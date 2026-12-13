"""Text, HTML and URL helpers shared by every module."""
from __future__ import annotations

import html
import re
import unicodedata
import warnings
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from bs4 import BeautifulSoup, MarkupResemblesLocatorWarning

warnings.filterwarnings("ignore", category=MarkupResemblesLocatorWarning)

_WS = re.compile(r"\s+")
_TRACKING_PARAM = re.compile(r"^(utm_.*|fbclid|gclid|dclid|mc_cid|mc_eid|ref|ref_src|xtor|cmpid|at_medium|at_campaign)$", re.I)
_GH_REPO = re.compile(r"^https?://(?:www\.)?github\.com/([A-Za-z0-9][A-Za-z0-9-]{0,38})/([A-Za-z0-9._-]{1,100})", re.I)
_GH_HREF = re.compile(r"""href=["'](https?://(?:www\.)?github\.com/[^"'\s<>]+)["']""", re.I)
_GH_RESERVED = {
    "about", "account", "apps", "advisories", "collections", "contact", "customer-stories", "enterprise",
    "events", "explore", "features", "github-copilot", "join", "login", "marketplace", "new", "notifications",
    "orgs", "pricing", "pulls", "issues", "readme", "resources", "search", "security", "settings", "site",
    "solutions", "sponsors", "team", "topics", "trending", "users", "codespaces", "signup", "logout",
}


def collapse_ws(text: str | None) -> str:
    return _WS.sub(" ", text or "").strip()


def html_to_text(markup: str | None) -> str:
    """Strip tags + decode entities into a single line of text."""
    if not markup:
        return ""
    if "<" not in markup:
        return collapse_ws(html.unescape(markup))
    return collapse_ws(BeautifulSoup(markup, "html.parser").get_text(" ", strip=True))


def html_to_lines(markup: str | None) -> str:
    """Like html_to_text but keeps paragraph/line breaks (one clean line per block)."""
    if not markup:
        return ""
    text = BeautifulSoup(markup, "html.parser").get_text("\n") if "<" in markup else html.unescape(markup)
    lines = [collapse_ws(line) for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def truncate(text: str | None, limit: int) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:.-–—(")
    return (cut or text[:limit]) + "…"


def first_sentences(text: str | None, limit: int = 220) -> str:
    """Trim to a sentence boundary when one falls in the second half of the window."""
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    window = text[:limit]
    idx = max(window.rfind(". "), window.rfind("! "), window.rfind("? "))
    if idx >= limit // 2:
        return window[: idx + 1]
    return truncate(text, limit)


def safe_url(url: str | None) -> str | None:
    """Only allow absolute http(s) URLs (blocks javascript:, data:, relative junk)."""
    if not url:
        return None
    url = str(url).strip()
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme.lower() not in {"http", "https"} or not parts.netloc:
        return None
    return url


def canonical_url(url: str) -> str:
    """Normalize a URL for de-duplication (scheme, www, trailing slash, tracking params)."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return url.strip()
    host = parts.netloc.lower().removeprefix("www.")
    path = parts.path.rstrip("/") or "/"
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                       if not _TRACKING_PARAM.match(k)])
    return urlunsplit(("https", host, path, query, ""))


def github_repo_url(url: str | None) -> str | None:
    """Return https://github.com/owner/repo if url points inside a GitHub repository."""
    if not url:
        return None
    match = _GH_REPO.match(url.strip())
    if not match:
        return None
    owner, repo = match.group(1), match.group(2)
    if owner.lower() in _GH_RESERVED:
        return None
    repo = re.sub(r"\.git$", "", repo, flags=re.I).rstrip(".")
    return f"https://github.com/{owner}/{repo}" if repo else None


def find_github_repo(link: str | None, content_html: str | None = None) -> str | None:
    """Exact repo URL from the item link, else from the first repo hyperlink in its content."""
    repo = github_repo_url(link)
    if repo:
        return repo
    if content_html and "github.com" in content_html:
        for href in _GH_HREF.findall(content_html):
            repo = github_repo_url(html.unescape(href))
            if repo:
                return repo
    return None


def host_of(url: str | None) -> str:
    try:
        return urlsplit(url or "").netloc.lower().removeprefix("www.")
    except ValueError:
        return ""


def norm_key(text: str | None) -> str:
    """Accent-free, lowercase, punctuation-free form used for fuzzy station matching."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", " ", stripped.lower()).strip()


def compact_number(value: int | None) -> str | None:
    if value is None:
        return None
    if value >= 1_000_000:
        return f"{value / 1_000_000:.1f}M".replace(".0M", "M")
    if value >= 10_000:
        return f"{value / 1000:.0f}k"
    if value >= 1000:
        return f"{value / 1000:.1f}k".replace(".0k", "k")
    return str(value)


def parse_int(text: str | None) -> int | None:
    digits = re.sub(r"[^\d]", "", text or "")
    return int(digits) if digits else None
