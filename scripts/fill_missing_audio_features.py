#!/usr/bin/env python3
"""Scan all available CSV/JSON sources and fill missing track_features rows.

Data sources (in priority order):
  1. bq-results NDJSON files (bq-results-*-*-*.json) -- 280K rows each with embedded
     ``audio_features`` dict + ``spotify_track_uri`` -- richest source
  2. old-csv-json/merged_data_audio_features.csv -- 57K rows, full 12 features + URI + ISRC
  3. data_to_import/ Skiley exports -- CSV + 3 JSON, ~35K tracks, full features + URI + ISRC
  4. old-csv-json/Copy of Your Extended History With Audio Features*.csv -- 210K rows, sparse
  5. old-csv-json/cleaned_spotify_history_with_all_data.csv -- 41K rows, sparse
  6. old-csv-json/spotify_listening_history_combined.csv -- 208K rows, sparse
  7. bq-results-*-*-*.csv (partial: danceability, energy, tempo only) -- 53K rows

Matching priority (per row):
  a. Exact match by track URI (spotify:track:*)
  b. ISRC cross-reference (from previously matched URI rows)
  c. Normalised (case-insensitive) track name + artist name

Usage:
    uv run python scripts/fill_missing_audio_features.py             # dry run
    uv run python scripts/fill_missing_audio_features.py --execute    # actually write
    uv run python scripts/fill_missing_audio_features.py --execute --source merged
"""

import argparse
import csv
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

# Ensure the project is on sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

# ---------------------------------------------------------------------------
# DB credentials -- set before importing project modules
# ---------------------------------------------------------------------------
os.environ.setdefault("RDS_HOST", "localhost")
os.environ.setdefault("RDS_PORT", "5433")
os.environ.setdefault("RDS_DB", "spotify")
os.environ.setdefault("RDS_USER", "")
os.environ.setdefault("RDS_PASSWORD", "")
os.environ.setdefault("CLOUD_PROVIDER", "aws")
os.environ.setdefault("LLM_PROVIDER", "proxy")

from sqlalchemy import text

from spotify_ai.db.session import sync_engine

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
PROJECT_ROOT = Path(__file__).resolve().parent.parent
SPOTIFY_DOC = Path(
    "/home/ubuntu/Spotify-project-main/Spotify-project-main/spotify-document"
)
DATA_DIR = PROJECT_ROOT / "data_to_import"
OLD_CSV = SPOTIFY_DOC / "old-csv-json"

BATCH_SIZE = 500

# The 12 audio feature columns in track_features table
FLOAT_FEATURES = [
    "danceability",
    "energy",
    "loudness",
    "speechiness",
    "acousticness",
    "instrumentalness",
    "liveness",
    "valence",
    "tempo",
]
CAT_FEATURES = ["key", "mode", "time_signature"]
ALL_FEATURES = FLOAT_FEATURES + CAT_FEATURES  # 12 total

# Column name aliases: lower_no_space -> canonical
_COL_ALIASES: dict[str, str] = {
    # URI variants
    "trackuri": "track_uri",
    "track_uri": "track_uri",
    "spotify_track_uri": "track_uri",
    "spotifytrackuri": "track_uri",
    "spotify:track": "track_uri",
    "uri": "track_uri",
    # Track name variants
    "trackname": "track_name",
    "track_name": "track_name",
    "master_metadata_track_name": "track_name",
    "master_metadata_track_name_x": "track_name",
    "master_metadata_track_name_y": "track_name",
    "master_metadata_track_name_releases": "track_name",
    "tracknamereleases": "track_name",
    # Artist name variants
    "artistname": "artist_name",
    "artist_name": "artist_name",
    "artistnames": "artist_name",
    "artist_names": "artist_name",
    "artistname_releases": "artist_name",
    "artist_name_releases": "artist_name",
    "artistnames_releases": "artist_name",
    "artistname(s)": "artist_name",
    "artistname(s)_releases": "artist_name",
    "master_metadata_album_artist_name": "artist_name",
    "master_metadata_album_artist_name_x": "artist_name",
    "master_metadata_album_artist_name_y": "artist_name",
    "master_metadata_album_artist_name_releases": "artist_name",
    "albumartistname": "artist_name",
    # Album name variants
    "albumname": "album_name",
    "album_name": "album_name",
    "master_metadata_album_album_name": "album_name",
    "master_metadata_album_album_name_x": "album_name",
    "master_metadata_album_album_name_y": "album_name",
    # ISRC variants
    "isrc": "isrc",
    "isrc_releases": "isrc",
    "trackisrc": "isrc",
    # Skiley prefix trackFeatureXxx
    "trackfeaturedanceability": "danceability",
    "trackfeatureenergy": "energy",
    "trackfeaturekey": "key",
    "trackfeatureloudness": "loudness",
    "trackfeaturemode": "mode",
    "trackfeaturespeechiness": "speechiness",
    "trackfeatureacousticness": "acousticness",
    "trackfeatureinstrumentalness": "instrumentalness",
    "trackfeatureliveness": "liveness",
    "trackfeaturevalence": "valence",
    "trackfeaturetempo": "tempo",
    "trackfeaturetimesignature": "time_signature",
}


def _norm_col(raw: str) -> str:
    """Normalise a raw column name to a standard key."""
    s = raw.strip().strip('"').lower()
    s = (
        s.replace("-", "")
        .replace(" ", "_")
        .replace(".", "")
        .replace("(", "")
        .replace(")", "")
    )
    # Collapse duplicate underscores
    s = re.sub(r"_+", "_", s).strip("_")
    return _COL_ALIASES.get(s, s)


