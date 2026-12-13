"""Curation: compact candidate list -> multi-provider LLM waterfall -> validated briefing.

Key design choice: every candidate gets a short ID (G1, A3, N2...). The LLM only returns IDs plus
rewritten title/summary/tag; URLs and GitHub links are resolved locally from those IDs. That keeps
the prompt small (no URLs in the payload) and makes hallucinated or mangled links impossible.
"""
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from openai import (APIConnectionError, APIStatusError, APITimeoutError, BadRequestError, OpenAI,
                    RateLimitError, UnprocessableEntityError)

from .config import ProviderConfig, Settings
from .models import Curation, Item, Section, StoryCard
from .textutil import compact_number, first_sentences, host_of, truncate

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Category:
    out_key: str
    key: str
    label: str
    title: str
    emoji: str
    lo: int
    hi: int
    default_tag: str


CATEGORIES: tuple[Category, ...] = (
    Category("github_projects", "github", "GitHub", "GitHub Trending", "⭐", 5, 6, "Repo"),
    Category("ai_world", "ai", "AI", "AI World", "🤖", 5, 6, "AI"),
    Category("open_models", "models", "Models", "Model Lab", "🧪", 0, 5, "Model"),
    Category("tech_dev", "dev", "Dev", "Tech & Dev", "💻", 4, 6, "Dev"),
    Category("hacks_jailbreaks", "hacks", "Hacks", "Hacks & Security", "🛡️", 3, 5, "Security"),
    Category("freebies_trials", "freebies", "Freebies", "Freebies & Perks", "🎁", 0, 5, "Free"),
    Category("world_news", "world", "World", "World Digest", "🌍", 4, 4, "World"),
)
CATEGORY_BY_OUT = {c.out_key: c for c in CATEGORIES}


@dataclass(frozen=True)
class Pool:
    key: str
    prefix: str
    heading: str
    cap: int     # max items offered to the LLM at full budget
    floor: int   # never shrink below this when compacting


POOLS: tuple[Pool, ...] = (
    Pool("github", "G", "GITHUB TRENDING — owner/repo: description [language · stars today]", 14, 6),
    Pool("dev", "D", "TECH & DEV — Hacker News, Lobsters", 18, 6),
    Pool("ai", "A", "AI — labs, blogs, r/LocalLLaMA", 20, 6),
    Pool("models", "M", "MODELS — trending abliterated/uncensored/quantized open models (Hugging Face, r/LocalLLM)", 14, 4),
    Pool("security", "S", "SECURITY — research, breaches, CVEs, r/netsec", 14, 4),
    Pool("freebies", "F", "FREEBIES, TOOLS & SELF-HOSTED — Show HN, r/selfhosted, r/freebies", 14, 4),
    Pool("world", "N", "WORLD — general news headlines", 12, 5),
)

# (scale applied to each pool's item cap, snippet length) tried in order until the payload fits.
_COMPACTION_LEVELS = ((1.0, 240), (1.0, 170), (1.0, 120), (0.85, 100), (0.7, 80), (0.55, 60),
                      (0.45, 40), (0.35, 0), (0.25, 0), (0.15, 0))

LANG_COLORS = {
    "Python": "#3572A5", "TypeScript": "#3178C6", "JavaScript": "#F1E05A", "Rust": "#DEA584", "Go": "#00ADD8",
    "C++": "#F34B7D", "C": "#A8B9CC", "C#": "#178600", "Java": "#B07219", "Kotlin": "#A97BFF", "Swift": "#F05138",
    "Ruby": "#CC342D", "PHP": "#4F5D95", "Shell": "#89E051", "Jupyter Notebook": "#DA5B0B", "HTML": "#E34C26",
    "CSS": "#663399", "Vue": "#41B883", "Svelte": "#FF3E00", "Dart": "#00B4AB", "Zig": "#EC915C", "Lua": "#5A6BD6",
    "Elixir": "#6E4A7E", "Haskell": "#5E5086", "Scala": "#C22D40", "Nix": "#7E7EFF", "MDX": "#FCB32C",
    "Dockerfile": "#384D54", "Astro": "#FF5A03", "Julia": "#A270BA", "OCaml": "#EF7A08", "Cuda": "#3A4E3A",
    "Mojo": "#FF4C1F", "Gleam": "#FFAFF3", "Solidity": "#AA6746", "Clojure": "#DB5855", "R": "#198CE7",
}

