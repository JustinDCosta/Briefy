"""Plain data containers passed between pipeline stages."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class Item:
    """One raw candidate story/repo from any source."""
    pool: str                      # github | dev | ai | security | freebies | world
    source_key: str
    source: str                    # human-readable source name
    title: str
    url: str
    snippet: str = ""
    published: datetime | None = None
    discussion_url: str | None = None
    github_url: str | None = None
    score: int | None = None       # HN points / GitHub stars today
    comments: int | None = None
    language: str | None = None
    stars_total: int | None = None
    rank: int = 0                  # position inside its source (0 = top)
    perk: bool = False             # matched the free-trial / credits / perk detector
    lang: str = "en"
    tags: tuple[str, ...] = ()     # source-provided topic tags (e.g. Lobsters, model size/quant)
    extra: dict = field(default_factory=dict)  # display-only metadata (downloads, likes...)
    id: str = ""                   # short LLM-facing ID (G1, A3...) assigned at curation time


@dataclass
class SourceStatus:
    key: str
    name: str
    ok: bool
    count: int = 0
    error: str | None = None
    note: str | None = None


@dataclass
class StoryCard:
    id: str
    title: str
    summary: str
    tag: str
    source_url: str
    github_url: str | None
    source_name: str
    discussion_url: str | None = None
    discussion_label: str | None = None
    stars_today: str | None = None
    stars_total: str | None = None
    language: str | None = None
    lang_color: str | None = None
    category: str = ""
    extra: dict = field(default_factory=dict)


@dataclass
class Section:
    key: str          # short UI key: github | ai | dev | hacks | freebies | world
    out_key: str      # JSON key: github_projects, ai_world...
    label: str        # pill label
    title: str        # section heading
    emoji: str
    items: list[StoryCard] = field(default_factory=list)


@dataclass
class Curation:
    sections: list[Section]
    highlights: list[str]
    provider: str
    model: str | None
    attempts: list[dict]
    llm: bool
