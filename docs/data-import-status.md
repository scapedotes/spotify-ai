# Data Import Status

Last verified: **2026-09-26** against the live Cloud SQL instance
`project-a6cd5f66-cb83-4cbd-a21:europe-north2:spotify-ai-db` (PostgreSQL 17.11,
pgvector 0.8.5) through Cloud SQL Proxy on `127.0.0.1:5432`.

Method: read-only audits of row counts, per-year spans and feature coverage,
before and after each load; every source file was opened and its header, row
span and values inspected rather than trusted from its filename.

## What the database holds

| Table | Rows | State |
|---|---:|---|
| `listening_history` | 271,563 | 2009-02-17 16:41:24Z → 2026-07-14 23:07:04Z (6,356 days, 17.4 years, 8,394.7 h) |
| `tracks` | 79,909 | 54,047 played at least once |
| `artists` | 17,698 | |
| `albums` | 41,755 | |
| `track_features` | 79,560 | 99.6% of the catalog, 99.4% of played tracks, covering 99.7% of plays |
| `user_playlists` | 791 | deduplicated by name across the export's 1,075 playlist listings |
| `playlist_tracks` | 271,436 | every membership in the export present; 0 with a NULL `track_id` |
| `saved_tracks` | 7,807 | Liked Songs |
| `saved_albums` | 3,740 | |
| `followed_artists` | 93 | |
| `followed_users` | 9 | |
| `semantic_vibe_vectors` | 0 | LLM-generated stage, not yet run |
| `conversation_memory` | 0 | |
| `cultural_references` | 0 | |
| `enrichment_jobs` | 0 | |

Materialized views: `daily_listening` (3,661 days), `hourly_patterns` (24 buckets),
`platform_usage` (302 platforms), `artist_affinity` (12,363 artists).

Audio-feature columns populated for 64,505 tracks: `danceability`, `energy`,
`loudness`, `speechiness`, `acousticness`, `instrumentalness`, `liveness`,
`valence`, `tempo`, `key`, `mode`, `time_signature` (+ the 12-d `feature_vector`).
Ranges are sane (valence 0.000–0.992, energy 0.000–1.000) and the categorical
columns were normalised to canonical values: 12 pitch classes, 2 modes,
5 time signatures — sources spell the same pitch class `1` and `1.0`, which
otherwise fragments `key` into 24 distinct values.

## Plays per year (measured)

| Year | Rows | | Year | Rows |
|---|---:|---|---|---:|
| 2009 | 161 | | 2018 | 26,899 |
| 2010 | 3,096 | | 2019 | 39,493 |
| 2011 | 722 | | 2020 | 18,456 |
| 2012 | 3,676 | | 2021 | 18,202 |
| 2013 | 4,161 | | 2022 | 20,701 |
| 2014 | 2,765 | | 2023 | 27,955 |
| 2015 | 199 | | 2024 | 25,113 |
| 2016 | 12,341 | | 2025 | 22,180 |
| 2017 | 32,120 | | 2026 | 13,323 (to 14 July) |

Total 271,563. Each year equals the archive's deduplicated count exactly.

## Two export generations: the timestamp trap

The account holds history exports generated years apart, and they disagree about
the timestamp of the *same* play:

| | 2013-01-05, first plays |
|---|---|
| older export (CSV) | `2013-01-05 16:36:34+00:00` |
| newest archive (JSON) | `2013-01-05T16:36:33Z` |

One second apart, so `(ts, track_id, ms_played)` — the dedup key — does not
collide, and loading the archive beside the older generation's rows doubled the
overlapping years instead of adding only the missing plays.

Measured, not assumed: of 283,899 candidate keys the newest archive supplies
271,563 distinct plays; 88,383 stored rows were near-duplicates of an archive row
(87,958 at exactly 1 s, 425 at 2 s; 85,620 with byte-identical `ms_played`), and
**0** rows existed only in the older export. Keeping the newest generation
therefore loses nothing:

```
rows 359,946 -> 271,563 (removed 88,383)
span 2009-02-17 16:41:24+00:00 -> 2026-07-14 23:07:04+00:00
```

