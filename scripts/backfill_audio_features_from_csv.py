#!/usr/bin/env python3
"""Backfill ``track_features`` from local audio-feature exports.

The account's audio features live in Skiley/export CSVs keyed by
``spotify:track:`` URI -- they are *not* part of the extended streaming
history, so they have to be joined onto ``tracks`` by URI.  This script takes
one or more such files in priority order (first file wins for a given URI),
matches them against the URIs already in the database, upserts the 12 feature
columns, and finally populates ``feature_vector`` (the pgvector column behind
``idx_feature_vector``) exactly as migration
``001b_backfill_feature_vector.sql`` defines it.

Idempotent: re-running updates the same rows instead of inserting duplicates.

Usage::

    uv run python scripts/backfill_audio_features_from_csv.py \
        --source /path/merged_data_audio_features.csv \
        --source /path/other_features.csv

    # report coverage without writing anything
    uv run python scripts/backfill_audio_features_from_csv.py --source ... --dry-run

Notes
-----
* ``key``, ``mode`` and ``time_signature`` are stored as ``varchar`` in this
  schema, so they are kept as their original strings.
* ``feature_vector`` is NOT NULL-element safe: pgvector rejects a vector with
  a NULL element, so the three varchar columns are coalesced to ``-1`` when
  building it.
"""

import argparse
import csv
import sys
import time
from pathlib import Path
from typing import Any, cast

from sqlalchemy import Table, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from spotify_ai.db.models import TrackFeatures
from spotify_ai.db.session import sync_engine

# --- the 9 NOT NULL float columns -----------------------------------------
FLOAT_COLUMNS = (
    "danceability",
    "energy",
    "loudness",
    "speechiness",
    "acousticness",
    "instrumentalness",
    "liveness",
    "valence",
    "tempo",
)
# --- the 3 nullable varchar columns ---------------------------------------
TEXT_COLUMNS = ("key", "mode", "time_signature")

# Source files use different spellings for the same field. Skiley's playlist
# exports carry the same values under ``trackFeature*`` names.
COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "danceability": ("danceability", "trackfeaturedanceability"),
    "energy": ("energy", "trackfeatureenergy"),
    "loudness": ("loudness", "trackfeatureloudness"),
    "speechiness": ("speechiness", "trackfeaturespeechiness"),
    "acousticness": ("acousticness", "trackfeatureacousticness"),
    "instrumentalness": ("instrumentalness", "trackfeatureinstrumentalness"),
    "liveness": ("liveness", "trackfeatureliveness"),
    "valence": ("valence", "trackfeaturevalence"),
    "tempo": ("tempo", "trackfeaturetempo"),
    "key": ("key", "trackfeaturekey"),
    "mode": ("mode", "trackfeaturemode"),
    "time_signature": (
        "time_signature",
        "time signature",
        "trackfeaturetimesignature",
    ),
}
URI_ALIASES = (
    "track uri",
    "track_uri",
    "trackuri",
    "spotify_track_uri",
    "uri",
)

VECTOR_SQL = (
    "UPDATE track_features SET feature_vector = ARRAY["
    + ", ".join(FLOAT_COLUMNS)
    + ", coalesce(key::float8, -1), coalesce(mode::float8, -1), "
    "coalesce(time_signature::float8, -1)]::vector "
    "WHERE feature_vector IS NULL"
)


def _header_map(fieldnames: list[str]) -> dict[str, str]:
    """Lower-cased, stripped header -> original column name."""
    return {(c or "").lower().strip(): c for c in fieldnames}


def _resolve(header: dict[str, str], aliases: tuple[str, ...]) -> str | None:
    for alias in aliases:
        if alias in header:
            return header[alias]
    return None


def _to_float(value: Any) -> float | None:
    raw = ("" if value is None else str(value)).strip()
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def _to_text(value: Any) -> str | None:
    """Normalise a categorical feature to a canonical string.

    Sources disagree on formatting (``1`` vs ``1.0`` for the same pitch class),
    which fragments the column into duplicate labels; numeric values are
    collapsed to their integer form.
    """
    raw = ("" if value is None else str(value)).strip()
    if not raw:
        return None
    number = _to_float(raw)
    if number is not None and number == int(number):
        return str(int(number))
    return raw


def read_source(path: Path, wanted: set[str]) -> tuple[dict[str, dict], int, int]:
    """Return (uri -> feature dict, rows seen, rows usable)."""
    features: dict[str, dict] = {}
    seen = 0
    usable = 0
    with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as handle:
        reader = csv.DictReader(handle)
        header = _header_map(reader.fieldnames or [])
        uri_col = _resolve(header, URI_ALIASES)
        if not uri_col:
            print(f"  ! no URI column in {path.name}; skipping", file=sys.stderr)
            return {}, 0, 0
        cols = {
            key: _resolve(header, aliases) for key, aliases in COLUMN_ALIASES.items()
        }

        for row in reader:
            seen += 1
            uri = (row.get(uri_col) or "").strip()
            if uri not in wanted or uri in features:
                continue
            values = {
                name: _to_float(row.get(col)) if col else None
                for name, col in cols.items()
                if name in FLOAT_COLUMNS
            }
            if any(values.get(name) is None for name in FLOAT_COLUMNS):
                continue  # incomplete row: the target columns are NOT NULL
            record: dict[str, Any] = dict(values)
            for name in TEXT_COLUMNS:
                col = cols.get(name)
                record[name] = _to_text(row.get(col)) if col else None
            features[uri] = record
            usable += 1
    return features, seen, usable


