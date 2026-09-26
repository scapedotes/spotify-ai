"""Import audio features from CSV files into the track_features table.

Usage:
    cd /home/ubuntu/spotify-ai && uv run python3 scripts/import_audio_features.py

Processes merged CSV first (priority), then extended CSV for any remaining
tracks without features.  Commits in batches of 1000.
"""

import csv
import sys
from pathlib import Path

from sqlalchemy import text

from spotify_ai.db.session import sync_engine

# ── Paths ─────────────────────────────────────────────────────────────────────

MERGED_CSV = Path(
    "/home/ubuntu/Spotify-project-main/Spotify-project-main/"
    "spotify-document/old-csv-json/merged_data_audio_features.csv"
)
EXTENDED_CSV = Path(
    "/home/ubuntu/Spotify-project-main/Spotify-project-main/"
    "spotify-document/old-csv-json/Copy of Your Extended History With Audio Features (1).csv"
)

BATCH_SIZE = 1000

# ── CSV column names for audio features ──────────────────────────────────────

FEATURE_COLUMNS = [
    "Danceability",
    "Energy",
    "Key",
    "Loudness",
    "Mode",
    "Speechiness",
    "Acousticness",
    "Instrumentalness",
    "Liveness",
    "Valence",
    "Tempo",
    "Time Signature",
]

# Map CSV column names to DB column names
CSV_TO_DB = {
    "Danceability": "danceability",
    "Energy": "energy",
    "Key": "key",
    "Loudness": "loudness",
    "Mode": "mode",
    "Speechiness": "speechiness",
    "Acousticness": "acousticness",
    "Instrumentalness": "instrumentalness",
    "Liveness": "liveness",
    "Valence": "valence",
    "Tempo": "tempo",
    "Time Signature": "time_signature",
}

# Columns that are numeric (float) in the DB
_NUMERIC_COLS = {
    "danceability",
    "energy",
    "loudness",
    "speechiness",
    "acousticness",
    "instrumentalness",
    "liveness",
    "valence",
    "tempo",
}

# Columns that are nullable strings in the DB
_STRING_COLS = {"key", "mode", "time_signature"}


def parse_features(row: dict) -> dict | None:
    """Extract audio features from a CSV row dict.

    Returns a dict of ``{db_column: value}`` if Danceability is present and
    non-empty, otherwise ``None``.
    """
    danceability_raw = row.get("Danceability", "")
    if not danceability_raw or not danceability_raw.strip():
        return None
    features: dict[str, float | str | None] = {}
    try:
        for csv_col, db_col in CSV_TO_DB.items():
            raw = row.get(csv_col, "").strip()
            if not raw:
                features[db_col] = None
            elif db_col in _NUMERIC_COLS:
                features[db_col] = float(raw)
            else:
                features[db_col] = raw
    except (ValueError, TypeError) as exc:
        print(f"  [SKIP] Parse error: {exc}", file=sys.stderr)
        return None
    return features


