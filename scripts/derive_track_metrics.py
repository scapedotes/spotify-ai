#!/usr/bin/env python3
"""Derive per-track metrics from the listening history itself.

Two columns on ``tracks`` stayed empty because nothing external fills them and
they are properties of the user's own behaviour, not of Spotify's catalogue:

* ``historical_skip_ratio`` — fraction of that track's plays the user skipped.
* ``album_completion_rate`` — of the tracks known to belong to the track's album,
  the fraction the user has actually played (1.0 for single-track albums).

Both are computed from ``listening_history``; nothing is estimated or invented.
Idempotent: re-running rewrites the same values.

Usage::

    uv run python scripts/derive_track_metrics.py
"""

import sys
import time
from pathlib import Path

from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from spotify_ai.db.session import sync_engine  # noqa: E402

SKIP_RATIO_SQL = """
UPDATE tracks t SET historical_skip_ratio = s.ratio
FROM (
    SELECT track_id,
           count(*) FILTER (WHERE skipped)::float8 / count(*)::float8 AS ratio
    FROM listening_history GROUP BY track_id
) s
WHERE s.track_id = t.id
"""

ALBUM_COMPLETION_SQL = """
UPDATE tracks t SET album_completion_rate = c.rate
FROM (
    SELECT t2.album_id,
           count(DISTINCT h.track_id)::float8
             / NULLIF(count(DISTINCT t2.id), 0)::float8 AS rate
    FROM tracks t2
    LEFT JOIN listening_history h ON h.track_id = t2.id
    GROUP BY t2.album_id
) c
WHERE c.album_id = t.album_id AND c.album_id IS NOT NULL
"""


def main() -> None:
    started = time.time()
    with sync_engine.begin() as conn:
        skipped = conn.execute(text(SKIP_RATIO_SQL)).rowcount
        completed = conn.execute(text(ALBUM_COMPLETION_SQL)).rowcount
        conn.execute(text("ANALYZE tracks"))

    with sync_engine.connect() as conn:
        total, with_skip, with_completion, played = conn.execute(
            text(
                "SELECT count(*), count(historical_skip_ratio), "
                "count(album_completion_rate), "
                "(SELECT count(DISTINCT track_id) FROM listening_history) FROM tracks"
            )
        ).one()
        extremes = conn.execute(
            text(
                "SELECT min(historical_skip_ratio), avg(historical_skip_ratio), "
                "max(historical_skip_ratio), avg(album_completion_rate) FROM tracks "
                "WHERE historical_skip_ratio IS NOT NULL"
            )
        ).one()
        top = conn.execute(
            text(
                "SELECT t.name, a.name, t.historical_skip_ratio, count(h.id) AS plays "
                "FROM tracks t JOIN listening_history h ON h.track_id = t.id "
                "LEFT JOIN artists a ON a.id = t.artist_id "
                "GROUP BY 1,2,3 HAVING count(h.id) >= 20 "
                "ORDER BY t.historical_skip_ratio DESC LIMIT 5"
            )
        ).fetchall()

    print(f"historical_skip_ratio set on {skipped:,} rows")
    print(f"album_completion_rate set on {completed:,} rows")
    print(
        f"\ntracks {total:,}   with skip ratio {with_skip:,} ({played:,} played)   "
        f"with album completion {with_completion:,}"
    )
    print(
        f"skip ratio  min {extremes[0]:.3f}  avg {extremes[1]:.3f}  max {extremes[2]:.3f}"
    )
    print(f"avg album completion: {extremes[3]:.3f}")
    print("\nmost-skipped tracks (>=20 plays):")
    for name, artist, ratio, plays in top:
        print(f"  {ratio * 100:5.1f}% skipped  {plays:>4} plays  {name} — {artist}")
    print(f"\nelapsed {time.time() - started:.1f}s")


if __name__ == "__main__":
    main()
