"""Content sources: RSS/Atom feeds, GitHub Trending (with API fallback) and grouped Reddit feeds.

Every source fails independently; failures are reported in SourceStatus and shown in the footer.
"""
from __future__ import annotations

import calendar
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import feedparser
from bs4 import BeautifulSoup

from .config import Settings
from .models import Item, SourceStatus
from .net import FEED_ACCEPT, FetchError, http_get
from .textutil import (canonical_url, compact_number, find_github_repo, github_repo_url, host_of, html_to_text, parse_int,
                       safe_url, truncate)

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class FeedSource:
    key: str
    name: str
    pool: str
    urls: tuple[str, ...]      # tried in order (first that works wins)
    limit: int = 10
    cadence: str = "news"      # "news" -> LOOKBACK_HOURS, "blog" -> BLOG_LOOKBACK_HOURS
    kind: str = "rss"          # rss | hn | lobsters
    lang: str = "en"


@dataclass(frozen=True)
class RedditSub:
    key: str
    name: str                  # subreddit name, case as on Reddit
    pool: str
    group: int                 # subs sharing a group are fetched in ONE multireddit request
    limit: int = 10


# Swap, add or remove sources here. Keys can also be switched off with DISABLED_SOURCES in .env.
# BleepingComputer was dropped: its feed sits behind bot protection that answers automated readers
# with HTTP 403. The Hacker News + Krebs + r/netsec cover the same ground reliably.
FEEDS: tuple[FeedSource, ...] = (
    FeedSource("hn", "Hacker News", "dev", ("https://hnrss.org/frontpage?points=100",), limit=18, kind="hn"),
    FeedSource("lobsters", "Lobsters", "dev", ("https://lobste.rs/rss",), limit=12, kind="lobsters"),
    FeedSource("show_hn", "Show HN", "freebies", ("https://hnrss.org/show?points=60",), limit=6, kind="hn"),
    FeedSource("openai", "OpenAI News", "ai", ("https://openai.com/news/rss.xml",), limit=4, cadence="blog"),
    FeedSource("hf_blog", "Hugging Face", "ai", ("https://huggingface.co/blog/feed.xml",), limit=4, cadence="blog"),
    FeedSource("google_ai", "Google AI", "ai", ("https://blog.google/innovation-and-ai/technology/ai/rss/",
                                                "https://blog.google/technology/ai/rss/"), limit=4, cadence="blog"),
    FeedSource("deepmind", "Google DeepMind", "ai", ("https://deepmind.google/blog/rss.xml",), limit=3, cadence="blog"),
    FeedSource("simonw", "Simon Willison", "ai", ("https://simonwillison.net/atom/everything/",), limit=8),
    FeedSource("gh_seclab", "GitHub Security Lab", "security", ("https://github.blog/tag/github-security-lab/feed/",
                                                                "https://securitylab.github.com/feed.xml"),
               limit=3, cadence="blog"),
    FeedSource("thn", "The Hacker News", "security", ("https://feeds.feedburner.com/TheHackersNews",), limit=10),
    FeedSource("krebs", "Krebs on Security", "security", ("https://krebsonsecurity.com/feed/",), limit=3, cadence="blog"),
    FeedSource("embracethered", "Embrace The Red", "security", ("https://embracethered.com/blog/index.xml",),
               limit=3, cadence="blog"),
    FeedSource("bbc", "BBC World", "world", ("https://feeds.bbci.co.uk/news/world/rss.xml",), limit=10),
    FeedSource("aljazeera", "Al Jazeera", "world", ("https://www.aljazeera.com/xml/rss/all.xml",), limit=10),
)

