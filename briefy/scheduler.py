"""Background work inside the server process: feed jobs, live-data caches and the daily scheduler."""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import asdict
from datetime import datetime, time as dtime, timedelta

from . import pipeline, weather
from .config import Settings
from .db import Database

log = logging.getLogger(__name__)

REFRESH_COOLDOWN = 90        # seconds between on-demand refreshes (Reddit allows ~1 request/minute)
BRIEF_CATCH_UP = timedelta(hours=4)


class JobRunner:
    """Runs one feed pipeline at a time in a worker thread; the web UI polls its state."""

    def __init__(self, settings: Settings, db: Database):
        self.settings, self.db = settings, db
        self._lock = threading.Lock()
        self.state: dict = {"running": False, "kind": None, "started_at": None, "finished_at": None,
                            "result": None, "error": None}
        self._last_refresh = 0.0

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self.state)

    def start(self, kind: str, send: bool = False, use_llm: bool = True,
              scheduled: bool = False) -> tuple[bool, str]:
        with self._lock:
            if self.state["running"]:
                return False, f"A {self.state['kind']} run is already in progress"
            if kind == "refresh":
                wait = REFRESH_COOLDOWN - (time.monotonic() - self._last_refresh)
                if wait > 0:
                    return False, f"Just refreshed — try again in {int(wait) + 1}s"
                self._last_refresh = time.monotonic()
            self.state = {"running": True, "kind": kind, "started_at": self.db.now(), "finished_at": None,
                          "result": None, "error": None}
        threading.Thread(target=self._work, args=(kind, send, use_llm, scheduled), name=f"job-{kind}", daemon=True).start()
        return True, "started"

    def _work(self, kind: str, send: bool, use_llm: bool, scheduled: bool) -> None:
        result, error = None, None
        try:
            if kind == "resend":
                result = self._resend()
            else:
                result = pipeline.run(self.settings, self.db, kind=kind,
                                      use_llm=use_llm, send=send).to_dict()
            self._record_brief(result.get("sent"), scheduled)
        except Exception as exc:  # noqa: BLE001 - surface to the UI, keep the server alive
            log.exception("%s run failed", kind)
            error = f"{type(exc).__name__}: {exc}"
        with self._lock:
            self.state.update(running=False, finished_at=self.db.now(), result=result, error=error)

    def _record_brief(self, sent: bool | None, scheduled: bool) -> None:
        """Only the scheduled brief (or a manual send that makes up for a failed one) settles the day."""
        today = datetime.now(self.settings.tz).date().isoformat()
        if (sent and self.db.get_meta("brief_unsent") == today) or \
                (scheduled and (sent or not self.settings.telegram_enabled)):
            self.db.set_meta("brief_done", today)
        elif scheduled:
            self.db.set_meta("brief_unsent", today)

    def _resend(self) -> dict:
        """Send the already-built brief again: rebuilding would find its stories already posted."""
        now = datetime.now(self.settings.tz)
        batch = self.db.latest_batch("daily") or {"stats": {}}
        sent = pipeline.send_brief(self.settings, self.db, now, weather.fetch_weather(self.settings),
                                   batch["stats"].get("highlights", []))
        return {"sent": sent, "message": "Brief sent" if sent else "Brief not sent"}


class LiveData:
    """Short-lived caches so many open tabs don't multiply upstream API calls."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[float, object]] = {}

    def _cached(self, key: str, ttl: float, producer):
        with self._lock:
            hit = self._cache.get(key)
            if hit and time.monotonic() - hit[0] < ttl:
                return hit[1]
        value = producer()
        with self._lock:
            self._cache[key] = (time.monotonic(), value)
        return value

    def weather(self) -> dict:
        return self._cached("weather", 600, lambda: asdict(weather.fetch_weather(self.settings)))


class Scheduler(threading.Thread):
    """Ticks every 20 s and starts the daily brief."""

    def __init__(self, settings: Settings, db: Database, jobs: JobRunner):
        super().__init__(name="scheduler", daemon=True)
        self.settings, self.db, self.jobs = settings, db, jobs
        self._stop_event = threading.Event()
        self._last_brief_try = 0.0

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        log.info("Scheduler started")
        while not self._stop_event.is_set():
            try:
                self.tick(datetime.now(self.settings.tz))
            except Exception:  # noqa: BLE001
                log.exception("Scheduler tick failed")
            self._stop_event.wait(20)

    def brief_time(self, now: datetime) -> datetime:
        hh, mm = (int(x) for x in self.db.get_settings()["brief_time"].split(":"))
        at = datetime.combine(now.date(), dtime(hh, mm), tzinfo=self.settings.tz)
        self.db.set_meta(f"brief_at:{now.date().isoformat()}", at.isoformat())
        return at

    def tick(self, now: datetime) -> None:
        today = now.date().isoformat()
        if self.db.get_meta("brief_done") == today or time.monotonic() - self._last_brief_try <= 600:
            return
        at = self.brief_time(now)
        if at <= now <= at + BRIEF_CATCH_UP:
            kind = "resend" if self.db.get_meta("brief_unsent") == today else "daily"
            started, _ = self.jobs.start(kind, send=True, scheduled=True)
            if started:
                self._last_brief_try = time.monotonic()  # a failed run is retried every 10 min
                log.info("Daily brief started")
