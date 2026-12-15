"""Centralized Spotify Web API rate-limit guard, token bucket, singleflight, and TTL caches.

Implements Spotify Web API best practices for the 30-second rolling window:
- Smooths bursts with a process-wide token bucket (capacity=6, refill=5.5 req/s)
  so playlist creation, export, and dashboard polling never trigger burst 429s.
- Coalesces concurrent identical GET requests (singleflight) so parallel UI
  fragments or chat tool calls hit Spotify once instead of N times.
- Respects ``Retry-After`` on ``HTTP 429 Too Many Requests`` with a +0.5s buffer
  and small jitter, retrying transparently up to ``max_retries`` when the wait is
  within ``max_wait_s`` (default 30s).
- Detects Development Mode ``QUOTA_EXCEEDED`` responses and trips a short
  circuit breaker so callers fail fast with an honest error instead of extending
  the ban window.
- Provides bounded TTL caches for ``/v1/me`` (15 min), ``/v1/search`` (30 min),
  ``/v1/audio-features`` (24 h), and ``/v1/me/tracks/contains`` (2 min).
- Exposes both ``spotify_request_async`` and ``spotify_request_sync`` so async
  routes/tools and sync playlist exports share the exact same pacing and caches.
"""

import asyncio
import hashlib
import json as _json
import logging
import random
import threading
import time
from typing import Any

import httpx

logger = logging.getLogger(__name__)

# Process-wide rate-limit coordination state
_blocked_until: float = 0.0
_quota_blocked_until: float = 0.0
_last_call_ts: float = 0.0
_min_spacing_s: float = 0.12  # ~8 req/s hard floor between calls

# Process-wide Spotify Web API call accounting, used by diagnostics/ingest
# health to explain where the Developer-Mode request quota went.
_call_stats_lock = threading.Lock()
_call_counts: dict[str, int] = {}
_call_total: int = 0


class SpotifyQuotaExceeded(RuntimeError):
    """Raised when Spotify's Development-Mode quota circuit breaker is open.

    ``spotify_rate_limit`` exposes this so ingest and audio-feature callers fail
    fast instead of retrying a daily quota ban (which only lengthens it).
    """


def record_spotify_call(endpoint: str) -> None:
    """Count one Spotify Web API request under a normalized endpoint key."""
    global _call_total
    key = endpoint or "unknown"
    with _call_stats_lock:
        _call_total += 1
        _call_counts[key] = _call_counts.get(key, 0) + 1


def spotify_call_stats() -> dict[str, Any]:
    """Return a snapshot of in-process Spotify call counts."""
    with _call_stats_lock:
        return {
            "total": _call_total,
            "by_endpoint": dict(sorted(_call_counts.items())),
        }


def endpoint_key(url: str) -> str:
    """Normalize a Spotify API URL to a stable, low-cardinality endpoint key."""
    path = url.split("?", 1)[0].replace("https://api.spotify.com/v1", "")
    parts: list[str] = []
    for part in path.strip("/").split("/"):
        if not part:
            continue
        if len(part) >= 16 or (
            len(part) >= 8 and any(ch.isdigit() for ch in part) and len(part) % 2 == 0
        ):
            parts.append("{id}")
        else:
            parts.append(part)
    return "/" + "/".join(parts)


def mark_quota_blocked(seconds: float) -> float:
    """Trip the global Development-Mode QUOTA_EXCEEDED circuit breaker."""
    global _quota_blocked_until
    wait_s = max(60.0, min(float(seconds or 0.0), 86400.0))
    _quota_blocked_until = max(_quota_blocked_until, time.monotonic() + wait_s)
    return wait_s


def mark_rate_limited(seconds: float) -> None:
    """Record a rolling-window sticky gate so peers stop bursting."""
    global _blocked_until
    _blocked_until = max(_blocked_until, time.monotonic() + max(0.0, float(seconds)))


def wait_for_sync_slot(is_mock: bool = False) -> float:
    """Reserve one token and honor min spacing for a synchronous request.

    Returns seconds waited (useful for tests); real clients are paced, while
    mock clients reserve no wall-clock delay.
    """
    global _last_call_ts
    waited = 0.0
    bucket_delay = _BUCKET.reserve_delay(1.0)
    if bucket_delay > 0:
        if not is_mock:
            time.sleep(bucket_delay)
        waited += bucket_delay
    if _min_spacing_s > 0:
        gap = time.monotonic() - _last_call_ts
        if gap < _min_spacing_s:
            delay = _min_spacing_s - gap
            if not is_mock:
                time.sleep(delay)
            waited += delay
    _last_call_ts = time.monotonic()
    return waited