# Unauthenticated Reddit allows ~1 request per minute per IP, and big subs crowd small ones out of a
# shared "top" listing. So: two grouped requests, spaced by the server's x-ratelimit-reset header.
REDDIT_SUBS: tuple[RedditSub, ...] = (
    RedditSub("r_localllama", "LocalLLaMA", "ai", group=0, limit=12),
    RedditSub("r_selfhosted", "selfhosted", "freebies", group=0, limit=8),
    RedditSub("r_netsec", "netsec", "security", group=1, limit=10),
    RedditSub("r_freebies", "freebies", "freebies", group=1, limit=8),
    RedditSub("r_localllm", "LocalLLM", "models", group=1, limit=8),
)

# Hugging Face Hub: trending abliterated / uncensored / quantized models (small ones run on low-spec devices).
HF_API = "https://huggingface.co/api/models"
HF_QUERIES: tuple[dict, ...] = (
    {"search": "abliterated", "limit": 12},
    {"search": "uncensored", "limit": 8},
    {"search": "heretic", "limit": 6},
    {"filter": "gguf", "limit": 14},
)
_HF_TASKS = {"text-generation", "image-text-to-text", "any-to-any", "text2text-generation", None, ""}
_HF_SIZE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*[bB](?![a-zA-Z])")
_HF_LOW_SPEC = {"gguf", "mlx", "on-device", "2-bit", "3-bit", "4-bit", "awq", "gptq", "exl2", "int4", "onnx"}

# Every built-in source key, for the admin UI (custom feeds use "custom:<id>").
BUILTIN_SOURCES: tuple[tuple[str, str, str], ...] = (
    ("github_trending", "GitHub Trending", "github"),
    ("hf_models", "Hugging Face models", "models"),
    *((f.key, f.name, f.pool) for f in FEEDS),
    *((s.key, f"r/{s.name}", s.pool) for s in REDDIT_SUBS),
)
REDDIT_MAX_WAIT = 70.0

PERK_RE = re.compile(r"""
    \bfree\s+(?:trial|tier|plan|credits?|access|forever|month|months|year|api|for\s+(?:students?|developers?|open[- ]source|a\s+(?:month|year)|\d+\s+(?:days?|months?)))\b
  | \b(?:\d+|one|two|three|six|twelve)[- ](?:days?|weeks?|months?|years?)\s+(?:free|trial)\b
  | \b(?:student|education|startup|developer)\s+(?:pack|plan|program|programme|offer|discount|perks?|credits?)\b
  | \bgithub\s+student\b | \b(?:api|cloud|gpu|inference)\s+credits?\b
  | \bgiveaway\b | \bcoupon\b | \bpromo(?:\s+code)?\b | \b100%\s+off\b | \bfreebies?\b
  | \bnow\s+(?:free|open[- ]source)\b | \bfor\s+free\b | \bopen[- ]sourc(?:ed|es|ing)\b | \bopen[- ]weights?\b
""", re.I | re.X)


def _entry_time(entry) -> datetime | None:
    struct = entry.get("published_parsed") or entry.get("updated_parsed")
    if not struct:
        return None
    try:
        return datetime.fromtimestamp(calendar.timegm(struct), tz=timezone.utc)
    except (OverflowError, ValueError, TypeError):
        return None


def _entry_html(entry) -> str:
    content = entry.get("content")
    if content:
        try:
            return content[0].get("value") or ""
        except (IndexError, AttributeError, TypeError):
            pass
    return entry.get("summary") or entry.get("description") or ""


def _flag_perk(item: Item) -> Item:
    item.perk = bool(PERK_RE.search(f"{item.title} {item.snippet}"))
    return item


_HN_META = re.compile(r"(Article URL|Comments URL|Points|# Comments)\s*:\s*\S*", re.I)


