#!/usr/bin/env python3
"""Fill ``tracks.duration_ms`` from the local Spotify exports.

The history export carries no durations, so the column was empty for every track
even after the catalogue was fully loaded. The Skiley-style exports carry
``trackDuration`` as ``mm:ss`` and the older merges carry ``Track Duration (ms)``
in milliseconds; this reads both, first source wins, and only touches rows whose
duration is still NULL.

Usage::

    uv run python scripts/backfill_track_durations.py --source <file.csv> [--source ...]
    uv run python scripts/backfill_track_durations.py --source <file.csv> --dry-run
"""

import argparse
import csv
import sys
import time
from pathlib import Path
from typing import Any

from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from spotify_ai.db.session import sync_engine  # noqa: E402

# 1 second .. 60 minutes; anything outside is a parse artefact, not a track.
MIN_MS, MAX_MS = 1_000, 3_600_000

URI_ALIASES = ("track uri", "track_uri", "trackuri", "spotify_track_uri", "uri")
DURATION_ALIASES = (
    "track duration (ms)",
    "track duration (ms)_releases",
    "track duration (ms)_skiley_releases",
    "trackduration",
    "duration_ms",
    "duration",
)


def _norm(value: Any) -> str:
    return str(value or "").strip()


def _header_map(fieldnames: list[str]) -> dict[str, str]:
    return {(c or "").lower().strip(): c for c in fieldnames}


def _resolve(header: dict[str, str], aliases: tuple[str, ...]) -> str | None:
    for alias in aliases:
        if alias in header:
            return header[alias]
    return None


def parse_duration(value: Any) -> int | None:
    """Return milliseconds from ``mm:ss``, ``h:mm:ss`` or a millisecond number."""
    raw = _norm(value)
    if not raw:
        return None
    try:
        if ":" in raw:
            parts = [p.strip() for p in raw.split(":")]
            if len(parts) == 2:
                minutes, seconds = int(parts[0]), float(parts[1])
                ms = int(round((minutes * 60 + seconds) * 1000))
            elif len(parts) == 3:
                hours, minutes, seconds = int(parts[0]), int(parts[1]), float(parts[2])
                ms = int(round((hours * 3600 + minutes * 60 + seconds) * 1000))
            else:
                return None
        else:
            ms = int(round(float(raw)))
    except TypeError, ValueError:
        return None
    return ms if MIN_MS <= ms <= MAX_MS else None


def read_source(path: Path, wanted: set[str]) -> dict[str, int]:
    """Return uri → duration_ms for rows whose URI is a known track."""
    found: dict[str, int] = {}
    with path.open(encoding="utf-8", errors="replace", newline="") as handle:
        reader = csv.DictReader(handle)
        header = _header_map(list(reader.fieldnames or []))
        uri_col = _resolve(header, URI_ALIASES)
        dur_col = _resolve(header, DURATION_ALIASES)
        if not uri_col or not dur_col:
            print(
                f"  {path.name}: no usable URI/duration column "
                f"(uri={uri_col!r}, duration={dur_col!r})"
            )
            return found
        for record in reader:
            uri = _norm(record.get(uri_col))
            if uri not in wanted or uri in found:
                continue
            ms = parse_duration(record.get(dur_col))
            if ms is not None:
                found[uri] = ms
    return found


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", action="append", required=True)
    parser.add_argument("--batch-size", type=int, default=5000)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    started = time.time()
    with sync_engine.connect() as conn:
        missing = {
            str(uri)
            for (uri,) in conn.execute(
                text(
                    "SELECT spotify_uri FROM tracks "
                    "WHERE duration_ms IS NULL AND spotify_uri LIKE 'spotify:track:%'"
                )
            ).fetchall()
        }
        total = conn.execute(text("SELECT count(*) FROM tracks")).scalar_one()
    print(f"tracks without a duration: {len(missing):,} of {total:,}")
    wanted: set[str] = set(missing)

    collected: dict[str, int] = {}
    for raw_path in args.source:
        path = Path(raw_path).expanduser()
        if not path.exists():
            print(f"\n{path.name}: MISSING")
            continue
        found = read_source(path, wanted)
        for uri, ms in found.items():
            collected.setdefault(uri, ms)
        print(f"\n{path.name}: {len(found):,} durations for tracks still missing one")
        print(f"  running total: {len(collected):,}")

    if not collected:
        print("\nNothing to fill.")
        return
    if args.dry_run:
        print(f"\ndry run: would fill {len(collected):,} of {len(missing):,}")
        return

    rows = list(collected.items())
    filled = 0
    for i in range(0, len(rows), args.batch_size):
        chunk = rows[i : i + args.batch_size]
        with sync_engine.begin() as conn:
            filled += conn.execute(
                text(
                    "UPDATE tracks AS t SET duration_ms = d.ms "
                    "FROM (SELECT unnest(CAST(:uris AS text[])) AS uri, "
                    "             unnest(CAST(:ms AS bigint[])) AS ms) AS d "
                    "WHERE t.spotify_uri = d.uri AND t.duration_ms IS NULL"
                ),
                {"uris": [u for u, _ in chunk], "ms": [m for _, m in chunk]},
            ).rowcount
        print(f"  batch {i // args.batch_size + 1}: filled {filled:,}/{len(rows):,}")

    with sync_engine.connect() as conn:
        remaining = conn.execute(
            text("SELECT count(*) FROM tracks WHERE duration_ms IS NULL")
        ).scalar_one()
        played_missing = conn.execute(
            text(
                "SELECT count(DISTINCT t.id) FROM tracks t "
                "JOIN listening_history h ON h.track_id = t.id "
                "WHERE t.duration_ms IS NULL"
            )
        ).scalar_one()
        avg = conn.execute(text("SELECT avg(duration_ms) FROM tracks")).scalar_one()

    print(f"\nfilled {filled:,} rows in {time.time() - started:.1f}s")
    print(
        f"tracks still without a duration: {remaining:,} "
        f"({played_missing:,} of them played at least once)"
    )
    print(f"average duration now: {avg:,.0f} ms")


if __name__ == "__main__":
    main()