SYSTEM_PROMPT = """You are the editor of a personal morning briefing for {audience}.
From the candidate list, select the most important, novel and useful items and write a tight, factual briefing.

RULES
- Use only IDs from the list. Never invent stories, IDs, facts, numbers or links. Each ID at most once overall.
- Several IDs about the same story: keep only the best one (primary source beats aggregator).
- Skip noise: memes, rants, help requests, low-effort or promotional posts, rumours.
- title: clear English rewrite, max 12 words, no clickbait, no trailing period.
- summary: 1-2 punchy sentences, max 40 words: what happened and why it matters. Concrete facts only.
- tag: 1-2 words, e.g. "Rust", "Open weights", "CVE", "Free tier", "Politics".
- Translate non-English items into English.

CATEGORIES (any pool can feed any category)
- github_projects: 5-6 notable repositories (prefer G items).
- ai_world: 5-6 key AI updates: models, research, tools, industry.
- open_models: 0-5 notable abliterated / uncensored / fine-tuned or quantized open models (prefer M items), favouring small fast ones that run on low-spec hardware (laptops, phones, mini PCs). Say the size/quant and what it is good at.
- tech_dev: 4-6 strongest software engineering / tech stories.
- hacks_jailbreaks: 3-5 exploits, CVEs, breaches, security research, AI jailbreaks or prompt injection.
- freebies_trials: 0-5 genuinely useful free trials, free tiers or credits, student/developer perks, free tools or notable open-source releases ("perk?" marks hints). Never pad with junk.
- world_news: exactly 4 important world news items (N items).
- telegram_highlights: 6-8 plain-text bullets, max 15 words each, each starting with one fitting emoji: the day's top takeaways across all categories.

Reply with ONLY this JSON object (no markdown fences, no commentary):
{{"github_projects":[{{"id":"G1","title":"...","summary":"...","tag":"..."}}],"ai_world":[...],"open_models":[...],"tech_dev":[...],"hacks_jailbreaks":[...],"freebies_trials":[...],"world_news":[...],"telegram_highlights":["..."]}}"""


class InvalidOutput(Exception):
    """The provider answered, but not with a usable briefing."""


# ---------------------------------------------------------------- candidates & compaction

def _order_pool(items: list[Item]) -> list[Item]:
    """Round-robin across sources (each in score/rank order) so compaction trims every source fairly."""
    by_source: dict[str, list[Item]] = {}
    for item in items:
        by_source.setdefault(item.source_key, []).append(item)
    queues = [sorted(group, key=lambda i: (-(i.score or 0), i.rank)) for group in by_source.values()]
    ordered: list[Item] = []
    while any(queues):
        for queue in queues:
            if queue:
                ordered.append(queue.pop(0))
    return ordered


_URL = re.compile(r"https?://\S+")


def _line(item: Item, snippet_len: int) -> str:
    meta = [item.source]
    if item.pool == "github":
        if item.language:
            meta.append(item.language)
        if item.score:
            meta.append(f"+{item.score}★ today")
    elif item.score:
        meta.append(f"{item.score} pts")
    if item.tags:
        meta.append(", ".join(item.tags[:3]))
    if item.github_url and item.pool != "github":
        meta.append("GitHub repo")
    if item.perk:
        meta.append("perk?")
    title = truncate(item.title, 150)
    line = f"{item.id} [{' · '.join(meta)}] {title}"
    if snippet_len and item.snippet:
        snippet = truncate(" ".join(_URL.sub("", item.snippet).split()), snippet_len)
        if snippet and snippet.lower() != title.lower():
            line += f" — {snippet}"
    return line


class Candidates:
    def __init__(self, items: list[Item], now: datetime):
        self.now = now
        self.pools: dict[str, list[Item]] = {p.key: [] for p in POOLS}
        for item in items:
            if item.pool in self.pools:
                self.pools[item.pool].append(item)
        for pool in POOLS:
            ordered = _order_pool(self.pools[pool.key])
            for n, item in enumerate(ordered, 1):
                item.id = f"{pool.prefix}{n}"
            self.pools[pool.key] = ordered
        self.index: dict[str, Item] = {i.id: i for p in POOLS for i in self.pools[p.key]}
        self._cache: dict[int, str] = {}

    def __len__(self) -> int:
        return len(self.index)

    def _render(self, caps: dict[str, int], snippet_len: int) -> str:
        tz = getattr(self.now.tzinfo, "key", "local time")
        lines = [f"Date: {self.now:%A} {self.now.day} {self.now:%B %Y} ({tz})",
                 "Format: ID [source · meta] title — snippet"]
        for pool in POOLS:
            chosen = self.pools[pool.key][: caps[pool.key]]
            if chosen:
                lines += ["", f"## {pool.heading}"] + [_line(item, snippet_len) for item in chosen]
        return "\n".join(lines)

    def payload(self, budget: int) -> str:
        """Largest rendering that fits `budget` characters (shorter snippets first, then fewer items)."""
        if budget in self._cache:
            return self._cache[budget]
        text = ""
        for scale, snippet_len in _COMPACTION_LEVELS:
            caps = {p.key: max(p.floor, round(p.cap * scale)) for p in POOLS}
            text = self._render(caps, snippet_len)
            if len(text) <= budget:
                break
        else:
            cut = text[:budget]
            text = cut[: cut.rfind("\n")] if "\n" in cut else cut
        self._cache[budget] = text
        return text