def parse_feed_entry(src: FeedSource, entry, rank: int) -> Item | None:
    link = safe_url(entry.get("link"))
    title = html_to_text(entry.get("title"))
    if not link or not title:
        return None
    content = _entry_html(entry)
    text = html_to_text(content)
    item = Item(pool=src.pool, source_key=src.key, source=src.name, title=title, url=link,
                published=_entry_time(entry), rank=rank, lang=src.lang,
                github_url=find_github_repo(link, content))
    if src.kind == "hn":
        points = re.search(r"Points:\s*(\d+)", text)
        comments = re.search(r"# Comments:\s*(\d+)", text)
        item.score = int(points.group(1)) if points else None
        item.comments = int(comments.group(1)) if comments else None
        item.discussion_url = safe_url(entry.get("comments"))
        text = _HN_META.sub(" ", text)
        if item.discussion_url and canonical_url(item.discussion_url) == canonical_url(link):
            item.discussion_url = None  # Ask/Show HN self post: link already is the thread
    elif src.kind == "lobsters":
        item.discussion_url = safe_url(entry.get("comments"))
        item.tags = tuple(t.get("term") for t in entry.get("tags") or [] if t.get("term"))[:4]
        text = re.sub(r"\bComments\b\s*$", "", text).strip()
    item.snippet = truncate(" ".join(text.split()), 400)
    return _flag_perk(item)


def _fresh(item: Item, now: datetime, max_age: timedelta) -> bool:
    return item.published is None or now - item.published <= max_age


def fetch_feed(src: FeedSource, settings: Settings, now: datetime) -> tuple[list[Item], SourceStatus]:
    hours = settings.blog_lookback_hours if src.cadence == "blog" else settings.lookback_hours
    max_age = timedelta(hours=hours)
    last_error = "no URL configured"
    for url in src.urls:
        try:
            response = http_get(url, user_agent=settings.user_agent, headers={"Accept": FEED_ACCEPT})
        except FetchError as exc:
            last_error = str(exc)
            continue
        parsed = feedparser.parse(response.content)
        if not parsed.entries:
            last_error = "empty or unparseable feed"
            continue
        items: list[Item] = []
        for rank, entry in enumerate(parsed.entries):
            item = parse_feed_entry(src, entry, rank)
            if item and _fresh(item, now, max_age):
                items.append(item)
            if len(items) >= src.limit:
                break
        note = None if url == src.urls[0] else "mirror URL"
        return items, SourceStatus(src.key, src.name, True, len(items), note=note)
    log.warning("Feed %s failed: %s", src.name, last_error)
    return [], SourceStatus(src.key, src.name, False, 0, error=last_error)


# ---------------------------------------------------------------- GitHub Trending

def parse_trending(html: str) -> list[Item]:
    soup = BeautifulSoup(html, "html.parser")
    items: list[Item] = []
    for rank, article in enumerate(soup.select("article.Box-row")):
        anchor = article.select_one("h2 a[href]")
        if not anchor:
            continue
        path = anchor["href"].strip().strip("/")
        repo_url = github_repo_url(f"https://github.com/{path}")
        if not repo_url or path.count("/") != 1:
            continue
        desc_el = article.select_one("p")
        lang_el = article.select_one('[itemprop="programmingLanguage"]')
        stars_el = article.select_one('a[href$="/stargazers"]')
        today = re.search(r"(\d[\d,.]*)\s+stars?\s+today", article.get_text(" ", strip=True), re.I)
        description = desc_el.get_text(" ", strip=True) if desc_el else ""
        items.append(_flag_perk(Item(
            pool="github", source_key="github_trending", source="GitHub Trending", title=path,
            url=repo_url, snippet=truncate(description, 400), github_url=repo_url, rank=rank,
            language=lang_el.get_text(strip=True) if lang_el else None,
            stars_total=parse_int(stars_el.get_text()) if stars_el else None,
            score=parse_int(today.group(1)) if today else None,
        )))
    return items


