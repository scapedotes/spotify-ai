"""The cache registry — every cache, its TTL and its invalidation path (I-10).

I-10 restores v2's ``E-2`` (*name every cache, its TTL and its invalidation
path; invalidate on write*) and ``U-7`` (*the dashboard's refresh must be
honest*).  This module is the machine half of that: one registry, one
invalidation entry point, and one counter that says whether the numbers a page
is showing still describe the database.

Three rules, each with the reason it exists:

* **A cache that never expires still names what clears it.**  ``ai.embedding``
  is keyed by the SHA-256 of its input text and ``ai.router.handlers`` holds
  stateless producer objects; neither can go stale, and that is written down
  here rather than re-derived by the next reader.
* **Invalidate on write, never on read.**  :func:`invalidate_on_write` is called
  by the writers that changed rows a cached reader would have returned — *and
  only when the write actually changed a row*.  An idle poll must not clear a
  warm cache: that is A-13's cold-start generator, and the guard is the point.
* **A reader can say how old its number is.**  :func:`data_generation` counts
  invalidations in this process, and the dashboard stamps the generation next to
  the totals it swapped in, so "just refreshed" is a fact rather than a promise.

``docs/caching-strategy.md`` is the human document.  Its process-cache table is
asserted against :data:`CACHES` by ``tests/test_caching_strategy.py``, so the
document cannot drift from the code.
"""

import logging
import threading
from dataclasses import dataclass
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CacheSpec:
    """One cache: what it holds, how long it lives, and what throws it away."""

    name: str
    holder: str
    ttl_seconds: Optional[int]
    ttl: str
    invalidation: str
    #: True when a database write can change what this cache would return, and
    #: therefore when ``invalidate_on_write`` must clear it.
    cleared_by_write: bool

    def as_dict(self) -> dict[str, Any]:
        """A JSON-safe view, for ``GET /api/system/status`` and the doc test."""
        return {
            "name": self.name,
            "holder": self.holder,
            "ttl_seconds": self.ttl_seconds,
            "ttl": self.ttl,
            "invalidation": self.invalidation,
            "cleared_by_write": self.cleared_by_write,
        }


#: Every cache that lives in this process.  The order is the reading order of
#: ``docs/caching-strategy.md``'s process-cache table.
CACHES: tuple[CacheSpec, ...] = (
    CacheSpec(
        name="analytics.query",
        holder="spotify_ai.analytics.cache.global_query_cache",
        ttl_seconds=300,
        ttl="300 s (5 min)",
        invalidation=(
            "global_query_cache.clear() — invalidate_on_write() from every writer, "
            "POST /api/system/cache/flush, POST /dashboard/refresh"
        ),
        cleared_by_write=True,
    ),
    CacheSpec(
        name="ai.tolerance",
        holder="spotify_ai.ai.tolerance._cache",
        ttl_seconds=300,
        ttl="300 s (5 min)",
        invalidation="_invalidate_cache() — invalidate_on_write() from every writer",
        cleared_by_write=True,
    ),
    CacheSpec(
        name="config.data_anchor",
        holder="spotify_ai.config.settings._derived_anchor_cached",
        ttl_seconds=None,
        ttl="process lifetime (no expiry; one indexed MAX(ts) probe per DSN)",
        invalidation=(
            "_derived_anchor_cached.cache_clear() — invalidate_on_write() from every writer"
        ),
        cleared_by_write=True,
    ),
    CacheSpec(
        name="ai.embedding",
        holder="spotify_ai.ai.embedding.EmbeddingService._cache",
        ttl_seconds=None,
        ttl="instance lifetime (no expiry; keyed by the SHA-256 of the input text)",
        invalidation=(
            "EmbeddingService.clear_cache(); otherwise it dies with the instance"
        ),
        cleared_by_write=False,
    ),
    CacheSpec(
        name="ai.router.handlers",
        holder="spotify_ai.ai.router.Router._handlers",
        ttl_seconds=None,
        ttl="instance lifetime (no expiry)",
        invalidation=(
            "dies with its Router instance; handlers hold only a stateless LLM client, "
            "so there is nothing to clear"
        ),
        cleared_by_write=False,
    ),
    CacheSpec(
        name="web.covers.tokens",
        holder="spotify_ai.web.covers._tokens",
        ttl_seconds=None,
        ttl="process lifetime (no expiry; lru_cache maxsize=1)",
        invalidation=(
            "_tokens.cache_clear() via invalidate_all(); changes only when the deployed "
            "stylesheet changes"
        ),
        cleared_by_write=False,
    ),
)


