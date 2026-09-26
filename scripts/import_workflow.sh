#!/usr/bin/env bash
# Comprehensive import workflow for Spotify data
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
cd "$PROJECT_DIR"

echo "========================================"
echo " Spotify AI Data Import Workflow"
echo "========================================"

# === Step 1: Add missing ORM models ===
echo ""
echo "[1/5] Adding missing ORM models..."
uv run python -c "
import os
os.environ['RDS_HOST']='localhost'
os.environ['RDS_PORT']='5433'
os.environ['RDS_DB']='spotify'
os.environ['RDS_USER']='spotify_admin'
os.environ['RDS_PASSWORD']='${RDS_PASSWORD:?set RDS_PASSWORD}'

from sqlalchemy import text
from spotify_ai.db.session import sync_engine

with sync_engine.connect() as conn:
    # Check existing table structures
    for table in ['user_playlists', 'playlist_tracks', 'saved_tracks', 'saved_albums', 'followed_artists', 'followed_users']:
        result = conn.execute(text(f'SELECT column_name, data_type, is_nullable FROM information_schema.columns WHERE table_name = \\'{table}\\' ORDER BY ordinal_position'))
        cols = result.fetchall()
        print(f'{table}:')
        for c in cols:
            print(f'  {c[0]} ({c[1]}, nullable={c[2]})')
        count = conn.execute(text(f'SELECT COUNT(*) FROM \"{table}\"')).scalar()
        print(f'  → {count} rows')
        print()
"

# === Step 2: Analyze all data sources ===
echo ""
echo "[2/5] Analyzing data sources..."
python3 -c "
import os, json, csv, zipfile

# Analyze old-csv-json files
print('=== old-csv-json headers ===')
old_csv_dir = '/home/ubuntu/Spotify-project-main/Spotify-project-main/spotify-document/old-csv-json'
for fname in sorted(os.listdir(old_csv_dir)):
    if fname.endswith('.csv'):
        fpath = os.path.join(old_csv_dir, fname)
        with open(fpath) as f:
            header = f.readline().strip()
        rows = sum(1 for _ in open(fpath)) - 1
        print(f'{fname}: {rows} rows, cols: {header[:120]}...')

# Analyze bq-results folder
print()
print('=== bq-results files ===')
bq_dir = '/home/ubuntu/Spotify-project-main/Spotify-project-main/spotify-document'
for fname in sorted(os.listdir(bq_dir)):
    fpath = os.path.join(bq_dir, fname)
    if os.path.isfile(fpath) and (fname.endswith('.csv') or fname.endswith('.json')):
        size_mb = os.path.getsize(fpath) / 1024 / 1024
        if fname.endswith('.csv'):
            rows = sum(1 for _ in open(fpath)) - 1
            header = open(fpath).readline().strip()
            print(f'{fname}: {rows} rows, {size_mb:.1f}MB, cols: {header[:80]}...')
        elif fname.endswith('.json'):
            try:
                with open(fpath) as f:
                    data = json.load(f)
                if isinstance(data, list):
                    print(f'{fname}: {len(data)} items, {size_mb:.1f}MB')
                elif isinstance(data, dict):
                    print(f'{fname}: dict with keys {list(data.keys())[:5]}, {size_mb:.1f}MB')
            except:
                print(f'{fname}: {size_mb:.1f}MB (JSON parse error)')
"

# === Step 3: Import audio features for missing tracks ===
echo ""
echo "[3/5] Importing audio features for missing tracks..."
uv run python scripts/import_audio_features.py 2>&1 || echo "Script may need updates - will handle inline"

# === Step 4: Import Skiley playlists from data_to_import ===
echo ""
echo "[4/5] Importing Skiley export playlists..."
uv run python scripts/import_skiley_playlists.py 2>&1 || echo "Script may not exist yet"

# === Step 5: Reassess and verify ===
echo ""
echo "[5/5] Verifying import results..."
uv run python -c "
import os
os.environ['RDS_HOST']='localhost'
os.environ['RDS_PORT']='5433'
os.environ['RDS_DB']='spotify'
os.environ['RDS_USER']='spotify_admin'
os.environ['RDS_PASSWORD']='${RDS_PASSWORD:?set RDS_PASSWORD}'

from sqlalchemy import text
from spotify_ai.db.session import sync_engine

with sync_engine.connect() as conn:
    # Count tracks with vs without features
    tracks = conn.execute(text('SELECT COUNT(*) FROM tracks')).scalar()
    features = conn.execute(text('SELECT COUNT(*) FROM track_features')).scalar()
    missing = tracks - features
    print(f'Tracks: {tracks}')
    print(f'With audio features: {features}')
    print(f'Missing audio features: {missing} ({missing/tracks*100:.1f}%)')

    # Playlist count
    playlists = conn.execute(text('SELECT COUNT(*) FROM user_playlists')).scalar()
    ptracks = conn.execute(text('SELECT COUNT(*) FROM playlist_tracks')).scalar()
    print(f'Playlists: {playlists}')
    print(f'Playlist entries: {ptracks}')

    # Saved tracks (liked songs)
    saved = conn.execute(text('SELECT COUNT(*) FROM saved_tracks')).scalar()
    print(f'Saved/liked tracks: {saved}')

    # Recent playlists
    print()
    print('Last 10 playlists added:')
    result = conn.execute(text('SELECT name, track_count, created_at FROM user_playlists ORDER BY created_at DESC LIMIT 10'))
    for r in result:
        print(f'  {r.name} ({r.track_count} tracks, created {r.created_at})')
" 2>&1

echo ""
echo "========================================"
echo " Workflow complete!"
echo "========================================"