def _to_float(v: Any) -> float | None:
    """Coerce value to float, returning None on failure."""
    if v is None:
        return None
    if isinstance(v, str):
        v = v.strip().strip('"')
        if not v:
            return None
    try:
        return float(v)
    except ValueError, TypeError:
        return None


def _clean_key(v: Any) -> str | None:
    """Normalise key to a number string ('0'-'11')."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        v = str(int(v))
    if isinstance(v, str):
        v = v.strip().strip('"')
        if not v:
            return None
        note_map = {
            "c": "0",
            "c#": "1",
            "db": "1",
            "d": "2",
            "d#": "3",
            "eb": "3",
            "e": "4",
            "f": "5",
            "f#": "6",
            "gb": "6",
            "g": "7",
            "g#": "8",
            "ab": "8",
            "a": "9",
            "a#": "10",
            "bb": "10",
            "b": "11",
        }
        return note_map.get(v.lower(), v)
    return str(v)


def _clean_mode(v: Any) -> str | None:
    """Normalise mode to '0' (minor) or '1' (major)."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        v = str(int(v))
    if isinstance(v, str):
        v = v.strip().strip('"')
        if not v:
            return None
        lo = v.lower()
        if lo in ("0", "minor"):
            return "0"
        if lo in ("1", "major"):
            return "1"
    return str(v)


