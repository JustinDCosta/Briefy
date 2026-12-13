"""HTTP plumbing: one pooled session per thread, bounded retries, short error messages."""
from __future__ import annotations

import threading

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

DEFAULT_TIMEOUT = (6.0, 20.0)  # (connect, read) seconds
FEED_ACCEPT = "application/rss+xml, application/atom+xml, application/xml;q=0.9, text/xml;q=0.8, */*;q=0.5"

_local = threading.local()


class FetchError(Exception):
    def __init__(self, message: str, status: int | None = None, response: requests.Response | None = None):
        super().__init__(message)
        self.status = status
        self.response = response


def _session() -> requests.Session:
    session = getattr(_local, "session", None)
    if session is None:
        session = requests.Session()
        retry = Retry(
            total=2, connect=2, read=1, status=2, backoff_factor=0.8,
            status_forcelist=(500, 502, 503, 504),
            allowed_methods=frozenset({"GET", "HEAD"}),  # never auto-retry POSTs (no duplicate messages)
            raise_on_status=False,
        )
        adapter = HTTPAdapter(max_retries=retry, pool_connections=4, pool_maxsize=8)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        _local.session = session
    return session


def http_get(url: str, *, user_agent: str, params: dict | None = None, headers: dict | None = None,
             timeout: tuple[float, float] = DEFAULT_TIMEOUT) -> requests.Response:
    merged = {"User-Agent": user_agent, "Accept-Language": "en-US,en;q=0.8,fr;q=0.6"}
    merged.update(headers or {})
    try:
        response = _session().get(url, params=params, headers=merged, timeout=timeout)
    except requests.Timeout as exc:
        raise FetchError("timeout") from exc
    except requests.ConnectionError as exc:
        raise FetchError("connection error") from exc
    except requests.RequestException as exc:
        raise FetchError(type(exc).__name__) from exc
    if response.status_code >= 400:
        raise FetchError(f"HTTP {response.status_code}", status=response.status_code, response=response)
    return response


def http_post_json(url: str, payload: dict, *, user_agent: str,
                   timeout: tuple[float, float] = DEFAULT_TIMEOUT) -> requests.Response:
    """Single POST attempt. Raises FetchError only for transport failures; caller inspects status."""
    try:
        return _session().post(url, json=payload, headers={"User-Agent": user_agent}, timeout=timeout)
    except requests.Timeout as exc:
        raise FetchError("timeout") from exc
    except requests.ConnectionError as exc:
        raise FetchError("connection error") from exc
    except requests.RequestException as exc:
        raise FetchError(type(exc).__name__) from exc