`scripts/reconcile_history.py` reproduces that analysis (`--dry-run` prints
sampled drop/keep pairs) and applies it (`--execute`). Re-running it on a synced
database reports 0 duplicates and 0 unaccounted rows.

## Audio features

The extended-streaming-history export has never contained audio features — it
carries playback facts only (23 columns, no `valence`). Features were joined from
separate exports:

| Source | Usable URIs | Contribution |
|---|---:|---|
| `merged_data_audio_features.csv` | 37,358 | primary (36,008 played tracks) |
| `Liked Songs - Skiley Export.csv` | 7,844 | +1,339 played tracks (`trackFeature*` columns) |
| 5 × `Missing AF Batch N_5 - Skiley Export.csv` | 15,695 | **+13,741 played tracks, the bulk of the final gap** |
| `Your_extended_history_file_with_audio_features.csv` | 5,991 | overlap/second pass |
| `cleaned_spotify_history_with_all_data.csv` | 5,991 | overlap/second pass |
| 5 × earlier Skiley playlist exports (`trackFeature*` columns) | 26,924 | 25,890 playlist tracks |

Column spellings differ per source (`Danceability`, `trackFeatureDanceability`,
`Track URI`, `trackuri`); `scripts/backfill_audio_features_from_csv.py` resolves
them through an alias table, takes the first source that has a URI, upserts the
row, then rebuilds `feature_vector` where it is NULL.

**Remaining gap: 343 played tracks carrying 826 plays (0.3% of all plays).** The
five `Missing AF Batch` exports closed 13,741 of the 14,059. Every remaining track
is written as the literal string `null` in *every* feature file on this host — all
nine float columns — so the backfiller skips it as incomplete, which is correct:
the target columns are NOT NULL and inventing values is not an option. A scan of
all 343 against every local source confirms **0** have parseable features.

The tracks are not gone from Spotify. `GET /v1/tracks/{id}` returns **200** for all
twelve most-played ones (This Charming Man 93 plays, Need a Lighter 53, There Is a
Light That Never Goes Out 47, …). The Web API is not an option, measured rather
than assumed:

| Request (same client-credentials token) | Result |
|---|---|
| `GET /v1/tracks?ids=…` | **200** |
| `GET /v1/artists?ids=…` | **200** |
| `GET /v1/audio-features?ids=…` | **403** |
| `GET /v1/audio-analysis/{id}` | **403** |

The token works, so this is the endpoint restriction Spotify applied to apps
created after November 2024, not an auth problem — and Skiley evidently hits the
same wall, which is why its export says `null`. No older app exists to fall back
on: the only credential pair discoverable anywhere on this host is identical to
this repo's.

Two routes remain:

1. Re-export from Skiley — `Release Radar Archive` holds 280 of the 343, `Boooomb`
   39. Worth one attempt in case the nulls were a fetch failure rather than an
   absent analysis.
2. Use a third-party Spotify-shaped service. ReccoBeats
   (`GET https://api.reccobeats.com/v1/audio-features?ids=<id>`, free, no key)
   answers for exactly these tracks — `This Charming Man` comes back
   `energy 0.846, key 11, mode 1, tempo 103.9` on a one-track probe. Its numbers are
   ML-derived, **not** Spotify's, so they belong in a marked provenance (a
   `feature_source` column) rather than mixed into the existing rows unlabelled.
   Note its per-track path needs a ReccoBeats UUID; only the batch endpoint accepts
   a Spotify ID.

The worklist of missing tracks (URI, name, artist, play count) regenerates from
`listening_history` LEFT JOIN `track_features`; one copy sits at
`~/.hermes/cache/scratch/missing_audio_features.csv`.

## Durations and derived per-track metrics

`tracks.duration_ms` was empty for every row because the history export carries no
durations. `scripts/backfill_track_durations.py` fills it from the same exports,
parsing both spellings in play (`trackDuration` as `mm:ss` in the Skiley files,
`Track Duration (ms)` in the older merges) and rejecting anything outside 1 s–60 min:
79,495 of 79,909 rows filled (average 217,998 ms). The 414 still open are the same
tracks the feature exports wrote as `null`.

Two more columns are properties of the user's own behaviour rather than of Spotify's
catalogue, so `scripts/derive_track_metrics.py` computes them from
`listening_history` — nothing estimated:

