"""Watchers: each check takes (watch, state) and returns (state, alert_or_None). Standard library only."""
from __future__ import annotations
import hashlib, html, http.client, json, re, time, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone

UA = "Mozilla/5.0 (X11; Linux x86_64) Briefy/2.0"


def fetch(url, limit=4_000_000, seconds=60):
    if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
        raise ValueError("only http(s) URLs")
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en,fr"})
    with urllib.request.urlopen(req, timeout=30) as r:
        body, deadline = bytearray(), time.time() + seconds  # the socket timeout alone is per read
        while len(body) < limit and (chunk := r.read1(65536)):
            body += chunk
            if time.time() > deadline:
                raise TimeoutError("server too slow")
        if len(body) < limit and r.length:
            raise http.client.IncompleteRead(b"", r.length)
        return bytes(body[:limit]).decode(r.headers.get_content_charset() or "utf-8", "replace")


def get_json(url):
    return json.loads(fetch(url))


# No ".*?" across a document here: on unclosed tags that is quadratic and freezes every thread.
def drop_blocks(page):
    """Remove comments and script/style/noscript/svg blocks in one linear pass."""
    low, out, pos = page.lower(), [], 0
    for m in re.finditer(r"<(script|style|noscript|svg)\b|<!--", low):
        if m.start() < pos:
            continue
        out.append(page[pos:m.start()])
        closer = f"</{m.group(1)}>" if m.group(1) else "-->"
        end = low.find(closer, m.end())
        pos = len(page) if end < 0 else end + len(closer)
    out.append(page[pos:])
    return " ".join(out)


def inner(page, tag):
    """Content of the first <tag> element, or None."""
    low = page.lower()
    m = re.search(rf"<{tag}\b[^<>]*>", low)
    end = low.find(f"</{tag}>", m.end()) if m else -1
    return page[m.end():end] if end >= 0 else None


def text_of(page):
    return " ".join(html.unescape(re.sub(r"<[^<>]*>", " ", drop_blocks(page))).split())


def number(s):
    s = re.sub(r"[^\d.,]", "", s)
    m = re.search(r"[.,](\d{1,2})$", s)
    whole = re.sub(r"[.,]", "", s[: m.start()] if m else s)
    return float(f"{whole}.{m.group(1) if m else 0}") if whole else None


def find_price(page):
    for pat in (r'"price"\s*:\s*"?([\d][\d.,]*)',
                r'(?:product:price:amount|itemprop="price")[^<>]{0,200}?content="([\d.,]+)"'):
        m = re.search(pat, page)
        if m:
            return number(m.group(1))
    m = re.search(r"(\d[\d .,  ]{0,9})\s*€|[€$£]\s*(\d[\d.,]{0,9})", text_of(page))
    return number(m.group(1) or m.group(2)) if m else None


def page(w, state):
    """Alert when the text changes, or when a keyword appears / disappears."""
    text = text_of(fetch(w["target"]))
    if w["arg"]:
        found = w["arg"].lower() in text.lower()
        msg = None
        if "found" in state and found != state["found"]:
            msg = f"'{w['arg']}' {'now appears' if found else 'is gone'}"
        return {"found": found, "value": "present" if found else "absent"}, msg
    digest = hashlib.sha256(text.encode()).hexdigest()
    changed = "hash" in state and digest != state["hash"]
    return {"hash": digest, "value": f"{len(text)} chars"}, "page changed" if changed else None


def price(w, state):
    """arg = optional target price."""
    p = find_price(fetch(w["target"]))
    if p is None:
        raise ValueError("no price found on page")
    old, goal = state.get("price"), number(w["arg"]) if w["arg"] else None
    msg = None
    if old is not None and p < old and (goal is None or p <= goal):
        msg = f"price dropped {old:g} -> {p:g}"
    elif goal is not None and p <= goal and (old is None or old > goal):
        msg = f"price {p:g} is at your target {goal:g}"
    return {"price": p, "value": f"{p:g}"}, msg


def release(w, state):
    """target = owner/repo on GitHub."""
    repo = w["target"].strip().removeprefix("https://github.com/").strip("/")
    tag = get_json(f"https://api.github.com/repos/{repo}/releases/latest")["tag_name"]
    msg = f"new release {tag}" if state.get("tag") not in (None, tag) else None
    return {"tag": tag, "value": tag}, msg


def feed_items(xml):
    out = []
    for el in ET.fromstring(xml.lstrip()).iter():
        if el.tag.rsplit("}", 1)[-1] not in ("item", "entry"):
            continue
        f = {}
        for c in el:
            k = c.tag.rsplit("}", 1)[-1]
            if k == "link":
                f.setdefault("link", c.get("href") or (c.text or "").strip())
            elif k in ("title", "guid", "id", "description", "summary"):
                f[k] = (c.text or "").strip()
        out.append({"id": f.get("guid") or f.get("id") or f.get("link") or f.get("title"),
                    "title": " ".join(f.get("title", "").split()), "link": f.get("link", ""),
                    "text": text_of(f.get("description") or f.get("summary") or "")[:600]})
    return out


