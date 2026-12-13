"""Telegram Bot API notifier: daily brief and alerts."""
from __future__ import annotations

import html
import logging
import re
import time
from datetime import timedelta

from .config import Settings
from .net import FetchError, http_get, http_post_json
from .textutil import truncate

log = logging.getLogger(__name__)

API = "https://api.telegram.org/bot{token}/{method}"
BUTTON_TEXT = "📱 Open Briefy"
_TAG = re.compile(r"<[^>]+>")


def _e(value) -> str:
    return html.escape(str(value), quote=False)


def _temp(value) -> str:
    return "–" if value is None else f"{value}°"


def countdown(delta: timedelta) -> str:
    seconds = max(0, int(delta.total_seconds()))
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    if days:
        return f"{days}d {hours}h"
    return f"{hours}h {rem // 60:02d}m" if hours else f"{rem // 60} min"


def build_brief(ctx: dict, public_url: str) -> str:
    """ctx keys: date_short, weather, highlights, deadlines, now."""
    weather = ctx["weather"]
    out = [f"☕ <b>Briefy</b> · {_e(ctx['date_short'])}"]

    if weather.ok:
        parts = [f"{loc.icon} {_e(loc.short)} {loc.morning.emoji} {_temp(loc.morning.temp)}→{_temp(loc.evening.temp)}"
                 for loc in weather.locations]
        rain = max(loc.peak_rain for loc in weather.locations)
        if rain >= 30:
            parts.append(f"☔ {rain}%")
        out.append(" · ".join(parts))
    else:
        out.append("🌡️ Weather unavailable")

    now = ctx.get("now")
    soon = [d for d in ctx.get("deadlines") or [] if now and d["due"] - now <= timedelta(days=7)][:4]
    if soon:
        out.append("⏰ " + " · ".join(f"{_e(truncate(d['title'], 40))} in {countdown(d['due'] - now)}" for d in soon))

    if ctx["highlights"]:
        out += ["", "<b>Top takeaways</b>"]
        out += [f"• {_e(h)}" for h in ctx["highlights"]]
    if public_url:
        out += ["", f"🔗 {_e(public_url)}"]
    text = "\n".join(out)
    return text if len(text) <= 4000 else text[:3990] + "…"


def _call(settings: Settings, method: str, payload: dict) -> tuple[bool, dict, str]:
    url = API.format(token=settings.telegram_bot_token, method=method)
    try:
        response = http_post_json(url, payload, user_agent=settings.user_agent, timeout=(6, 20))
    except FetchError as exc:  # message never contains the token-bearing URL
        return False, {}, f"network error ({exc})"
    try:
        body = response.json()
    except ValueError:
        body = {}
    if response.status_code == 200 and body.get("ok"):
        return True, body, ""
    return False, body, f"HTTP {response.status_code}: {body.get('description', 'unknown error')}"


def send_to_chat(settings: Settings, chat_id: str, text: str, button_url: str | None,
                 button_text: str = BUTTON_TEXT) -> bool:
    payload: dict = {"chat_id": chat_id, "text": text, "parse_mode": "HTML",
                     "link_preview_options": {"is_disabled": True}}
    if button_url:
        payload["reply_markup"] = {"inline_keyboard": [[{"text": button_text, "url": button_url}]]}
    for attempt in range(5):
        ok, body, error = _call(settings, "sendMessage", payload)
        if ok:
            return True
        code = body.get("error_code")
        desc = str(body.get("description", "")).lower()
        if code == 429:
            delay = min(30, int((body.get("parameters") or {}).get("retry_after", 5)))
            log.warning("Telegram rate limit, retrying in %ss", delay)
            time.sleep(delay)
        elif code == 400 and "reply_markup" in payload and ("button" in desc or "url" in desc or "markup" in desc):
            # Telegram refuses some button URLs (localhost, bare hostnames, private IPs...):
            # resend without the button; the plain link is already in the text.
            log.warning("Telegram rejected the button URL (%s); sending with the plain link only", error)
            payload.pop("reply_markup")
        elif code == 400 and "parse" in desc and payload.get("parse_mode"):
            log.warning("Telegram could not parse HTML (%s); sending as plain text", error)
            payload.pop("parse_mode")
            payload["text"] = html.unescape(_TAG.sub("", text))
        elif code in (400, 401, 403, 404):
            log.error("Telegram send to %s failed permanently: %s", chat_id, error)
            return False
        else:
            log.warning("Telegram send attempt %d failed: %s", attempt + 1, error)
            time.sleep(2 * (attempt + 1))
    log.error("Telegram send to %s failed after retries", chat_id)
    return False


def send_briefing(settings: Settings, text: str, button_path: str = "") -> bool:
    button = (settings.public_url.rstrip("/") + "/" + button_path.lstrip("/")) if settings.public_url else None
    if button and not button_path:
        button = settings.public_url
    results = [send_to_chat(settings, chat_id, text, button) for chat_id in settings.telegram_chat_ids]
    if results and all(results):
        log.info("Telegram message sent to %d chat(s)", len(results))
    return bool(results) and all(results)


def check(settings: Settings) -> list[tuple[str, bool | None, str]]:
    if not settings.telegram_bot_token:
        return [("Telegram bot", None, "skipped (TELEGRAM_BOT_TOKEN empty)")]
    rows: list[tuple[str, bool | None, str]] = []
    try:
        me = http_get(API.format(token=settings.telegram_bot_token, method="getMe"),
                      user_agent=settings.user_agent, timeout=(6, 15)).json()
        rows.append(("Telegram bot", True, f"@{me['result'].get('username')}"))
    except (FetchError, ValueError, KeyError) as exc:
        return [("Telegram bot", False, f"getMe failed ({exc}) — check TELEGRAM_BOT_TOKEN")]
    if not settings.telegram_chat_ids:
        rows.append(("Telegram chat", False, "TELEGRAM_CHAT_ID empty — message your bot, then open "
                                             "https://api.telegram.org/bot<TOKEN>/getUpdates to find it"))
    for chat_id in settings.telegram_chat_ids:
        ok, body, error = _call(settings, "getChat", {"chat_id": chat_id})
        name = (body.get("result") or {}).get("title") or (body.get("result") or {}).get("first_name") or chat_id
        rows.append((f"Telegram chat {chat_id}", ok, f"reachable ({name})" if ok else error))
    return rows
