"""Dynamic tolerance ceilings for music recommendations.

Computes a tolerance parameter based on user listening behavior.
The tolerance value influences how conservatively or exploratorily
the recommendation engine behaves.

- tolerance < 1.0: user tends to skip -> be more conservative
- tolerance ~ 1.0: neutral baseline
- tolerance > 1.0: user is open -> be more exploratory

Results are cached with a 5-minute TTL to avoid repeated DB queries.
"""

import logging
import time
from typing import Any

from sqlalchemy import text

from spotify_ai.db.session import async_session_factory

logger = logging.getLogger(__name__)

#: 300 s (5 min).  The comment here used to say "5 seconds", which is 60× off
#: the value and would have made the I-10 cache registry's TTL a lie; a write
#: invalidates this cache directly (:func:`spotify_ai.caching.invalidate_on_write`),
#: so the TTL is only the backstop for a read that never follows a write.
_CACHE_TTL = 300
_cache: dict[
    str, tuple[float, dict[str, Any], float]
] = {}  # key -> (tolerance, debug, timestamp)


def _invalidate_cache() -> None:
    _cache.clear()


async def compute_tolerance(
    session_id: str = "default",
) -> tuple[float, dict[str, Any]]:
    """Compute recommendation tolerance from user listening patterns.

    Factors in:
      1. Skip rate (fwdbtn / total plays) — higher skips -> lower tolerance
      2. Listening variety (distinct tracks / total plays) — higher variety -> higher tolerance

    Args:
        session_id: Session ID (currently unused; queries aggregate data).

    Returns:
        Tuple of ``(tolerance_value, debug_info)``.
    """
    now = time.monotonic()

    # Check cache
    cached = _cache.get(session_id)
    if cached is not None and (now - cached[2]) < _CACHE_TTL:
        return cached[0], cached[1]

    # Query skip rate and variety
    async with async_session_factory() as session:
        result = await session.execute(
            text("""
            SELECT
                COUNT(*) FILTER (WHERE reason_end = 'fwdbtn') AS skip_count,
                COUNT(*) AS total_count,
                COUNT(DISTINCT track_id) AS distinct_tracks
            FROM listening_history
        """)
        )
        row = result.fetchone()
        if row is None:
            skip_count = 0
            total_count = 0
            distinct_tracks = 0
        else:
            skip_count = row._mapping.get("skip_count", 0) or 0
            total_count = row._mapping.get("total_count", 0) or 0
            distinct_tracks = row._mapping.get("distinct_tracks", 0) or 0

    skip_rate = skip_count / max(total_count, 1)
    variety_rate = distinct_tracks / max(total_count, 1)

    # Base: high skip rate -> lower tolerance
    tolerance = 1.0 - (skip_rate * 0.5)

    # Variety boost: more diverse listening -> higher tolerance
    variety_boost = min(variety_rate * 0.3, 0.3)
    tolerance = max(0.5, min(1.5, tolerance + variety_boost))

    debug = {
        "skip_rate": round(skip_rate, 3),
        "skip_count": skip_count,
        "total_count": total_count,
        "distinct_tracks": distinct_tracks,
        "variety_rate": round(variety_rate, 3),
        "variety_boost": round(variety_boost, 3),
        "tolerance": round(tolerance, 3),
    }

    _cache[session_id] = (tolerance, debug, now)
    return tolerance, debug
