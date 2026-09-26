# Data Import Status

Last verified: **2026-09-26** against the live Cloud SQL instance
`project-a6cd5f66-cb83-4cbd-a21:europe-north2:spotify-ai-db` (PostgreSQL 17.11,
pgvector 0.8.5) through Cloud SQL Proxy on `127.0.0.1:5432`.

Method: a read-only audit of row counts, date span and audio-feature coverage,
plus `uv run python scripts/verify_import.py`.

## What the database actually holds

| Table | Rows | State |
|---|---:|---|
| `listening_history` | 220,204 | 2010-05-03 09:14:32Z → 2024-05-05 14:17:43Z |
| `tracks` | 42,707 | |
| `albums` | 21,683 | |
| `artists` | 9,919 | |
| `track_features` | **0** | table has all 12 feature columns — no rows |
| `semantic_vibe_vectors` | 0 | |
| `conversation_memory` | 0 | |
| `cultural_references` | 0 | |
| `enrichment_jobs` | 0 | |
| `user_playlists` | 0 | |
| `playlist_tracks` | 0 | |
| `saved_tracks` | 0 | |
| `saved_albums` | 0 | |
| `followed_artists` | 0 | |
| `followed_users` | 0 | |

Materialized views: `daily_listening` (2,902 days), `hourly_patterns`
(6,891 hours), `platform_usage` (293 platforms), `artist_affinity`
(9,919 artists).

Audio-feature columns present but empty: `danceability`, `energy`, `loudness`,
`speechiness`, `acousticness`, `instrumentalness`, `liveness`, `valence`,
`tempo`, `key`, `mode`, `time_signature` (+ `feature_vector`, 12-d).

## Plays per year (measured)

| Year | Rows | | Year | Rows |
|---|---:|---|---|---:|
| 2010 | 3,025 | | 2018 | 26,923 |
| 2011 | 720 | | 2019 | 39,513 |
| 2012 | 3,675 | | 2020 | 18,470 |
| 2013 | 4,161 | | 2021 | 18,241 |
| 2014 | 2,764 | | 2022 | 20,702 |
| 2015 | 199 | | 2023 | 27,802 |
| 2016 | 12,353 | | 2024 | 9,529 (Jan–May only) |
| 2017 | 32,127 | | | |

## Gaps to close

1. **History ends 2024-05-05.** Nothing from 2024-05-06 onward is loaded, so
   "recent" queries return empty by construction rather than by bug.
2. **`track_features` is empty.** No audio features, so `valence`/`energy`-style
   analysis, the 12-d `feature_vector`, the vibe quiz and feature-based
   similarity all have nothing to read.

## Source exports available on disk

Located 2026-09-26 by filesystem search. The first entry is the export that
produced the 220,204 loaded rows; the per-year files after it carry the missing
span.

| Source | Coverage | Size | Path |
|---|---|---:|---|
| `extended_spotify_history.csv` | 2010-05-03 → 2024-05-05 | 60 MB | `<OneDrive>/willexmen8@gmail.com - Google Drive/extended_spotify_history.csv` |
| `Streaming_History_Audio_2024-2025_15.csv` | 2024-05-30 → 2025-02-01 | 3.2 MB | `<OneDrive>/willexmen8@gmail.com - Google Drive/1 backup realme x2 pro 2025/files (1)/` |
| `Streaming_History_Audio_2025_16.csv` | 2025-02-01 → 2025-03-13 | 0.6 MB | same directory as above |
| Per-era `Streaming_History_Audio_*.json` | 2010 → 2025 | ~12.7 MB each | `<OneDrive>/Videos/Spotify-echo/Spotify-echo/data/` |
| `Your_extended_history_file_with_audio_features.csv` | history + audio features | 102 MB | `<OneDrive>/willexmen8@gmail.com - Google Drive/1 backup realme x2 pro 2025/` (6 copies found) |
| `merged_data_audio_features.csv` | audio features | 43 MB | `<OneDrive>/Videos/Spotify-echo/Spotify-echo/data/` |
| `cleaned_spotify_history_with_all_data.csv` | history + features | 12.8 MB | `<OneDrive>/willexmen8@gmail.com - Google Drive/1 backup realme x2 pro 2025/` |
| `df_missing_audio_features.csv` | rows to backfill | 14 MB | same directory as above |
| `Spotify-project-backup.zip` | previous project snapshot | — | `<OneDrive - lunaclone.me>/Documents/Backups & Archives/Archives/` |
| `my_spotify_data*.zip` | account export (+ `YourLibrary.json`) | — | `<OneDrive>/willexmen8@gmail.com - Google Drive/1 backup realme x2 pro 2025/` |

`<OneDrive>` = `/mnt/c/Users/primo/OneDrive`;
`<OneDrive - lunaclone.me>` = `/mnt/c/Users/primo/OneDrive - lunaclone.me`.

## Historical (stale) figures — do not cite

An earlier revision of this document reported 305,657 `listening_history` rows
spanning 2009–2026 with 80,171 `track_features`, 653,494 `playlist_tracks`,
1,775 `user_playlists` and non-zero `saved_*` tables. Those numbers describe an
earlier, larger database that is **not** the instance this application is
deployed against, and no export named `full_spotify_extended.zip` (282,972
records, referenced by that revision) exists anywhere on this host. Treat
everything in this section as unverified.

## Next steps

1. Locate or rebuild the export covering 2024-05-06 → 2026 and import it with
   `scripts/import_extended_csv.py` (idempotent; skips duplicate
   `(ts, track_id, ms_played)` triples).
2. Backfill audio features with `scripts/import_audio_features.py` (Spotify API,
   needs a live broker token) and `scripts/fill_missing_audio_features.py`
   (offline CSV/JSON matching by track URI → ISRC → name+artist).
3. Verify coverage with `scripts/verify_import.py`, then re-run the vibe-vector
   and memory enrichment stages.