def load_track_ids() -> dict[str, int]:
    """Map spotify:track: URI -> tracks.id for every track in the database."""
    with sync_engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT spotify_uri, id FROM tracks WHERE spotify_uri LIKE 'spotify:track:%'"
            )
        ).fetchall()
    return {uri: track_id for uri, track_id in rows}


def upsert(records: list[dict], batch_size: int) -> int:
    """Upsert feature rows in bounded batches; returns rows written.

    Each batch is sent as ONE multi-row ``INSERT ... VALUES`` statement.
    Passing a list of parameter dicts to ``Connection.execute`` would make
    SQLAlchemy emit *executemany* -- a separate INSERT per row, i.e. one round
    trip through the Cloud SQL Auth Proxy per row (~20 rows/s, hours for this
    dataset).  A single multi-row VALUES per batch turns that into ~19
    statements.

    The batch size is also capped so that one statement never carries more than
    PostgreSQL's ceiling of 65,535 bind parameters: 5,000 rows x 14 columns is
    70,000 parameters and is rejected outright.
    """
    columns = ("track_id", *FLOAT_COLUMNS, *TEXT_COLUMNS)
    max_rows = 60_000 // len(columns)
    if batch_size > max_rows:
        print(
            f"batch size {batch_size} exceeds the bind-parameter ceiling; using {max_rows}"
        )
        batch_size = max_rows

    table = cast(Table, TrackFeatures.__table__)
    written = 0
    batches = (len(records) + batch_size - 1) // batch_size
    for index in range(batches):
        batch = records[index * batch_size : (index + 1) * batch_size]
        insert_stmt = pg_insert(table).values(batch)
        statement = insert_stmt.on_conflict_do_update(
            index_elements=["track_id"],
            set_={c: insert_stmt.excluded[c] for c in (*FLOAT_COLUMNS, *TEXT_COLUMNS)},
        )
        with sync_engine.begin() as conn:
            conn.execute(text("SET LOCAL synchronous_commit = off"))
            conn.execute(statement)
        written += len(batch)
        print(
            f"  batch {index + 1}/{batches}: {written:,}/{len(records):,} rows "
            f"[{100 * written / len(records):.0f}%]",
            flush=True,
        )
    return written


def main() -> None:
    """Run the backfill end to end."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source",
        action="append",
        required=True,
        help="CSV with audio features (repeatable; earlier files win)",
    )
    parser.add_argument("--batch-size", type=int, default=1000)
    parser.add_argument(
        "--dry-run", action="store_true", help="report only, write nothing"
    )
    args = parser.parse_args()

    started = time.time()
    track_ids = load_track_ids()
    wanted = set(track_ids)
    print(f"tracks in DB with spotify:track: URI: {len(wanted):,}")

    collected: dict[str, dict] = {}
    for raw_path in args.source:
        path = Path(raw_path).expanduser()
        if not path.exists():
            print(f"\n{path.name}: MISSING")
            continue
        features, seen, usable = read_source(path, wanted)
        for uri, record in features.items():
            collected.setdefault(uri, record)
        print(f"\n{path.name}: {seen:,} rows, {usable:,} usable URIs")
        print(f"  running total matched: {len(collected):,}")

    if not collected:
        print("\nNothing to backfill.")
        return

    records = [
        {"track_id": track_ids[uri], **record} for uri, record in collected.items()
    ]
    print(f"\nwriting {len(records):,} feature rows ...")
    if args.dry_run:
        print("dry run: no rows written")
        return

    written = upsert(records, args.batch_size)
    with sync_engine.begin() as conn:
        conn.execute(text(VECTOR_SQL))
        conn.execute(text("ANALYZE track_features"))

    with sync_engine.connect() as conn:
        total, with_vec = conn.execute(
            text("SELECT count(*), count(feature_vector) FROM track_features")
        ).one()
        tracks = conn.execute(text("SELECT count(*) FROM tracks")).scalar_one()

    print(f"\nDone in {time.time() - started:.1f}s: {written:,} rows written")
    print(f"track_features: {total:,} rows ({with_vec:,} with feature_vector)")
    print(f"coverage: {total / tracks * 100:.1f}% of {tracks:,} tracks")
    print(f"still missing features: {tracks - total:,} tracks")


if __name__ == "__main__":
    main()
