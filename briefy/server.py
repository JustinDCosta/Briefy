"""Briefy web app: JSON API + single-page Instagram-style UI + background scheduler (one process)."""
from __future__ import annotations

import hmac
import logging
import threading
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any

import feedparser
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__, sources
from .config import Settings
from .db import POOLS, Database
from .net import FEED_ACCEPT, FetchError, http_get
from .pipeline import upcoming_deadlines
from .scheduler import JobRunner, LiveData, Scheduler
from .textutil import html_to_text, safe_url
from .watch import Watcher

log = logging.getLogger(__name__)
COOKIE = "briefy_session"


# ---------------------------------------------------------------- request bodies
class LoginIn(BaseModel):
    password: str = Field(max_length=200)


class LikeIn(BaseModel):
    liked: bool


class CommentIn(BaseModel):
    body: str = Field(min_length=1, max_length=2000)


class SeenIn(BaseModel):
    ids: list[int] = Field(max_length=200)


class TaskIn(BaseModel):
    kind: str
    title: str = Field(min_length=1, max_length=200)
    due_at: str
    notes: str = ""


class TaskPatch(BaseModel):
    kind: str | None = None
    title: str | None = None
    due_at: str | None = None
    notes: str | None = None

class DoneIn(BaseModel):
    done: bool


class FeedIn(BaseModel):
    name: str = Field(default="", max_length=80)
    url: str
    pool: str


class FeedPatch(BaseModel):
    name: str | None = None
    pool: str | None = None
    enabled: bool | None = None


class ToggleIn(BaseModel):
    enabled: bool


class UrlIn(BaseModel):
    url: str


class BriefIn(BaseModel):
    send: bool = True