def _github_search_fallback(settings: Settings, now: datetime) -> list[Item]:
    since = (now - timedelta(days=7)).date().isoformat()
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if settings.github_token:
        headers["Authorization"] = f"Bearer {settings.github_token}"
    data = http_get("https://api.github.com/search/repositories", user_agent=settings.user_agent,
                    params={"q": f"created:>{since} stars:>40", "sort": "stars", "order": "desc", "per_page": 15},
                    headers=headers).json()
    items = []
    for rank, repo in enumerate(data.get("items") or []):
        url = safe_url(repo.get("html_url"))
        if not url:
            continue
        items.append(_flag_perk(Item(
            pool="github", source_key="github_trending", source="GitHub (new & rising)",
            title=repo.get("full_name") or url, url=url, github_url=url, rank=rank,
            snippet=truncate(repo.get("description") or "", 400), language=repo.get("language"),
            stars_total=repo.get("stargazers_count"),
        )))
    return items


def fetch_github_trending(settings: Settings, now: datetime) -> tuple[list[Item], SourceStatus]:
    name = "GitHub Trending"
    try:
        html = http_get("https://github.com/trending", user_agent=settings.user_agent,
                        params={"since": "daily"}, headers={"Accept": "text/html"}).text
        items = parse_trending(html)
        if items:
            return items[:20], SourceStatus("github_trending", name, True, len(items[:20]))
        error = "no repositories parsed (markup changed?)"
    except FetchError as exc:
        error = str(exc)
    log.warning("GitHub Trending scrape failed (%s); using search API fallback", error)
    try:
        items = _github_search_fallback(settings, now)
        return items, SourceStatus("github_trending", name, bool(items), len(items),
                                   note="search API fallback", error=None if items else error)
    except (FetchError, ValueError) as exc:
        return [], SourceStatus("github_trending", name, False, 0, error=f"{error}; fallback: {exc}")


# ---------------------------------------------------------------- Hugging Face models

