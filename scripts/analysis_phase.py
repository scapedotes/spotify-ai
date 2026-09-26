#!/usr/bin/env python3
"""Phase 1: Analyze all data sources and determine what needs importing."""

import json
import zipfile
import csv
import datetime
import sys
import os
from collections import defaultdict

sys.path.insert(0, "src")
from spotify_ai.db.session import sync_engine
from sqlalchemy import text

out = []

with sync_engine.connect() as conn:
    r = conn.execute(text("SELECT min(ts), max(ts) FROM listening_history"))
    min_ts, max_ts = r.fetchone()
    out.append(f"DB listening_history: count=280328, min={min_ts}, max={max_ts}")

    r = conn.execute(text("SELECT spotify_uri FROM tracks"))
    db_track_uris = set(r.scalars().all())
    out.append(f"DB track URIs: {len(db_track_uris)}")

    # Find tracks without features
    r = conn.execute(
        text(
            "SELECT t.spotify_uri FROM tracks t LEFT JOIN track_features tf ON tf.track_id = t.id WHERE tf.track_id IS NULL"
        )
    )
    no_features = set(r.scalars().all())
    out.append(f"Tracks without features: {len(no_features)}")

    # Recent entries
    r = conn.execute(text("SELECT ts FROM listening_history ORDER BY ts DESC LIMIT 3"))
    out.append(f"Last 3 DB entries: {[str(x[0]) for x in r.fetchall()]}")

print("\n=== DB State ===")
print("\n".join(out))

# 2. Analyze extended zip
print("\n=== Extended Zip Analysis ===")
zf = zipfile.ZipFile("/home/ubuntu/spotify-ai/full_spotify_extended.zip")
new_rows = 0
pre_db_rows = 0
total_rows = 0
uri_counts = defaultdict(int)

new_entries = []
for name in sorted(zf.namelist()):
    if not name.endswith(".json") or name.endswith("/") or "ReadMe" in name:
        continue
    data = json.loads(zf.read(name))
    total_rows += len(data)
    for row in data:
        ts_str = row.get("ts", "")
        if ts_str:
            try:
                ts_str_clean = ts_str.replace("Z", "+00:00")
                ts = datetime.datetime.fromisoformat(ts_str_clean)
            except Exception:
                continue
            uri = row.get("spotify_track_uri", "") or ""
            if uri and uri.startswith("spotify:track:"):
                uri_counts["with_uri"] += 1
                if ts > max_ts:
                    new_entries.append(row)
                    new_rows += 1
                elif ts < min_ts:
                    pre_db_rows += 1
            else:
                uri_counts["no_uri"] += 1

print(f"Extended zip total rows: {total_rows}")
print(f"Rows with track URI: {uri_counts['with_uri']}")
print(f"Rows without track URI (podcasts/etc): {uri_counts['no_uri']}")
print(f"New entries after DB max ({max_ts}): {new_rows}")
print(f"Entries before DB min ({min_ts}): {pre_db_rows}")

# 3. Analyze account zip streaming
print("\n=== Account Zip Streaming History ===")
azf = zipfile.ZipFile("/home/ubuntu/spotify-ai/Full_music-account_spotify.zip")
account_total = 0
account_new = 0
account_pre = 0
for name in [
    "StreamingHistory_music_0.json",
    "StreamingHistory_music_1.json",
    "StreamingHistory_music_2.json",
]:
    data = json.loads(azf.read(f"Spotify Account Data/{name}"))
    account_total += len(data)
    for row in data:
        end_time = row.get("endTime", "")
        if end_time:
            try:
                ts = datetime.datetime.strptime(end_time, "%Y-%m-%d %H:%M")
                ts = ts.replace(tzinfo=datetime.timezone.utc)
            except Exception:
                continue
            if ts > max_ts:
                account_new += 1
            elif ts < min_ts:
                account_pre += 1

print(f"Account zip streaming total: {account_total}")
print(f"Account new after {max_ts}: {account_new}")
print(f"Account before {min_ts}: {account_pre}")

# 4. Count playlists
print("\n=== Playlist Data ===")
total_playlists = 0
total_playlist_tracks = 0
for name in azf.namelist():
    if "Playlist" in name and name.endswith(".json"):
        data = json.loads(azf.read(name))
        plists = data.get("playlists", [])
        total_playlists += len(plists)
        for p in plists:
            total_playlist_tracks += len(p.get("items", []))

print(f"Total playlists: {total_playlists}")
print(f"Total playlist tracks: {total_playlist_tracks}")

# 5. Library data
lib = json.loads(azf.read("Spotify Account Data/YourLibrary.json"))
print(f"Saved tracks: {len(lib.get('tracks', []))}")
print(f"Saved albums: {len(lib.get('albums', []))}")
print(f"Followed artists: {len(lib.get('artists', []))}")

# 6. Audio features in reference CSVs
print("\n=== Audio Features in Reference CSVs ===")
ref_dir = "/home/ubuntu/Spotify-project-main/Spotify-project-main/spotify-document/old-csv-json"
af_path = os.path.join(ref_dir, "merged_data_audio_features.csv")
af_count = 0
af_with_features = 0
af_uris = set()
with open(af_path) as f:
    reader = csv.DictReader(f)
    for row in reader:
        af_count += 1
        if row.get("Danceability", ""):
            af_with_features += 1
        uri = row.get("Track URI", "")
        if uri:
            af_uris.add(uri)
print(f"Merged audio features rows: {af_count}")
print(f"Rows with danceability: {af_with_features}")
print(f"Unique track URIs: {len(af_uris)}")

# Check how many of those URIs are in DB without features
missing_feature_uris = af_uris & no_features
print(f"Track URIs from CSV that need features: {len(missing_feature_uris)}")

# Also check extended CSV
extended_af_path = os.path.join(
    ref_dir, "Copy of Your Extended History With Audio Features (1).csv"
)
eaf_count = 0
eaf_uris = set()
with open(extended_af_path) as f:
    reader = csv.DictReader(f)
    for row in reader:
        eaf_count += 1
        uri = row.get("spotify_track_uri", "")
        if uri:
            eaf_uris.add(uri)
print(f"\nExtended audio features CSV: {eaf_count} rows, {len(eaf_uris)} unique URIs")

# Overlap check
overlap = af_uris & eaf_uris
print(f"Overlap between merged and extended CSVs: {len(overlap)}")
missing_feature_e_uris = eaf_uris & no_features
print(
    f"Extended CSV URIs that need features: {len(missing_feature_e_uris)} (some DB tracks may already have features)"
)

print("\n=== FINAL SUMMARY ===")
print("NEW LISTENING HISTORY:")
print(f"  From extended zip (post {max_ts}): ~{new_rows}")
print(f"  Account zip unique new: ~{account_new}")
all_new = new_rows + account_new
# Account zip might fully overlap with extended zip, so be conservative
print(f"  Estimated total new: ~{all_new}")
print("\nAUDIO FEATURES:")
print(f"  Tracks without features: {len(no_features)}")
print(f"  Could fill from merged CSV: {len(missing_feature_uris)}")
print(f"  Could fill from extended CSV: {len(missing_feature_e_uris)}")
print("\nPLAYLISTS:")
print(f"  Playlists to create: {total_playlists}")
print(f"  Playlist tracks to import: {total_playlist_tracks}")
print("\nLIBRARY:")
print(f"  Saved tracks: {len(lib.get('tracks', []))}")
print(f"  Saved albums: {len(lib.get('albums', []))}")
print(f"  Followed artists: {len(lib.get('artists', []))}")