class _LoginLimiter:
    def __init__(self, attempts: int = 8, window: float = 300):
        self.attempts, self.window = attempts, window
        self._hits: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            hits = self._hits[key]
            while hits and now - hits[0] > self.window:
                hits.popleft()
            if len(hits) >= self.attempts:
                return False
            hits.append(now)
            return True


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def create_app(settings: Settings, *, start_scheduler: bool = True) -> FastAPI:
    db = Database(settings.db_path, settings.tz)
    db.bind_password(settings.password)
    jobs = JobRunner(settings, db)
    live = LiveData(settings)
    scheduler = Scheduler(settings, db, jobs)
    limiter = _LoginLimiter()
    watcher = Watcher(settings)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if start_scheduler:
            scheduler.start()
            watcher.start()
        yield
        scheduler.stop()
        watcher.stop()

    app = FastAPI(title="Briefy", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None,
                  openapi_url=None)
    app.state.db, app.state.jobs, app.state.scheduler = db, jobs, scheduler

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'; "
            "connect-src 'self'; manifest-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        path = request.url.path
        if path.startswith("/api/") or path in ("/", "/index.html"):
            response.headers["Cache-Control"] = "no-store"
        elif path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache"  # revalidate (ETag) so updates are picked up at once
        return response

    # ------------------------------------------------------------ auth
    def authed(request: Request) -> bool:
        return not settings.password or db.session_valid(request.cookies.get(COOKIE))

    def guard(request: Request) -> None:
        if not authed(request):
            raise HTTPException(401, "Login required")
        if request.method not in ("GET", "HEAD") and request.headers.get("x-briefy") != "1":
            raise HTTPException(403, "Missing X-Briefy header")

    api = Depends(guard)
    app.include_router(watcher.router(), dependencies=[api])

    @app.get("/api/me")
    def me(request: Request) -> dict:
        return {"authenticated": authed(request), "password_set": bool(settings.password), "version": __version__,
                "app": "Briefy"}

    @app.post("/api/login")
    def login(body: LoginIn, request: Request, response: Response) -> dict:
        client = request.client.host if request.client else "?"
        if not limiter.allow(client):
            raise HTTPException(429, "Too many attempts — wait a few minutes")
        if not settings.password:
            return {"ok": True}
        if not hmac.compare_digest(body.password.encode(), settings.password.encode()):
            raise HTTPException(401, "Wrong password")
        token = db.create_session(request.headers.get("user-agent", ""))
        response.set_cookie(COOKIE, token, max_age=90 * 86400, httponly=True, samesite="lax",
                            secure=request.url.scheme == "https", path="/")
        return {"ok": True}

    @app.post("/api/logout")
    def logout(request: Request, response: Response) -> dict:
        db.delete_session(request.cookies.get(COOKIE))
        response.delete_cookie(COOKIE, path="/")
        return {"ok": True}

    # ------------------------------------------------------------ today / live
    @app.get("/api/today", dependencies=[api])
    def today() -> dict:
        now = datetime.now(settings.tz)
        latest = db.latest_batch("daily") or db.latest_batch()
        hour = now.hour
        greeting = ("Good morning", "☀️") if hour < 12 else ("Good afternoon", "🌤️") if hour < 18 else ("Good evening", "🌙")
        return {
            "now": _iso(now), "date_long": f"{now:%A} {now.day} {now:%B}", "greeting": greeting[0],
            "greeting_emoji": greeting[1],
            "highlights": (latest or {}).get("stats", {}).get("highlights", []),
            "brief": {"at": latest["created_at"], "provider": latest["provider"], "model": latest["model"],
                      "llm": bool(latest["llm"])} if latest else None,
            "deadlines": [{**d, "due": _iso(d["due"])} for d in upcoming_deadlines(db, now)],
            "counts": db.counts(), "job": jobs.snapshot(),
        }

    @app.get("/api/weather", dependencies=[api])
    def weather_now() -> dict:
        return live.weather()

    # ------------------------------------------------------------ feed
    @app.get("/api/feed", dependencies=[api])
    def feed(before: int | None = None, limit: int = 20, category: str | None = None, q: str | None = None) -> dict:
        posts = db.feed(before=before, limit=limit, category=category or None, query=(q or "").strip() or None)
        return {"posts": posts, "next": posts[-1]["sort_key"] if len(posts) >= min(limit, 60) else None}

    @app.get("/api/saved", dependencies=[api])
    def saved(before: int | None = None, limit: int = 30) -> dict:
        posts = db.feed(before=before, limit=limit, liked=True)
        return {"posts": posts, "next": posts[-1]["sort_key"] if len(posts) >= min(limit, 60) else None}

    @app.get("/api/posts/{post_id}", dependencies=[api])
    def get_post(post_id: int) -> dict:
        post = db.post(post_id)
        if not post:
            raise HTTPException(404, "Post not found")
        return post

    @app.post("/api/posts/{post_id}/like", dependencies=[api])
    def like(post_id: int, body: LikeIn) -> dict:
        if not db.set_like(post_id, body.liked):
            raise HTTPException(404, "Post not found")
        return {"ok": True, "liked": body.liked}

    @app.get("/api/posts/{post_id}/comments", dependencies=[api])
    def list_comments(post_id: int) -> list[dict]:
        return db.comments(post_id)

    @app.post("/api/posts/{post_id}/comments", dependencies=[api])
    def add_comment(post_id: int, body: CommentIn) -> dict:
        try:
            return db.add_comment(post_id, body.body)
        except KeyError:
            raise HTTPException(404, "Post not found") from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @app.delete("/api/comments/{comment_id}", dependencies=[api])
    def delete_comment(comment_id: int) -> dict:
        return {"ok": db.delete_comment(comment_id)}

    @app.post("/api/seen", dependencies=[api])
    def seen(body: SeenIn) -> dict:
        db.mark_seen(body.ids)
        return {"ok": True}

    @app.post("/api/refresh", dependencies=[api])
    def refresh() -> JSONResponse:
        started, message = jobs.start("refresh")
        return JSONResponse({"started": started, "message": message, "job": jobs.snapshot()},
                            status_code=202 if started else 409)

    @app.post("/api/brief", dependencies=[api])
    def brief(body: BriefIn) -> JSONResponse:
        started, message = jobs.start("daily", send=body.send)
        return JSONResponse({"started": started, "message": message, "job": jobs.snapshot()},
                            status_code=202 if started else 409)

    @app.get("/api/jobs", dependencies=[api])
    def job_state() -> dict:
        return jobs.snapshot()

    # ------------------------------------------------------------ to-dos & deadlines
    @app.get("/api/tasks", dependencies=[api])
    def tasks() -> dict:
        return {"tasks": db.tasks(include_done=True)}

    @app.post("/api/tasks", dependencies=[api])
    def add_task(body: TaskIn) -> dict:
        try:
            return db.add_task(body.kind, body.title, body.due_at, body.notes)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @app.patch("/api/tasks/{task_id}", dependencies=[api])
    def edit_task(task_id: int, body: TaskPatch) -> dict:
        try:
            task = db.update_task(task_id, **body.model_dump(exclude_none=True))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if not task:
            raise HTTPException(404, "Task not found")
        return task

    @app.post("/api/tasks/{task_id}/done", dependencies=[api])
    def task_done(task_id: int, body: DoneIn) -> dict:
        task = db.set_task_done(task_id, body.done)
        if not task:
            raise HTTPException(404, "Task not found")
        return task

    @app.delete("/api/tasks/{task_id}", dependencies=[api])
    def delete_task(task_id: int) -> dict:
        return {"ok": db.delete_task(task_id)}

    # ------------------------------------------------------------ sources & custom feeds
    @app.get("/api/sources", dependencies=[api])
    def list_sources() -> dict:
        disabled = set(db.get_settings()["disabled_sources"]) | set(settings.disabled_sources)
        latest = db.latest_batch() or {}
        health = {h["key"]: h for h in (latest.get("stats") or {}).get("health", [])}
        builtin = [{"key": key, "name": name, "pool": pool, "enabled": key not in disabled,
                    "locked": key in settings.disabled_sources, "health": health.get(key)}
                   for key, name, pool in sources.BUILTIN_SOURCES]
        return {"builtin": builtin, "custom": db.feeds(), "pools": list(POOLS)}

    @app.patch("/api/sources/{key}", dependencies=[api])
    def toggle_source(key: str, body: ToggleIn) -> dict:
        if key not in {k for k, _, _ in sources.BUILTIN_SOURCES}:
            raise HTTPException(404, "Unknown source")
        disabled = set(db.get_settings()["disabled_sources"])
        disabled.discard(key) if body.enabled else disabled.add(key)
        db.update_settings({"disabled_sources": sorted(disabled)})
        return {"ok": True}

    def _probe_feed(url: str) -> dict:
        if not safe_url(url):
            raise HTTPException(422, "Feed URL must start with http:// or https://")
        try:
            response = http_get(url, user_agent=settings.user_agent, headers={"Accept": FEED_ACCEPT}, timeout=(6, 15))
        except FetchError as exc:
            return {"ok": False, "error": str(exc), "title": "", "items": []}
        parsed = feedparser.parse(response.content)
        if not parsed.entries:
            return {"ok": False, "error": "No entries found — is this an RSS/Atom feed?", "title": "", "items": []}
        return {"ok": True, "error": None, "title": html_to_text(parsed.feed.get("title", ""))[:80],
                "items": [html_to_text(e.get("title", ""))[:120] for e in parsed.entries[:5]],
                "count": len(parsed.entries)}

    @app.post("/api/feeds/test", dependencies=[api])
    def test_feed(body: UrlIn) -> dict:
        return _probe_feed(body.url.strip())

    @app.post("/api/feeds", dependencies=[api])
    def add_feed(body: FeedIn) -> dict:
        probe = _probe_feed(body.url.strip())
        if not probe["ok"]:
            raise HTTPException(422, probe["error"])
        try:
            return db.add_feed(body.name.strip() or probe["title"] or body.url, body.url.strip(), body.pool)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        except Exception as exc:  # sqlite3.IntegrityError on duplicates
            raise HTTPException(409, "That feed is already in your list") from exc

    @app.patch("/api/feeds/{feed_id}", dependencies=[api])
    def edit_feed(feed_id: int, body: FeedPatch) -> dict:
        try:
            feed_row = db.update_feed(feed_id, **body.model_dump(exclude_none=True))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if not feed_row:
            raise HTTPException(404, "Feed not found")
        return feed_row

    @app.delete("/api/feeds/{feed_id}", dependencies=[api])
    def delete_feed(feed_id: int) -> dict:
        return {"ok": db.delete_feed(feed_id)}

    # ------------------------------------------------------------ settings & status
    @app.get("/api/settings", dependencies=[api])
    def get_settings() -> dict:
        return db.get_settings()

    @app.patch("/api/settings", dependencies=[api])
    def patch_settings(body: dict[str, Any]) -> dict:
        try:
            updated = db.update_settings(body)
        except (ValueError, TypeError) as exc:
            raise HTTPException(422, str(exc)) from None
        today_key = f"brief_at:{datetime.now(settings.tz).date().isoformat()}"
        if "brief_time" in body and db.get_meta(today_key):
            db.set_meta(today_key, "")  # recompute today's brief time
        return updated

    @app.get("/api/status", dependencies=[api])
    def status() -> dict:
        daily, refresh_batch = db.latest_batch("daily"), db.latest_batch("refresh")
        brief_at = db.get_meta(f"brief_at:{datetime.now(settings.tz).date().isoformat()}")
        return {
            "version": __version__,
            "providers": [{"label": p.label, "model": p.model, "configured": bool(p.api_key)} for p in settings.providers],
            "telegram": settings.telegram_enabled,
            "public_url": settings.public_url, "password": bool(settings.password),
            "last_daily": daily, "last_refresh": refresh_batch, "brief_at": brief_at or None,
            "brief_done": db.get_meta("brief_done"), "job": jobs.snapshot(), "counts": db.counts(),
        }

    @app.post("/api/telegram/test", dependencies=[api])
    def telegram_test() -> dict:
        from . import telegram
        if not settings.telegram_enabled:
            raise HTTPException(422, "Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env first")
        ok = telegram.send_briefing(settings, "✅ <b>Briefy</b> is connected — alerts and briefs will arrive here.")
        if not ok:
            raise HTTPException(502, "Telegram rejected the message — check the server logs")
        return {"ok": True}

    # ------------------------------------------------------------ the app shell
    web = settings.web_dir
    app.mount("/static", StaticFiles(directory=str(web / "static")), name="static")

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(web / "index.html", media_type="text/html")

    @app.get("/sw.js", include_in_schema=False)
    def service_worker() -> FileResponse:
        return FileResponse(web / "sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    @app.get("/manifest.webmanifest", include_in_schema=False)
    def manifest() -> FileResponse:
        return FileResponse(web / "manifest.webmanifest", media_type="application/manifest+json")

    return app


def serve(settings: Settings) -> None:
    import uvicorn
    app = create_app(settings)
    log.info("Briefy %s listening on http://%s:%d", __version__, settings.host, settings.port)
    uvicorn.run(app, host=settings.host, port=settings.port, log_level="warning", proxy_headers=True,
                forwarded_allow_ips="127.0.0.1")
