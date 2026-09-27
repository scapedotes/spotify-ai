#!/usr/bin/env python3
"""Measure the audio-feature gap for played tracks (roadmap C-15 / KI-018).

Read-only. Prints, from the live database:

* how many **distinct played** tracks have no ``track_features`` row, and what
  fraction of the played catalogue and of all plays that is;
* a structural breakdown of those tracks by Spotify URI shape — how many are
  canonical, local-file or missing, i.e. which are fetchable **in principle**;
* with ``--probe``, a live reachability check against the Spotify Web API, which
  classifies the fetchable set as ``ok``, ``unavailable`` (the API knows of no
  features for the id) or ``endpoint_restricted`` (the app is refused the
  endpoint as a whole).

The structural breakdown is a *guess at* reachability; the ``--probe`` result is
the measured one. Nothing here writes to the database.

Usage:
    uv run python scripts/measure_audio_feature_gap.py
    uv run python scripts/measure_audio_feature_gap.py --probe
    uv run python scripts/measure_audio_feature_gap.py --limit 100 --batch-size 100
"""

import argparse
import asyncio
import os
import sys
from pathlib import Path
from typing import Any

# Ensure the project is on sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

os.environ.setdefault("CLOUD_PROVIDER", "google")

from sqlalchemy import text  # noqa: E402

from spotify_ai.db.session import sync_engine  # noqa: E402
from spotify_ai.enrichment.audio_feature_backfill import (  # noqa: E402
    REASON_ENDPOINT_RESTRICTED,
    REASON_FETCH_ERROR,
    REASON_UNAVAILABLE,
    AudioFeatureEndpointRestricted,
    SpotifyAudioFeatureFetcher,
    _chunks,
    _clean_track_id,
    measure_gap_sync,
)

#: The played tracks that have no features, split by the shape of their URI —
#: the structural ceiling on what any fetcher could ever close.
_URI_SHAPE_SQL = text("""
    WITH played AS (
        SELECT track_id
        FROM listening_history
        WHERE track_id IS NOT NULL
        GROUP BY track_id
    )
    SELECT
        t.spotify_uri
    FROM played p
    JOIN tracks t ON t.id = p.track_id
    LEFT JOIN track_features tf ON tf.track_id = t.id
    WHERE tf.track_id IS NULL
""")


def _structural_breakdown() -> dict[str, int]:
    """Count the gap by URI shape: canonical, local-file, or missing/other."""
    canonical = local = missing = 0
    with sync_engine.connect() as conn:
        for (uri,) in conn.execute(_URI_SHAPE_SQL).fetchall():
            if uri is None or not str(uri).strip():
                missing += 1
            elif str(uri).startswith("spotify:track:"):
                canonical += 1
            elif str(uri).startswith("spotify:local:"):
                local += 1
            else:
                missing += 1
    return {
        "canonical_spotify_uri": canonical,
        "local_file": local,
        "missing_or_other": missing,
    }


def _missing_track_rows(limit: int) -> list[dict[str, Any]]:
    """The played tracks with no features, most-played first, capped at *limit*."""
    if limit <= 0:
        return []
    sql = text("""
        WITH plays AS (
            SELECT track_id, COUNT(*) AS play_count
            FROM listening_history
            WHERE track_id IS NOT NULL
            GROUP BY track_id
        )
        SELECT t.id, t.name AS track_name, t.spotify_uri,
               COALESCE(a.name, '(unknown)') AS artist_name, p.play_count
        FROM plays p
        JOIN tracks t ON t.id = p.track_id
        LEFT JOIN artists a ON a.id = t.artist_id
        LEFT JOIN track_features tf ON tf.track_id = t.id
        WHERE tf.track_id IS NULL
        ORDER BY p.play_count DESC, t.id
        LIMIT :limit
    """).bindparams(limit=limit)
    with sync_engine.connect() as conn:
        return [dict(row._mapping) for row in conn.execute(sql).fetchall()]


async def _probe_reachability(limit: int, batch_size: int) -> dict[str, int]:
    """Live-fetch the work list and classify what the Spotify API returns."""
    rows = _missing_track_rows(limit)
    counts = {
        "ok": 0,
        REASON_UNAVAILABLE: 0,
        REASON_ENDPOINT_RESTRICTED: 0,
        REASON_FETCH_ERROR: 0,
    }
    if not rows:
        return counts
    fetcher = SpotifyAudioFeatureFetcher()
    try:
        for chunk in _chunks(rows, min(batch_size, 100)):
            fetchable = [
                (cid, row)
                for row in chunk
                if (cid := _clean_track_id(row["spotify_uri"]))
            ]
            counts[REASON_FETCH_ERROR] += len(chunk) - len(fetchable)
            if not fetchable:
                continue
            ids = [cid for cid, _ in fetchable]
            try:
                got = await fetcher.fetch(ids)
            except AudioFeatureEndpointRestricted as exc:
                print(f"  endpoint refused a batch of {len(ids)}: {exc}")
                counts[REASON_ENDPOINT_RESTRICTED] += len(ids)
                continue
            except Exception as exc:  # noqa: BLE001 — a probe reports, never raises
                print(f"  probe batch failed: {type(exc).__name__}: {exc}")
                counts[REASON_FETCH_ERROR] += len(ids)
                continue
            for cid in ids:
                if got.get(cid):
                    counts["ok"] += 1
                else:
                    counts[REASON_UNAVAILABLE] += 1
    finally:
        await fetcher.aclose()
    return counts


def _print_gap(gap: dict[str, Any]) -> None:
    print("Audio-feature gap (played catalogue)")
    print(f"  distinct played tracks:      {gap['played_total']:,}")
    print(f"  played tracks WITH features: {gap['played_with_features']:,}")
    print(
        f"  played tracks MISSING:       {gap['played_missing']:,}"
        f"  ({gap['missing_pct_of_tracks']}% of distinct played tracks)"
    )
    print(
        f"  plays affected:              {gap['plays_missing']:,}"
        f"  ({gap['missing_pct_of_plays']}% of {gap['total_plays']:,} plays)"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Measure the C-15 audio-feature gap")
    parser.add_argument(
        "--probe",
        action="store_true",
        help="live-fetch the work list to classify reachability",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="cap the probe work list (0 = probe all missing)",
    )
    parser.add_argument("--batch-size", type=int, default=100)
    args = parser.parse_args()

    gap = measure_gap_sync().as_dict()
    _print_gap(gap)

    print("\nStructural breakdown of the missing set (fetchability in principle):")
    breakdown = _structural_breakdown()
    for key, value in breakdown.items():
        print(f"  {key}: {value:,}")

    if args.probe:
        limit = args.limit if args.limit > 0 else gap["played_missing"]
        print(f"\nLive reachability probe (up to {limit:,} tracks):")
        counts = asyncio.run(_probe_reachability(limit, args.batch_size))
        for key, value in counts.items():
            print(f"  {key}: {value:,}")
    else:
        print("\n(pass --probe to measure live reachability against the Spotify API)")


if __name__ == "__main__":
    main()
