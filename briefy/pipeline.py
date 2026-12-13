"""Feed pipeline: collect sources -> drop anything already posted -> curate -> store a batch (+ daily brief)."""
from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

from . import curate, sources, telegram, weather
from .config import Settings
from .db import Database
from .models import Section, StoryCard
from .textutil import canonical_url, github_repo_url

log = logging.getLogger(__name__)

FEED_ORDER = ("ai", "github", "dev", "hacks", "models", "freebies", "world")


@dataclass
class RunResult:
    kind: str
    batch_id: int | None
    new_posts: int
    provider: str
    llm: bool
    seconds: float
    message: str
    sent: bool | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def post_key(url: str) -> str:
    return canonical_url(github_repo_url(url) or url)


def interleave(sections: list[Section]) -> list[StoryCard]:
    """Mix categories so the main feed alternates topics instead of showing six repos in a row."""
    queues = {s.key: list(s.items) for s in sections}
    ordered: list[StoryCard] = []
    while any(queues.values()):
        for key in FEED_ORDER:
            if queues.get(key):
                ordered.append(queues[key].pop(0))
    return ordered


def card_to_post(card: StoryCard) -> dict:
    extra = dict(card.extra)
    for name in ("stars_today", "stars_total", "language", "lang_color"):
        if getattr(card, name):
            extra[name] = getattr(card, name)
    return {
        "category": card.category, "title": card.title, "summary": card.summary, "tag": card.tag,
        "source_name": card.source_name, "source_url": card.source_url, "canonical": post_key(card.source_url),
        "github_url": card.github_url, "discussion_url": card.discussion_url,
        "discussion_label": card.discussion_label, "extra": extra,
    }


def upcoming_deadlines(db: Database, now: datetime, days: int = 21) -> list[dict]:
    horizon = now + timedelta(days=days)
    items = []
    for task in db.tasks(include_done=False):
        due = datetime.fromisoformat(task["due_at"])
        due = due if due.tzinfo else due.replace(tzinfo=now.tzinfo)
        if now - timedelta(days=2) < due < horizon:
            items.append({"id": task["id"], "kind": task["kind"], "title": task["title"], "due": due})
    return sorted(items, key=lambda d: d["due"])


def run(settings: Settings, db: Database, *,
        kind: str = "daily", use_llm: bool = True, send: bool = False) -> RunResult:
    started = time.monotonic()
    now = datetime.now(settings.tz)
    prefs = db.get_settings()
    custom = [f for f in db.feeds() if f["enabled"]]
    log.info("Briefy %s run — %s", kind, now.strftime("%Y-%m-%d %H:%M"))

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="brief") as pool:
        wx_job = pool.submit(weather.fetch_weather, settings) if send else None
        items, statuses = sources.collect_all(settings, now, [sources.custom_feed_source(f) for f in custom],
                                              set(prefs.get("disabled_sources") or []))

    by_key = {s.key: s for s in statuses}
    for feed in custom:
        status = by_key.get(f"custom:{feed['id']}")
        if status:
            db.record_feed_status(feed["id"], status.ok, status.count, status.error)

    posted = db.posted_canonicals([post_key(i.url) for i in items])
    fresh = [i for i in items if post_key(i.url) not in posted]
    log.info("%d candidates, %d new since earlier batches", len(items), len(fresh))
    if not fresh and kind == "refresh":
        return RunResult(kind, None, 0, "", False, round(time.monotonic() - started, 1),
                         "You're all caught up — nothing new right now.")

    cands = curate.Candidates(fresh, now)
    curation = curate.curate(cands, settings, use_llm=use_llm)
    posts = [card_to_post(card) for card in interleave(curation.sections)]
    stats = {"highlights": curation.highlights, "attempts": curation.attempts,
             "health": [asdict(s) for s in statuses], "candidates": len(fresh)}
    batch_id, inserted = db.add_batch(kind, posts, curation.provider, curation.model, curation.llm, stats)
    result = RunResult(kind, batch_id, inserted, curation.provider, curation.llm,
                       round(time.monotonic() - started, 1),
                       f"{inserted} new post{'s' if inserted != 1 else ''}" if inserted else "Nothing new right now.")

    if send:
        result.sent = send_brief(settings, db, now, wx_job.result(), curation.highlights)
    log.info("Run done in %.1fs: %s (curated by %s)", result.seconds, result.message, curation.provider)
    return result


def send_brief(settings: Settings, db: Database, now: datetime, wx: weather.WeatherReport,
               highlights: list[str]) -> bool:
    if not settings.telegram_enabled:
        log.warning("Telegram not configured — brief not sent")
        return False
    ctx = {"date_short": f"{now:%a} {now.day} {now:%b}", "weather": wx, "highlights": highlights, "now": now,
           "deadlines": upcoming_deadlines(db, now)}
    ok = telegram.send_briefing(settings, telegram.build_brief(ctx, settings.public_url))
    if ok:
        db.set_meta("brief_sent", now.date().isoformat())
    return ok