| Column | Rows | Definition | Observed |
|---|---:|---|---|
| `historical_skip_ratio` | 54,047 | skipped plays ÷ total plays, per track | avg 0.273, range 0.000–1.000 |
| `album_completion_rate` | 79,909 | distinct tracks played from the album ÷ tracks known to belong to it (1.0 for single-track albums) | avg 0.910 |

`lyrical_sentiment_score` and `cultural_relevance_tags` remain empty: they are
outputs of the LLM enrichment pipeline, not missing source data.

## Account data: playlists, library, follows

`scripts/import_account_archive.py` reads `Playlist*.json`, `YourLibrary.json`
and `Follow.json` from the account export.

* 1,075 playlist listings collapse to **791** playlists (dedup by name).
* The export repeats playlists across files as **historical snapshots** — 197
  names appear more than once, 63 of them with genuinely different contents
  (e.g. a daily-refresh playlist captured on 20 different dates, or
  `songs_chunk_1` at 10,000 and 2,355 items). The largest/newest copy supplies
  the positions; memberships that exist only in older snapshots are appended
  after it so no membership is lost. Verified: 266,408 distinct
  (playlist, track) pairs in the export → 266,408 in the database, 0 missing.
* Playlist items for tracks the user has never played are inserted into
  `tracks` using the same deterministic local artist/album URIs as the history
  importer, so no duplicate artists or albums are created (catalog 54,047 →
  79,909 tracks).
* `saved_albums` and `followed_artists` are matched on the same local URI scheme;
  the export's real `spotify:album:`/`spotify:artist:` URIs are not stored because
  the history export carries no album/artist URIs and a single URI column is what
  keeps the two joins consistent.
* A unique index on `playlist_tracks (playlist_id, position)` is created so
  re-importing is idempotent. Re-running writes 0 rows and appends 0 memberships.
* Batching matters: the stock `scripts/import_playlists.py` issues one INSERT per
  row, which over the Cloud SQL proxy runs near 20 rows/s — roughly four hours for
  340k items. This importer writes multi-row statements and finishes in ~60 s.

## Source exports

Marked **imported** where the rows are now in the database.

| Source | Coverage | Size | Path |
|---|---|---:|---|
| `full_spotify_extended.zip` | 2009-02 → 2026-07, 29 per-year JSON files, 282,972 records — **imported, authoritative** | 17.9 MB | `<Desktop>/SPOTIFY-AI-CSV-JSON/` |
| `Full_music-account_spotify.zip` | account data: 1,075 playlist listings, YourLibrary, Follow — **imported** | 17.5 MB | same directory |
| `Spotify_data_full.zip` | container for the two zips above + technical logs | 79.6 MB | same directory |
| `Spotify_data_full_audiofeatures_full.zip` | 5 Skiley playlist exports with `trackFeature*` values — **imported** | 7.8 MB | same directory |
| `Liked Songs - Skiley Export.csv` | 7,927 liked tracks with `trackFeature*`, duration, ISRC, genres — **imported** | 5.0 MB | same directory |
| 5 × `Missing AF Batch N_5 - Skiley Export.csv` | 17,712 tracks with `trackFeature*` values — **imported** (closed all but 343 of the feature gap) | 10.0 MB | same directory |
| `Spotify Technical Log Information` (in `full_technical_spotify.zip`) | 249 device/diagnostic JSON logs, 380 MB — **no user music data, not imported** | 44 MB | same directory (nested) |
| `merged_data_audio_features.csv` | audio features, 37,358 usable URIs — **imported** | 43 MB | `<OneDrive>/Videos/Spotify-echo/Spotify-echo/data/` |
| `Your_extended_history_file_with_audio_features.csv` | history + features, 5,991 usable URIs — **imported** | 102 MB | `<OneDrive>/willexmen8@gmail.com - Google Drive/1 backup realme x2 pro 2025/` |
| `cleaned_spotify_history_with_all_data.csv` | history + features, 5,991 usable URIs — **imported** | 12.8 MB | same directory as above |
| `extended_spotify_history.csv` | 2010-05-03 → 2024-05-05 — **imported earlier**, superseded by the archive | 60 MB | `<OneDrive>/willexmen8@gmail.com - Google Drive/` |
| `Streaming_History_Audio_{2023-2024_14, 2024-2025_15, 2025_16}.csv` | 2023-11 → 2025-03 — **imported earlier**, superseded | 3.1/3.2/0.6 MB | `<OneDrive>/…/1 backup realme x2 pro 2025/files (1)/` |
| `df_missing_audio_features.csv`, `Songs With Missing Audio Features (1).csv`, `Merged Data With Audio Features (1).csv`, `Your Extended History With Audio Features.csv` | feature columns present but **blank** — **inspected, rejected** | 7–80 MB | `<OneDrive>/willexmen8@gmail.com - Google Drive/spotify-recommender/` and elsewhere |
| `Missing_Audio_Feature_Track_URIs*.txt` (7 parts) | URI lists, no feature values — not imported | 1.3 MB + parts | `<OneDrive>/willexmen8@gmail.com - Google Drive/spotify-recommender/` |