def _clean_time_sig(v: Any) -> str | None:
    """Normalise time_signature to a plain integer string."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return str(int(v))
    s = str(v).strip().strip('"')
    if not s:
        return None
    # Extract digits
    digits = re.sub(r"[^0-9]", "", s)
    return digits if digits else None


# ---------------------------------------------------------------------------
# Feature vector builder (matches existing DB compute pattern)
# ---------------------------------------------------------------------------

# Normalisation bounds matched to existing DB rows
_NORM_BOUNDS: dict[str, tuple[float, float]] = {
    "danceability": (0.0, 1.0),
    "energy": (0.0, 1.0),
    "loudness": (0.0, 1.0),  # (val + 60) / 60  on  [-60, 0]
    "speechiness": (0.0, 1.0),
    "acousticness": (0.0, 1.0),
    "instrumentalness": (0.0, 1.0),
    "liveness": (0.0, 1.0),
    "valence": (0.0, 1.0),
    "tempo": (0.0, 1.0),  # val / 250  on  [0, 250]
    "key": (0.0, 1.0),  # val / 11  on  [0, 11]
    "mode": (0.0, 1.0),  # 0 or 1  on  [0, 1]
    "time_signature": (0.0, 1.0),  # val / 12  on  [1, 12]
}


def _build_feature_vector(feat: dict[str, Any]) -> list[float]:
    """Build a 12-element normalised vector matching existing DB rows.

    Order: danceability, energy, loudness, speechiness, acousticness,
           instrumentalness, liveness, valence, tempo, key_num, mode_num, ts_num.

    Normalisation (verified against existing rows):
      danceability     = raw              (0.0-1.0)
      energy           = raw              (0.0-1.0)
      loudness         = (x + 60) / 60    (clamp 0.0-1.0)
      speechiness      = raw              (0.0-1.0)
      acousticness     = raw              (0.0-1.0)
      instrumentalness = raw              (0.0-1.0)
      liveness         = raw              (0.0-1.0)
      valence          = raw              (0.0-1.0)
      tempo            = x / 250          (clamp 0.0-1.0)
      key              = int_val / 11     (0.0-1.0)
      mode             = int(mode)        (0.0 or 1.0)
      time_signature   = int(ts) / 12     (clamp 0.0-1.0)
    """
    v: list[float] = []

    # Float features (indices 0-8)
    v.append(_to_float(feat.get("danceability")) or 0.0)
    v.append(_to_float(feat.get("energy")) or 0.0)

    loudness = _to_float(feat.get("loudness"))
    if loudness is not None:
        loudness = max(0.0, min(1.0, (loudness + 60.0) / 60.0))
    else:
        loudness = 0.0
    v.append(loudness)

    v.append(_to_float(feat.get("speechiness")) or 0.0)
    v.append(_to_float(feat.get("acousticness")) or 0.0)
    v.append(_to_float(feat.get("instrumentalness")) or 0.0)
    v.append(_to_float(feat.get("liveness")) or 0.0)
    v.append(_to_float(feat.get("valence")) or 0.0)

    tempo = _to_float(feat.get("tempo"))
    if tempo is not None:
        tempo = max(0.0, min(1.0, tempo / 250.0))
    else:
        tempo = 0.0
    v.append(tempo)

    # Key (index 9) -- convert to int, then / 11
    key_raw = _clean_key(feat.get("key"))
    key_int = 0
    if key_raw is not None:
        try:
            ki = int(key_raw)
            key_int = max(0, min(11, ki))
        except ValueError, TypeError:
            pass
    v.append(key_int / 11.0)

    # Mode (index 10) -- 0.0 or 1.0
    mode_raw = _clean_mode(feat.get("mode"))
    v.append(1.0 if mode_raw == "1" else 0.0)

    # Time signature (index 11) -- int / 12
    ts_raw = _clean_time_sig(feat.get("time_signature"))
    ts_int = 4  # default
    if ts_raw is not None:
        try:
            ti = int(ts_raw)
            ts_int = max(1, min(12, ti))
        except ValueError, TypeError:
            pass
    v.append(ts_int / 12.0)

    return v


def format_vector_for_sql(v: list[float]) -> str:
    """Format a 12-element vector as a pgvector literal string."""
    return "[" + ",".join(f"{x:.15g}" for x in v) + "]"


# ---------------------------------------------------------------------------
# Source discovery
# ---------------------------------------------------------------------------


def discover_sources() -> list[dict[str, Any]]:
    """Scan directories for files containing audio feature data.

    Returns list of metadata dicts with keys:
      path, path_label, kind ('csv'|'json'|'ndjson'), feat_keys,
      row_count_est, has_uri, has_isrc
    """
    sources: list[dict[str, Any]] = []

    # ---- NDJSON files with embedded audio_features (highest priority) ----
    for fp in SPOTIFY_DOC.glob("bq-results-*.json"):
        try:
            with open(fp) as f:
                first_char = f.read(1)
            if first_char == "{":  # NDJSON starts with '{' not '['
                meta = _probe_ndjson(fp)
                if meta and "audio_features" in meta.get("keys", []):
                    sources.append(
                        {
                            "path": fp,
                            "path_label": fp.name,
                            "kind": "ndjson",
                            "keys": meta["keys"],
                            "row_count": meta.get("row_count", 0),
                            "has_uri": "spotify_track_uri" in meta.get("keys", []),
                            "has_isrc": False,
                            "has_name": "master_metadata_track_name"
                            in meta.get("keys", []),
                            "has_artist": "master_metadata_album_artist_name"
                            in meta.get("keys", []),
                            "priority": 1,
                        }
                    )
        except Exception:
            pass

    # ---- bq-results NDJSON files with top-level audio features (no audio_features dict) ----
    for fp in SPOTIFY_DOC.glob("bq-results-*.json"):
        try:
            with open(fp) as f:
                first_char = f.read(1)
            if first_char == "{":
                meta = _probe_ndjson(fp)
                # Skip files already added (with audio_features dict) or with no audio features
                already_added = any(s["path"] == fp for s in sources)
                if not already_added and meta:
                    keys_set = set(meta.get("keys", []))
                    has_any_audio = any(
                        k in keys_set for k in ("danceability", "energy", "tempo")
                    )
                    if has_any_audio:
                        sources.append(
                            {
                                "path": fp,
                                "path_label": fp.name,
                                "kind": "ndjson",
                                "keys": meta["keys"],
                                "row_count": meta.get("row_count", 0),
                                "has_uri": any(
                                    k in keys_set
                                    for k in ("track_uri", "spotify_track_uri")
                                ),
                                "has_isrc": False,
                                "has_name": "track_name" in keys_set,
                                "has_artist": "artist_name" in keys_set,
                                "priority": 5,
                            }
                        )
        except Exception:
            pass

    # ---- merged_data_audio_features.csv (full features + URI) ----
    merged_path = OLD_CSV / "merged_data_audio_features.csv"
    if merged_path.exists():
        feats = _probe_csv_header(merged_path)
        if feats and "danceability" in feats:
            sources.append(
                {
                    "path": merged_path,
                    "path_label": merged_path.name,
                    "kind": "csv",
                    "keys": feats,
                    "row_count": _count_csv_rows(merged_path),
                    "has_uri": "track_uri" in feats,
                    "has_isrc": "isrc" in feats,
                    "has_name": "track_name" in feats,
                    "has_artist": "artist_name" in feats,
                    "priority": 2,
                }
            )

    # ---- Skiley exports ----
    for fp in sorted(DATA_DIR.iterdir()):
        if fp.suffix == ".csv":
            feats = _probe_csv_header(fp)
            has_af = any("trackfeature" in k or "danceability" in k for k in feats)
            if has_af:
                sources.append(
                    {
                        "path": fp,
                        "path_label": fp.name,
                        "kind": "csv",
                        "keys": feats,
                        "row_count": _count_csv_rows(fp),
                        "has_uri": "track_uri" in feats or "trackuri" in feats,
                        "has_isrc": "isrc" in feats or "trackisrc" in feats,
                        "has_name": "track_name" in feats or "trackname" in feats,
                        "has_artist": "artist_name" in feats or "artistname" in feats,
                        "priority": 3,
                    }
                )
        elif fp.suffix == ".json":
            try:
                with open(fp) as f:
                    data = json.load(f)
                if isinstance(data, list) and len(data) > 0:
                    item = data[0]
                    if isinstance(item, dict):
                        keys = set(_norm_col(k) for k in item)
                        has_af = any(
                            "danceability" in k or "trackfeature" in k for k in keys
                        )
                        if has_af:
                            sources.append(
                                {
                                    "path": fp,
                                    "path_label": fp.name,
                                    "kind": "json",
                                    "keys": list(item.keys()),
                                    "row_count": len(data),
                                    "has_uri": "track_uri" in keys
                                    or "trackuri" in keys,
                                    "has_isrc": "isrc" in keys or "trackisrc" in keys,
                                    "has_name": "track_name" in keys
                                    or "trackname" in keys,
                                    "has_artist": "artist_name" in keys
                                    or "artistname" in keys,
                                    "priority": 3,
                                    "_data": data,
                                }
                            )
            except json.JSONDecodeError, Exception:
                pass

    # ---- old-csv-json CSVs (sparse features) ----
    for fp in sorted(OLD_CSV.glob("*.csv")):
        if fp.name == "merged_data_audio_features.csv":
            continue  # already added above
        feats = _probe_csv_header(fp)
        has_audio = any(k in feats for k in ("danceability", "energy", "tempo"))
        if has_audio:
            sources.append(
                {
                    "path": fp,
                    "path_label": fp.name,
                    "kind": "csv",
                    "keys": feats,
                    "row_count": _count_csv_rows(fp),
                    "has_uri": "track_uri" in feats,
                    "has_isrc": "isrc" in feats,
                    "has_name": (
                        "track_name" in feats or "master_metadata_track_name" in feats
                    ),
                    "has_artist": (
                        "artist_name" in feats
                        or "master_metadata_album_artist_name" in feats
                    ),
                    "priority": 4,
                }
            )

    # ---- bq-results CSV files with partial audio features ----
    for fp in SPOTIFY_DOC.glob("bq-results-*.csv"):
        feats = _probe_csv_header(fp)
        has_audio = any(k in feats for k in ("danceability", "energy", "tempo"))
        if has_audio and not any(s["path"] == fp for s in sources):
            sources.append(
                {
                    "path": fp,
                    "path_label": fp.name,
                    "kind": "csv",
                    "keys": feats,
                    "row_count": _count_csv_rows(fp),
                    "has_uri": "track_uri" in feats,
                    "has_isrc": "isrc" in feats,
                    "has_name": "track_name" in feats,
                    "has_artist": "artist_name" in feats,
                    "priority": 5,
                }
            )

    # Sort by priority, then by path name
    sources.sort(key=lambda s: (s["priority"], s["path_label"]))
    return sources


def _probe_csv_header(fp: Path) -> list[str]:
    """Read the header row and return normalised column names."""
    try:
        with open(fp, newline="", encoding="utf-8") as f:
            reader = csv.reader(f)
            header = next(reader, [])
        return [_norm_col(c) for c in header]
    except Exception:
        return []


def _count_csv_rows(fp: Path) -> int:
    """Quickly estimate data rows in a CSV (minus header).

    Uses ``wc -l`` for speed on large files instead of Python iteration.
    """
    try:
        os.pipe()
        # Use subprocess for reliability
        import subprocess as _sp

        out = _sp.check_output(
            ["wc", "-l", str(fp)],
            timeout=30,
        )
        total = int(out.strip().split()[0])
        return max(0, total - 1)  # subtract header
    except Exception:
        # Fallback: estimate from file size / avg header length
        try:
            with open(fp, newline="", encoding="utf-8") as f:
                header = f.readline()
            avg_line = len(header) + 50  # rough estimate
            total_size = fp.stat().st_size
            est = max(0, total_size // max(avg_line, 1) - 1)
            return est
        except Exception:
            pass
        return 0


def _probe_ndjson(fp: Path) -> dict[str, Any] | None:
    """Probe an NDJSON file: read first line, return parsed keys + count estimate."""
    try:
        with open(fp) as f:
            line = f.readline()
            if not line:
                return None
            data = json.loads(line)
            keys = list(data.keys())
        total_size = fp.stat().st_size
        avg_line = len(line)
        est_rows = max(1, total_size // max(avg_line, 1))
        return {"keys": keys, "row_count": est_rows}
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Row-level parsing from various formats
# ---------------------------------------------------------------------------


FeatureRow = dict[str, Any]  # canonical keys


def parse_csv_row(row: dict[str, str]) -> FeatureRow:
    """Parse a CSV row (DictReader row) into a normalised FeatureRow dict."""
    result = _empty_feature_row()
    for raw_key, raw_val in row.items():
        canon = _norm_col(raw_key)
        val = raw_val.strip().strip('"') if isinstance(raw_val, str) else raw_val
        _set_feature_value(result, canon, val)
    return result


def parse_json_row(item: dict[str, Any]) -> FeatureRow:
    """Parse a JSON object into a normalised FeatureRow dict."""
    result = _empty_feature_row()
    for raw_key, raw_val in item.items():
        canon = _norm_col(raw_key)
        _set_feature_value(result, canon, raw_val)
    return result


def parse_ndjson_row(data: dict[str, Any]) -> FeatureRow:
    """Parse a bq NDJSON row (with optional nested ``audio_features``)."""
    result = _empty_feature_row()
    for raw_key, raw_val in data.items():
        if raw_key == "audio_features" and isinstance(raw_val, dict):
            for af_key, af_val in raw_val.items():
                canon = _norm_col(af_key)
                _set_feature_value(result, canon, af_val)
        else:
            canon = _norm_col(raw_key)
            _set_feature_value(result, canon, raw_val)
    return result


def _empty_feature_row() -> FeatureRow:
    return {
        "track_uri": None,
        "track_name": None,
        "artist_name": None,
        "album_name": None,
        "isrc": None,
        "danceability": None,
        "energy": None,
        "loudness": None,
        "speechiness": None,
        "acousticness": None,
        "instrumentalness": None,
        "liveness": None,
        "valence": None,
        "tempo": None,
        "key": None,
        "mode": None,
        "time_signature": None,
    }


def _set_feature_value(result: FeatureRow, canon: str, val: Any) -> None:
    """Set a value in a FeatureRow by canonical key, cleaning appropriately."""
    if canon in ("track_uri", "track_name", "artist_name", "album_name", "isrc"):
        if val is not None:
            if isinstance(val, str):
                val = val.strip()
                if not val:
                    return
            # First source wins (already-set values are kept)
            if result[canon] is None:
                result[canon] = val
        return

    if canon in FLOAT_FEATURES:
        result[canon] = _to_float(val)
    elif canon == "key":
        result[canon] = _clean_key(val)
    elif canon == "mode":
        result[canon] = _clean_mode(val)
    elif canon == "time_signature":
        result[canon] = _clean_time_sig(val)


def row_has_any_features(row: FeatureRow) -> bool:
    """Check if the row has at least one non-None audio feature."""
    for feat in ALL_FEATURES:
        if row.get(feat) is not None:
            return True
    return False


# ---------------------------------------------------------------------------
# Track info from DB
# ---------------------------------------------------------------------------


TrackInfo = dict[str, Any]  # id, spotify_uri, track_name, artist_name


def load_missing_tracks(conn: Any) -> list[TrackInfo]:
    """Query all tracks that are missing audio features."""
    result = conn.execute(
        text(
            "SELECT t.id, t.spotify_uri, t.name AS track_name, "
            "COALESCE(a.name, '') AS artist_name "
            "FROM tracks t "
            "LEFT JOIN artists a ON t.artist_id = a.id "
            "LEFT JOIN track_features tf ON t.id = tf.track_id "
            "WHERE tf.track_id IS NULL"
        )
    )
    return [dict(r._mapping) for r in result]


def build_lookups(
    tracks: list[TrackInfo],
) -> tuple[dict[str, int], dict[str, int], dict[int, TrackInfo]]:
    """Build lookup maps from list of track info.

    Returns:
      uri_to_id:          spotify URI -> track_id
      name_artist_to_id:  'name|artist' (lower) -> track_id
      id_to_track:        track_id -> TrackInfo
    """
    uri_to_id: dict[str, int] = {}
    name_artist_to_id: dict[str, int] = {}
    id_to_track: dict[int, TrackInfo] = {}

    for t in tracks:
        tid = t["id"]
        id_to_track[tid] = t

        uri = (t.get("spotify_uri") or "").strip()
        if uri:
            uri_to_id[uri] = tid
            if uri.startswith("spotify:track:"):
                short_id = uri.split("spotify:track:")[-1]
                if short_id not in uri_to_id:
                    uri_to_id[short_id] = tid

        name = (t.get("track_name") or "").strip().lower()
        artist = (t.get("artist_name") or "").strip().lower()
        if name and artist:
            name_artist_to_id[f"{name}|{artist}"] = tid
        elif name:
            name_artist_to_id[name] = tid

    return uri_to_id, name_artist_to_id, id_to_track


# ---------------------------------------------------------------------------
# Matching logic
# ---------------------------------------------------------------------------


def match_features(
    row: FeatureRow,
    uri_to_id: dict[str, int],
    name_artist_to_id: dict[str, int],
    isrc_to_track_info: dict[str, tuple[str, str, str]],
    matched_ids: set[int],
) -> tuple[int | None, str | None]:
    """Try to match a FeatureRow to a track_id.

    Returns (track_id, match_type) where match_type is one of
    ``'uri'``, ``'isrc'``, ``'name_artist'``, or ``None``.

    Match order:
      1. Exact track URI match
      2. ISRC cross-reference
      3. Normalised track name + artist name match
    """
    # 1. URI match
    uri = (row.get("track_uri") or "").strip()
    if uri:
        tid = uri_to_id.get(uri)
        if tid is not None and tid not in matched_ids:
            return tid, "uri"
        short = uri.replace("spotify:track:", "")
        if short != uri:
            tid = uri_to_id.get(short)
            if tid is not None and tid not in matched_ids:
                return tid, "uri"

    # 2. ISRC match
    isrc = (row.get("isrc") or "").strip()
    if isrc and isrc in isrc_to_track_info:
        mapped_uri, mapped_name, mapped_artist = isrc_to_track_info[isrc]
        if mapped_uri:
            tid = uri_to_id.get(mapped_uri)
            if tid is not None and tid not in matched_ids:
                return tid, "isrc"
        if mapped_name and mapped_artist:
            key = f"{mapped_name.strip().lower()}|{mapped_artist.strip().lower()}"
            tid = name_artist_to_id.get(key)
            if tid is not None and tid not in matched_ids:
                return tid, "isrc"

    # 3. Name + artist match
    name = (row.get("track_name") or "").strip().lower()
    artist = (row.get("artist_name") or "").strip().lower()
    if name and artist:
        key = f"{name}|{artist}"
        tid = name_artist_to_id.get(key)
        if tid is not None and tid not in matched_ids:
            return tid, "name_artist"
    if name:
        tid = name_artist_to_id.get(name)
        if tid is not None and tid not in matched_ids:
            return tid, "name_artist"

    return None, None


# ---------------------------------------------------------------------------
# INSERT helpers
# ---------------------------------------------------------------------------


def build_insert_values(
    track_id: int,
    feat: FeatureRow,
) -> dict[str, Any]:
    """Build a parameter dict for the INSERT statement."""
    fv = _build_feature_vector(feat)
    return {
        "tid": track_id,
        "danceability": feat.get("danceability"),
        "energy": feat.get("energy"),
        "loudness": feat.get("loudness"),
        "speechiness": feat.get("speechiness"),
        "acousticness": feat.get("acousticness"),
        "instrumentalness": feat.get("instrumentalness"),
        "liveness": feat.get("liveness"),
        "valence": feat.get("valence"),
        "tempo": feat.get("tempo"),
        "key": feat.get("key"),
        "mode": feat.get("mode"),
        "time_signature": feat.get("time_signature"),
        "fv": format_vector_for_sql(fv),
    }


INSERT_STMT = text(
    "INSERT INTO track_features "
    "(track_id, danceability, energy, loudness, speechiness, "
    " acousticness, instrumentalness, liveness, valence, tempo, "
    " key, mode, time_signature, feature_vector) "
    "VALUES "
    "(:tid, :danceability, :energy, :loudness, :speechiness, "
    " :acousticness, :instrumentalness, :liveness, :valence, :tempo, "
    " :key, :mode, :time_signature, CAST(:fv AS vector)) "
    "ON CONFLICT (track_id) DO NOTHING"
)


def execute_insert_batch(
    conn: Any,
    batch: list[dict[str, Any]],
) -> int:
    """Execute a batch INSERT via executemany. Returns rowcount."""
    result = conn.execute(INSERT_STMT, batch)
    return result.rowcount if result.rowcount != -1 else len(batch)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Fill missing track_features from CSV/JSON sources"
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually write to DB (default: dry run)",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=BATCH_SIZE,
        help=f"Batch size for INSERT (default {BATCH_SIZE})",
    )
    parser.add_argument(
        "--source",
        type=str,
        default=None,
        help="Only process files whose path contains this substring",
    )
    parser.add_argument(
        "--max-per-source",
        type=int,
        default=None,
        help="Limit rows processed per source (for testing)",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Show individual match details",
    )
    args = parser.parse_args()

    dry_run = not args.execute
    t0 = time.time()
    print(
        f"=== fill_missing_audio_features.py "
        f"{'[DRY RUN]' if dry_run else '[EXECUTING]'} ==="
    )

    # ---- 1. Discover sources ----
    print("\n[1/5] Discovering source files with audio features...")
    all_sources = discover_sources()
    if args.source:
        all_sources = [
            s for s in all_sources if args.source.lower() in s["path_label"].lower()
        ]

    print(f"  Found {len(all_sources)} source files:")
    for s in all_sources:
        label = s["path_label"]
        size_mb = s["path"].stat().st_size / 1024 / 1024
        feat_flags = []
        for f_name in (
            "danceability",
            "energy",
            "tempo",
            "key",
            "loudness",
            "acousticness",
            "instrumentalness",
            "liveness",
            "valence",
            "speechiness",
            "mode",
            "time_signature",
        ):
            if f_name in s.get("keys", []):
                feat_flags.append(f_name)
            # Also check raw (non-normalised) keys for reporter only
        print(
            f"    {label} ({size_mb:.1f}MB, ~{s.get('row_count', '?'):,} rows) "
            f"-- {len(feat_flags)}/12 features, "
            f"{'URI ' if s.get('has_uri') else ''}"
            f"{'ISRC ' if s.get('has_isrc') else ''}"
            f"{'name ' if s.get('has_name') else ''}"
            f"{'artist ' if s.get('has_artist') else ''}"
        )

    if not all_sources:
        print("  No source files found! Exiting.")
        return

    # ---- 2. Load missing tracks ----
    print("\n[2/5] Querying tracks missing audio features...")
    with sync_engine.connect() as conn:
        missing_tracks = load_missing_tracks(conn)

    print(f"  Tracks missing features: {len(missing_tracks):,}")
    if not missing_tracks:
        print("  Nothing to do!")
        return

    uri_to_id, name_artist_to_id, id_to_track = build_lookups(missing_tracks)
    print(f"  URI index: {len(uri_to_id):,} entries")
    print(f"  Name+artist index: {len(name_artist_to_id):,} entries")

    # ---- 3. Process sources ----
    print("\n[3/5] Scanning sources and matching tracks...")

    total_matched = 0
    total_by_uri = 0
    total_by_isrc = 0
    total_by_name = 0
    matched_ids: set[int] = set()
    all_matched_pairs: list[
        tuple[int, str, str]
    ] = []  # (track_id, match_type, src_label)
    insert_batch: list[dict[str, Any]] = []
    stats_by_source: dict[str, dict[str, int]] = {}

    # ISRC -> (uri, name, artist) cross-reference
    isrc_to_track_info: dict[str, tuple[str, str, str]] = {}

    for source in all_sources:
        if len(matched_ids) >= len(missing_tracks):
            print("  (all tracks matched, skipping remaining sources)")
            break

        fp = source["path"]
        src_name = source["path_label"]
        stats = {
            "read": 0,
            "uri_match": 0,
            "isrc_match": 0,
            "name_match": 0,
            "total": 0,
            "no_features": 0,
        }
        stats_by_source[src_name] = stats
        kind = source["kind"]
        max_rows = args.max_per_source

        print(f"\n  --- {src_name} ---")

        # ---- Parse rows from this source ----
        parsed_rows: list[tuple[FeatureRow, int]] = []

        if kind == "csv":
            try:
                with open(fp, newline="", encoding="utf-8", errors="replace") as f:
                    reader = csv.DictReader(f)
                    for line_no, row in enumerate(reader, start=2):
                        feat_row = parse_csv_row(row)
                        if row_has_any_features(feat_row):
                            parsed_rows.append((feat_row, line_no))
                        else:
                            stats["no_features"] += 1
                        stats["read"] += 1
                        if max_rows and stats["read"] >= max_rows:
                            break
            except Exception as e:
                print(f"    ERROR reading {src_name}: {e}")
                continue
        elif kind == "json":
            data = source.get("_data", [])
            for idx, item in enumerate(data):
                if isinstance(item, dict):
                    feat_row = parse_json_row(item)
                    if row_has_any_features(feat_row):
                        parsed_rows.append((feat_row, idx + 1))
                    else:
                        stats["no_features"] += 1
                    stats["read"] += 1
                    if max_rows and stats["read"] >= max_rows:
                        break
        elif kind == "ndjson":
            try:
                with open(fp, encoding="utf-8", errors="replace") as f:
                    for line_no, line in enumerate(f, start=1):
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            data = json.loads(line)
                            if isinstance(data, dict):
                                feat_row = parse_ndjson_row(data)
                                if row_has_any_features(feat_row):
                                    parsed_rows.append((feat_row, line_no))
                                else:
                                    stats["no_features"] += 1
                        except json.JSONDecodeError:
                            pass
                        stats["read"] += 1
                        if max_rows and stats["read"] >= max_rows:
                            break
            except Exception as e:
                print(f"    ERROR reading {src_name}: {e}")
                continue

        print(f"    Read {stats['read']:,} rows, {len(parsed_rows):,} with features")

        # ---- Match rows to tracks ----
        # Pass 1: URI + name+artist matching (no ISRC yet)
        # Track ISRC info for rows that were matched (to build cross-reference)
        remaining_rows: list[tuple[FeatureRow, int]] = []
        local_inserts: list[dict[str, Any]] = []

        for feat_row, line_no in parsed_rows:
            tid, match_type = match_features(
                feat_row,
                uri_to_id,
                name_artist_to_id,
                isrc_to_track_info,
                matched_ids,
            )

            if tid is not None:
                local_inserts.append(
                    {"track_id": tid, "features": feat_row, "source": src_name}
                )
                matched_ids.add(tid)
                all_matched_pairs.append((tid, match_type, src_name))
                total_matched += 1
                stats["total"] += 1

                if match_type == "uri":
                    stats["uri_match"] += 1
                    total_by_uri += 1
                else:
                    stats["name_match"] += 1
                    total_by_name += 1

                # Accumulate ISRC info from this match for future ISRC lookups
                isrc = (feat_row.get("isrc") or "").strip()
                src_uri = (feat_row.get("track_uri") or "").strip()
                src_name_val = (feat_row.get("track_name") or "").strip()
                src_artist = (feat_row.get("artist_name") or "").strip()
                if isrc and (src_uri or (src_name_val and src_artist)):
                    if isrc not in isrc_to_track_info:
                        isrc_to_track_info[isrc] = (src_uri, src_name_val, src_artist)

                if args.verbose:
                    t = id_to_track.get(tid, {})
                    print(
                        f"    + {match_type}: src=({feat_row.get('track_name', '?')!r}/"
                        f"{feat_row.get('artist_name', '?')!r}) -> "
                        f"db=({t.get('track_name', '?')!r}/"
                        f"{t.get('artist_name', '?')!r})"
                    )
            else:
                remaining_rows.append((feat_row, line_no))

        # Pass 2: ISRC cross-reference for remaining rows
        # (ISRC map was populated from Pass 1 matches above)
        still_remaining: list[tuple[FeatureRow, int]] = []
        for feat_row, line_no in remaining_rows:
            # Also accumulate ISRC from unmatched rows (may help other rows later)
            isrc = (feat_row.get("isrc") or "").strip()
            src_uri = (feat_row.get("track_uri") or "").strip()
            src_name_val = (feat_row.get("track_name") or "").strip()
            src_artist = (feat_row.get("artist_name") or "").strip()
            if isrc and (src_uri or (src_name_val and src_artist)):
                if isrc not in isrc_to_track_info:
                    isrc_to_track_info[isrc] = (src_uri, src_name_val, src_artist)

            tid, match_type = match_features(
                feat_row,
                uri_to_id,
                name_artist_to_id,
                isrc_to_track_info,
                matched_ids,
            )
            if tid is not None and match_type == "isrc":
                local_inserts.append(
                    {"track_id": tid, "features": feat_row, "source": src_name}
                )
                matched_ids.add(tid)
                all_matched_pairs.append((tid, "isrc", src_name))
                total_matched += 1
                stats["total"] += 1
                stats["isrc_match"] += 1
                total_by_isrc += 1
                if args.verbose:
                    t = id_to_track.get(tid, {})
                    print(
                        f"    + isrc(src): src=({feat_row.get('track_name', '?')!r}) -> "
                        f"db=({t.get('track_name', '?')!r})"
                    )
            else:
                still_remaining.append((feat_row, line_no))

        # Pass 3: repeat ISRC for any rows whose ISRC was just added in Pass 2
        # (new ISRC entries from Pass 2 may unlock more matches)
        final_remaining: list[tuple[FeatureRow, int]] = []
        for feat_row, line_no in still_remaining:
            tid, match_type = match_features(
                feat_row,
                uri_to_id,
                name_artist_to_id,
                isrc_to_track_info,
                matched_ids,
            )
            if tid is not None and match_type == "isrc":
                local_inserts.append(
                    {"track_id": tid, "features": feat_row, "source": src_name}
                )
                matched_ids.add(tid)
                all_matched_pairs.append((tid, "isrc", src_name))
                total_matched += 1
                stats["total"] += 1
                stats["isrc_match"] += 1
                total_by_isrc += 1
            else:
                final_remaining.append((feat_row, line_no))

        remaining_rows = final_remaining
        insert_batch.extend(local_inserts)

        # Update unmatched list
        print(
            f"    Matched: {stats['total']} "
            f"({stats['uri_match']} uri, "
            f"{stats['isrc_match']} isrc, "
            f"{stats['name_match']} name) -- "
            f"{len(missing_tracks) - len(matched_ids):,} still unmatched"
        )

    # ---- 4. Deduplicate and prepare ----
    print(f"\n[4/5] Preparing INSERT batches ({len(insert_batch):,} raw matches)...")

    # Deduplicate: keep last occurrence of each track_id
    seen: set[int] = set()
    deduped: list[dict[str, Any]] = []
    for item in reversed(insert_batch):
        if item["track_id"] not in seen:
            seen.add(item["track_id"])
            deduped.append(item)
    deduped.reverse()
    insert_batch = deduped

    # Filter out rows with null required features (danceability/energy not NULL)
    skipped_null = 0
    valid_batch: list[dict[str, Any]] = []
    for item in insert_batch:
        feat = item["features"]
        if feat.get("danceability") is None or feat.get("energy") is None:
            skipped_null += 1
            matched_ids.discard(item["track_id"])
        else:
            valid_batch.append(item)
    if skipped_null:
        print(
            f"  Skipped {skipped_null} rows with null danceability/energy "
            f"({len(valid_batch):,} valid)"
        )
    insert_batch = valid_batch
    total_matched = len(insert_batch)

    if not dry_run and insert_batch:
        batch_size = args.batch_size
        with sync_engine.begin() as conn:
            inserted_total = 0
            for i in range(0, len(insert_batch), batch_size):
                batch = insert_batch[i : i + batch_size]
                values = [
                    build_insert_values(b["track_id"], b["features"]) for b in batch
                ]
                rows_affected = execute_insert_batch(conn, values)
                inserted_total += rows_affected
                if (i + batch_size) % (batch_size * 20) == 0 or (
                    i + batch_size >= len(insert_batch)
                ):
                    print(
                        f"    ... {inserted_total:,} / {len(insert_batch):,} "
                        f"rows inserted"
                    )

        print(
            f"  ✓ {inserted_total:,} track_features rows inserted "
            f"(of {len(insert_batch):,} matched)"
        )
    elif dry_run and insert_batch:
        print(f"  Dry run -- would insert {len(insert_batch):,} rows")
        # Show samples from top-3 sources
        srcs = sorted(
            set(
                s["path_label"]
                for s in all_sources
                if stats_by_source.get(s["path_label"], {}).get("total", 0) > 0
            )
        )[:3]
        for src in srcs:
            samples = [ins for ins in insert_batch if ins.get("source") == src][:2]
            for ins in samples:
                feat = ins["features"]
                print(
                    f"  Source '{src}': track_id={ins['track_id']}, "
                    f"uri={feat.get('track_uri', '?')}, "
                    f"danceability={feat.get('danceability', '?')}, "
                    f"energy={feat.get('energy', '?')}, "
                    f"tempo={feat.get('tempo', '?')}"
                )
        if not any(ins.get("source") for ins in insert_batch[:5]):
            for ins in insert_batch[:3]:
                feat = ins["features"]
                print(
                    f"  track_id={ins['track_id']}, "
                    f"danceability={feat.get('danceability', '?')}, "
                    f"energy={feat.get('energy', '?')}"
                )
    else:
        print("  No matches found -- nothing to insert")

    # ---- 5. Report ----
    elapsed = time.time() - t0
    final_unmatched = len(missing_tracks) - len(matched_ids)
    print(f"\n[5/5] Summary ({elapsed:.1f}s)")
    print(f"  {'=' * 55}")

    print("\n  Per-source matching stats:")
    for src_name, st in stats_by_source.items():
        if st["read"] > 0:
            print(f"    {src_name}:")
            print(f"      Rows read:  {st['read']:>8,}")
            if st["no_features"]:
                print(f"      No features: {st['no_features']:>6}")
            print(f"      URI:        {st['uri_match']:>6}")
            print(f"      ISRC:       {st['isrc_match']:>6}")
            print(f"      Name:       {st['name_match']:>6}")
            print(f"      Total:      {st['total']:>6}")

    if total_by_uri or total_by_isrc or total_by_name:
        print("\n  Match method breakdown:")
        if total_by_uri:
            print(
                f"    Track URI:     {total_by_uri:>6,}  "
                f"({total_by_uri / max(total_matched, 1) * 100:.0f}%)"
            )
        if total_by_isrc:
            print(
                f"    ISRC:           {total_by_isrc:>6,}  "
                f"({total_by_isrc / max(total_matched, 1) * 100:.0f}%)"
            )
        if total_by_name:
            print(
                f"    Name+artist:    {total_by_name:>6,}  "
                f"({total_by_name / max(total_matched, 1) * 100:.0f}%)"
            )

    print("\n  Totals:")
    print(f"    Initially missing:     {len(missing_tracks):>6,}")
    print(f"    Total matched:         {total_matched:>6,}")
    print(f"    Still unmatched:       {final_unmatched:>6,}")

    if final_unmatched > 0 and total_matched > 0:
        pct = total_matched / len(missing_tracks) * 100
        print(f"    Coverage:              {pct:.1f}%")

    if final_unmatched > 0:
        print("\n  Sample unmatched tracks:")
        unmatched_tracks = [t for t in missing_tracks if t["id"] not in matched_ids]
        for t in unmatched_tracks[:10]:
            uri = t.get("spotify_uri", "?")
            name = t.get("track_name", "?")
            artist = t.get("artist_name", "?")
            print(f"    id={t['id']:>6} uri={uri} name={name!r} artist={artist!r}")

    if not dry_run:
        print(f"\n  Execution complete -- {total_matched:,} features inserted.")
    else:
        msg = (
            "  To actually write, re-run with: "
            "uv run python scripts/fill_missing_audio_features.py --execute"
        )
        print(f"\n  {msg}")

    print(f"  Elapsed: {elapsed:.1f}s")


if __name__ == "__main__":
    main()
