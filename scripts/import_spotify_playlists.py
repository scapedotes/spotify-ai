#!/usr/bin/env python3
"""Import Spotify Playlist*.json files from Full_music-account_spotify.zip.

Dedup by playlist name + track_count against existing user_playlists.
First occurrence of each playlist name wins (earliest file in ZIP).
"""

import json
import os
import sys
import time
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

os.environ.setdefault("RDS_HOST", "localhost")
os.environ.setdefault("RDS_PORT", "5433")
os.environ.setdefault("RDS_DB", "spotify")
os.environ.setdefault("RDS_USER", "")
os.environ.setdefault("RDS_PASSWORD", "")
os.environ.setdefault("CLOUD_PROVIDER", "aws")

from sqlalchemy import text
from spotify_ai.db.session import sync_engine

ZIP_PATH = Path("/home/ubuntu/spotify-ai/Full_music-account_spotify.zip")


def _normalise_uri(uri: str) -> str:
    s = uri.strip()
    if s.startswith("spotify:track:"):
        return s
    if s.startswith("https://open.spotify.com/track/"):
        return "spotify:track:" + s.split("/")[-1].split("?")[0]
    if len(s) == 22 and s.isalnum():
        return f"spotify:track:{s}"
    return s


def main() -> None:
    t0 = time.time()

    if not ZIP_PATH.exists():
        print(f"ZIP not found: {ZIP_PATH}")
        sys.exit(1)

    conn = sync_engine.connect()

    # 1. Build URI → track_id lookup
    print("Building URI lookup...")
    uri_rows = conn.execute(
        text("SELECT id, spotify_uri FROM tracks WHERE spotify_uri IS NOT NULL")
    ).all()
    uri_to_id: dict[str, int] = {}
    for row in uri_rows:
        uri_to_id[row.spotify_uri] = row.id
        short = row.spotify_uri.replace("spotify:track:", "")
        uri_to_id[short] = row.id
    print(f"  {len(uri_rows):,} track URIs indexed")

    # 2. Load existing playlist (name, track_count) → id
    print("Loading existing playlists...")
    existing_rows = conn.execute(
        text("SELECT id, name, track_count FROM user_playlists")
    ).all()
    existing_pairs: dict[tuple[str, int], int] = {}
    for row in existing_rows:
        existing_pairs[(row.name, row.track_count)] = row.id
    print(f"  {len(existing_pairs):,} existing playlists (unique name+track_count)")

    # 3. Read all playlists from ZIP
    print("Reading playlists from ZIP...")
    playlist_files = sorted(
        [
            f
            for f in zipfile.ZipFile(ZIP_PATH).namelist()
            if "Playlist" in f and f.endswith(".json")
        ]
    )

    new_playlists: list[dict] = []
    seen_names: set[str] = set()
    skipped_dup = 0
    skipped_exists = 0

    with zipfile.ZipFile(ZIP_PATH) as zf:
        for fname in playlist_files:
            with zf.open(fname) as f:
                data = json.loads(f.read())

            for pl in data.get("playlists", []):
                name = pl["name"]
                items = pl.get("items", [])

                # Extract track URIs
                track_uris: list[str] = []
                for item in items:
                    if isinstance(item, dict):
                        track = item.get("track")
                        if track and isinstance(track, dict):
                            uri = track.get("trackUri", "")
                            if uri:
                                track_uris.append(uri)

                track_count = len(track_uris)
                key = (name, track_count)

                if key in existing_pairs:
                    skipped_exists += 1
                    continue
                if name in seen_names:
                    skipped_dup += 1
                    continue

                seen_names.add(name)
                matched_tids: list[int] = []
                for uri in track_uris:
                    norm = _normalise_uri(uri)
                    tid = uri_to_id.get(norm)
                    if tid is None:
                        tid = uri_to_id.get(norm.replace("spotify:track:", ""))
                    if tid:
                        matched_tids.append(tid)

                if matched_tids:
                    new_playlists.append(
                        {
                            "name": name,
                            "track_count": track_count,
                            "track_ids": matched_tids,
                            "num_matched": len(matched_tids),
                        }
                    )

    print(f"  {skipped_exists:,} skipped (already in DB)")
    print(f"  {skipped_dup:,} skipped (duplicate name in ZIP)")
    print(f"  {len(new_playlists):,} new playlists to import")

    # 4. Insert new playlists + track entries
    total_playlists_inserted = 0
    total_tracks_inserted = 0

    with sync_engine.begin() as txn:
        for pl in new_playlists:
            result = txn.execute(
                text("""
                    INSERT INTO user_playlists (name, track_count)
                    VALUES (:name, :track_count)
                    RETURNING id
                """),
                {"name": pl["name"], "track_count": pl["track_count"]},
            )
            playlist_id = result.scalar_one()

            batch = [
                {"playlist_id": playlist_id, "track_id": tid, "position": pos}
                for pos, tid in enumerate(pl["track_ids"])
            ]
            for i in range(0, len(batch), 500):
                chunk = batch[i : i + 500]
                txn.execute(
                    text("""
                        INSERT INTO playlist_tracks (playlist_id, track_id, position)
                        VALUES (:playlist_id, :track_id, :position)
                        ON CONFLICT DO NOTHING
                    """),
                    chunk,
                )

            total_playlists_inserted += 1
            total_tracks_inserted += len(pl["track_ids"])

    elapsed = time.time() - t0
    print("\n=== Done ===")
    print(f"Playlists inserted: {total_playlists_inserted:,}")
    print(f"Playlist tracks inserted: {total_tracks_inserted:,}")
    print(f"Time: {elapsed:.1f}s")


if __name__ == "__main__":
    main()
