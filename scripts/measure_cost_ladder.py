#!/usr/bin/env python3
"""Time the cost ladder's query set against one Postgres target (roadmap **H-6**).

The decision record ``docs/cost-ladder.md`` has to carry a *measured* p95 for every
rung it names, and a number nobody can re-run is a claim, not a measurement.  This
script is the measurement H-6 ran: one fixed query set, one target per invocation,
p50/p95/max per statement as a markdown table.

**Relationship to H-2.**  Roadmap item **H-2** owns the durable benchmark
(``scripts/bench_db.py``, driven by **H-1**'s ten-query budget and exiting non-zero
on a breach).  H-2 does not exist yet, so H-6 needs its own probe to have any
numbers at all; this is that probe, deliberately small.  When H-2 lands it should
absorb this query set and this script can be deleted.  Nothing here compares a
result against a target, because H-1's budget — the target — is not written down
yet either; H-6's document states the measured values and what would breach them.

The query set is the app's own SQL, imported from ``spotify_ai.db.queries`` (and,
for the vector search, copied verbatim from the statement ``insight_service``
executes).  Nothing in it is invented SQL: a benchmark that measures SQL nobody runs
measures nothing.

Usage
-----

    # rung 1 — the live instance, through the proxy the app already uses
    PYTHONPATH=$PWD/src uv run --no-sync python scripts/measure_cost_ladder.py \\
        --target app --label "cloud-sql db-g1-small" --runs 15 --json /tmp/cloud.json

    # rung 3 — A-4's containerised Postgres 17 + pgvector
    PYTHONPATH=$PWD/src uv run --no-sync python scripts/measure_cost_ladder.py \\
        --dsn postgresql://devuser:devpassword@127.0.0.1:5433/spotify \\
        --label "container pg17" --runs 15

    # the same container at our data size, for a like-for-like p95
    PYTHONPATH=$PWD/src uv run --no-sync python scripts/measure_cost_ladder.py \\
        --dsn postgresql://devuser:devpassword@127.0.0.1:5433/spotify \\
        --label "container pg17 @ scale" --runs 15 \\
        --scale-plays 300000 --scale-tracks 78000 --scale-artists 40000

``--scale-*`` generates synthetic rows (``data_source='synthetic-scale'``) so a
fixture-sized database can be measured at the live dataset's size.  It refuses any
DSN whose host is not loopback: generated rows belong in a throwaway local
container, never in the shared instance.  ``--clear-scale`` removes exactly the
rows it added, matched on ``data_source``.
"""

import argparse
import json
import math
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from spotify_ai.db.queries import (  # noqa: E402
    get_daily_trend,
    get_hourly_patterns,
    get_listening_stats_daily,
    get_mood_map,
    get_platform_breakdown,
    get_tempo_breakdown,
    get_top_artists,
    get_top_tracks,
    get_unique_counts_range,
    search_catalog,
)
from spotify_ai.db.session import sync_engine  # noqa: E402

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
SYNTHETIC_MARKER = "synthetic-scale"

#: The statement ``insight_service.search_by_vibe`` runs, with a fixed unit-ish
#: query vector so the run needs no embedding rail.  HNSW is approximate: the
#: vector's values choose *which* rows come back, not whether the index is walked.
VIBE_SEARCH_SQL = """
    SELECT t.name AS track, t.spotify_uri, ar.name AS artist,
           1 - (svv.semantic_vibe_vector <=> CAST(:vec AS vector(128))) AS similarity
    FROM semantic_vibe_vectors svv
    JOIN tracks t ON t.id = svv.track_id
    LEFT JOIN artists ar ON ar.id = t.artist_id
    WHERE 1 - (svv.semantic_vibe_vector <=> CAST(:vec AS vector(128))) >= :min_similarity
    ORDER BY svv.semantic_vibe_vector <=> CAST(:vec AS vector(128))
    LIMIT :limit
"""


