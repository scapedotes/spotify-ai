#!/usr/bin/env python3
"""Process a single Skiley export file, match tracks by URI, insert features.

Usage:
    uv run python scripts/import_single_skiley_file.py \\
        --file "data_to_import/🤖 AI Generated Bangers - Skiley Export.csv"

Runs independently — queries missing tracks, reads the file, matches by URI,
and inserts into track_features with ON CONFLICT DO NOTHING.
Designed to be run concurrently across multiple files.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

os.environ.setdefault("RDS_HOST", "localhost")
os.environ.setdefault("RDS_PORT", "5433")
os.environ.setdefault("RDS_DB", "spotify")
os.environ.setdefault("RDS_USER", "")
os.environ.setdefault("RDS_PASSWORD", "")
os.environ.setdefault("CLOUD_PROVIDER", "aws")
os.environ.setdefault("LLM_PROVIDER", "proxy")

from sqlalchemy import text
from spotify_ai.db.session import sync_engine

BATCH_SIZE = 500

# Skiley camelCase → internal name
FIELD_MAP: dict[str, str] = {
    "trackUri": "track_uri",
    "track_uri": "track_uri",
    "trackName": "track_name",
    "track_name": "track_name",
    "artistName": "artist_name",
    "artist_name": "artist_name",
}
AUDIO_MAP: dict[str, str] = {
    "trackFeatureDanceability": "danceability",
    "trackfeaturedanceability": "danceability",
    "trackFeatureEnergy": "energy",
    "trackfeatureenergy": "energy",
    "trackFeatureKey": "key",
    "trackfeaturekey": "key",
    "trackFeatureLoudness": "loudness",
    "trackfeatureloudness": "loudness",
    "trackFeatureMode": "mode",
    "trackfeaturemode": "mode",
    "trackFeatureSpeechiness": "speechiness",
    "trackfeaturespeechiness": "speechiness",
    "trackFeatureAcousticness": "acousticness",
    "trackfeatureacousticness": "acousticness",
    "trackFeatureInstrumentalness": "instrumentalness",
    "trackfeatureinstrumentalness": "instrumentalness",
    "trackFeatureLiveness": "liveness",
    "trackfeatureliveness": "liveness",
    "trackFeatureValence": "valence",
    "trackfeaturevalence": "valence",
    "trackFeatureTempo": "tempo",
    "trackfeaturetempo": "tempo",
    "trackFeatureTimeSignature": "time_signature",
    "trackfeaturetimesignature": "time_signature",
}


def _normalise_uri(uri: str | None) -> str | None:
    if not uri:
        return None
    s = str(uri).strip()
    if s.startswith("spotify:track:"):
        return s
    if s.startswith("https://open.spotify.com/track/"):
        return "spotify:track:" + s.split("/")[-1].split("?")[0]
    if len(s) == 22 and s.isalnum():
        return f"spotify:track:{s}"
    return s


def _to_float(v):
    if v is None:
        return None
    if isinstance(v, str):
        v = v.strip().strip('"')
        if not v or v in ("-1", "null", "Null", "NULL"):
            return None
    try:
        return float(v)
    except ValueError, TypeError:
        return None


def _clean_key(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return str(int(v))
    s = str(v).strip().strip('"')
    if not s or s.lower() in ("null", "-1"):
        return None
    note_map = {
        "c": "0",
        "c#": "1",
        "d": "2",
        "d#": "3",
        "e": "4",
        "f": "5",
        "f#": "6",
        "g": "7",
        "g#": "8",
        "a": "9",
        "a#": "10",
        "b": "11",
    }
    return note_map.get(s.lower(), s)


def _clean_mode(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return str(int(v))
    s = str(v).strip().strip('"')
    if not s or s.lower() in ("null", "-1"):
        return None
    lo = s.lower()
    if lo in ("0", "minor"):
        return "0"
    if lo in ("1", "major"):
        return "1"
    return s


def _clean_time_sig(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return str(int(v))
    s = str(v).strip().strip('"')
    if not s or s.lower() in ("null", "-1"):
        return None
    import re

    digits = re.sub(r"[^0-9]", "", s)
    return digits if digits else None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--file", required=True, help="Path to Skiley export file")
    args = parser.parse_args()

    fp = Path(args.file)
    if not fp.exists():
        print(f"File not found: {fp}")
        sys.exit(1)

    t0 = time.time()
    print(f"=== Processing: {fp.name} ===")

    # 1. Load missing tracks
    with sync_engine.connect() as conn:
        rows = conn.execute(
            text("""
            SELECT t.id, t.spotify_uri, t.name AS track_name,
                   COALESCE(a.name, '') AS artist_name
            FROM tracks t
            LEFT JOIN artists a ON t.artist_id = a.id
            LEFT JOIN track_features tf ON t.id = tf.track_id
            WHERE tf.track_id IS NULL AND t.spotify_uri IS NOT NULL
        """)
        ).all()

    uri_to_id: dict[str, int] = {}
    for r in rows:
        uri = (r.spotify_uri or "").strip()
        if uri:
            uri_to_id[uri] = r.id
            short = (
                uri.split("spotify:track:")[-1]
                if uri.startswith("spotify:track:")
                else uri
            )
            if short != uri:
                uri_to_id[short] = r.id

    print(f"  Missing tracks with URIs: {len(rows):,}")
    print(f"  URI index size: {len(uri_to_id):,}")

    # 2. Read file and match
    matched_count = 0
    insert_batch: list[dict] = []
    total_rows = 0

    if fp.suffix == ".csv":
        with open(fp, newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                total_rows += 1
                _process_row(row, uri_to_id, insert_batch, matched_count)
    elif fp.suffix == ".json":
        with open(fp, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            total_rows = len(data)
            for item in data:
                if isinstance(item, dict):
                    _process_row(item, uri_to_id, insert_batch, matched_count)

    matched_count = len(insert_batch)
    print(f"  Total rows read: {total_rows:,}")
    print(f"  Matched by URI: {matched_count:,}")

    # 3. Insert in batches
    inserted = 0
    if insert_batch:
        with sync_engine.begin() as conn:
            for i in range(0, len(insert_batch), BATCH_SIZE):
                batch = insert_batch[i : i + BATCH_SIZE]
                conn.execute(
                    text("""
                        INSERT INTO track_features
                            (track_id, danceability, energy, loudness, speechiness,
                             acousticness, instrumentalness, liveness, valence, tempo,
                             key, mode, time_signature)
                        VALUES
                            (:tid, :danceability, :energy, :loudness, :speechiness,
                             :acousticness, :instrumentalness, :liveness, :valence, :tempo,
                             :key, :mode, :time_signature)
                        ON CONFLICT (track_id) DO NOTHING
                    """),
                    batch,
                )
                inserted += len(batch)
                if (i + BATCH_SIZE) % (BATCH_SIZE * 10) == 0 or (
                    i + BATCH_SIZE >= len(insert_batch)
                ):
                    print(f"    ... {inserted:,} / {len(insert_batch):,} inserted")

    elapsed = time.time() - t0
    print(f"  ✓ {inserted:,} rows inserted in {elapsed:.1f}s")
    return matched_count


def _process_row(
    item: dict, uri_to_id: dict[str, int], batch: list[dict], _mc: int
) -> None:
    """Extract URI and features from a Skiley row, match to track, append to batch."""
    # Shortcut: just try known key patterns
    uri_raw = item.get("trackUri") or item.get("track_uri") or ""
    uri = _normalise_uri(uri_raw)
    if not uri:
        return

    tid = uri_to_id.get(uri)
    if tid is None:
        short = uri.replace("spotify:track:", "")
        tid = uri_to_id.get(short)
    if tid is None:
        return

    # Extract audio features
    feats: dict[str, object] = {"tid": tid}
    has_any = False
    for src_key, dst_key in AUDIO_MAP.items():
        val = item.get(src_key)
        if val is not None:
            sval = str(val).strip().strip('"')
            if sval and sval != "-1":
                if dst_key in (
                    "danceability",
                    "energy",
                    "loudness",
                    "speechiness",
                    "acousticness",
                    "instrumentalness",
                    "liveness",
                    "valence",
                    "tempo",
                ):
                    fv = _to_float(sval)
                    if fv is not None:
                        feats[dst_key] = fv
                        has_any = True
                elif dst_key == "key":
                    feats["key"] = _clean_key(sval)
                    has_any = True
                elif dst_key == "mode":
                    feats["mode"] = _clean_mode(sval)
                    has_any = True
                elif dst_key == "time_signature":
                    feats["time_signature"] = _clean_time_sig(sval)
                    has_any = True

    if not has_any:
        return

    # Default nulls for missing features
    for k in [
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
    ]:
        feats.setdefault(k, None)

    # Skip rows where all core numeric features are null (e.g. Skiley "null" strings)
    if feats.get("danceability") is None:
        return

    batch.append(feats)


if __name__ == "__main__":
    main()