def all_caches() -> tuple[CacheSpec, ...]:
    """The registry, in document order."""
    return CACHES


def cache_inventory() -> list[dict[str, Any]]:
    """The registry as JSON-safe dicts (``GET /api/system/status``)."""
    return [spec.as_dict() for spec in CACHES]


# ---------------------------------------------------------------------------
# Invalidation
# ---------------------------------------------------------------------------


def _clear_analytics_query() -> int:
    """Drop the analytics query cache; return how many entries went with it."""
    from spotify_ai.analytics.cache import global_query_cache

    return global_query_cache.clear()


def _clear_tolerance() -> int:
    """Drop the recommendation-tolerance cache (it reads ``listening_history``)."""
    from spotify_ai.ai.tolerance import _cache, _invalidate_cache

    depth = len(_cache)
    _invalidate_cache()
    return depth


def _clear_data_anchor() -> int:
    """Drop the memoised ``MAX(ts)`` data anchor; a new play can move it."""
    from spotify_ai.config.settings import _derived_anchor_cached

    depth = _derived_anchor_cached.cache_info().currsize
    _derived_anchor_cached.cache_clear()
    return depth


def _clear_cover_tokens() -> int:
    """Drop the stylesheet-token memo (a deploy, not a write, changes it)."""
    from spotify_ai.web.covers import _tokens

    depth = _tokens.cache_info().currsize
    _tokens.cache_clear()
    return depth


#: Cache name -> the callable that empties it.  A cache with no runtime
#: invalidator here is one whose lifetime is an object's (see the registry).
_INVALIDATORS: dict[str, Callable[[], int]] = {
    "analytics.query": _clear_analytics_query,
    "ai.tolerance": _clear_tolerance,
    "config.data_anchor": _clear_data_anchor,
    "web.covers.tokens": _clear_cover_tokens,
}


_generation_lock = threading.Lock()
_generation = 0


def data_generation() -> int:
    """How many invalidations have happened in this process.

    Readers stamp this next to their numbers: a page whose generation has not
    moved since a write is displaying a pre-write value, and saying so is the
    difference between a refresh and a repaint.
    """
    with _generation_lock:
        return _generation


def _bump_generation() -> int:
    global _generation
    with _generation_lock:
        _generation += 1
        return _generation


def invalidate(name: str) -> int:
    """Empty one named cache and return how many entries it held.

    Raises ``KeyError`` for a cache whose lifetime is owned by an object rather
    than by this process — those cannot be cleared from here, and pretending
    otherwise would make the registry lie.
    """
    invalidator = _INVALIDATORS.get(name)
    if invalidator is None:
        known = ", ".join(sorted(_INVALIDATORS))
        raise KeyError(f"{name!r} has no process-wide invalidator; known: {known}")
    return invalidator()


def invalidate_on_write(reason: str) -> dict[str, Any]:
    """Invalidate what a committed write must invalidate.

    Called by the writers that changed rows a cached reader would have
    returned (ingest syncs, enrichment runs, the manual dashboard refresh).
    Only the caches with ``cleared_by_write`` are dropped: the embedding and
    handler caches cannot be made stale by a *content* change.

    The caller is responsible for calling this **only when rows actually
    changed** — an unconditional call on every poll is the cold-start generator
    A-13 warns about.
    """
    cleared = {
        spec.name: invalidate(spec.name) for spec in CACHES if spec.cleared_by_write
    }
    generation = _bump_generation()
    logger.info(
        "cache invalidation on write (%s): generation=%d cleared=%s",
        reason,
        generation,
        cleared,
    )
    return {"reason": reason, "generation": generation, "cleared": cleared}


def invalidate_all(reason: str = "manual") -> dict[str, Any]:
    """Empty every cache that has a process-wide invalidator.

    The manual flush (``POST /api/system/cache/flush``) goes through here, so
    the button and the registry cannot disagree about what "flush the cache"
    means.
    """
    cleared = {name: invalidator() for name, invalidator in _INVALIDATORS.items()}
    generation = _bump_generation()
    logger.info(
        "cache invalidation (all, %s): generation=%d cleared=%s",
        reason,
        generation,
        cleared,
    )
    return {"reason": reason, "generation": generation, "cleared": cleared}
