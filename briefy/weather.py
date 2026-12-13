"""Weather from Open-Meteo (free, no API key). One request covers every location."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

from .config import Location, Settings
from .net import FetchError, http_get

log = logging.getLogger(__name__)

API_URL = "https://api.open-meteo.com/v1/forecast"

# WMO weather interpretation codes -> (description, day emoji, night emoji)
_WMO: dict[int, tuple[str, str, str]] = {
    0: ("Clear sky", "☀️", "🌙"),
    1: ("Mostly clear", "🌤️", "🌙"),
    2: ("Partly cloudy", "⛅", "☁️"),
    3: ("Overcast", "☁️", "☁️"),
    45: ("Fog", "🌫️", "🌫️"),
    48: ("Freezing fog", "🌫️", "🌫️"),
    51: ("Light drizzle", "🌦️", "🌧️"),
    53: ("Drizzle", "🌦️", "🌧️"),
    55: ("Heavy drizzle", "🌧️", "🌧️"),
    56: ("Freezing drizzle", "🌧️", "🌧️"),
    57: ("Freezing drizzle", "🌧️", "🌧️"),
    61: ("Light rain", "🌦️", "🌧️"),
    63: ("Rain", "🌧️", "🌧️"),
    65: ("Heavy rain", "🌧️", "🌧️"),
    66: ("Freezing rain", "🌧️", "🌧️"),
    67: ("Freezing rain", "🌧️", "🌧️"),
    71: ("Light snow", "🌨️", "🌨️"),
    73: ("Snow", "🌨️", "🌨️"),
    75: ("Heavy snow", "❄️", "❄️"),
    77: ("Snow grains", "🌨️", "🌨️"),
    80: ("Rain showers", "🌦️", "🌧️"),
    81: ("Rain showers", "🌧️", "🌧️"),
    82: ("Violent showers", "⛈️", "⛈️"),
    85: ("Snow showers", "🌨️", "🌨️"),
    86: ("Heavy snow showers", "❄️", "❄️"),
    95: ("Thunderstorm", "⛈️", "⛈️"),
    96: ("Thunderstorm, hail", "⛈️", "⛈️"),
    99: ("Thunderstorm, hail", "⛈️", "⛈️"),
}


def describe(code: int | float | None, is_day: bool = True) -> tuple[str, str]:
    try:
        desc, day, night = _WMO[int(code)]  # type: ignore[arg-type]
    except (KeyError, TypeError, ValueError):
        return "Unknown", "🌡️"
    return desc, day if is_day else night


@dataclass
class Slot:
    label: str
    temp: int | None
    rain_prob: int | None
    emoji: str
    desc: str


@dataclass
class HourPoint:
    time: str                 # ISO local time
    hour: int
    temp: int | None
    feels: int | None
    rain_prob: int | None
    precip_mm: float | None
    wind_kmh: int | None
    emoji: str
    desc: str


@dataclass
class LocationWeather:
    key: str
    label: str
    short: str
    sublabel: str
    icon: str
    now_temp: int | None
    now_feels: int | None
    now_emoji: str
    now_desc: str
    wind_kmh: int | None
    morning: Slot
    evening: Slot
    t_min: int | None
    t_max: int | None
    rain_max: int | None
    sunrise: str | None
    sunset: str | None
    peak_rain: int
    hours: list[HourPoint] = field(default_factory=list)


@dataclass
class WeatherReport:
    ok: bool
    locations: list[LocationWeather] = field(default_factory=list)
    tip: str | None = None
    error: str | None = None


def _round(value) -> int | None:
    return None if value is None else int(round(float(value)))


def _series(block: dict, name: str, idx: int):
    values = block.get(name) or []
    return values[idx] if idx < len(values) else None


def _hhmm(iso: str | None) -> str | None:
    return iso[11:16] if iso and len(iso) >= 16 else None


def parse_location(loc: Location, data: dict, morning_hour: int, evening_hour: int) -> LocationWeather:
    current = data.get("current") or {}
    hourly = data.get("hourly") or {}
    daily = data.get("daily") or {}
    times: list[str] = hourly.get("time") or []
    index = {t: i for i, t in enumerate(times)}
    day = (daily.get("time") or [times[0][:10] if times else ""])[0]

    def slot(hour: int) -> Slot:
        i = index.get(f"{day}T{hour:02d}:00")
        if i is None:
            return Slot(f"{hour:02d}:00", None, None, "·", "n/a")
        desc, emoji = describe(_series(hourly, "weather_code", i), bool(_series(hourly, "is_day", i) or 0))
        return Slot(f"{hour:02d}:00", _round(_series(hourly, "temperature_2m", i)),
                    _round(_series(hourly, "precipitation_probability", i)), emoji, desc)

    def window_max(start: int, end: int) -> int:
        probs = []
        for hour in range(start, end + 1):
            i = index.get(f"{day}T{hour:02d}:00")
            if i is not None and _series(hourly, "precipitation_probability", i) is not None:
                probs.append(_series(hourly, "precipitation_probability", i))
        return int(max(probs)) if probs else 0

    hours = []
    for i, stamp in enumerate(times):
        if not stamp.startswith(day):
            continue
        desc, emoji = describe(_series(hourly, "weather_code", i), bool(_series(hourly, "is_day", i) or 0))
        precip = _series(hourly, "precipitation", i)
        hours.append(HourPoint(time=stamp, hour=int(stamp[11:13]), temp=_round(_series(hourly, "temperature_2m", i)),
                               feels=_round(_series(hourly, "apparent_temperature", i)),
                               rain_prob=_round(_series(hourly, "precipitation_probability", i)),
                               precip_mm=None if precip is None else round(float(precip), 1),
                               wind_kmh=_round(_series(hourly, "wind_speed_10m", i)), emoji=emoji, desc=desc))

    now_desc, now_emoji = describe(current.get("weather_code"), bool(current.get("is_day", 1)))
    return LocationWeather(
        hours=hours,
        key=loc.key, label=loc.label, short=loc.short, sublabel=loc.sublabel, icon=loc.icon,
        now_temp=_round(current.get("temperature_2m")),
        now_feels=_round(current.get("apparent_temperature")),
        now_emoji=now_emoji, now_desc=now_desc,
        wind_kmh=_round(current.get("wind_speed_10m")),
        morning=slot(morning_hour), evening=slot(evening_hour),
        t_min=_round(_series(daily, "temperature_2m_min", 0)),
        t_max=_round(_series(daily, "temperature_2m_max", 0)),
        rain_max=_round(_series(daily, "precipitation_probability_max", 0)),
        sunrise=_hhmm(_series(daily, "sunrise", 0)),
        sunset=_hhmm(_series(daily, "sunset", 0)),
        peak_rain=max(window_max(morning_hour - 1, morning_hour + 1),
                         window_max(evening_hour - 1, evening_hour + 1)),
    )


def weather_tip(locations: list[LocationWeather]) -> str | None:
    if not locations:
        return None
    tips: list[str] = []
    rain = max(loc.peak_rain for loc in locations)
    if rain >= 60:
        tips.append(f"☂️ Rain very likely (up to {rain}%) — take an umbrella.")
    elif rain >= 35:
        tips.append(f"🌂 Showers possible (up to {rain}%) — a compact umbrella is wise.")
    mornings = [loc.morning.temp for loc in locations if loc.morning.temp is not None]
    if mornings and min(mornings) <= 0:
        tips.append(f"🧊 Freezing at {locations[0].morning.label} ({min(mornings)}°) — watch for ice.")
    elif mornings and min(mornings) <= 4:
        tips.append(f"🧣 Cold start ({min(mornings)}°) — layer up.")
    highs = [loc.t_max for loc in locations if loc.t_max is not None]
    if highs and max(highs) >= 30:
        tips.append(f"🥵 Hot afternoon ({max(highs)}°) — bring water.")
    winds = [loc.wind_kmh for loc in locations if loc.wind_kmh is not None]
    if winds and max(winds) >= 45:
        tips.append(f"💨 Strong wind right now ({max(winds)} km/h).")
    return " ".join(tips[:2]) if tips else "👌 No weather surprises today."


def fetch_weather(settings: Settings) -> WeatherReport:
    locs = settings.locations
    params = {
        "latitude": ",".join(f"{loc.lat:.4f}" for loc in locs),
        "longitude": ",".join(f"{loc.lon:.4f}" for loc in locs),
        "current": "temperature_2m,apparent_temperature,weather_code,is_day,wind_speed_10m",
        "hourly": "temperature_2m,apparent_temperature,precipitation_probability,precipitation,weather_code,"
                  "is_day,wind_speed_10m",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,sunrise,sunset",
        "timezone": settings.tz_name,
        "forecast_days": 1,
        "wind_speed_unit": "kmh",
    }
    try:
        data = http_get(API_URL, user_agent=settings.user_agent, params=params, timeout=(6, 15)).json()
    except FetchError as exc:
        log.warning("Open-Meteo request failed: %s", exc)
        return WeatherReport(ok=False, error=str(exc))
    except ValueError:
        return WeatherReport(ok=False, error="invalid JSON from Open-Meteo")
    blocks = data if isinstance(data, list) else [data]
    try:
        parsed = [parse_location(loc, block, settings.morning_hour, settings.evening_hour)
                  for loc, block in zip(locs, blocks)]
    except (AttributeError, KeyError, TypeError, ValueError, IndexError) as exc:
        log.warning("Unexpected Open-Meteo payload: %s", exc)
        return WeatherReport(ok=False, error="unexpected Open-Meteo response")
    if not parsed:
        return WeatherReport(ok=False, error="empty Open-Meteo response")
    return WeatherReport(ok=True, locations=parsed, tip=weather_tip(parsed))
