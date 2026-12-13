"""SQLite storage: feed posts, likes, comments, to-dos, custom feeds, settings, sessions."""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    kind TEXT NOT NULL,                     -- daily | refresh
    provider TEXT, model TEXT, llm INTEGER NOT NULL DEFAULT 0,
    stats TEXT NOT NULL DEFAULT '{}'        -- JSON: highlights, health, attempts, weather snapshot
);
CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id INTEGER NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
    sort_key INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    category TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    tag TEXT NOT NULL DEFAULT '',
    source_name TEXT NOT NULL DEFAULT '',
    source_url TEXT NOT NULL,
    canonical TEXT NOT NULL UNIQUE,
    github_url TEXT, discussion_url TEXT, discussion_label TEXT,
    extra TEXT NOT NULL DEFAULT '{}',
    liked_at TEXT, seen_at TEXT
);
CREATE INDEX IF NOT EXISTS posts_sort ON posts(sort_key DESC);
CREATE INDEX IF NOT EXISTS posts_liked ON posts(liked_at);
CREATE TABLE IF NOT EXISTS comments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id INTEGER NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS comments_post ON comments(post_id);
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,                     -- task | deadline
    title TEXT NOT NULL,
    due_at TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    done_at TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS feeds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL, url TEXT NOT NULL UNIQUE, pool TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    last_ok_at TEXT, last_error TEXT, last_count INTEGER
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    created_at TEXT NOT NULL, expires_at TEXT NOT NULL, user_agent TEXT NOT NULL DEFAULT ''
);
"""

DEFAULT_SETTINGS: dict[str, Any] = {
    "brief_time": "07:45",
    "disabled_sources": [],
}

TASK_KINDS = ("task", "deadline")
POOLS = ("github", "dev", "ai", "models", "security", "freebies", "world")


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _password_hash(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 200_000).hex()


class Database:
    def __init__(self, path: Path, tz):
        self.path = Path(path)
        self.tz = tz
        self._local = threading.local()
        self._lock = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            self.conn().executescript(SCHEMA)  # executescript manages its own transaction

    # ------------------------------------------------------------ plumbing
    def conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=10, isolation_level=None, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=5000")
            self._local.conn = conn
        return conn

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = self.conn()
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise

    def now(self) -> str:
        return datetime.now(self.tz).isoformat(timespec="seconds")

    def _rows(self, sql: str, args: tuple | list = ()) -> list[dict]:
        return [dict(r) for r in self.conn().execute(sql, args).fetchall()]

    def _row(self, sql: str, args: tuple | list = ()) -> dict | None:
        row = self.conn().execute(sql, args).fetchone()
        return dict(row) if row else None

    # ------------------------------------------------------------ meta & settings
    def get_meta(self, key: str, default: str | None = None) -> str | None:
        row = self._row("SELECT value FROM meta WHERE key=?", (key,))
        return row["value"] if row else default

    def set_meta(self, key: str, value: str) -> None:
        with self.tx() as conn:
            conn.execute("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                         (key, value))

    def get_settings(self) -> dict[str, Any]:
        stored = {r["key"]: json.loads(r["value"]) for r in self._rows("SELECT key, value FROM settings")}
        return {**DEFAULT_SETTINGS, **{k: v for k, v in stored.items() if k in DEFAULT_SETTINGS}}

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        clean = {}
        for key, value in patch.items():
            if key not in DEFAULT_SETTINGS:
                raise ValueError(f"unknown setting {key!r}")
            default = DEFAULT_SETTINGS[key]
            if isinstance(default, bool):
                value = bool(value)
            elif isinstance(default, int):
                value = int(value)
            elif isinstance(default, list):
                value = [str(v) for v in value]
            else:
                value = str(value).strip()
            if key == "brief_time":
                datetime.strptime(value, "%H:%M")
            clean[key] = value
        with self.tx() as conn:
            for key, value in clean.items():
                conn.execute("INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                             (key, json.dumps(value)))
        return self.get_settings()

    # ------------------------------------------------------------ posts
    def posted_canonicals(self, canonicals: list[str]) -> set[str]:
        found: set[str] = set()
        for i in range(0, len(canonicals), 500):
            chunk = canonicals[i:i + 500]
            marks = ",".join("?" * len(chunk))
            found |= {r["canonical"] for r in self._rows(f"SELECT canonical FROM posts WHERE canonical IN ({marks})", chunk)}
        return found

    def add_batch(self, kind: str, posts: list[dict], provider: str | None, model: str | None, llm: bool,
                  stats: dict) -> tuple[int, int]:
        """Store a curated batch. posts are in display order. Returns (batch_id, posts inserted)."""
        now = self.now()
        with self.tx() as conn:
            batch_id = conn.execute(
                "INSERT INTO batches(created_at, kind, provider, model, llm, stats) VALUES(?, ?, ?, ?, ?, ?)",
                (now, kind, provider, model, int(llm), json.dumps(stats, ensure_ascii=False, default=str))).lastrowid
            inserted = 0
            for rank, post in enumerate(posts):
                cur = conn.execute(
                    "INSERT OR IGNORE INTO posts(batch_id, sort_key, created_at, category, title, summary, tag, "
                    "source_name, source_url, canonical, github_url, discussion_url, discussion_label, extra) "
                    "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (batch_id, batch_id * 10000 + (9999 - rank), now, post["category"], post["title"], post["summary"],
                     post.get("tag") or "", post.get("source_name") or "", post["source_url"], post["canonical"],
                     post.get("github_url"), post.get("discussion_url"), post.get("discussion_label"),
                     json.dumps(post.get("extra") or {}, ensure_ascii=False)))
                inserted += cur.rowcount
        return batch_id, inserted

    def latest_batch(self, kind: str | None = None) -> dict | None:
        sql = "SELECT * FROM batches" + (" WHERE kind=?" if kind else "") + " ORDER BY id DESC LIMIT 1"
        row = self._row(sql, (kind,) if kind else ())
        if row:
            row["stats"] = json.loads(row["stats"] or "{}")
        return row

    def _post_rows(self, where: str, args: list, limit: int) -> list[dict]:
        rows = self._rows(
            "SELECT p.*, (SELECT COUNT(*) FROM comments c WHERE c.post_id = p.id) AS comment_count "
            f"FROM posts p {where} ORDER BY p.sort_key DESC LIMIT ?", [*args, limit])
        for row in rows:
            row["extra"] = json.loads(row["extra"] or "{}")
            row["liked"] = bool(row.pop("liked_at"))
            row["seen"] = bool(row.pop("seen_at"))
            row.pop("canonical", None)
        return rows

    def feed(self, before: int | None = None, limit: int = 20, category: str | None = None,
             query: str | None = None, liked: bool = False) -> list[dict]:
        clauses, args = [], []
        if before:
            clauses.append("p.sort_key < ?")
            args.append(before)
        if category:
            clauses.append("p.category = ?")
            args.append(category)
        if query:
            clauses.append("(p.title LIKE ? OR p.summary LIKE ? OR p.source_name LIKE ? OR p.tag LIKE ?)")
            args += [f"%{query}%"] * 4
        if liked:
            clauses.append("p.liked_at IS NOT NULL")
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        return self._post_rows(where, args, max(1, min(limit, 60)))

    def post(self, post_id: int) -> dict | None:
        rows = self._post_rows("WHERE p.id = ?", [post_id], 1)
        return rows[0] if rows else None

    def set_like(self, post_id: int, liked: bool) -> bool:
        with self.tx() as conn:
            cur = conn.execute("UPDATE posts SET liked_at=? WHERE id=?", (self.now() if liked else None, post_id))
        return cur.rowcount > 0

    def mark_seen(self, post_ids: list[int]) -> None:
        if not post_ids:
            return
        marks = ",".join("?" * len(post_ids))
        with self.tx() as conn:
            conn.execute(f"UPDATE posts SET seen_at=? WHERE seen_at IS NULL AND id IN ({marks})",
                         [self.now(), *post_ids])

    def counts(self) -> dict[str, int]:
        row = self._row("SELECT COUNT(*) AS posts, SUM(liked_at IS NOT NULL) AS saved, "
                        "SUM(seen_at IS NULL) AS unseen FROM posts") or {}
        todo = self._row("SELECT COUNT(*) AS n FROM tasks WHERE done_at IS NULL") or {"n": 0}
        return {"posts": row.get("posts") or 0, "saved": row.get("saved") or 0,
                "unseen": row.get("unseen") or 0, "todo": todo["n"]}

    # ------------------------------------------------------------ comments
    def comments(self, post_id: int) -> list[dict]:
        return self._rows("SELECT * FROM comments WHERE post_id=? ORDER BY id", (post_id,))

    def add_comment(self, post_id: int, body: str) -> dict:
        body = body.strip()
        if not body:
            raise ValueError("empty comment")
        with self.tx() as conn:
            if not conn.execute("SELECT 1 FROM posts WHERE id=?", (post_id,)).fetchone():
                raise KeyError(post_id)
            cid = conn.execute("INSERT INTO comments(post_id, body, created_at) VALUES(?, ?, ?)",
                               (post_id, body[:2000], self.now())).lastrowid
        return self._row("SELECT * FROM comments WHERE id=?", (cid,))

    def delete_comment(self, comment_id: int) -> bool:
        with self.tx() as conn:
            return conn.execute("DELETE FROM comments WHERE id=?", (comment_id,)).rowcount > 0

    # ------------------------------------------------------------ tasks (tasks / deadlines)
    def tasks(self, include_done: bool = True) -> list[dict]:
        sql = "SELECT * FROM tasks" + ("" if include_done else " WHERE done_at IS NULL") + " ORDER BY due_at"
        return self._rows(sql)

    def add_task(self, kind: str, title: str, due_at: str, notes: str = "") -> dict:
        self._check_task(kind, title, due_at)
        with self.tx() as conn:
            tid = conn.execute("INSERT INTO tasks(kind, title, due_at, notes, created_at) VALUES(?, ?, ?, ?, ?)",
                               (kind, title.strip()[:200], due_at, notes.strip()[:2000],
                                self.now())).lastrowid
        return self._row("SELECT * FROM tasks WHERE id=?", (tid,))

    def update_task(self, task_id: int, **fields) -> dict | None:
        current = self._row("SELECT * FROM tasks WHERE id=?", (task_id,))
        if not current:
            return None
        merged = {**current, **{k: v for k, v in fields.items() if v is not None and k in
                                {"kind", "title", "due_at", "notes"}}}
        self._check_task(merged["kind"], merged["title"], merged["due_at"])
        with self.tx() as conn:
            conn.execute("UPDATE tasks SET kind=?, title=?, due_at=?, notes=? WHERE id=?",
                         (merged["kind"], merged["title"].strip()[:200],
                          merged["due_at"], merged["notes"].strip()[:2000], task_id))
        return self._row("SELECT * FROM tasks WHERE id=?", (task_id,))

    def set_task_done(self, task_id: int, done: bool) -> dict | None:
        with self.tx() as conn:
            conn.execute("UPDATE tasks SET done_at=? WHERE id=?", (self.now() if done else None, task_id))
        return self._row("SELECT * FROM tasks WHERE id=?", (task_id,))

    def delete_task(self, task_id: int) -> bool:
        with self.tx() as conn:
            return conn.execute("DELETE FROM tasks WHERE id=?", (task_id,)).rowcount > 0

    @staticmethod
    def _check_task(kind: str, title: str, due_at: str) -> None:
        if kind not in TASK_KINDS:
            raise ValueError(f"kind must be one of {TASK_KINDS}")
        if not (title or "").strip():
            raise ValueError("title is required")
        datetime.fromisoformat(due_at)

    # ------------------------------------------------------------ custom RSS feeds
    def feeds(self) -> list[dict]:
        rows = self._rows("SELECT * FROM feeds ORDER BY id")
        for row in rows:
            row["enabled"] = bool(row["enabled"])
        return rows

    def add_feed(self, name: str, url: str, pool: str) -> dict:
        if pool not in POOLS:
            raise ValueError(f"category must be one of {POOLS}")
        with self.tx() as conn:
            fid = conn.execute("INSERT INTO feeds(name, url, pool, created_at) VALUES(?, ?, ?, ?)",
                               (name.strip()[:80] or url, url.strip(), pool, self.now())).lastrowid
        return self._row("SELECT * FROM feeds WHERE id=?", (fid,))

    def update_feed(self, feed_id: int, **fields) -> dict | None:
        current = self._row("SELECT * FROM feeds WHERE id=?", (feed_id,))
        if not current:
            return None
        name = (fields.get("name") or current["name"]).strip()[:80]
        pool = fields.get("pool") or current["pool"]
        if pool not in POOLS:
            raise ValueError(f"category must be one of {POOLS}")
        enabled = current["enabled"] if fields.get("enabled") is None else int(bool(fields["enabled"]))
        with self.tx() as conn:
            conn.execute("UPDATE feeds SET name=?, pool=?, enabled=? WHERE id=?", (name, pool, enabled, feed_id))
        return self._row("SELECT * FROM feeds WHERE id=?", (feed_id,))

    def delete_feed(self, feed_id: int) -> bool:
        with self.tx() as conn:
            return conn.execute("DELETE FROM feeds WHERE id=?", (feed_id,)).rowcount > 0

    def record_feed_status(self, feed_id: int, ok: bool, count: int, error: str | None) -> None:
        with self.tx() as conn:
            conn.execute("UPDATE feeds SET last_ok_at=COALESCE(?, last_ok_at), last_error=?, last_count=? WHERE id=?",
                         (self.now() if ok else None, None if ok else error, count, feed_id))

    # ------------------------------------------------------------ sessions
    def bind_password(self, password: str) -> None:
        """Sessions belong to the password they were opened with: a changed password ends them all."""
        salt, _, digest = (self.get_meta("password_check") or "").partition(":")
        if salt and hmac.compare_digest(_password_hash(password, salt), digest):
            return
        salt = secrets.token_hex(16)
        with self.tx() as conn:
            conn.execute("DELETE FROM sessions")
            conn.execute("INSERT INTO meta(key, value) VALUES('password_check', ?) "
                         "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                         (f"{salt}:{_password_hash(password, salt)}",))

    def create_session(self, user_agent: str = "", days: int = 90) -> str:
        token = secrets.token_urlsafe(32)
        now = datetime.now(self.tz)
        with self.tx() as conn:
            conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now.isoformat(),))
            conn.execute("INSERT INTO sessions(token_hash, created_at, expires_at, user_agent) VALUES(?, ?, ?, ?)",
                         (_hash(token), now.isoformat(timespec="seconds"),
                          (now + timedelta(days=days)).isoformat(timespec="seconds"), user_agent[:200]))
        return token

    def session_valid(self, token: str | None) -> bool:
        if not token:
            return False
        row = self._row("SELECT expires_at FROM sessions WHERE token_hash=?", (_hash(token),))
        return bool(row) and row["expires_at"] > datetime.now(self.tz).isoformat()

    def delete_session(self, token: str | None) -> None:
        if token:
            with self.tx() as conn:
                conn.execute("DELETE FROM sessions WHERE token_hash=?", (_hash(token),))