# ---------------------------------------------------------------- JSON extraction & validation

_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S | re.I)
_THINK = re.compile(r"<think(?:ing)?>.*?</think(?:ing)?>", re.S | re.I)
_TRAILING_COMMA = re.compile(r",\s*([}\]])")
_ID_RE = re.compile(r"\b([GDASFNM]\d{1,3})\b")
_BULLET = re.compile(r"^\s*(?:[-*•·]|\d+[.)])\s*")
_REQUIRED_KEYS = {c.out_key for c in CATEGORIES} | {"telegram_highlights"}


def extract_json_object(text: str | None) -> dict:
    """Find the briefing JSON object in a reply that may contain fences, <think> blocks or prose."""
    if not text or not text.strip():
        raise InvalidOutput("empty response")
    cleaned = _THINK.sub("", text).strip()
    decoder = json.JSONDecoder()
    candidates = [m.group(1) for m in _FENCE.finditer(cleaned)] + [cleaned]
    for candidate in candidates:
        for variant in (candidate, _TRAILING_COMMA.sub(r"\1", candidate)):
            start = variant.find("{")
            while start != -1:
                try:
                    obj, _ = decoder.raw_decode(variant, start)
                except ValueError:
                    obj = None
                if isinstance(obj, dict) and _REQUIRED_KEYS & obj.keys():
                    return obj
                start = variant.find("{", start + 1)
    raise InvalidOutput("no JSON object with briefing keys")


def _clean(value) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.replace("**", "").replace("`", "").split())


def _discussion_label(url: str | None) -> str | None:
    host = host_of(url)
    if not host:
        return None
    if "ycombinator" in host:
        return "HN"
    if "lobste.rs" in host:
        return "Lobsters"
    if "reddit" in host:
        return "Reddit"
    return "Thread"


def default_tag(cat: Category, item: Item) -> str:
    if cat.key == "github":
        return item.language or "Repo"
    if cat.key == "models":
        flavour = next((t.title() for t in item.tags if t in ("abliterated", "uncensored", "heretic")), "")
        return flavour or item.extra.get("size") or cat.default_tag
    if cat.key == "freebies" and item.perk:
        return "Free"
    return cat.default_tag


def make_card(item: Item, title: str, summary: str, tag: str, category: str = "") -> StoryCard:
    is_repo = item.pool == "github"
    return StoryCard(
        category=category, extra=dict(item.extra),
        id=item.id, title=title, summary=summary, tag=tag, source_url=item.url, github_url=item.github_url,
        source_name=item.source, discussion_url=item.discussion_url,
        discussion_label=_discussion_label(item.discussion_url),
        stars_today=f"{item.score:,}" if is_repo and item.score else None,
        stars_total=compact_number(item.stars_total) if is_repo else None,
        language=item.language if is_repo else None,
        lang_color=LANG_COLORS.get(item.language or "") if is_repo else None,
    )


def resolve(data: dict, cands: Candidates) -> tuple[dict[str, list[StoryCard]], list[str]]:
    """Map LLM output back onto real items; drop unknown/duplicate IDs; enforce category caps."""
    used: set[str] = set()
    sections: dict[str, list[StoryCard]] = {}
    for cat in CATEGORIES:
        raw_items = data.get(cat.out_key) or []
        if isinstance(raw_items, dict):
            raw_items = [raw_items]
        cards: list[StoryCard] = []
        for raw in raw_items if isinstance(raw_items, list) else []:
            if not isinstance(raw, dict):
                continue
            match = _ID_RE.search(str(raw.get("id") or raw.get("ID") or raw.get("item_id") or "").upper())
            item = cands.index.get(match.group(1)) if match else None
            if item is None or item.id in used:
                continue
            used.add(item.id)
            title = truncate(_clean(raw.get("title")) or item.title, 140)
            summary = truncate(_clean(raw.get("summary")) or _fallback_summary(item), 320)
            tag = truncate(_clean(raw.get("tag")), 22) or default_tag(cat, item)
            cards.append(make_card(item, title, summary, tag, cat.key))
            if len(cards) >= cat.hi:
                break
        sections[cat.out_key] = cards
    total = sum(len(cards) for cards in sections.values())
    if total < 6:
        raise InvalidOutput(f"only {total} usable items")
    highlights: list[str] = []
    raw_highlights = data.get("telegram_highlights") or []
    for bullet in raw_highlights if isinstance(raw_highlights, list) else []:
        text = _BULLET.sub("", _clean(bullet))
        if text:
            highlights.append(truncate(text, 160))
    return sections, highlights[:8]


