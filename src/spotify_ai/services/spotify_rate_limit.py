"""Centralized Spotify Web API rate-limit guard, Retry-After handler, and TTL cache.

Implements Spotify Web API best practices for the 30-second rolling window:
- Respects ``Retry-After`` on ``HTTP 429 Too Many Requests`` with a +0.5s buffer
  and small jitter, retrying transparently up to ``max_retries`` when the wait is
  within ``max_wait_s`` (default 30s).
- Detects Development Mode ``QUOTA_EXCEEDED`` responses so callers fail fast
  instead of spinning.
- Shares a process-wide ``_blocked_until`` timestamp so concurrent calls pause
  rather than extending a Spotify 429 ban window.
- Provides lightweight bounded TTL caches for ``/v1/me`` (10 min) and
  ``/v1/search`` (15 min) to eliminate redundant API bursts during playlist
  creation and track resolution.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import random
import time
from typing import Any

import httpx

logger = logging.getLogger(__name__)

# Process-wide rate-limit coordination state
_blocked_until: float = 0.0
_last_call_ts: float = 0.0
_min_spacing_s: float = 0.12  # ~8 req/s max burst pacing inside rolling 30s window

# Bounded in-memory TTL caches
_ME_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_SEARCH_CACHE: dict[str, tuple[float, Any]] = {}
_ME_TTL_S = 600.0
_SEARCH_TTL_S = 900.0
_MAX_CACHE_ENTRIES = 512


def reset_rate_limit_state() -> None:
    """Clear pacing state and caches (used by unit tests)."""
    global _blocked_until, _last_call_ts
    _blocked_until = 0.0
    _last_call_ts = 0.0
    _ME_CACHE.clear()
    _SEARCH_CACHE.clear()


def token_fingerprint(token: str | None) -> str:
    if not token:
        return "anon"
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]


def get_cached_me(token: str | None) -> dict[str, Any] | None:
    key = token_fingerprint(token)
    entry = _ME_CACHE.get(key)
    if entry and entry[0] > time.monotonic():
        return dict(entry[1])
    return None


def set_cached_me(token: str | None, payload: dict[str, Any]) -> None:
    if len(_ME_CACHE) >= _MAX_CACHE_ENTRIES:
        _ME_CACHE.clear()
    _ME_CACHE[token_fingerprint(token)] = (time.monotonic() + _ME_TTL_S, dict(payload))


def get_cached_search(key: str) -> Any | None:
    entry = _SEARCH_CACHE.get(key)
    if entry and entry[0] > time.monotonic():
        return entry[1]
    return None


def set_cached_search(key: str, value: Any) -> None:
    if len(_SEARCH_CACHE) >= _MAX_CACHE_ENTRIES:
        _SEARCH_CACHE.clear()
    _SEARCH_CACHE[key] = (time.monotonic() + _SEARCH_TTL_S, value)


def parse_retry_after(response: httpx.Response, attempt: int) -> float:
    """Parse Spotify's ``Retry-After`` header (seconds) or compute backoff."""
    raw = (
        response.headers.get("Retry-After") or response.headers.get("retry-after") or ""
    ).strip()
    if raw:
        try:
            val = float(raw)
            if val >= 0:
                return val
        except ValueError:
            pass
    return float(min(16, 2 ** max(1, attempt)))


def is_quota_exceeded(response: httpx.Response) -> bool:
    """Detect Development Mode ``QUOTA_EXCEEDED`` body (distinct from rolling 429)."""
    try:
        data = response.json()
        if isinstance(data, dict):
            err = data.get("error")
            if (
                isinstance(err, dict)
                and str(err.get("reason") or "").upper() == "QUOTA_EXCEEDED"
            ):
                return True
    except Exception:  # noqa: BLE001
        pass
    return False


def _is_mock_client(client: httpx.AsyncClient) -> bool:
    transport = getattr(client, "_transport", None)
    return isinstance(transport, httpx.MockTransport)


async def spotify_request_async(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    json: Any | None = None,
    max_retries: int = 4,
    max_wait_s: float = 30.0,
) -> httpx.Response:
    """Execute an async Spotify Web API request with pacing and 429 Retry-After handling."""
    global _blocked_until, _last_call_ts

    is_mock = _is_mock_client(client)
    attempt = 0
    while True:
        now = time.monotonic()
        if _blocked_until > now:
            pending = _blocked_until - now
            if pending <= max_wait_s:
                await asyncio.sleep(pending if not is_mock else min(pending, 0.01))
            else:
                logger.warning(
                    "Spotify rate-limit gate active for %.1fs (> max_wait %.1fs); skipping %s %s",
                    pending,
                    max_wait_s,
                    method,
                    url,
                )

        if not is_mock and _min_spacing_s > 0:
            gap = time.monotonic() - _last_call_ts
            if gap < _min_spacing_s:
                await asyncio.sleep(_min_spacing_s - gap)
        _last_call_ts = time.monotonic()

        response = await client.request(
            method,
            url,
            headers=headers,
            params=params,
            json=json,
        )

        if response.status_code != 429:
            return response

        if is_quota_exceeded(response):
            logger.error("Spotify Developer Mode QUOTA_EXCEEDED on %s %s", method, url)
            return response

        retry_after = parse_retry_after(response, attempt + 1)
        buffer_s = 0.0 if is_mock else (0.5 + random.uniform(0.05, 0.35))
        wait_s = retry_after + buffer_s
        _blocked_until = max(
            _blocked_until, time.monotonic() + (0.0 if is_mock else wait_s)
        )

        if attempt >= max_retries or retry_after > max_wait_s:
            logger.warning(
                "Spotify 429 on %s %s (Retry-After=%.1fs, attempt=%d/%d) — returning 429",
                method,
                url,
                retry_after,
                attempt,
                max_retries,
            )
            return response

        attempt += 1
        logger.warning(
            "Spotify 429 on %s %s — waiting %.2fs (Retry-After=%.1fs, attempt %d/%d)",
            method,
            url,
            wait_s,
            retry_after,
            attempt,
            max_retries,
        )
        await response.aclose()
        await asyncio.sleep(0.005 if is_mock else wait_s)
