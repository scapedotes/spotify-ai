#!/usr/bin/env python3
"""Import Skiley playlist exports as UserPlaylist entries with full dedup.

Files processed (in volume order): Vol 1 → Vol 4
  - 🤖 AI Generated Bangers - Skiley Export.csv        (8869 tracks)
  - 🤖 AI Bangers Vol. 2 — No Features Yet - Skiley Export.json  (8807)
  - 🤖 AI Bangers Vol. 3 — No Features Yet - Skiley Export.json  (8907)
  - 🤖 AI Bangers Vol. 4 — No Features Yet - Skiley Export.json  (8908)

Dedup: skip if playlist with same name already exists in user_playlists.

Usage:
    uv run python scripts/import_skiley_playlists.py             # dry run
    uv run python scripts/import_skiley_playlists.py --execute    # actually write
"""

from __future__ import annotations

import csv
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

# ---------------------------------------------------------------------------
# DB credentials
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
DATA_DIR = Path("/home/ubuntu/spotify-ai/data_to_import")

# Playlists in order: Vol 1 → Vol 4
PLAYLIST_FILES: list[str] = [
    "🤖 AI Generated Bangers - Skiley Export.csv",
    "🤖 AI Bangers Vol. 2 — No Features Yet - Skiley Export.json",
    "🤖 AI Bangers Vol. 3 — No Features Yet - Skiley Export.json",
    "🤖 AI Bangers Vol. 4 — No Features Yet - Skiley Export.json",
]

BATCH_SIZE = 500

# Skiley field name → internal name
FIELD_MAP: dict[str, str] = {
    "trackUri": "track_uri",
    "track_uri": "track_uri",
    "trackName": "track_name",
    "track_name": "track_name",
    "artistName": "artist_name",
    "artist_name": "artist_name",
    "albumName": "album_name",
    "album_name": "album_name",
    "artistUri": "artist_uri",
    "artist_uri": "artist_uri",
    "albumUri": "album_uri",
    "album_uri": "album_uri",
    "artistGenres": "artist_genres",
    "artist_genres": "artist_genres",
    "addedAt": "added_at",
    "added_at": "added_at",
    "addedBy": "added_by",
    "added_by": "added_by",
    "trackDuration": "track_duration",
    "track_duration": "track_duration",
    "trackNumber": "track_number",
    "track_number": "track_number",
    "trackPopularity": "track_popularity",
    "track_popularity": "track_popularity",
    "trackIsrc": "track_isrc",
    "track_isrc": "track_isrc",
    "albumArtistsNames": "album_artists_names",
    "album_artists_names": "album_artists_names",
    "albumReleaseDate": "album_release_date",
    "album_release_date": "album_release_date",
    "albumPopularity": "album_popularity",
    "album_popularity": "album_popularity",
    "albumRecordLabel": "album_record_label",
    "album_record_label": "album_record_label",
    "albumUpc": "album_upc",
    "album_upc": "album_upc",
}