# ---------------------------------------------------------------- raw fallback formatter

def _fallback_summary(item: Item) -> str:
    if item.snippet:
        return first_sentences(item.snippet, 220)
    if item.score and item.source_key in {"hn", "show_hn"}:
        comments = f" · {item.comments} comments" if item.comments is not None else ""
        return f"{item.score} points on Hacker News{comments}."
    if item.tags:
        return f"Discussed on {item.source} · {', '.join(item.tags)}."
    return f"Via {item.source}."


def fallback_sections(cands: Candidates, exclude: set[str] | frozenset[str] = frozenset()) -> dict[str, list[StoryCard]]:
    used = set(exclude)
    pools = cands.pools
    everything = [i for p in POOLS for i in pools[p.key]]

    def take(items: list[Item], limit: int, out_key: str) -> list[StoryCard]:
        cat = CATEGORY_BY_OUT[out_key]
        cards: list[StoryCard] = []
        for item in items:
            if item.id in used:
                continue
            used.add(item.id)
            cards.append(make_card(item, truncate(item.title, 140), _fallback_summary(item), default_tag(cat, item),
                                   cat.key))
            if len(cards) >= limit:
                break
        return cards

    return {
        "github_projects": take(pools["github"] or [i for i in everything if i.github_url], 6, "github_projects"),
        "ai_world": take(pools["ai"], 6, "ai_world"),
        "open_models": take(pools["models"], 4, "open_models"),
        "tech_dev": take(pools["dev"], 5, "tech_dev"),
        "hacks_jailbreaks": take(pools["security"], 5, "hacks_jailbreaks"),
        "freebies_trials": take([i for i in everything if i.perk and i.pool != "world"] + pools["freebies"], 5,
                                "freebies_trials"),
        "world_news": take(pools["world"], 4, "world_news"),
    }


def fallback_highlights(sections: dict[str, list[StoryCard]]) -> list[str]:
    picks: list[str] = []
    for cat in CATEGORIES:
        per_category = 2 if cat.key in {"ai", "dev"} else 1
        picks += [f"{cat.emoji} {truncate(card.title, 100)}" for card in (sections.get(cat.out_key) or [])[:per_category]]
    return picks[:8]


def _as_sections(cards_by_key: dict[str, list[StoryCard]]) -> list[Section]:
    return [Section(key=c.key, out_key=c.out_key, label=c.label, title=c.title, emoji=c.emoji,
                    items=cards_by_key.get(c.out_key) or []) for c in CATEGORIES]


# ---------------------------------------------------------------- LLM waterfall

def describe_error(exc: BaseException) -> str:
    """Short, secret-free classification (shown in the HTML footer)."""
    if isinstance(exc, APITimeoutError):
        return "timeout"
    if isinstance(exc, RateLimitError):
        return "rate limited (429)"
    if isinstance(exc, APIStatusError):
        return f"HTTP {exc.status_code}"
    if isinstance(exc, APIConnectionError):
        return "connection error"
    if isinstance(exc, InvalidOutput):
        return truncate(f"invalid output: {exc}", 80)
    return type(exc).__name__


def _detail(exc: BaseException) -> str:
    return truncate(" ".join(str(exc).split()), 300)


