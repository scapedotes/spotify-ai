#!/usr/bin/env python3
"""Import playlists, saved tracks/albums/artists from account data zip.

Reads Full_music-account_spotify.zip → Playlist*.json + YourLibrary.json
Creates tables if not present, imports all data via SQLAlchemy bulk insert.
"""

import json
import sys
import time
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from spotify_ai.db.session import sync_engine as engine
from sqlalchemy import text


def ensure_tables(conn) -> None:
    """Create target tables if they don't exist."""
    conn.execute(
        text("""
        CREATE TABLE IF NOT EXISTS user_playlists (
            id SERIAL PRIMARY KEY,
            spotify_id TEXT UNIQUE,
            name TEXT NOT NULL,
            description TEXT,
            last_modified DATE,
            track_count INTEGER DEFAULT 0,
            total_duration_ms BIGINT DEFAULT 0,
            created_at TIMESTAMP DEFAULT NOW()
        )
    """)
    )
    conn.execute(
        text("""
        CREATE TABLE IF NOT EXISTS playlist_tracks (
            id BIGSERIAL PRIMARY KEY,
            playlist_id INTEGER NOT NULL REFERENCES user_playlists(id) ON DELETE CASCADE,
            track_id INTEGER REFERENCES tracks(id) ON DELETE SET NULL,
            position INTEGER NOT NULL,
            added_at TIMESTAMP,
            added_by TEXT,
            UNIQUE (playlist_id, track_id, position)
        )
    """)
    )
    conn.execute(
        text("""
        CREATE TABLE IF NOT EXISTS saved_tracks (
            id BIGSERIAL PRIMARY KEY,
            track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
            added_at TIMESTAMP,
            position INTEGER,
            UNIQUE (track_id)
        )
    """)
    )
    conn.execute(
        text("""
        CREATE TABLE IF NOT EXISTS saved_albums (
            id BIGSERIAL PRIMARY KEY,
            album_id INTEGER NOT NULL REFERENCES albums(id) ON DELETE CASCADE,
            added_at TIMESTAMP,
            UNIQUE (album_id)
        )
    """)
    )
    conn.execute(
        text("""
        CREATE TABLE IF NOT EXISTS followed_artists (
            id BIGSERIAL PRIMARY KEY,
            artist_id INTEGER NOT NULL REFERENCES artists(id) ON DELETE CASCADE,
            added_at TIMESTAMP,
            UNIQUE (artist_id)
        )
    """)
    )
    # Create indexes for performance
    conn.execute(
        text("""
        CREATE INDEX IF NOT EXISTS ix_playlist_tracks_playlist_id
        ON playlist_tracks(playlist_id)
    """)
    )
    conn.execute(
        text("""
        CREATE INDEX IF NOT EXISTS ix_playlist_tracks_track_id
        ON playlist_tracks(track_id)
    """)
    )


def import_playlists(zf: zipfile.ZipFile) -> dict[str, int]:
    """Import all playlists from Playlist*.json files."""
    stats = {"playlists": 0, "tracks": 0, "skipped_no_track": 0}

    with engine.begin() as conn:
        ensure_tables(conn)

        # Resolve track URIs to IDs once
        r = conn.execute(text("SELECT spotify_uri, id FROM tracks"))
        uri_to_tid: dict[str, int] = dict(r.fetchall())

    for name in sorted(zf.namelist()):
        if not name.startswith("Spotify Account Data/Playlist") or not name.endswith(
            ".json"
        ):
            continue
        data = json.loads(zf.read(name))
        playlists = data.get("playlists", [])

        for pl in playlists:
            pl_name = pl.get("name", "Unnamed")
            pl_id = f"local:playlist:{hash(pl_name + name) % 10**15}"
            items = pl.get("items", [])

            with engine.begin() as conn:
                # Insert playlist
                r = conn.execute(
                    text("""
                        INSERT INTO user_playlists (spotify_id, name, last_modified, track_count)
                        VALUES (:sid, :name, :lm, :cnt)
                        ON CONFLICT (spotify_id) DO UPDATE SET
                            name = EXCLUDED.name,
                            track_count = EXCLUDED.track_count
                        RETURNING id
                    """),
                    {
                        "sid": pl_id,
                        "name": pl_name,
                        "lm": pl.get("lastModifiedDate"),
                        "cnt": len(items),
                    },
                )
                pl_db_id = r.scalar()

                # Insert playlist tracks
                track_inserted = 0
                for pos, item in enumerate(items):
                    track_item = item.get("track", {})
                    uri = track_item.get("trackUri", "")
                    tid = uri_to_tid.get(uri)

                    if tid is None:
                        stats["skipped_no_track"] += 1
                        continue

                    try:
                        conn.execute(
                            text("""
                                INSERT INTO playlist_tracks
                                    (playlist_id, track_id, position)
                                VALUES (:pid, :tid, :pos)
                                ON CONFLICT (playlist_id, track_id, position) DO NOTHING
                            """),
                            {"pid": pl_db_id, "tid": tid, "pos": pos},
                        )
                        track_inserted += 1
                    except Exception:
                        pass

                stats["tracks"] += track_inserted
                stats["playlists"] += 1

            if stats["playlists"] % 100 == 0:
                print(
                    f"  ... {stats['playlists']} playlists, {stats['tracks']} tracks",
                    flush=True,
                )

    return stats