def _vibe_vector() -> str:
    """``[0.088, 0.088, …]`` — 128 components, the search route's own format."""
    return "[" + ",".join(["0.088388"] * 128) + "]"


def query_set() -> dict[str, tuple[Any, dict[str, Any] | None]]:
    """The measured statements: name -> ``(statement, params)``.

    Each name is the surface that runs it.  ``data_anchor`` is bound as ``None``,
    which is how the app binds it when ``DATA_ANCHOR_DATE`` is unset: the trailing
    window then anchors on the newest play (KI-006) instead of the wall clock.
    """
    return {
        "home: top artists (30d)": (get_top_artists(30, 20), {"data_anchor": None}),
        "home: top tracks (30d)": (get_top_tracks(30, 20), {"data_anchor": None}),
        "insights: listening stats (all dates)": (
            get_listening_stats_daily(),
            {"from_date": "2000-01-01", "to_date": "2100-01-01"},
        ),
        "insights: mood map (30d)": (get_mood_map(30), {"data_anchor": None}),
        "insights: tempo breakdown (30d)": (
            get_tempo_breakdown(30),
            {"period_days": 30, "data_anchor": None},
        ),
        "insights: hourly patterns": (get_hourly_patterns(), None),
        "insights: daily trend (30d)": (get_daily_trend(30), {"data_anchor": None}),
        "insights: platform breakdown": (get_platform_breakdown(), None),
        "explore: unique counts (all dates)": (
            get_unique_counts_range(),
            {"from_date": "2000-01-01", "to_date": "2100-01-01"},
        ),
        "explore: search_catalog('weeknd')": (search_catalog("weeknd", 20), None),
        "explore: vibe search (HNSW, 128d)": (
            text(VIBE_SEARCH_SQL),
            {"vec": _vibe_vector(), "limit": 12, "min_similarity": 0.0},
        ),
    }


def percentile(values: Sequence[float], quantile: float) -> float:
    """Nearest-rank percentile over *values* (sorted copy; no interpolation).

    Nearest-rank is deliberate: with the sample sizes this script collects
    (tens per statement) an interpolated percentile would invent a value between
    two real observations.
    """
    if not values:
        raise ValueError("percentile of an empty sample")
    ordered = sorted(values)
    rank = max(1, math.ceil(quantile * len(ordered)))
    return ordered[rank - 1]


def measure(
    engine: Engine,
    statements: dict[str, tuple[Any, dict[str, Any] | None]],
    runs: int,
    warmups: int,
) -> list[dict[str, Any]]:
    """Run every statement *warmups* + *runs* times; return per-statement stats."""
    results: list[dict[str, Any]] = []
    with engine.connect() as conn:
        for name, (statement, params) in statements.items():
            rows = 0
            timings: list[float] = []
            for index in range(warmups + runs):
                started = time.perf_counter()
                result = conn.execute(statement, params or {})
                rows = len(result.fetchall())
                elapsed = (time.perf_counter() - started) * 1000.0
                if index >= warmups:
                    timings.append(elapsed)
            results.append(
                {
                    "query": name,
                    "runs": len(timings),
                    "rows": rows,
                    "p50_ms": round(percentile(timings, 0.50), 2),
                    "p95_ms": round(percentile(timings, 0.95), 2),
                    "max_ms": round(max(timings), 2),
                }
            )
    return results


def render(label: str, results: Sequence[dict[str, Any]]) -> str:
    lines = [
        f"### {label}",
        "",
        "| Surface | n | rows | p50 (ms) | p95 (ms) | max (ms) |",
        "|---|---|---|---|---|---|",
    ]
    for row in results:
        lines.append(
            f"| {row['query']} | {row['runs']} | {row['rows']} | "
            f"{row['p50_ms']} | {row['p95_ms']} | {row['max_ms']} |"
        )
    worst = max(results, key=lambda row: row["p95_ms"])
    lines.append("")
    lines.append(f"Worst p95: **{worst['p95_ms']} ms** ({worst['query']}).")
    return "\n".join(lines)