def _hf_time(raw: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat((raw or "").replace("Z", "+00:00"))
    except ValueError:
        return None


def parse_hf_models(models: list[dict], now: datetime, max_age_days: int = 30) -> list[Item]:
    items: list[Item] = []
    for model in sorted(models, key=lambda m: -(m.get("trendingScore") or 0)):
        model_id = model.get("id") or model.get("modelId")
        task = model.get("pipeline_tag")
        if not model_id or task not in _HF_TASKS:
            continue  # keep it about language/vision-language models
        changed = _hf_time(model.get("lastModified")) or _hf_time(model.get("createdAt"))
        if changed and now - changed > timedelta(days=max_age_days):
            continue
        tags = {str(t).lower() for t in model.get("tags") or []}
        lowered = model_id.lower()
        size_match = _HF_SIZE.search(model_id)
        size = f"{size_match.group(1)}B" if size_match else ""
        flavours = [f for f in ("abliterated", "uncensored", "heretic") if f in tags or f in lowered]
        quant = "GGUF" if "gguf" in tags or "gguf" in lowered else ("MLX" if "mlx" in tags else "")
        low_spec = bool(tags & _HF_LOW_SPEC) or (size_match is not None and float(size_match.group(1)) <= 9)
        bits = [task or "model", size, quant, *flavours, "low-spec friendly" if low_spec else "",
                f"{compact_number(model.get('downloads') or 0)} downloads", f"{model.get('likes') or 0} likes"]
        items.append(_flag_perk(Item(
            pool="models", source_key="hf_models", source="Hugging Face", title=model_id,
            url=f"https://huggingface.co/{model_id}", snippet=" · ".join(b for b in bits if b),
            published=changed, score=round(model.get("trendingScore") or 0), rank=len(items),
            tags=tuple(t for t in (size, quant, *flavours) if t),
            extra={"downloads": compact_number(model.get("downloads") or 0), "likes": model.get("likes") or 0,
                   "size": size, "quant": quant, "low_spec": low_spec},
        )))
    return items


def fetch_hf_models(settings: Settings, now: datetime) -> tuple[list[Item], SourceStatus]:
    found: dict[str, dict] = {}
    errors: list[str] = []
    expand = [("expand[]", f) for f in ("tags", "likes", "downloads", "lastModified", "createdAt",
                                        "pipeline_tag", "trendingScore")]
    for query in HF_QUERIES:
        params = [("sort", "trendingScore"), *query.items(), *expand]
        try:
            data = http_get(HF_API, user_agent=settings.user_agent, params=params,
                            headers={"Accept": "application/json"}, timeout=(6, 15)).json()
        except (FetchError, ValueError) as exc:
            errors.append(str(exc))
            continue
        for model in data if isinstance(data, list) else []:
            found.setdefault(model.get("id") or "", model)
    found.pop("", None)
    if not found and errors:
        return [], SourceStatus("hf_models", "Hugging Face models", False, 0, error=errors[0])
    items = parse_hf_models(list(found.values()), now)[:16]
    return items, SourceStatus("hf_models", "Hugging Face models", True, len(items))


# ---------------------------------------------------------------- Reddit

def _is_reddit_host(url: str | None) -> bool:
    host = host_of(url)
    return host.endswith("reddit.com") or host.endswith("redd.it")


def parse_reddit_entry(sub: RedditSub, entry, rank: int) -> Item | None:
    thread = safe_url(entry.get("link"))
    title = html_to_text(entry.get("title"))
    if not thread or not title:
        return None
    content = _entry_html(entry)
    soup = BeautifulSoup(content, "html.parser")
    external = None
    for anchor in soup.find_all("a"):
        if anchor.get_text(strip=True) == "[link]":
            external = safe_url(anchor.get("href"))
            break
    body = soup.select_one("div.md")
    snippet = body.get_text(" ", strip=True) if body else ""
    is_self = not external or _is_reddit_host(external)
    item = Item(
        pool=sub.pool, source_key=sub.key, source=f"r/{sub.name}", title=title,
        url=thread if is_self else external, discussion_url=None if is_self else thread,
        snippet=truncate(" ".join(snippet.split()), 400), published=_entry_time(entry), rank=rank,
        github_url=github_repo_url(external) or find_github_repo(None, str(body) if body else None),
    )
    return _flag_perk(item)


def _reddit_wait_seconds(response) -> float:
    try:
        remaining = float(response.headers.get("x-ratelimit-remaining", "1"))
        reset = float(response.headers.get("x-ratelimit-reset", "0"))
    except (TypeError, ValueError):
        return 0.0
    return reset + 1.0 if remaining < 1 else 0.0


def fetch_reddit(subs: list[RedditSub], settings: Settings, now: datetime) -> tuple[list[Item], list[SourceStatus]]:
    groups: dict[int, list[RedditSub]] = {}
    for sub in subs:
        groups.setdefault(sub.group, []).append(sub)
    items: list[Item] = []
    statuses: list[SourceStatus] = []
    max_age = timedelta(hours=settings.lookback_hours)
    wait = 0.0
    for _, members in sorted(groups.items()):
        if wait > REDDIT_MAX_WAIT:
            statuses += [SourceStatus(s.key, f"r/{s.name}", False, 0, error="rate limited (reset too far)") for s in members]
            continue
        if wait:
            log.info("Reddit rate limit: waiting %.0fs before the next grouped request", wait)
            time.sleep(wait)
        url = f"https://www.reddit.com/r/{'+'.join(s.name for s in members)}/top/.rss"
        params = {"t": "day", "limit": 100}
        response, error = None, None
        for attempt in range(2):
            try:
                response = http_get(url, user_agent=settings.reddit_user_agent, params=params,
                                    headers={"Accept": FEED_ACCEPT})
                break
            except FetchError as exc:
                error = str(exc)
                retry_in = _reddit_wait_seconds(exc.response) if exc.status == 429 and exc.response is not None else 0
                if attempt == 0 and exc.status == 429 and 0 < retry_in <= REDDIT_MAX_WAIT:
                    log.info("Reddit 429: retrying in %.0fs", retry_in)
                    time.sleep(retry_in)
                    continue
                break
        if response is None:
            statuses += [SourceStatus(s.key, f"r/{s.name}", False, 0, error=error) for s in members]
            wait = 61.0 if error == "HTTP 429" else 0.0
            continue
        wait = _reddit_wait_seconds(response)
        parsed = feedparser.parse(response.content)
        by_sub = {s.name.lower(): s for s in members}
        counts = {s.key: 0 for s in members}
        ranks = {s.key: 0 for s in members}
        for entry in parsed.entries:
            term = ((entry.get("tags") or [{}])[0].get("term") or "").lower()
            sub = by_sub.get(term) or (members[0] if len(members) == 1 else None)
            if not sub or counts[sub.key] >= sub.limit:
                continue
            item = parse_reddit_entry(sub, entry, ranks[sub.key])
            ranks[sub.key] += 1
            if item and _fresh(item, now, max_age):
                items.append(item)
                counts[sub.key] += 1
        statuses += [SourceStatus(s.key, f"r/{s.name}", True, counts[s.key]) for s in members]
    return items, statuses


# ---------------------------------------------------------------- orchestration

def dedupe(items: list[Item]) -> list[Item]:
    """Drop duplicate URLs across sources, merging discussion/repo links into the survivor."""
    kept: dict[str, Item] = {}
    for item in items:
        key = canonical_url(github_repo_url(item.url) or item.url)
        if key in kept:
            survivor = kept[key]
            survivor.discussion_url = survivor.discussion_url or item.discussion_url
            survivor.github_url = survivor.github_url or item.github_url
            survivor.perk = survivor.perk or item.perk
            continue
        kept[key] = item
    return list(kept.values())


def custom_feed_source(feed: dict) -> FeedSource:
    """A user-added RSS/Atom feed (admin UI) as a regular source; slow-cadence window, history prevents repeats."""
    return FeedSource(f"custom:{feed['id']}", feed["name"], feed["pool"], (feed["url"],), limit=10, cadence="blog")


def collect_all(settings: Settings, now: datetime, extra_feeds: list[FeedSource] | tuple = (),
                disabled: set[str] | frozenset[str] = frozenset()) -> tuple[list[Item], list[SourceStatus]]:
    disabled = set(settings.disabled_sources) | set(disabled)
    feeds = [f for f in (*FEEDS, *extra_feeds) if f.key not in disabled]
    subs = [s for s in REDDIT_SUBS if s.key not in disabled]
    results: dict[str, tuple[list[Item], list[SourceStatus]]] = {}
    with ThreadPoolExecutor(max_workers=10, thread_name_prefix="src") as pool:
        futures = {f.key: pool.submit(fetch_feed, f, settings, now) for f in feeds}
        gh = None if "github_trending" in disabled else pool.submit(fetch_github_trending, settings, now)
        hf = None if "hf_models" in disabled else pool.submit(fetch_hf_models, settings, now)
        reddit = pool.submit(fetch_reddit, subs, settings, now) if subs else None
        for key, job in (("github_trending", gh), ("hf_models", hf)):
            if job:
                items, status = job.result()
                results[key] = (items, [status])
        for key, future in futures.items():
            items, status = future.result()
            results[key] = (items, [status])
        if reddit:
            results["reddit"] = reddit.result()
    ordered_keys = ["github_trending", "hf_models"] + [f.key for f in feeds] + ["reddit"]
    all_items: list[Item] = []
    statuses: list[SourceStatus] = []
    for key in ordered_keys:
        if key in results:
            all_items.extend(results[key][0])
            statuses.extend(results[key][1])
    unique = dedupe(all_items)
    ok = sum(1 for s in statuses if s.ok)
    log.info("Sources: %d/%d healthy, %d items (%d after de-duplication)", ok, len(statuses), len(all_items), len(unique))
    return unique, statuses
