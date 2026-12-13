#!/usr/bin/env python3
"""Briefy — CLI entry point.

    python main.py serve                      web app + scheduler (what systemd runs)
    python main.py brief [--no-telegram]      build today's brief now (also: --now)
    python main.py refresh                    pull more stories into the feed
    python main.py check                      validate .env and test every API / provider (also: --check)

Common flags: --no-llm (raw formatter), -v (debug logs).
Exit codes: 0 ok · 1 failure · 2 bad config.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from briefy import __version__, curate, telegram, weather
from briefy.config import ConfigError, Settings, load_settings

EXIT_OK, EXIT_FAILED, EXIT_CONFIG = 0, 1, 2
log = logging.getLogger("briefy")


def setup_logging(level: str, verbose: bool) -> None:
    under_journald = bool(os.environ.get("JOURNAL_STREAM"))  # journald adds its own timestamps
    fmt = "%(levelname)s %(name)s: %(message)s" if under_journald else "%(asctime)s %(levelname)-7s %(name)s: %(message)s"
    logging.basicConfig(level=logging.DEBUG if verbose else getattr(logging, level, logging.INFO),
                        format=fmt, datefmt="%H:%M:%S")
    # urllib3 logs retry warnings with full URLs (Telegram URLs embed the bot token) -> keep it quiet.
    for noisy in ("urllib3", "httpx", "httpcore", "httpx2", "httpcore2", "openai", "charset_normalizer",
                  "uvicorn.access"):
        logging.getLogger(noisy).setLevel(logging.ERROR)


def _stack(settings: Settings):
    from briefy.db import Database
    return Database(settings.db_path, settings.tz)


def run_once(settings: Settings, kind: str, send: bool, use_llm: bool) -> int:
    from briefy import pipeline
    db = _stack(settings)
    result = pipeline.run(settings, db, kind=kind, use_llm=use_llm, send=send)
    if kind == "daily" and result.sent is not False:
        db.set_meta("brief_done", datetime.now(settings.tz).date().isoformat())
    print(f"{result.message} · curated by {result.provider or '—'} · {result.seconds}s"
          + ("" if result.sent is None else f" · Telegram {'sent' if result.sent else 'NOT sent'}"))
    return EXIT_FAILED if result.sent is False else EXIT_OK


def _writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=path):
            return True
    except OSError:
        return False


def check(settings: Settings) -> int:
    rows: list[tuple[str, bool | None, str]] = []
    now = datetime.now(settings.tz)
    rows.append(("Timezone", True, f"{settings.tz_name} (now {now:%H:%M})"))
    rows.append(("State dir", _writable(settings.state_dir), str(settings.state_dir)))
    rows.append(("Login password", True if settings.password else False,
                 "set" if settings.password else "BRIEFY_PASSWORD is empty — anyone on your network can edit Briefy"))
    if "your-server" in settings.public_url:
        rows.append(("Public URL", False, "still the .env.example placeholder — set BRIEFY_PUBLIC_URL"))
    else:
        rows.append(("Public URL", True if settings.public_url else None,
                     settings.public_url or "not set — Telegram will have no button/link"))

    wx = weather.fetch_weather(settings)
    rows.append(("Open-Meteo", wx.ok, wx.error or " · ".join(f"{loc.short} {loc.now_temp}°" for loc in wx.locations)))
    keyed = [p for p in settings.providers if p.api_key]
    for provider in settings.providers:
        if not provider.api_key:
            rows.append((f"LLM {provider.label}", None, "skipped (no API key)"))
            continue
        ok, info = curate.ping_provider(provider, settings.llm_timeout)
        rows.append((f"LLM {provider.label}", ok, f"[{provider.model}] {info}"))
    if not keyed:
        rows.append(("LLM waterfall", None, "no provider keys — the raw feed formatter will be used"))
    rows.extend(telegram.check(settings))

    width = max(len(name) for name, _, _ in rows)
    for name, ok, info in rows:
        mark = "OK  " if ok else ("--  " if ok is None else "FAIL")
        print(f"{mark} {name:<{width}}  {info}")
    problems = sum(1 for _, ok, _ in rows if ok is False)
    print(f"\n{problems} problem(s) found." if problems else "\nAll configured checks passed.")
    return EXIT_FAILED if problems else EXIT_OK


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="main.py", description="Briefy — your feed, deadlines and watch list")
    parser.add_argument("command", nargs="?", choices=("serve", "brief", "refresh", "check"),
                        help="what to do (default: serve)")
    parser.add_argument("--now", action="store_true", help="same as 'brief'")
    parser.add_argument("--check", action="store_true", help="same as 'check'")
    parser.add_argument("--no-telegram", action="store_true", help="brief: build the feed but send nothing")
    parser.add_argument("--no-llm", action="store_true", help="skip the LLM waterfall (raw feed formatter)")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    parser.add_argument("--version", action="version", version=f"Briefy {__version__}")
    args = parser.parse_args(argv)
    command = "check" if args.check else "brief" if args.now else (args.command or "serve")

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    setup_logging(settings.log_level, args.verbose)

    try:
        if command == "check":
            return check(settings)
        if command == "serve":
            from briefy.server import serve
            serve(settings)
            return EXIT_OK
        return run_once(settings, "daily" if command == "brief" else "refresh",
                        send=command == "brief" and not args.no_telegram, use_llm=not args.no_llm)
    except KeyboardInterrupt:
        return 130
    except Exception:  # noqa: BLE001 - log the traceback to journald, exit non-zero
        log.exception("Briefy %s crashed", command)
        return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