# ── the synthetic scale loader (loopback only) ───────────────────────────────

_SCALE_SQL: tuple[tuple[str, str], ...] = (
    (
        "artists",
        """
        INSERT INTO artists (spotify_uri, name, genres)
        SELECT 'local:artist:' || :marker || ':' || g, 'scale artist ' || g, '[]'::jsonb
        FROM generate_series(1, :count) AS g
        ON CONFLICT (spotify_uri) DO NOTHING
        """,
    ),
    (
        "tracks",
        """
        INSERT INTO tracks (spotify_uri, name, artist_id, duration_ms)
        SELECT 'local:track:' || :marker || ':' || g, 'scale track ' || g,
               (SELECT id FROM artists
                 WHERE spotify_uri = 'local:artist:' || :marker || ':' || (1 + (g % :artists))),
               180000
        FROM generate_series(1, :count) AS g
        ON CONFLICT (spotify_uri) DO NOTHING
        """,
    ),
    (
        "listening_history",
        """
        INSERT INTO listening_history
            (ts, platform, ms_played, conn_country, track_id, reason_end, skipped, data_source)
        SELECT now() - make_interval(mins => (g * 37) % (:span_days * 1440)),
               'scale platform', 180000, 'SE',
               (SELECT id FROM tracks
                 WHERE spotify_uri = 'local:track:' || :marker || ':' || (1 + (g % :tracks))),
               'trackdone', false, :marker
        FROM generate_series(1, :count) AS g
        """,
    ),
    (
        "track_features",
        """
        INSERT INTO track_features
            (track_id, danceability, energy, loudness, speechiness, acousticness,
             instrumentalness, liveness, valence, tempo, feature_vector)
        SELECT t.id, 0.5, 0.5, -8.0, 0.05, 0.2, 0.01, 0.2, 0.5, 120.0,
               (SELECT ('[' || string_agg((0.05 * (1 + ((t.id + s) % 13)))::text, ',')
                        || ']')::vector(12)
                  FROM generate_series(1, 12) AS s)
        FROM tracks t
        WHERE t.spotify_uri LIKE 'local:track:' || :marker || ':%'
        ON CONFLICT (track_id) DO NOTHING
        """,
    ),
    (
        "semantic_vibe_vectors",
        """
        INSERT INTO semantic_vibe_vectors (track_id, semantic_vibe_vector)
        SELECT t.id,
               (SELECT ('[' || string_agg((0.05 * (1 + ((t.id * 31 + s) % 19)))::text, ',')
                        || ']')::vector(128)
                  FROM generate_series(1, 128) AS s)
        FROM tracks t
        WHERE t.spotify_uri LIKE 'local:track:' || :marker || ':%'
        ON CONFLICT (track_id) DO NOTHING
        """,
    ),
)

REFRESH_SQL = (
    "REFRESH MATERIALIZED VIEW daily_listening",
    "REFRESH MATERIALIZED VIEW artist_affinity",
    "REFRESH MATERIALIZED VIEW hourly_patterns",
    "REFRESH MATERIALIZED VIEW platform_usage",
)


def _loopback(engine: Engine) -> bool:
    return (make_url(str(engine.url)).host or "") in LOOPBACK_HOSTS


def load_scale(engine: Engine, counts: dict[str, int]) -> None:
    """Generate rows up to *counts* on a loopback target, then refresh the views."""
    if not _loopback(engine):
        raise SystemExit(
            "refusing to generate rows on a non-loopback target "
            f"({make_url(str(engine.url)).host}); --scale-* is for a throwaway local "
            "container only"
        )
    params = {
        "marker": SYNTHETIC_MARKER,
        "artists": max(1, counts.get("artists", 1)),
        "tracks": max(1, counts.get("tracks", 1)),
        # the synthetic plays are spread over the year the live data covers, so the
        # trailing-window queries see a populated period instead of one hot day
        "span_days": 365,
    }
    with engine.begin() as conn:
        for table, sql in _SCALE_SQL:
            count = counts.get(table, 0)
            if count <= 0:
                continue
            started = time.perf_counter()
            conn.execute(text(sql), {**params, "count": count})
            print(
                f"  loaded {table} (target {counts[table]:,}) in "
                f"{time.perf_counter() - started:.1f} s"
            )
        for statement in REFRESH_SQL:
            conn.execute(text(statement))
    print("  materialized views refreshed")