def import_library(zf: zipfile.ZipFile) -> dict[str, int]:
    """Import saved tracks, albums, and artists from YourLibrary.json."""
    stats: dict[str, int] = {
        "saved_tracks": 0,
        "saved_albums": 0,
        "followed_artists": 0,
    }
    data = json.loads(zf.read("Spotify Account Data/YourLibrary.json"))

    with engine.begin() as conn:
        # Resolve URIs
        r = conn.execute(text("SELECT spotify_uri, id FROM tracks"))
        track_map: dict[str, int] = dict(r.fetchall())
        r = conn.execute(text("SELECT spotify_uri, id FROM albums"))
        album_map: dict[str, int] = dict(r.fetchall())
        r = conn.execute(text("SELECT spotify_uri, id FROM artists"))
        artist_map: dict[str, int] = dict(r.fetchall())

    # Saved tracks
    tracks = data.get("tracks", [])
    for item in tracks:
        uri = item.get("uri", "")
        added = item.get("addedAt", "")
        tid = track_map.get(uri)
        if tid is None:
            continue
        try:
            with engine.begin() as conn:
                conn.execute(
                    text("""
                        INSERT INTO saved_tracks (track_id, added_at)
                        VALUES (:tid, :added)
                        ON CONFLICT (track_id) DO NOTHING
                    """),
                    {"tid": tid, "added": added or None},
                )
                stats["saved_tracks"] += 1
        except Exception:
            pass

    # Saved albums
    albums = data.get("albums", [])
    for item in albums:
        uri = item.get("uri", "")
        added = item.get("addedAt", "")
        aid = album_map.get(uri)
        if aid is None:
            continue
        try:
            with engine.begin() as conn:
                conn.execute(
                    text("""
                        INSERT INTO saved_albums (album_id, added_at)
                        VALUES (:aid, :added)
                        ON CONFLICT (album_id) DO NOTHING
                    """),
                    {"aid": aid, "added": added or None},
                )
                stats["saved_albums"] += 1
        except Exception:
            pass

    # Followed artists
    artists = data.get("artists", [])
    for item in artists:
        uri = item.get("uri", "")
        aid = artist_map.get(uri)
        if aid is None:
            continue
        try:
            with engine.begin() as conn:
                conn.execute(
                    text("""
                        INSERT INTO followed_artists (artist_id)
                        VALUES (:aid)
                        ON CONFLICT (artist_id) DO NOTHING
                    """),
                    {"aid": aid},
                )
                stats["followed_artists"] += 1
        except Exception:
            pass

    # Also import Follow.json for any followed users
    try:
        follow_data = json.loads(zf.read("Spotify Account Data/Follow.json"))
        following = follow_data.get("userIsFollowing", [])
        # Store as a simple table
        with engine.begin() as conn:
            conn.execute(
                text("""
                CREATE TABLE IF NOT EXISTS followed_users (
                    id SERIAL PRIMARY KEY,
                    username TEXT UNIQUE
                )
            """)
            )
            for username in following:
                conn.execute(
                    text("""
                        INSERT INTO followed_users (username)
                        VALUES (:u)
                        ON CONFLICT (username) DO NOTHING
                    """),
                    {"u": username},
                )
        stats["followed_users"] = len(following)
    except Exception:
        pass

    return stats


def main() -> None:
    t0 = time.time()
    zf = zipfile.ZipFile("Full_music-account_spotify.zip")

    print("=== Importing Playlists ===")
    pl_stats = import_playlists(zf)
    print(f"  Playlists: {pl_stats['playlists']}")
    print(f"  Tracks: {pl_stats['tracks']}")
    print(f"  Skipped (no track match): {pl_stats['skipped_no_track']}")

    print("\n=== Importing Library ===")
    lib_stats = import_library(zf)
    print(f"  Saved tracks: {lib_stats['saved_tracks']}")
    print(f"  Saved albums: {lib_stats['saved_albums']}")
    print(f"  Followed artists: {lib_stats['followed_artists']}")

    print(f"\nDone in {time.time() - t0:.1f}s")

    # Final counts
    with engine.connect() as conn:
        for tbl in [
            "user_playlists",
            "playlist_tracks",
            "saved_tracks",
            "saved_albums",
            "followed_artists",
            "followed_users",
        ]:
            r = conn.execute(text(f"SELECT count(*) FROM {tbl}"))
            print(f"  {tbl}: {r.scalar()}")


if __name__ == "__main__":
    main()