class _TokenBucket:
    """Thread- and asyncio-friendly token bucket for smoothing Spotify API bursts."""

    def __init__(self, capacity: float = 6.0, refill_per_s: float = 5.5) -> None:
        self._capacity = capacity
        self._refill_per_s = refill_per_s
        self._tokens = capacity
        self._updated = time.monotonic()
        self._lock = threading.Lock()

    def reset(self) -> None:
        with self._lock:
            self._tokens = self._capacity
            self._updated = time.monotonic()

    def reserve_delay(self, cost: float = 1.0) -> float:
        """Consume *cost* tokens and return seconds the caller should wait (0 if ready)."""
        with self._lock:
            now = time.monotonic()
            elapsed = max(0.0, now - self._updated)
            self._tokens = min(
                self._capacity, self._tokens + elapsed * self._refill_per_s
            )
            self._updated = now
            if self._tokens >= cost:
                self._tokens -= cost
                return 0.0
            deficit = cost - self._tokens
            self._tokens = 0.0
            return deficit / self._refill_per_s


_BUCKET = _TokenBucket(capacity=6.0, refill_per_s=5.5)

# Singleflight map for concurrent identical async GET requests
_INFLIGHT_GETS: dict[str, asyncio.Future[httpx.Response]] = {}

# Bounded in-memory TTL caches
_ME_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_SEARCH_CACHE: dict[str, tuple[float, Any]] = {}
_AUDIO_FEATURES_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_SAVED_CACHE: dict[str, tuple[float, bool]] = {}

_ME_TTL_S = 900.0  # 15 minutes
_SEARCH_TTL_S = 1800.0  # 30 minutes
_AUDIO_FEATURES_TTL_S = 86400.0  # 24 hours (immutable catalog data)
_SAVED_TTL_S = 120.0  # 2 minutes (invalidated on save/unsave)
_MAX_CACHE_ENTRIES = 1024


def reset_rate_limit_state() -> None:
    """Clear pacing state, circuit breakers, caches and call stats (tests)."""
    global _blocked_until, _quota_blocked_until, _last_call_ts, _call_total
    _blocked_until = 0.0
    _quota_blocked_until = 0.0
    _last_call_ts = 0.0
    with _call_stats_lock:
        _call_total = 0
        _call_counts.clear()
    _BUCKET.reset()
    _INFLIGHT_GETS.clear()
    _ME_CACHE.clear()
    _SEARCH_CACHE.clear()
    _AUDIO_FEATURES_CACHE.clear()
    _SAVED_CACHE.clear()


def token_fingerprint(token: str | None) -> str:
    if not token:
        return "anon"
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]


def is_quota_blocked() -> float:
    """Return remaining seconds on the QUOTA_EXCEEDED circuit breaker (0 if clear)."""
    remaining = _quota_blocked_until - time.monotonic()
    return remaining if remaining > 0 else 0.0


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


def get_cached_audio_features(track_id: str) -> dict[str, Any] | None:
    entry = _AUDIO_FEATURES_CACHE.get(track_id)
    if entry and entry[0] > time.monotonic():
        return dict(entry[1])
    return None


def set_cached_audio_features(track_id: str, features: dict[str, Any]) -> None:
    if len(_AUDIO_FEATURES_CACHE) >= _MAX_CACHE_ENTRIES:
        _AUDIO_FEATURES_CACHE.clear()
    _AUDIO_FEATURES_CACHE[track_id] = (
        time.monotonic() + _AUDIO_FEATURES_TTL_S,
        dict(features),
    )


def get_cached_saved(token: str | None, track_id: str) -> bool | None:
    key = f"{token_fingerprint(token)}:{track_id}"
    entry = _SAVED_CACHE.get(key)
    if entry and entry[0] > time.monotonic():
        return entry[1]
    return None


def set_cached_saved(token: str | None, track_id: str, saved: bool) -> None:
    if len(_SAVED_CACHE) >= _MAX_CACHE_ENTRIES:
        _SAVED_CACHE.clear()
    key = f"{token_fingerprint(token)}:{track_id}"
    _SAVED_CACHE[key] = (time.monotonic() + _SAVED_TTL_S, bool(saved))


def invalidate_saved_cache(
    token: str | None = None, track_id: str | None = None
) -> None:
    """Drop cached liked-track status after a save/remove mutation."""
    if token and track_id:
        _SAVED_CACHE.pop(f"{token_fingerprint(token)}:{track_id}", None)
    else:
        _SAVED_CACHE.clear()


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


def _is_mock_client(client: httpx.AsyncClient | httpx.Client) -> bool:
    transport = getattr(client, "_transport", None)
    return isinstance(transport, httpx.MockTransport)


def _singleflight_key(
    method: str,
    url: str,
    headers: dict[str, str] | None,
    params: dict[str, Any] | None,
) -> str | None:
    if method.upper() != "GET":
        return None
    auth = (headers or {}).get("Authorization", "")
    fp = token_fingerprint(auth)
    p_str = _json.dumps(params or {}, sort_keys=True, default=str)
    return f"{fp}:{url}:{p_str}"


