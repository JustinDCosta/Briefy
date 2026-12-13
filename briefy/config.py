"""Settings loaded from .env (python-dotenv) with sane defaults for every optional value."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

DEFAULT_PROVIDER_ORDER = "gemini,groq,llm7,gonka"

# Defaults for the bundled OpenAI-compatible providers. Any field can be overridden in .env as
# <NAME>_<FIELD> (e.g. GROQ_MODEL, GEMINI_MAX_INPUT_CHARS), and extra providers can be added
# without code changes: list them in LLM_PROVIDERS and set <NAME>_API_KEY/_BASE_URL/_MODEL.
PROVIDER_DEFAULTS: dict[str, dict] = {
    "gemini": {
        "label": "Google Gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "model": "gemini-3.8-flash",
        "max_input_chars": 20000,
        "max_tokens": 6000,
        "reasoning_effort": "low",
    },
    "groq": {
        "label": "Groq",
        "base_url": "https://api.groq.com/openai/v1",
        "model": "openai/gpt-oss-120b",
        # Groq's free tier counts prompt + max_tokens against an ~8k tokens/minute budget,
        # so it gets a smaller payload and output cap than the other providers.
        "max_input_chars": 11000,
        "max_tokens": 3500,
        "reasoning_effort": "low",
    },
    "llm7": {
        "label": "LLM7",
        "base_url": "https://api.llm7.io/v1",
        "model": "default",
        "max_input_chars": 20000,
        "max_tokens": 6000,
        "reasoning_effort": "",
    },
    "gonka": {
        "label": "Gonka",
        "base_url": "https://api.gonkarouter.io/v1",
        "model": "zai-org/GLM-5.3-Flash",
        "max_input_chars": 20000,
        "max_tokens": 6000,
        "reasoning_effort": "",
    },
}


class ConfigError(ValueError):
    """Raised for invalid configuration values (reported without a traceback)."""


@dataclass(frozen=True)
class Location:
    key: str
    label: str
    short: str
    sublabel: str
    icon: str
    lat: float
    lon: float


@dataclass(frozen=True)
class ProviderConfig:
    name: str
    label: str
    base_url: str
    api_key: str
    model: str
    max_input_chars: int
    max_tokens: int
    reasoning_effort: str
    json_mode: bool
    temperature: float


@dataclass(frozen=True)
class Settings:
    base_dir: Path
    tz_name: str
    tz: ZoneInfo
    state_dir: Path
    db_path: Path
    web_dir: Path
    host: str
    port: int
    password: str
    public_url: str
    user_agent: str
    reddit_user_agent: str
    lookback_hours: int
    blog_lookback_hours: int
    disabled_sources: frozenset[str]
    locations: tuple[Location, ...]
    morning_hour: int
    evening_hour: int
    telegram_bot_token: str
    telegram_chat_ids: tuple[str, ...]
    providers: tuple[ProviderConfig, ...]
    llm_timeout: float
    llm_max_input_chars: int
    audience: str
    github_token: str
    log_level: str

    @property
    def telegram_enabled(self) -> bool:
        return bool(self.telegram_bot_token and self.telegram_chat_ids)

    @property
    def home(self) -> Location:
        return self.locations[0]


def _str(name: str, default: str = "") -> str:
    value = os.environ.get(name)
    return default if value is None or value.strip() == "" else value.strip()


def _int(name: str, default: int) -> int:
    raw = _str(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer (got {raw!r})") from exc


def _float(name: str, default: float) -> float:
    raw = _str(name)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number (got {raw!r})") from exc


def _bool(name: str, default: bool) -> bool:
    raw = _str(name).lower()
    if not raw:
        return default
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    raise ConfigError(f"{name} must be true/false (got {raw!r})")


def _path(name: str, default: Path) -> Path:
    raw = _str(name)
    path = Path(raw).expanduser() if raw else default
    return path if path.is_absolute() else (BASE_DIR / path).resolve()


def _location(prefix: str, key: str, label: str, short: str, sublabel: str, icon: str,
              lat: float, lon: float) -> Location:
    return Location(
        key=key,
        label=_str(f"{prefix}_LABEL", label),
        short=_str(f"{prefix}_SHORT", short),
        sublabel=_str(f"{prefix}_SUBLABEL", sublabel),
        icon=icon,
        lat=_float(f"{prefix}_LAT", lat),
        lon=_float(f"{prefix}_LON", lon),
    )


def _providers(global_cap: int) -> tuple[ProviderConfig, ...]:
    providers = []
    for name in [n.strip().lower() for n in _str("LLM_PROVIDERS", DEFAULT_PROVIDER_ORDER).split(",") if n.strip()]:
        defaults = PROVIDER_DEFAULTS.get(name, {})
        env = name.upper().replace("-", "_")
        base_url = _str(f"{env}_BASE_URL", defaults.get("base_url", ""))
        model = _str(f"{env}_MODEL", defaults.get("model", ""))
        api_key = _str(f"{env}_API_KEY")
        if api_key and not (base_url and model):
            raise ConfigError(f"Provider '{name}' needs {env}_BASE_URL and {env}_MODEL")
        effort_raw = os.environ.get(f"{env}_REASONING_EFFORT")
        effort = defaults.get("reasoning_effort", "") if effort_raw is None else effort_raw.strip()
        providers.append(ProviderConfig(
            name=name,
            label=_str(f"{env}_LABEL", defaults.get("label", name.replace("_", " ").title())),
            base_url=base_url,
            api_key=api_key,
            model=model,
            max_input_chars=min(global_cap, _int(f"{env}_MAX_INPUT_CHARS", defaults.get("max_input_chars", global_cap))),
            max_tokens=_int(f"{env}_MAX_TOKENS", defaults.get("max_tokens", 6000)),
            reasoning_effort=effort.lower(),
            json_mode=_bool(f"{env}_JSON_MODE", True),
            temperature=_float(f"{env}_TEMPERATURE", 0.3),
        ))
    return tuple(providers)


def load_settings(env_file: Path | None = None) -> Settings:
    # Real environment variables win over .env (override=False), handy for one-off tests.
    load_dotenv(env_file or BASE_DIR / ".env", override=False)

    tz_name = _str("BRIEFING_TZ", "UTC")
    try:
        tz = ZoneInfo(tz_name)
    except ZoneInfoNotFoundError as exc:
        raise ConfigError(f"Unknown timezone BRIEFING_TZ={tz_name!r}") from exc

    public_url = _str("BRIEFY_PUBLIC_URL", _str("BRIEFING_PUBLIC_URL"))
    if public_url and urlsplit(public_url).scheme not in {"http", "https"}:
        raise ConfigError("BRIEFY_PUBLIC_URL must start with http:// or https://")

    global_cap = _int("LLM_MAX_INPUT_CHARS", 20000)
    chat_ids = tuple(c.strip() for c in _str("TELEGRAM_CHAT_ID").split(",") if c.strip())
    state_dir = _path("STATE_DIR", BASE_DIR / "state")

    return Settings(
        base_dir=BASE_DIR,
        tz_name=tz_name,
        tz=tz,
        state_dir=state_dir,
        db_path=_path("BRIEFY_DB", state_dir / "briefy.db"),
        web_dir=BASE_DIR / "web",
        host=_str("BRIEFY_HOST", "0.0.0.0"),
        port=_int("BRIEFY_PORT", 8085),
        password=_str("BRIEFY_PASSWORD"),
        public_url=public_url,
        user_agent=_str("HTTP_USER_AGENT", "Briefy/2.0 (self-hosted personal RSS aggregator)"),
        reddit_user_agent=_str("REDDIT_USER_AGENT", "linux:briefy:2.0 (self-hosted personal RSS reader)"),
        lookback_hours=_int("LOOKBACK_HOURS", 26),
        blog_lookback_hours=_int("BLOG_LOOKBACK_HOURS", 72),
        disabled_sources=frozenset(s.strip().lower() for s in _str("DISABLED_SOURCES").split(",") if s.strip()),
        locations=(
            _location("HOME", "home", "London", "London", "Home", "🏠", 51.5074, -0.1278),
        ),
        morning_hour=_int("WEATHER_MORNING_HOUR", 8),
        evening_hour=_int("WEATHER_EVENING_HOUR", 18),
        telegram_bot_token=_str("TELEGRAM_BOT_TOKEN"),
        telegram_chat_ids=chat_ids,
        providers=_providers(global_cap),
        llm_timeout=_float("LLM_TIMEOUT", 35.0),
        llm_max_input_chars=global_cap,
        audience=_str("BRIEFING_AUDIENCE", "a developer who follows open source, AI and security"),
        github_token=_str("GITHUB_TOKEN"),
        log_level=_str("LOG_LEVEL", "INFO").upper(),
    )
