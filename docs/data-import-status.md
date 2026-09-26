# Data Import Status

Last verified: **2026-09-26** against the live Cloud SQL instance
`project-a6cd5f66-cb83-4cbd-a21:europe-north2:spotify-ai-db` (PostgreSQL 17.11,
pgvector 0.8.5) through Cloud SQL Proxy on `127.0.0.1:5432`.

Method: a read-only audit of row counts, date span and audio-feature coverage,
plus `uv run python scripts/verify_import.py`.

## What the database actually holds

| Table | Rows | State |
|---|---:|---|
| `listening_history` | 239,486 | 2010-05-03 09:14:32Z → 2025-03-13 18:53:20Z (14.9 years, 7,377.2 h) |
| `tracks` | 46,276 | |
| `albums` | 23,645 | |
| `artists` | 10,741 | |
| `track_features` | 36,559 | 79.0% of tracks; 12 feature columns + 12-d `feature_vector` populated |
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

Materialized views: `daily_listening` (3,158 days), `hourly_patterns` (24 buckets),
`platform_usage` (293 platforms), `artist_affinity` (10,741 artists).

Audio-feature columns populated for 36,559 tracks: `danceability`, `energy`,
`loudness`, `speechiness`, `acousticness`, `instrumentalness`, `liveness`,
`valence`, `tempo`, `key`, `mode`, `time_signature` (+ `feature_vector`, 12-d).
Measured ranges are sane: valence 0.000–0.992 (avg 0.439), energy 0.000–1.000
(avg 0.611), tempo avg 119.1; no NULLs in the nine float columns.

## Plays per year (measured)

| Year | Rows | | Year | Rows |
|---|---:|---|---|---:|
| 2010 | 3,025 | | 2018 | 26,923 |
| 2011 | 720 | | 2019 | 39,513 |
| 2012 | 3,675 | | 2020 | 18,470 |
| 2013 | 4,161 | | 2021 | 18,241 |
| 2014 | 2,764 | | 2022 | 20,702 |
| 2015 | 199 | | 2023 | 27,802 |
| 2016 | 12,353 | | 2024 | 25,113 |
| 2017 | 32,127 | | 2025 | 3,698 (Jan–13 Mar only) |

## Gaps to close

1. **History ends 2025-03-13.** The newest export on disk is dated 2025-03-15, so
   the 2025-03 → 2026-09 span (~18 months) exists nowhere on this host — a fresh
   Spotify data export is required. Note the earlier claim of data "to 2026" was a
   query range, not stored rows (see commit `2c7a69b`).
2. **9,717 tracks (21%) still have no audio features,** carrying 35,464 of 239,486
   plays. They span every year, most heavily 2024 (4,191 tracks) and 2025 (1,347).
   The extended-streaming-history export never contained audio features; they come
   from separate Skiley-style exports that predate the newest listening. Filling
   them needs either a newer feature export or the Spotify Web API
   (`/v1/audio-features`, which requires a stored OAuth token — `spotify_tokens`
   is empty — and is unavailable to apps created after Nov 2024).

## Source exports available on disk

Located 2026-09-26 by filesystem search. Marked **imported** where the rows are now
in the database; every file below was opened and its header/row-span verified, not
assumed from a filename.

| Source | Coverage | Size | Path |
|---|---|---:|---|
| `extended_spotify_history.csv` | 2010-05-03 → 2024-05-05 — **imported** | 60 MB | `<OneDrive>/willexmen8@gmail.com - Google Drive/extended_spotify_history.csv` |
| `Streaming_History_Audio_2023-2024_14.csv` | 2023-11-09 → 2024-05-30 — **imported** (+671 new) | 3.1 MB | `<OneDrive>/willexmen8@gmail.com - Google Drive/1 backup realme x2 pro 2025/files (1)/` |
| `Streaming_History_Audio_2024-2025_15.csv` | 2024-05-30 → 2025-02-01 — **imported** (+15,782) | 3.2 MB | same directory as above |
| `Streaming_History_Audio_2025_16.csv` | 2025-02-01 → 2025-03-13 — **imported** (+2,829) | 0.6 MB | same directory as above |
| Per-era `Streaming_History_Audio_*.json` | 2010 → 2025 (same 2025-03-15 export) | ~12.7 MB each | `<OneDrive>/Videos/Spotify-echo/Spotify-echo/data/` and `…/Spotify Extended Streaming History/` |
| `merged_data_audio_features.csv` | audio features, 37,358 usable URIs — **imported** (primary) | 43 MB | `<OneDrive>/Videos/Spotify-echo/Spotify-echo/data/` |
| `Your_extended_history_file_with_audio_features.csv` | history + features, 5,991 usable URIs — **imported** | 102 MB | `<OneDrive>/willexmen8@gmail.com - Google Drive/1 backup realme x2 pro 2025/` (6 copies found) |
| `cleaned_spotify_history_with_all_data.csv` | history + features, 5,991 usable URIs — **imported** | 12.8 MB | `<OneDrive>/willexmen8@gmail.com - Google Drive/1 backup realme x2 pro 2025/` |
| `df_missing_audio_features.csv` | *no* usable feature rows (all blank) — **rejected after inspection** | 14 MB | same directory as above |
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
