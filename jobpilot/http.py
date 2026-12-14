"""Polite HTTP: one shared client, a random delay per host, never raises."""
from __future__ import annotations

import random
import threading
import time
from urllib.parse import urlparse

import httpx

from .config import settings

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"
_client: httpx.Client | None = None
_last_hit: dict[str, float] = {}
_lock = threading.Lock()


def client() -> httpx.Client:
    global _client
    if _client is None:
        _client = httpx.Client(follow_redirects=True, timeout=20,
                               headers={"User-Agent": UA, "Accept-Language": "en-IN,en;q=0.9"})
    return _client


def _wait_for(host: str) -> None:
    lo, hi = settings().get("sources.request_delay_seconds", [0.6, 1.6])
    with _lock:
        ready_at = _last_hit.get(host, 0) + random.uniform(lo, hi)
        delay = ready_at - time.time()
        _last_hit[host] = max(time.time(), ready_at)
    if delay > 0:
        time.sleep(delay)


_dead_hosts: set[str] = set()


def fetch(url: str, *, params: dict | None = None, timeout: float = 20, json: bool = False) -> httpx.Response | None:
    """GET with a per-host polite delay. Hosts that refuse to connect are not retried in this process."""
    host = urlparse(url).netloc
    if host in _dead_hosts:
        return None
    _wait_for(host)
    try:
        return client().get(url, params=params, timeout=httpx.Timeout(timeout, connect=min(6.0, timeout)),
                            headers={"Accept": "application/json"} if json else None)
    except (httpx.ConnectError, httpx.ConnectTimeout):
        _dead_hosts.add(host)
        return None
    except (httpx.HTTPError, ValueError):
        return None