def read_feature_csv(csv_path: Path) -> dict[str, dict]:
    """Read a CSV and return ``{spotify_uri: features_dict}``.

    Only rows where Danceability is non-empty are kept.  First occurrence of
    each URI wins.
    """
    features_map: dict[str, dict] = {}
    total = 0
    skipped = 0

    with open(csv_path, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            total += 1
            uri = row.get("Track URI", "").strip()
            if not uri:
                skipped += 1
                continue
            feats = parse_features(row)
            if feats is None:
                skipped += 1
                continue
            if uri not in features_map:
                features_map[uri] = feats

    print(
        f"  Read {csv_path.name}: {total} rows, "
        f"{len(features_map)} unique URIs with features, "
        f"{skipped} skipped"
    )
    return features_map


def load_track_lookup(conn) -> dict[str, int]:
    """Load ``{spotify_uri: track_id}`` mapping from the ``tracks`` table."""
    result = conn.execute(text("SELECT id, spotify_uri FROM tracks"))
    lookup: dict[str, int] = {}
    for row in result:
        lookup[row.spotify_uri] = row.id
    print(f"  Loaded {len(lookup)} tracks from DB")
    return lookup


def load_existing_features(conn) -> set[int]:
    """Return the set of ``track_id`` that already have a ``track_features`` row."""
    result = conn.execute(text("SELECT track_id FROM track_features"))
    existing = {row[0] for row in result}
    print(f"  Loaded {len(existing)} existing track_features rows")
    return existing


def load_existing_feature_nulls(conn) -> dict[int, set[str]]:
    """Return ``{track_id: {null_column_name, ...}}`` for nullable columns.

    Only checks ``key``, ``mode``, and ``time_signature`` -- the other features
    are ``NOT NULL`` in the schema.
    """
    result = conn.execute(
        text("SELECT track_id, key, mode, time_signature FROM track_features")
    )
    null_map: dict[int, set[str]] = {}
    for row in result:
        nulls: set[str] = set()
        if row.key is None:
            nulls.add("key")
        if row.mode is None:
            nulls.add("mode")
        if row.time_signature is None:
            nulls.add("time_signature")
        if nulls:
            null_map[row.track_id] = nulls
    print(f"  Loaded {len(null_map)} rows with nullable columns needing fill")
    return null_map


def main() -> None:
    print("=== Audio Features Import ===\n")

    # ── Step 1: Read CSVs ─────────────────────────────────────────────────
    print("Step 1: Reading CSVs...")
    merged_features = read_feature_csv(MERGED_CSV)
    extended_features = read_feature_csv(EXTENDED_CSV)

    # ── Step 2: Load DB state ──────────────────────────────────────────────
    print("\nStep 2: Loading database state...")
    with sync_engine.connect() as conn:
        track_uri_to_id = load_track_lookup(conn)
        existing_features = load_existing_features(conn)
        existing_nulls = load_existing_feature_nulls(conn)

    # ── Step 3: Plan operations ────────────────────────────────────────────
    print("\nStep 3: Planning operations...")

    matched_merged = sum(1 for u in merged_features if u in track_uri_to_id)
    print(f"  URIs from merged CSV that exist in DB: {matched_merged}")

    insert_features: dict[int, dict] = {}  # track_id -> full feature dict
    update_features: dict[int, dict] = {}  # track_id -> {col: val}

    def _plan_uri(
        uri: str,
        feats: dict,
    ) -> None:
        tid = track_uri_to_id.get(uri)
        if tid is None:
            return
        if tid in insert_features:
            return  # already planned from higher-priority source
        if tid not in existing_features:
            insert_features[tid] = feats
        else:
            nulls = existing_nulls.get(tid, set())
            if nulls and tid not in update_features:
                partial = {
                    k: v for k, v in feats.items() if k in nulls and v is not None
                }
                if partial:
                    update_features[tid] = partial

    for uri, feats in merged_features.items():
        _plan_uri(uri, feats)
    for uri, feats in extended_features.items():
        _plan_uri(uri, feats)

    print(f"  Tracks to INSERT: {len(insert_features)}")
    print(f"  Tracks to UPDATE (null fill): {len(update_features)}")

    # ── Step 4: Execute inserts ───────────────────────────────────────────
    if insert_features:
        print(f"\nStep 4: Inserting {len(insert_features)} track_features rows...")
    insert_sql = text("""
        INSERT INTO track_features
            (track_id, danceability, energy, loudness, speechiness,
             acousticness, instrumentalness, liveness, valence, tempo,
             key, mode, time_signature)
        VALUES
            (:track_id, :danceability, :energy, :loudness, :speechiness,
             :acousticness, :instrumentalness, :liveness, :valence, :tempo,
             :key, :mode, :time_signature)
    """)
    inserted_count = 0
    items = list(insert_features.items())
    with sync_engine.begin() as conn:
        for i in range(0, len(items), BATCH_SIZE):
            batch = items[i : i + BATCH_SIZE]
            params: list[dict] = []
            for tid, feats in batch:
                params.append(
                    {
                        "track_id": tid,
                        **{
                            col: feats.get(col)
                            for col in (
                                "danceability",
                                "energy",
                                "loudness",
                                "speechiness",
                                "acousticness",
                                "instrumentalness",
                                "liveness",
                                "valence",
                                "tempo",
                                "key",
                                "mode",
                                "time_signature",
                            )
                        },
                    }
                )
            conn.execute(insert_sql, params)
            inserted_count += len(batch)
            print(f"  Inserted {inserted_count}/{len(insert_features)}", end="\r")
        conn.commit()
    if inserted_count:
        print()

    # ── Step 5: Execute updates ───────────────────────────────────────────
    if update_features:
        print(f"\nStep 5: Updating {len(update_features)} rows (null columns)...")
    updated_count = 0
    with sync_engine.begin() as conn:
        for tid, feats in update_features.items():
            set_clauses = ", ".join(f"{col} = :{col}" for col in feats)
            if not set_clauses:
                continue
            ud = text(
                f"UPDATE track_features SET {set_clauses} WHERE track_id = :track_id"
            )
            conn.execute(ud, {"track_id": tid, **feats})
            updated_count += 1
            if updated_count % 100 == 0:
                print(f"  Updated {updated_count}/{len(update_features)}", end="\r")
        conn.commit()
    if updated_count:
        print()

    # ── Summary ────────────────────────────────────────────────────────────
    with sync_engine.connect() as conn:
        final_count = conn.execute(text("SELECT COUNT(*) FROM track_features")).scalar()

    print()
    print("=" * 52)
    print("  IMPORT SUMMARY")
    print("=" * 52)
    print("  CSV source files:")
    print(f"    {MERGED_CSV.name}  ({len(merged_features)} URIs)")
    print(f"    {EXTENDED_CSV.name}  ({len(extended_features)} URIs)")
    print("  Database:")
    print(f"    Tracks in `tracks` table:          {len(track_uri_to_id)}")
    print(f"    Rows in `track_features` (before): {len(existing_features)}")
    print("  Operations:")
    print(f"    Inserted:                          {inserted_count}")
    print(f"    Updated (null fill):               {updated_count}")
    print(
        f"    Skipped (no DB match /             "
        f"{len(merged_features) + len(extended_features) - inserted_count - updated_count}"
    )
    print("             already complete)")
    print(f"    `track_features` count (after):     {final_count}")
    print("  Done.")


if __name__ == "__main__":
    main()