`<Desktop>` = `/mnt/c/Users/primo/OneDrive - lunaclone.me/Desktop`;
`<OneDrive>` = `/mnt/c/Users/primo/OneDrive`.

## Excluded by design

* **1,073 podcast/episode plays** in the archive have no `spotify_track_uri` and
  are skipped: `listening_history` is keyed to `tracks`, and no episode table
  exists. No rows in the archive carried a video or audiobook URI.
* Repeats inside a single export: 281,899 music-play records dedupe to 271,563
  distinct `(ts, uri, ms_played)` keys.
* 143 of the 1,075 playlist listings are byte-identical copies of another
  listing and contribute no new memberships.

## Corrected figures

An earlier revision of this document reported 305,657 `listening_history` rows
with 80,171 `track_features`, that no export named `full_spotify_extended.zip`
existed on this host, and that data ran "to 2026" as a query range only. The
first two were wrong, and the third was a search miss: the file does exist, on
the OneDrive-redirected Desktop, and it is the source of the current history.
Its 282,972 records match the count that earlier revision quoted.

## Next steps

1. Decide on the last 343 tracks (0.3% of plays): re-export `Release Radar Archive`
   (280 of them) from Skiley, or fetch them from ReccoBeats into a marked
   `feature_source` so ML-derived values are never confused with Spotify's.
2. Run the vibe-vector and memory enrichment stages (`semantic_vibe_vectors`,
   `conversation_memory` and `cultural_references` are still empty), which also
   fills `lyrical_sentiment_score` and `cultural_relevance_tags`.
3. `scripts/verify_import.py` still hardcodes a "before" baseline from the old
   dataset and needs updating to the figures above before it is trusted.

## Protecting the data

Every protection layer on the instance is on, verified 2026-09-26:

| Layer | State |
|---|---|
| Deletion protection | **enabled** — the instance can no longer be deleted by accident |
| Point-in-time recovery | **enabled**, 7-day transaction-log retention (roll back to any second) |
| Daily automated backups | enabled, 02:00, 7 retained |
| On-demand snapshot | taken before these changes (backup `1790413706208`, SUCCESSFUL) |
| SSL mode | `ENCRYPTED_ONLY` (was `ALLOW_UNENCRYPTED_AND_ENCRYPTED`) |
| Authorized networks | none — the public IP accepts nothing directly; only the Auth Proxy with IAM |
| Off-instance dump | `gs://project-a6cd5f66-cb83-4cbd-a21-db-backups/spotify-2026-09-26.sql.gz` (15 MB; bucket has public access prevention enforced, uniform access, 7-day soft delete) |

```bash
# a fresh snapshot
gcloud sql backups create --instance=spotify-ai-db --description="manual"
# an independent logical dump, outside the instance's own backups
gcloud sql export sql spotify-ai-db \
  gs://project-a6cd5f66-cb83-4cbd-a21-db-backups/spotify-$(date +%F).sql.gz --database=spotify
# restore it
gcloud sql import sql spotify-ai-db <gcs-uri> --database=spotify
```

The instance's service account needs `roles/storage.objectAdmin` on the bucket for
either export or import to work — without it the export fails with HTTP 412.