def rss(w, state):
    """arg = optional comma-separated keywords. New items also feed the digest."""
    items = feed_items(fetch(w["target"]))
    words = [k.strip().lower() for k in w["arg"].split(",") if k.strip()]
    if words:
        items = [i for i in items if any(k in (i["title"] + " " + i["text"]).lower() for k in words)]
    seen = state.get("seen")
    new = [i for i in items if seen is None or i["id"] not in seen]
    ids = [i["id"] for i in items]
    ids += [i for i in (seen or []) if i not in ids]
    fresh = new[:5] if seen is None else new
    return {"seen": ids[:500], "value": f"{len(items)} items", "new": fresh}, None


def ics_events(text, days=14):
    """Upcoming events from an iCalendar feed. Recurring rules are not expanded."""
    lines = re.sub(r"\r?\n[ \t]", "", text).splitlines()
    out, cur = {}, None
    for line in lines:
        if line == "BEGIN:VEVENT":
            cur = {}
        elif line == "END:VEVENT" and cur is not None:
            raw = cur.get("DTSTART", "")
            if len(raw) >= 8:
                day = datetime.strptime(raw[:8], "%Y%m%d").date()
                if date.today() <= day <= date.today() + timedelta(days=days):
                    when = f"{day:%a %d/%m}"
                    if len(raw) >= 13:
                        t = datetime.strptime(raw[:13], "%Y%m%dT%H%M")
                        if raw.endswith("Z"):  # local offset of that date, not of today
                            t = t.replace(tzinfo=timezone.utc).astimezone()
                        when = f"{t:%a %d/%m %H:%M}"
                    name = cur.get("SUMMARY", "?").replace("\\,", ",")
                    room = cur.get("LOCATION", "").replace("\\,", ",")
                    out[cur.get("UID", name) + raw[:8]] = f"{when} {name}" + (f" @ {room}" if room else "")
            cur = None
        elif cur is not None and ":" in line:
            key, value = line.split(":", 1)
            cur[key.split(";")[0]] = value
    return out


def calendar(w, state):
    """Alert when anything in the next 14 days is added, moved, changes room or disappears."""
    text = fetch(w["target"].replace("webcal://", "https://", 1))
    if "BEGIN:VCALENDAR" not in text or "END:VCALENDAR" not in text:
        raise ValueError("not a complete calendar feed")
    now, old = ics_events(text), state.get("events")
    changes = []
    if old is not None:
        horizon = state.get("until", "")
        for k, v in now.items():
            if k not in old and k[-8:] <= horizon:
                changes.append(f"new: {v}")
            elif k in old and old[k] != v:
                changes.append(f"changed: {v} (was {old[k]})")
        changes += [f"cancelled: {v}" for k, v in old.items() if k not in now and k[-8:] >= f"{date.today():%Y%m%d}"]
    until = f"{date.today() + timedelta(days=14):%Y%m%d}"
    return {"events": now, "until": until, "value": f"{len(now)} in 14 days"}, "\n".join(changes[:10]) or None


def youtube(w, state):
    """target = channel URL or @handle. New videos go into the digest and alert."""
    feed = state.get("feed")
    if not feed:
        t = w["target"].strip()
        url = t if t.startswith("http") else "https://www.youtube.com/" + ("@" + t.lstrip("@"))
        m = re.search(r'(?:channel_id=|"externalId":"|/channel/)(UC[\w-]{22})', url + " " + fetch(url))
        if not m:
            raise ValueError("channel not found")
        feed = f"https://www.youtube.com/feeds/videos.xml?channel_id={m.group(1)}"
    first = "seen" not in state
    out, _ = rss({"target": feed, "arg": w["arg"]}, state)
    out["feed"] = feed
    msg = None if first or not out["new"] else "\n".join(i["title"] for i in out["new"][:3])
    return out, msg


def article(url):
    """Title and readable text of a saved link."""
    page = fetch(url)
    title = " ".join(html.unescape(inner(page, "title") or url).split())
    body = inner(page, "article") or inner(page, "main") or page
    return title[:200], text_of(body)[:6000]


KINDS = {  # name: (check, minutes between checks, help)
    "page": (page, 30, "URL · optional keyword to wait for"),
    "price": (price, 180, "product URL · optional target price"),
    "release": (release, 360, "GitHub owner/repo"),
    "rss": (rss, 60, "feed URL · optional keywords, comma separated"),
    "calendar": (calendar, 60, "calendar (.ics) link: alerts on changes"),
    "youtube": (youtube, 120, "channel URL or @handle · optional title keywords"),
}