class LLMWaterfallRouter:
    """Try OpenAI-compatible providers in priority order; fail over on HTTP errors, 429s, timeouts,
    empty replies or unusable JSON. Returns (validated result, provider) or None when all fail."""

    def __init__(self, providers: tuple[ProviderConfig, ...] | list[ProviderConfig], timeout: float = 35.0):
        self.providers = list(providers)
        self.timeout = timeout
        self.attempts: list[dict] = []

    def _complete(self, provider: ProviderConfig, system: str, user: str) -> str:
        client = OpenAI(base_url=provider.base_url, api_key=provider.api_key, timeout=self.timeout, max_retries=0)
        try:
            request = {
                "model": provider.model,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "temperature": provider.temperature,
                "max_tokens": provider.max_tokens,
            }
            optional: dict = {}
            if provider.json_mode:
                optional["response_format"] = {"type": "json_object"}
            if provider.reasoning_effort:
                optional["reasoning_effort"] = provider.reasoning_effort
            try:
                response = client.chat.completions.create(**request, **optional)
            except (BadRequestError, UnprocessableEntityError) as exc:
                if not optional:
                    raise
                log.info("LLM %s rejected JSON mode/reasoning params (%s); retrying plain", provider.label, _detail(exc))
                response = client.chat.completions.create(**request)
        finally:
            client.close()
        choice = response.choices[0] if response.choices else None
        content = (choice.message.content or "") if choice and choice.message else ""
        if not content.strip():
            raise InvalidOutput(f"empty completion (finish_reason={getattr(choice, 'finish_reason', None)})")
        return content

    def run(self, system: str, build_user: Callable[[int], str], validate: Callable[[dict], object]):
        for provider in self.providers:
            record = {"provider": provider.label, "model": provider.model, "ok": False, "skipped": False,
                      "error": None, "seconds": 0.0}
            self.attempts.append(record)
            if not provider.api_key:
                record.update(skipped=True, error="no API key")
                log.info("LLM %s skipped (no API key)", provider.label)
                continue
            started = time.monotonic()
            try:
                user = build_user(provider.max_input_chars)
                log.info("LLM %s (%s): sending %d chars", provider.label, provider.model, len(system) + len(user))
                result = validate(extract_json_object(self._complete(provider, system, user)))
            except Exception as exc:  # noqa: BLE001 - any failure means "next provider"
                record.update(error=describe_error(exc), seconds=round(time.monotonic() - started, 1))
                log.warning("LLM %s failed after %.1fs: %s — %s", provider.label, record["seconds"],
                            record["error"], _detail(exc))
                continue
            record.update(ok=True, seconds=round(time.monotonic() - started, 1))
            log.info("LLM %s curated the briefing in %.1fs", provider.label, record["seconds"])
            return result, provider
        return None


def ping_provider(provider: ProviderConfig, timeout: float) -> tuple[bool, str]:
    client = OpenAI(base_url=provider.base_url, api_key=provider.api_key, timeout=timeout, max_retries=0)
    started = time.monotonic()
    request = {"model": provider.model, "max_tokens": 300, "temperature": 0,
               "messages": [{"role": "user", "content": 'Reply with exactly {"ok": true}'}]}
    try:
        try:  # same reasoning setting as the real run (an unbounded "thinking" ping can time out)
            extra = {"reasoning_effort": provider.reasoning_effort} if provider.reasoning_effort else {}
            response = client.chat.completions.create(**request, **extra)
        except (BadRequestError, UnprocessableEntityError):
            response = client.chat.completions.create(**request)
        return True, f"{time.monotonic() - started:.1f}s · model {response.model or provider.model}"
    except Exception as exc:  # noqa: BLE001
        return False, f"{describe_error(exc)} — {truncate(_detail(exc), 140)}"
    finally:
        client.close()


# ---------------------------------------------------------------- entry point

def curate(cands: Candidates, settings: Settings, use_llm: bool = True) -> Curation:
    attempts: list[dict] = []
    if use_llm and len(cands):
        router = LLMWaterfallRouter(settings.providers, timeout=settings.llm_timeout)
        system = SYSTEM_PROMPT.format(audience=settings.audience)
        outcome = router.run(system,
                             lambda budget: cands.payload(budget) + "\n\nReturn the JSON object now.",
                             lambda data: resolve(data, cands))
        attempts = router.attempts
        if outcome:
            (sections, highlights), provider = outcome
            used = {card.id for cards in sections.values() for card in cards}
            backup = fallback_sections(cands, exclude=used)
            for cat in CATEGORIES:
                if not sections.get(cat.out_key) and cat.lo and backup.get(cat.out_key):
                    sections[cat.out_key] = backup[cat.out_key][: max(cat.lo, 3)]
                    log.info("Back-filled empty category %s from raw feeds", cat.out_key)
            if len(highlights) < 4:
                highlights = fallback_highlights(sections)
            return Curation(_as_sections(sections), highlights, provider.label, provider.model, attempts, llm=True)
        if any(not a["skipped"] for a in attempts):
            log.warning("Every configured LLM provider failed — using the raw feed formatter")
        else:
            log.warning("No LLM provider has an API key — using the raw feed formatter")
    sections = fallback_sections(cands)
    return Curation(_as_sections(sections), fallback_highlights(sections), "Raw feed formatter", None, attempts, llm=False)


def featured_items(curation: Curation, cands: Candidates) -> list[Item]:
    return [cands.index[card.id] for section in curation.sections for card in section.items if card.id in cands.index]