# Skiley audio feature prefix → internal name
AUDIO_FEATURE_MAP: dict[str, str] = {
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


def _map_fields(raw: dict[str, Any]) -> dict[str, Any]:
    """Map Skiley camelCase fields to internal snake_case names."""
    mapped: dict[str, Any] = {}
    for k, v in raw.items():
        intern = FIELD_MAP.get(k)
        if intern:
            mapped[intern] = v
        # Check audio features
        intern_af = AUDIO_FEATURE_MAP.get(k)
        if intern_af:
            mapped[intern_af] = v
        # Direct passthrough for unrecognised keys
    # Also copy track_uri variants
    if "track_uri" not in mapped:
        for k in ("trackUri", "track_uri"):
            v = raw.get(k)
            if v:
                mapped["track_uri"] = v
                break
    if "artist_name" not in mapped:
        for k in ("artistName", "artist_name"):
            v = raw.get(k)
            if v:
                mapped["artist_name"] = v
                break
    if "track_name" not in mapped:
        for k in ("trackName", "track_name"):
            v = raw.get(k)
            if v:
                mapped["track_name"] = v
                break
    return mapped


def _normalise_uri(uri: str | None) -> str | None:
    """Return a clean spotify:track:URI."""
    if not uri or not str(uri).strip():
        return None
    s = str(uri).strip()
    if s.startswith("spotify:track:"):
        return s
    if s.startswith("https://open.spotify.com/track/"):
        return "spotify:track:" + s.split("/")[-1].split("?")[0]
    # Some Skiley exports might just use the track ID
    if s and len(s) == 22 and s.isalnum():
        return f"spotify:track:{s}"
    return s


def _read_playlist(fp: Path) -> tuple[str, list[dict[str, Any]]]:
    """Read a Skiley export file and return (playlist_name, list_of_tracks)."""
    name = (
        fp.stem.replace(" - Skiley Export", "")
        .replace(" — No Features Yet", "")
        .strip()
    )

    if fp.suffix == ".csv":
        tracks: list[dict[str, Any]] = []
        with open(fp, newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                tracks.append(dict(row))
        return name, tracks

    elif fp.suffix == ".json":
        with open(fp, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            # The number of tracks IS the playlist size
            return name, data
        return name, []

    return name, []


def _extract_audio_features(
    track: dict[str, Any],
) -> dict[str, float | str | None] | None:
    """Extract audio features from a Skiley track dict, or None if absent."""
    audio_keys = [k for k in track if "danceability" in k.lower()]
    if not audio_keys:
        return None

    af: dict[str, float | str | None] = {}
    for src_key, dst_key in AUDIO_FEATURE_MAP.items():
        val = track.get(src_key)
        if val is not None:
            s_val = str(val).strip()
            if s_val and s_val != "-1":
                try:
                    af[dst_key] = float(s_val)
                except ValueError, TypeError:
                    af[dst_key] = s_val

    if not af:
        return None
    return af


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main() -> None:
    dry_run = "--execute" not in sys.argv

    t0 = time.time()
    print(
        f"=== import_skiley_playlists.py {'[DRY RUN]' if dry_run else '[EXECUTING]'} ==="
    )

    # 1. Read existing playlists for dedup
    print("\n[1/5] Checking existing playlists for dedup...")
    with sync_engine.connect() as conn:
        result = conn.execute(text("SELECT name, track_count FROM user_playlists"))
        existing_playlists: set[str] = set()
        for row in result:
            existing_playlists.add(f"{row.name}|{row.track_count}")
        print(f"  Existing playlists: {len(existing_playlists)}")

        # Also read existing track URIs for fast lookup
        result = conn.execute(text("SELECT spotify_uri, id FROM tracks"))
        uri_to_id: dict[str, int] = {}
        for row in result:
            if row.spotify_uri:
                uri_to_id[row.spotify_uri] = row.id

        # Existing artist URIs
        result = conn.execute(text("SELECT spotify_uri, id, name FROM artists"))
        artist_uri_to_id: dict[str, int] = {}
        artist_name_to_id: dict[str, int] = {}
        for row in result:
            if row.spotify_uri:
                artist_uri_to_id[row.spotify_uri] = row.id
            artist_name_to_id[row.name.lower()] = row.id

        # Existing album URIs
        result = conn.execute(text("SELECT spotify_uri, id FROM albums"))
        album_uri_to_id: dict[str, int] = {}
        for row in result:
            if row.spotify_uri:
                album_uri_to_id[row.spotify_uri] = row.id

        # Existing track_features IDs
        result = conn.execute(text("SELECT track_id FROM track_features"))
        existing_features: set[int] = {r[0] for r in result}

    print(f"  Existing tracks: {len(uri_to_id)}")
    print(f"  Existing artists: {len(artist_uri_to_id)} (by URI)")

    # 2. Process each playlist file
    print("\n[2/5] Processing Skiley export files...")
    total_tracks_seen = 0
    total_tracks_created = 0
    total_tracks_matched = 0
    total_features_added = 0
    total_artists_created = 0
    total_albums_created = 0
    playlists_imported = 0
    playlists_skipped = 0

    for fname in PLAYLIST_FILES:
        fp = DATA_DIR / fname
        if not fp.exists():
            print(f"  ! WARNING: {fname} not found — skipping")
            continue

        playlist_name, tracks = _read_playlist(fp)
        print(f"\n  --- {playlist_name} ({len(tracks)} tracks) ---")

        # Dedup: check if same name exists
        dedup_key = f"{playlist_name}|{len(tracks)}"
        if dedup_key in existing_playlists:
            print("    DUPLICATE: same name+track_count already exists — SKIPPING")
            playlists_skipped += 1
            continue

        if dry_run:
            # In dry run, just count
            total_tracks_seen += len(tracks)
            print(f"    Would import {len(tracks)} tracks as new playlist")
            continue

        # --- Execute mode ---
        with sync_engine.begin() as conn:
            # Create playlist (spotify_id has a UNIQUE constraint)
            r = conn.execute(
                text("""
                    INSERT INTO user_playlists (name, spotify_id, track_count)
                    VALUES (:name, :sid, :cnt)
                    ON CONFLICT (spotify_id) DO NOTHING
                    RETURNING id
                """),
                {
                    "name": playlist_name,
                    "sid": f"skiley:{playlist_name}",
                    "cnt": len(tracks),
                },
            )
            playlist_id = r.scalar()

            if not playlist_id:
                print("    Failed to create playlist row (likely duplicate name)")
                playlists_skipped += 1
                continue

            playlists_imported += 1
            print(f"    Created playlist id={playlist_id}")

        # Process tracks
        tracks_matched = 0
        tracks_created_here = 0
        features_added = 0
        artists_created_here = 0
        albums_created_here = 0

        for pos, track_data in enumerate(tracks):
            mapped = _map_fields(track_data) if isinstance(track_data, dict) else {}
            if not mapped:
                continue

            track_uri = _normalise_uri(mapped.get("track_uri"))
            track_name = str(mapped.get("track_name", "")).strip() or "Unknown Track"
            artist_name = str(mapped.get("artist_name", "")).strip() or "Unknown Artist"
            album_name = str(mapped.get("album_name", "")).strip() or "Unknown Album"
            artist_uri = _normalise_uri(mapped.get("artist_uri"))
            album_uri = _normalise_uri(mapped.get("album_uri"))
            added_at = str(mapped.get("added_at", "")).strip() or None
            track_duration = mapped.get("track_duration")

            # ---- Resolve artist ----
            artist_id = None
            if artist_uri and artist_uri in artist_uri_to_id:
                artist_id = artist_uri_to_id[artist_uri]
            else:
                artist_key = artist_name.lower()
                if artist_key in artist_name_to_id:
                    artist_id = artist_name_to_id[artist_key]
                else:
                    # Create artist
                    artist_create_uri = artist_uri or f"local:artist:{artist_key}"
                    with sync_engine.begin() as conn:
                        r = conn.execute(
                            text("""
                                INSERT INTO artists (spotify_uri, name)
                                VALUES (:uri, :name)
                                ON CONFLICT (spotify_uri) DO UPDATE SET name = EXCLUDED.name
                                RETURNING id
                            """),
                            {"uri": artist_create_uri, "name": artist_name},
                        )
                        artist_id = r.scalar()
                    artist_uri_to_id[artist_create_uri] = artist_id
                    artist_name_to_id[artist_key] = artist_id
                    artists_created_here += 1

            # ---- Resolve album ----
            album_id = None
            if album_uri and album_uri in album_uri_to_id:
                album_id = album_uri_to_id[album_uri]
            elif album_name != "Unknown Album":
                # Try to find by name
                with sync_engine.connect() as conn:
                    r = conn.execute(
                        text("SELECT id FROM albums WHERE name = :name LIMIT 1"),
                        {"name": album_name},
                    )
                    row = r.fetchone()
                    if row:
                        album_id = row[0]
                    else:
                        album_create_uri = album_uri or f"local:album:{album_name}"
                        with sync_engine.begin() as conn:
                            r = conn.execute(
                                text("""
                                    INSERT INTO albums (spotify_uri, name)
                                    VALUES (:uri, :name)
                                    ON CONFLICT (spotify_uri) DO UPDATE SET name = EXCLUDED.name
                                    RETURNING id
                                """),
                                {"uri": album_create_uri, "name": album_name},
                            )
                            album_id = r.scalar()
                        album_uri_to_id[album_create_uri] = album_id
                        albums_created_here += 1

            # ---- Resolve / create track ----
            track_id = None
            if track_uri and track_uri in uri_to_id:
                track_id = uri_to_id[track_uri]
                tracks_matched += 1
            else:
                # Create track
                track_create_uri = (
                    track_uri or f"local:track:{playlist_name}:{pos}:{track_name}"
                )
                try:
                    with sync_engine.begin() as conn:
                        r = conn.execute(
                            text("""
                                INSERT INTO tracks (spotify_uri, name, artist_id, album_id, duration_ms)
                                VALUES (:uri, :name, :artist_id, :album_id, :duration)
                                ON CONFLICT (spotify_uri) DO UPDATE SET name = EXCLUDED.name
                                RETURNING id
                            """),
                            {
                                "uri": track_create_uri,
                                "name": track_name,
                                "artist_id": artist_id,
                                "album_id": album_id,
                                "duration": track_duration,
                            },
                        )
                        track_id = r.scalar()
                    uri_to_id[track_create_uri] = track_id
                    tracks_created_here += 1
                except Exception as e:
                    # Fallback: try to find the track that was just inserted via name
                    print(f"    ERROR creating track {track_name}: {e}")
                    with sync_engine.connect() as conn:
                        r = conn.execute(
                            text(
                                "SELECT id FROM tracks WHERE spotify_uri = :uri LIMIT 1"
                            ),
                            {"uri": track_create_uri},
                        )
                        row = r.fetchone()
                        if row:
                            track_id = row[0]
                            uri_to_id[track_create_uri] = track_id

            # ---- Add to playlist_tracks ----
            if track_id:
                try:
                    with sync_engine.begin() as conn:
                        conn.execute(
                            text("""
                                INSERT INTO playlist_tracks (playlist_id, track_id, position, added_at)
                                VALUES (:pid, :tid, :pos, :added)
                                ON CONFLICT (playlist_id, track_id, position) DO NOTHING
                            """),
                            {
                                "pid": playlist_id,
                                "tid": track_id,
                                "pos": pos,
                                "added": added_at,
                            },
                        )
                except Exception:
                    pass

                # ---- Insert audio features if track doesn't have them ----
                if track_id not in existing_features:
                    af = _extract_audio_features(mapped)
                    if af:
                        try:
                            with sync_engine.begin() as conn:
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
                                    {
                                        "tid": track_id,
                                        "danceability": af.get("danceability"),
                                        "energy": af.get("energy"),
                                        "loudness": af.get("loudness"),
                                        "speechiness": af.get("speechiness"),
                                        "acousticness": af.get("acousticness"),
                                        "instrumentalness": af.get("instrumentalness"),
                                        "liveness": af.get("liveness"),
                                        "valence": af.get("valence"),
                                        "tempo": af.get("tempo"),
                                        "key": str(af.get("key", "")),
                                        "mode": str(af.get("mode", "")),
                                        "time_signature": str(
                                            af.get("time_signature", "")
                                        ),
                                    },
                                )
                            existing_features.add(track_id)
                            features_added += 1
                        except Exception:
                            pass

            total_tracks_seen += 1
            if (pos + 1) % 1000 == 0:
                print(
                    f"    ... {pos + 1}/{len(tracks)} tracks processed "
                    f"(matched={tracks_matched}, created={tracks_created_here}, "
                    f"features={features_added})"
                )

        total_tracks_created += tracks_created_here
        total_tracks_matched += tracks_matched
        total_features_added += features_added
        total_artists_created += artists_created_here
        total_albums_created += albums_created_here

        # Update playlist track_count to reflect actual inserted count
        with sync_engine.begin() as conn:
            r = conn.execute(
                text("SELECT COUNT(*) FROM playlist_tracks WHERE playlist_id = :pid"),
                {"pid": playlist_id},
            )
            actual_count = r.scalar()
            conn.execute(
                text("UPDATE user_playlists SET track_count = :cnt WHERE id = :pid"),
                {"pid": playlist_id, "cnt": actual_count},
            )

        print(
            f"    ✓ Completed: {tracks_matched} matched, {tracks_created_here} created, "
            f"{features_added} features added"
        )

    # Summary
    elapsed = time.time() - t0
    print(f"\n{'=' * 50}")
    print(f"Done in {elapsed:.1f}s")
    print(f"  Playlists imported: {playlists_imported}")
    print(f"  Playlists skipped (dedup): {playlists_skipped}")
    print(f"  Tracks processed:   {total_tracks_seen}")
    print(f"  Tracks matched:     {total_tracks_matched}")
    print(f"  Tracks created:     {total_tracks_created}")
    print(f"  Artists created:    {total_artists_created}")
    print(f"  Albums created:     {total_albums_created}")
    print(f"  Audio features added: {total_features_added}")

    # Final counts
    if not dry_run:
        print("\nFinal DB counts:")
        with sync_engine.connect() as conn:
            for tbl in [
                "user_playlists",
                "playlist_tracks",
                "tracks",
                "track_features",
            ]:
                r = conn.execute(text(f"SELECT COUNT(*) FROM {tbl}"))
                print(f"  {tbl}: {r.scalar()}")


if __name__ == "__main__":
    main()