async def _execute_async_with_retry(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None,
    params: dict[str, Any] | None,
    json: Any | None,
    max_retries: int,
    max_wait_s: float,
    is_mock: bool,
) -> httpx.Response:
    global _blocked_until, _quota_blocked_until, _last_call_ts

    attempt = 0
    while True:
        now = time.monotonic()
        if _blocked_until > now:
            pending = _blocked_until - now
            if pending <= max_wait_s:
                await asyncio.sleep(pending if not is_mock else min(pending, 0.01))
            else:
                logger.warning(
                    "Spotify rate-limit gate active for %.1fs (> max_wait %.1fs); proceeding carefully on %s %s",
                    pending,
                    max_wait_s,
                    method,
                    url,
                )

        if not is_mock:
            bucket_delay = _BUCKET.reserve_delay(1.0)
            if bucket_delay > 0:
                await asyncio.sleep(bucket_delay)
            if _min_spacing_s > 0:
                gap = time.monotonic() - _last_call_ts
                if gap < _min_spacing_s:
                    await asyncio.sleep(_min_spacing_s - gap)
        _last_call_ts = time.monotonic()
        record_spotify_call(endpoint_key(url))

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
            retry_after = parse_retry_after(response, attempt + 1)
            if not is_mock:
                _quota_blocked_until = max(
                    _quota_blocked_until,
                    time.monotonic() + min(max(retry_after, 60.0), 86400.0),
                )
            logger.error(
                "Spotify Developer Mode QUOTA_EXCEEDED on %s %s (Retry-After=%.1fs)",
                method,
                url,
                retry_after,
            )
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
    """Execute an async Spotify Web API request with token-bucket pacing, singleflight, and 429 retry."""
    is_mock = _is_mock_client(client)
    sf_key = None if is_mock else _singleflight_key(method, url, headers, params)

    if sf_key and sf_key in _INFLIGHT_GETS:
        try:
            return await _INFLIGHT_GETS[sf_key]
        except Exception:  # noqa: BLE001
            pass

    fut: asyncio.Future[httpx.Response] | None = None
    if sf_key:
        fut = asyncio.get_running_loop().create_future()
        _INFLIGHT_GETS[sf_key] = fut

    try:
        resp = await _execute_async_with_retry(
            client,
            method,
            url,
            headers=headers,
            params=params,
            json=json,
            max_retries=max_retries,
            max_wait_s=max_wait_s,
            is_mock=is_mock,
        )
        if fut is not None and not fut.done():
            fut.set_result(resp)
        return resp
    except Exception as exc:
        if fut is not None and not fut.done():
            fut.set_exception(exc)
        raise
    finally:
        if sf_key:
            _INFLIGHT_GETS.pop(sf_key, None)


def spotify_request_sync(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    json: Any | None = None,
    max_retries: int = 4,
    max_wait_s: float = 30.0,
) -> httpx.Response:
    """Execute a sync Spotify Web API request with token-bucket pacing and 429 Retry-After handling."""
    global _blocked_until, _quota_blocked_until, _last_call_ts

    is_mock = _is_mock_client(client)
    attempt = 0
    while True:
        now = time.monotonic()
        if _blocked_until > now:
            pending = _blocked_until - now
            if pending <= max_wait_s:
                time.sleep(pending if not is_mock else min(pending, 0.01))

        if not is_mock:
            bucket_delay = _BUCKET.reserve_delay(1.0)
            if bucket_delay > 0:
                time.sleep(bucket_delay)
            if _min_spacing_s > 0:
                gap = time.monotonic() - _last_call_ts
                if gap < _min_spacing_s:
                    time.sleep(_min_spacing_s - gap)
        _last_call_ts = time.monotonic()
        record_spotify_call(endpoint_key(url))

        response = client.request(
            method,
            url,
            headers=headers,
            params=params,
            json=json,
        )

        if response.status_code != 429:
            return response

        if is_quota_exceeded(response):
            retry_after = parse_retry_after(response, attempt + 1)
            if not is_mock:
                _quota_blocked_until = max(
                    _quota_blocked_until,
                    time.monotonic() + min(max(retry_after, 60.0), 300.0),
                )
            logger.error("Spotify Developer Mode QUOTA_EXCEEDED on %s %s", method, url)
            return response

        retry_after = parse_retry_after(response, attempt + 1)
        buffer_s = 0.0 if is_mock else (0.5 + random.uniform(0.05, 0.35))
        wait_s = retry_after + buffer_s
        _blocked_until = max(
            _blocked_until, time.monotonic() + (0.0 if is_mock else wait_s)
        )

        if attempt >= max_retries or retry_after > max_wait_s:
            return response

        attempt += 1
        logger.warning(
            "Spotify 429 (sync) on %s %s — waiting %.2fs (attempt %d/%d)",
            method,
            url,
            wait_s,
            attempt,
            max_retries,
        )
        response.close()
        time.sleep(0.005 if is_mock else wait_s)