def clear_scale(engine: Engine) -> None:
    """Delete exactly the rows :func:`load_scale` added (matched on data_source)."""
    if not _loopback(engine):
        raise SystemExit("refusing to delete rows on a non-loopback target")
    with engine.begin() as conn:
        conn.execute(
            text("DELETE FROM listening_history WHERE data_source = :marker"),
            {"marker": SYNTHETIC_MARKER},
        )
        conn.execute(
            text(
                "DELETE FROM tracks WHERE spotify_uri LIKE 'local:track:' || :marker || ':%'"
            ),
            {"marker": SYNTHETIC_MARKER},
        )
        conn.execute(
            text(
                "DELETE FROM artists WHERE spotify_uri LIKE 'local:artist:' || :marker || ':%'"
            ),
            {"marker": SYNTHETIC_MARKER},
        )
        for statement in REFRESH_SQL:
            conn.execute(text(statement))
    print("  synthetic rows removed; materialized views refreshed")


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Time the cost ladder's query set against one Postgres target (H-6)."
    )
    parser.add_argument(
        "--target",
        choices=("app", "dsn"),
        default="app",
        help="app = the DSN the application itself builds (Settings); dsn = --dsn",
    )
    parser.add_argument("--dsn", default=None, help="target DSN when --target=dsn")
    parser.add_argument(
        "--label", default=None, help="table heading (default: the host)"
    )
    parser.add_argument("--runs", type=int, default=15)
    parser.add_argument("--warmups", type=int, default=2)
    parser.add_argument("--json", dest="json_path", default=None)
    parser.add_argument(
        "--scale", action="store_true", help="load synthetic rows first"
    )
    parser.add_argument("--scale-plays", type=int, default=300_000)
    parser.add_argument("--scale-tracks", type=int, default=78_000)
    parser.add_argument("--scale-artists", type=int, default=40_000)
    parser.add_argument("--scale-features", type=int, default=0)
    parser.add_argument("--scale-vibe", type=int, default=0)
    parser.add_argument("--clear-scale", action="store_true")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.target == "dsn":
        if not args.dsn:
            raise SystemExit("--target=dsn needs --dsn")
        engine = create_engine(args.dsn, pool_pre_ping=True)
    else:
        engine = sync_engine

    url = make_url(str(engine.url))
    label = args.label or f"{url.host}:{url.port}/{url.database}"

    if args.clear_scale:
        clear_scale(engine)
        return 0

    counts = {
        "artists": args.scale_artists,
        "tracks": args.scale_tracks,
        "listening_history": args.scale_plays,
        "track_features": args.scale_features,
        "semantic_vibe_vectors": args.scale_vibe,
    }
    if args.scale:
        print(f"loading synthetic scale into {label}:")
        load_scale(engine, counts)

    with engine.connect() as conn:
        for fact in (
            "SELECT count(*) FROM listening_history",
            "SELECT count(*) FROM tracks",
            "SELECT pg_size_pretty(pg_database_size(current_database()))",
        ):
            print(f"  {fact}: {conn.execute(text(fact)).scalar()}")

    results = measure(engine, query_set(), runs=args.runs, warmups=args.warmups)
    print()
    print(render(label, results))
    if args.json_path:
        Path(args.json_path).write_text(
            json.dumps({"label": label, "results": results}, indent=2) + "\n"
        )
        print(f"\njson written to {args.json_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
