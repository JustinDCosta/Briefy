"""Watch list and read-later: storage, background thread and API. Alerts go out over Telegram."""
from __future__ import annotations

import html
import json
import logging
import sqlite3
import threading
import time
from contextlib import closing

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import telegram, watchers
from .config import Settings
from .curate import LLMWaterfallRouter

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS watches (
    id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, name TEXT NOT NULL, target TEXT NOT NULL,
    arg TEXT NOT NULL DEFAULT '', state TEXT NOT NULL DEFAULT '{}', checked REAL NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS watch_alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL,
    sent INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS later (
    id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT NOT NULL UNIQUE, title TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '', at REAL NOT NULL
);
"""
SUMMARY_PROMPT = 'Summarise the article in three short sentences. Use only the article. Reply as JSON: {"telegram_highlights": ["...", "...", "..."]}'


class WatchIn(BaseModel):
    kind: str
    target: str = Field(default="", max_length=1000)
    arg: str = Field(default="", max_length=300)
    name: str = Field(default="", max_length=120)


class LinkIn(BaseModel):
    url: str = Field(max_length=2000)


class Watcher(threading.Thread):
    """Runs due checks in its own thread so a slow site never delays the daily brief."""

    def __init__(self, settings: Settings):
        super().__init__(name="watcher", daemon=True)
        self.settings = settings
        self._halt = threading.Event()
        self.wake = threading.Event()
        with self._db() as c, c:
            c.executescript(SCHEMA)

    def _db(self):
        c = sqlite3.connect(self.settings.db_path, timeout=30)
        c.row_factory = sqlite3.Row
        return closing(c)

    def query(self, sql: str, args: tuple = ()) -> list[dict]:
        with self._db() as c, c:
            return [dict(r) for r in c.execute(sql, args).fetchall()]

    # ------------------------------------------------------------ watches
    def add(self, kind: str, target: str, arg: str = "", name: str = "") -> int:
        if kind not in watchers.KINDS:
            raise ValueError("Unknown watch type")
        target, arg = target.strip(), arg.strip()
        if kind == "calendar":
            target = target.replace("webcal://", "https://", 1)
        if kind in ("page", "price", "rss", "calendar") and not target.startswith(("http://", "https://")):
            raise ValueError("A http(s) URL is needed")
        if kind in ("release", "youtube") and not target:
            raise ValueError("Target is empty")
        with self._db() as c, c:
            return c.execute("INSERT INTO watches(kind,name,target,arg) VALUES(?,?,?,?)",
                             (kind, name.strip() or target or kind, target, arg)).lastrowid

    def check(self, watch_id: int) -> None:
        rows = self.query("SELECT * FROM watches WHERE id=?", (watch_id,))
        if not rows:
            return
        watch = rows[0]
        state, error, message = json.loads(watch["state"]), "", None
        try:
            state, message = watchers.KINDS[watch["kind"]][0](watch, state)
            state.pop("fails", None)
        except Exception as exc:  # noqa: BLE001 - any site can break in any way
            error = f"{type(exc).__name__}: {exc}"[:200]
            state["fails"] = state.get("fails", 0) + 1
            if state["fails"] == 5:  # once, until it works again
                message = f"This watch keeps failing: {error}"
        new = state.pop("new", [])
        if new and watch["kind"] in ("rss",) and not message and watch["checked"]:
            message = "\n".join(item["title"] for item in new[:5])
        self.query("UPDATE watches SET state=?, checked=?, error=? WHERE id=?",
                   (json.dumps(state), time.time(), error, watch_id))
        if message:
            self.query("INSERT INTO watch_alerts(at,title,body) VALUES(?,?,?)", (time.time(), watch["name"], message))
            self.flush()

    def flush(self) -> None:
        """Send pending alerts; whatever fails is retried on the next tick."""
        if not self.settings.telegram_enabled:
            return
        for alert in self.query("SELECT * FROM watch_alerts WHERE sent=0 AND at>? ORDER BY id LIMIT 10",
                                (time.time() - 2 * 86400,)):
            text = f"🔔 <b>{html.escape(alert['title'])}</b>\n{html.escape(alert['body'][:3000])}"
            if not telegram.send_briefing(self.settings, text, button_path="static/watch.html"):
                return
            self.query("UPDATE watch_alerts SET sent=1 WHERE id=?", (alert["id"],))

    # ------------------------------------------------------------ read later
    def save(self, url: str) -> None:
        url = url.strip()
        if not url.startswith(("http://", "https://")):
            raise ValueError("A http(s) URL is needed")
        self.query("INSERT OR IGNORE INTO later(url,title,at) VALUES(?,?,?)", (url, url, time.time()))
        self.wake.set()

    def summarise_pending(self) -> None:
        for row in self.query("SELECT id,url FROM later WHERE summary=''"):
            try:
                title, text = watchers.article(row["url"])
            except Exception as exc:  # noqa: BLE001
                title, text = row["url"], ""
                summary = f"Could not fetch: {type(exc).__name__}"
            else:
                summary = self._summary(title, text) if len(text) > 200 else "Too little text to summarise."
            if summary:  # no provider available: try again later
                self.query("UPDATE later SET title=?, summary=? WHERE id=?", (title, summary, row["id"]))

    def _summary(self, title: str, text: str) -> str:
        router = LLMWaterfallRouter(self.settings.providers, timeout=self.settings.llm_timeout)
        answer = router.run(SUMMARY_PROMPT, lambda limit: f"{title}\n\n{text}"[:limit],
                            lambda data: " ".join(str(s).strip() for s in data["telegram_highlights"]))
        return answer[0] if answer else ""

    # ------------------------------------------------------------ loop
    def tick(self) -> None:
        for watch in self.query("SELECT id,kind,checked FROM watches"):
            kind = watchers.KINDS.get(watch["kind"])
            if kind and time.time() - watch["checked"] >= kind[1] * 60:
                self.check(watch["id"])
        self.summarise_pending()
        self.flush()
        self.query("DELETE FROM watch_alerts WHERE at<?", (time.time() - 60 * 86400,))

    def run(self) -> None:
        while not self._halt.is_set():
            try:
                self.tick()
            except Exception:  # noqa: BLE001
                log.exception("Watcher tick failed")
            self.wake.wait(60)
            self.wake.clear()

    def stop(self) -> None:
        self._halt.set()
        self.wake.set()

    # ------------------------------------------------------------ API
    def router(self) -> APIRouter:
        api = APIRouter(prefix="/api")

        def guarded(action):
            try:
                return action()
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None

        @api.get("/watches")
        def listing() -> dict:
            watches = self.query("SELECT * FROM watches ORDER BY id")
            for w in watches:
                w["value"] = json.loads(w.pop("state")).get("value", "")
            return {"watches": watches, "kinds": {k: v[2] for k, v in watchers.KINDS.items()},
                    "later": self.query("SELECT * FROM later ORDER BY id DESC LIMIT 30"),
                    "alerts": self.query("SELECT * FROM watch_alerts ORDER BY id DESC LIMIT 15")}

        @api.post("/watches")
        def create(body: WatchIn) -> dict:
            watch_id = guarded(lambda: self.add(body.kind, body.target, body.arg, body.name))
            self.check(watch_id)
            return {"ok": True, "id": watch_id}

        @api.post("/watches/{watch_id}/check")
        def check_now(watch_id: int) -> dict:
            self.check(watch_id)
            return {"ok": True}

        @api.delete("/watches/{watch_id}")
        def remove(watch_id: int) -> dict:
            self.query("DELETE FROM watches WHERE id=?", (watch_id,))
            return {"ok": True}

        @api.post("/later")
        def save_link(body: LinkIn) -> dict:
            guarded(lambda: self.save(body.url))
            return {"ok": True}

        @api.delete("/later/{link_id}")
        def forget(link_id: int) -> dict:
            self.query("DELETE FROM later WHERE id=?", (link_id,))
            return {"ok": True}

        return api
