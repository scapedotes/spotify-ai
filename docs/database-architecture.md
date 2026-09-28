# Database Architecture

> Complete schema reference for the Spotify AI Analytics database
> Last updated: 2026-09-27 (every counter re-measured against the live database)

---

## Overview

PostgreSQL 17+ with pgvector 0.8.0 extension. The database has 25 tables organized into 7 logical groups:

| Group | Tables | Purpose |
|-------|--------|---------|
| **Music Catalog** | `tracks`, `artists`, `albums` | Core music entities — all keyed by Spotify URI |
| **Audio Features** | `track_features`, `semantic_vibe_vectors` | Spotify audio analysis + AI embeddings |
| **Listening History** | `listening_history` | Every stream event since 2009 |
| **Playlists** | `user_playlists`, `playlist_tracks` | Playlist metadata + track-position listings |
| **Saved Library** | `saved_tracks`, `saved_albums`, `followed_artists` | User's collection (Spotify library sync) |
| **Analytics** | `daily_listening`, `hourly_patterns`, `platform_usage`, `artist_affinity` | Pre-computed aggregations |
| **AI/Enrichment** | `conversation_memory`, `cultural_references`, `enrichment_jobs` | LLM memory, scraped content, job tracking |
| **Auth** | `spotify_tokens`, `followed_users` | OAuth tokens, followed Spotify users |

---

## Entity-Relationship Diagram

```
┌──────────────────┐     ┌──────────────┐     ┌──────────────────┐
│     artists      │     │    tracks     │     │     albums       │
│──────────────────│     │──────────────│     │──────────────────│
│ id (PK)          │◄────│ artist_id FK │────►│ id (PK)          │
│ spotify_uri (UQ) │     │ album_id FK  │     │ spotify_uri (UQ) │
│ name             │     │ spotify_uri  │     │ name             │
└──────────────────┘     │ name         │     └──────────────────┘
                         │ duration_ms  │
                         │ lyrical_*    │
                         └──┬───┬───┬──┘
                            │   │   │
        ┌───────────────────┘   │   └───────────────────┐
        │                       │                       │
        ▼                       ▼                       ▼
┌──────────────┐  ┌────────────────────┐  ┌──────────────────────┐
│ track_       │  │ listening_history  │  │ playlist_tracks      │
│ features     │  │────────────────────│  │──────────────────────│
│──────────────│  │ id (PK)            │  │ id (PK)              │
│ track_id(PK) │  │ ts                 │  │ playlist_id (FK)     │
│ danceability │  │ track_id (FK)      │  │ track_id (FK)        │
│ energy       │  │ ms_played          │  │ position             │
│ loudness     │  │ platform           │  │ added_at             │
│ speechiness  │  │ shuffle            │  └──────┬───────────────┘
│ acousticness │  │ skipped            │         │
│ instrumental │  │ reason_start/end   │         ▼
│ liveness     │  │ conn_country       │  ┌──────────────────────┐
│ valence      │  │ offline/incognito  │  │ user_playlists       │
│ tempo        │  └────────────────────┘  │──────────────────────│
│ key/mode/ts  │                          │ id (PK)              │
│ feature_vec  │  ┌────────────────────┐  │ spotify_id (UQ)      │
└──────────────┘  │   saved_tracks     │  │ name                 │
                  │────────────────────│  │ description          │
┌──────────────┐  │ id (PK)            │  │ track_count          │
│ semantic_    │  │ track_id (FK, UQ)  │  │ last_modified        │
│ vibe_vectors │  │ added_at           │  └──────────────────────┘
│──────────────│  │ position           │
│ track_id(PK) │  └────────────────────┘
│ vector(128d) │
└──────────────┘  ┌────────────────────┐     ┌──────────────────┐
                  │   saved_albums     │     │ followed_artists │
┌──────────────┐  │────────────────────│     │──────────────────│
│ conversation │  │ id (PK)            │     │ id (PK)          │
│ _memory      │  │ album_id (FK, UQ)  │     │ artist_id (FK,UQ)│
│──────────────│  │ added_at           │     │ added_at         │
│ id (PK)      │  └────────────────────┘     └──────────────────┘
│ session_id   │
│ memory_text  │
│ memory_vec   │
│ mood_tag     │
└──────────────┘
```

---

## Music Catalog (3 tables, core entities)

### `tracks` — 84,185 rows
Every unique track encountered in the user's listening history, playlists, or saved library.

| Column | Type | Description |
|--------|------|-------------|
| `id` | `integer` (PK) | Auto-increment |
| `spotify_uri` | `text` (UNIQUE) | e.g. `spotify:track:4cOdK2wGLETKBW3PvgPWqT` |
| `name` | `text` | Track name |
| `artist_id` | `integer` (FK → artists) | Can be NULL for unmatched tracks |
| `album_id` | `integer` (FK → albums) | Can be NULL |
| `duration_ms` | `integer` | Track duration in milliseconds |
| `lyrical_sentiment_score` | `double precision` | VADER/TextBlob sentiment (-1 to +1) |
| `cultural_relevance_tags` | `json` | Scraped tags from Pitchfork/podcasts |
| `album_completion_rate` | `double precision` | Fraction of album listened to |
| `historical_skip_ratio` | `double precision` | Historical skip frequency |
| `last_external_sync` | `timestamptz` | Last time external data was synced |

**Constraints**: UNIQUE on `spotify_uri`. Foreign keys to `artists.id` and `albums.id` with ON DELETE SET NULL.

### `artists` — 19,646 rows

| Column | Type | Description |
|--------|------|-------------|
| `id` | `integer` (PK) | Auto-increment |
| `spotify_uri` | `text` (UNIQUE) | e.g. `spotify:artist:3WrFJ7ztbogyGnTHbHJFl2` |
| `name` | `text` | Artist name as on Spotify |

### `albums` — 44,570 rows

| Column | Type | Description |
|--------|------|-------------|
| `id` | `integer` (PK) | Auto-increment |
| `spotify_uri` | `text` (UNIQUE) | e.g. `spotify:album:4LH4d3cOWNNsVw41Gqt2kv` |
| `name` | `text` | Album name |

**Note**: Albums exceeds tracks (101K > 80K) because many albums contribute only a subset of their tracks, and some are entirely absent from the user's data but appear as album references in playlist/import metadata.

---

## Audio Features (2 tables)

### `track_features` — 79,560 rows (94.51% coverage)
Spotify's audio feature analysis — one row per track with data.

| Column | Type | Range | Description |
|--------|------|-------|-------------|
| `track_id` | `integer` (PK, FK) | — | One-to-one with tracks |
| `danceability` | `double precision` | 0.0–1.0 | Danceability confidence |
| `energy` | `double precision` | 0.0–1.0 | Perceptual energy/intensity |
| `loudness` | `double precision` | -60–0 dB | Average loudness |
| `speechiness` | `double precision` | 0.0–1.0 | Spoken word presence |
| `acousticness` | `double precision` | 0.0–1.0 | Acoustic confidence |
| `instrumentalness` | `double precision` | 0.0–1.0 | No-vocals confidence |
| `liveness` | `double precision` | 0.0–1.0 | Live audience presence |
| `valence` | `double precision` | 0.0–1.0 | Musical positiveness |
| `tempo` | `double precision` | BPM | Estimated tempo |
| `key` | `varchar` | 0–11 | Pitch class (0=C, 1=C#, etc.) |
| `mode` | `varchar` | 0–1 | Modality (0=minor, 1=major) |
| `time_signature` | `varchar` | 3–7 | Estimated time signature |
| `feature_vector` | `vector(12)` | — | pgvector embedding of all 12 features |

**37 tracks missing** — these are noise/skit/ambient tracks that Spotify's API does not provide features for (e.g., "Fart Sounds", "White Noise", "Sleep Rain").

### `semantic_vibe_vectors` — 408 rows (0.48 % of the 84,185-track catalogue; the
played share is 0.75 % — see KI-009)
Planned table for 128-dim LLM-generated vibe embeddings. Not yet in use.

---

## Listening History (1 table)

### `listening_history` — 271,618 rows
Every individual stream event from 2009 to 2026. Populated from Spotify extended streaming history.

| Column | Type | Description |
|--------|------|-------------|
| `id` | `bigint` (PK) | Auto-increment |
| `ts` | `timestamptz` | When the track was played (UTC) |
| `track_id` | `integer` (FK → tracks) | Track reference |
| `platform` | `varchar` | Device/platform (e.g., "linux", "Android", "Windows") |
| `ms_played` | `integer` | Milliseconds streamed |
| `conn_country` | `varchar` | Listener's country code (e.g., "SE") |
| `reason_start` | `varchar` | Why playback started (e.g., "clickrow", "playbtn") |
| `reason_end` | `varchar` | Why playback ended (e.g., "trackdone", "clickrow") |
| `shuffle` | `boolean` | Whether shuffle was active |
| `skipped` | `boolean` | Whether the track was skipped |
| `offline` | `boolean` | Whether played offline |
| `incognito_mode` | `boolean` | Whether in private session |
| `data_source` | `varchar` | Source export type ("extended", "music", etc.) |

**Dedup strategy**: The natural key is `(ts, track_id)` but there is no UNIQUE constraint on it. Insert scripts use `ON CONFLICT DO NOTHING` with application-level dedup.

**Coverage by year**:

| Year | Streams | Year | Streams |
|------|--------:|------|--------:|
| 2009 | 161 | 2018 | 26,899 |
| 2010 | 3,096 | 2019 | 39,493 |
| 2011 | 722 | 2020 | 18,456 |
| 2012 | 3,676 | 2021 | 18,202 |
| 2013 | 4,161 | 2022 | 20,708 |
| 2014 | 2,765 | 2023 | 27,955 |
| 2015 | 199 | 2024 | 25,177 |
| 2016 | 12,341 | 2025 | 38,535 |
| 2017 | 32,120 | 2026 | 19,429 |

**Data sources**: Spotify Extended History (BigQuery export, NDJSON + ZIP), Spotify Music History (account data, ZIP, name-only matching for pre-2016 records).

---

## Playlists (2 tables)

### `user_playlists` — 1,739 rows
All playlists imported from Spotify account data, Skiley exports, and manual curation.

| Column | Type | Description |
|--------|------|-------------|
| `id` | `integer` (PK) | Auto-increment |
| `spotify_id` | `text` (UNIQUE, NULL) | Spotify's playlist ID |
| `name` | `text` | Playlist name |
| `description` | `text` | Playlist description (NULL for many) |
| `last_modified` | `date` | Last modification date from Spotify |
| `track_count` | `integer` | Total tracks in playlist |
| `total_duration_ms` | `bigint` | Sum of track durations |
| `created_at` | `timestamp` | When imported into this DB |

**Dedup strategy**: Application-level dedup on `(name, track_count)` during import — same playlist name with same track count is considered a duplicate.

**Playlist categorization** (by name pattern):

| Category | Count | Description |
|----------|------:|-------------|
| Manual/Custom | 1,082 | User-created playlists |
| Skiley (auto-generated) | 494 | AI-generated from Skiley app |
| Batch imports | 16 | Bulk imports (Batch_1, Batch_2, etc.) |
| Missing Audio Features batch | 10 | Tracks needing feature backfill |
| Song chunks | 9 | Large playlists split into chunks |
| Empty playlists | 88 | 0-track playlists |
| Imported playlists | 24 | Imported from external services |
| Discover/Recommendation | 23 | Discover Weekly, Release Radar, etc. |
| Perfect Playlist (AI) | 19 | AI-generated playlists |
| Liked Songs partitions | 2 | Partitioned liked songs |
| Similar-to playlists | 2 | Skiley similarity playlists |
| Copied playlists | 6 | Duplicates with "copy of" prefix |

### `playlist_tracks` — 636,229 rows
Junction table linking playlists to tracks with positional ordering.

| Column | Type | Description |
|--------|------|-------------|
| `id` | `bigint` (PK) | Auto-increment |
| `playlist_id` | `integer` (FK → user_playlists) | Owning playlist |
| `track_id` | `integer` (FK → tracks) | Track reference (can be NULL) |
| `position` | `integer` | 0-based position in playlist |
| `added_at` | `timestamp` | When track was added to playlist |
| `added_by` | `text` | Spotify user ID who added it |

**Constraints**: UNIQUE on `(playlist_id, track_id, position)`. CASCADE delete from playlists.

---

## Saved Library (3 tables)

### `saved_tracks` — 7,928 rows
User's liked/saved tracks (Spotify "Your Library" sync).

| Column | Type | Description |
|--------|------|-------------|
| `id` | `bigint` (PK) | Auto-increment |
| `track_id` | `integer` (FK, UNIQUE) | Saved track |
| `added_at` | `timestamp` | When saved to library |
| `position` | `integer` | Library position |

### `saved_albums` — 3,739 rows
User's saved albums.

| Column | Type | Description |
|--------|------|-------------|
| `id` | `bigint` (PK) | Auto-increment |
| `album_id` | `integer` (FK, UNIQUE) | Saved album |
| `added_at` | `timestamp` | When saved |

### `followed_artists` — 143 rows
Artists the user follows on Spotify.

| Column | Type | Description |
|--------|------|-------------|
| `id` | `bigint` (PK) | Auto-increment |
| `artist_id` | `integer` (FK, UNIQUE) | Followed artist |
| `added_at` | `timestamp` | When followed |

---

## Analytics (4 tables — pre-computed)

### `daily_listening` — 3,664 rows

| Column | Type | Description |
|--------|------|-------------|
| `day` | `date` (PK) | Calendar date |
| `plays` | `integer` | Total streams that day |
| `hours_listened` | `double precision` | Total listening time |
| `unique_tracks` | `integer` | Distinct tracks played |
| `skip_rate` | `double precision` | Fraction of tracks skipped |

### `hourly_patterns` — 24 rows

| Column | Type | Description |
|--------|------|-------------|
| `hour` | `integer` (PK) | Hour of day (0-23) |
| `plays` | `integer` | Average plays in this hour |
| `avg_play_ms` | `double precision` | Average listen duration |
| `skip_rate` | `double precision` | Skip rate in this hour |

### `platform_usage` — 303 rows

| Column | Type | Description |
|--------|------|-------------|
| `platform` | `text` (PK) | Device/platform name |
| `plays` | `integer` | Total plays on this platform |
| `hours` | `double precision` | Total hours |
| `active_days` | `integer` | Days with at least one play |

### `artist_affinity` — 12,379 rows

| Column | Type | Description |
|--------|------|-------------|
| `id` | `integer` (PK) | Auto-increment |
| `name` | `text` | Artist name (denormalized) |
| `plays` | `integer` | Total stream count |
| `total_ms` | `bigint` | Total listening time |
| `skip_rate` | `double precision` | Skip rate |
| `days_listened` | `integer` | Distinct days with plays |

---

## AI / Enrichment (3 tables)

### `conversation_memory` — 20 rows
pgvector-powered persistent memory for AI chat. Stores extracted facts between conversations.

| Column | Type | Description |
|--------|------|-------------|
| `id` | `bigint` (PK) | Auto-increment |
| `session_id` | `varchar` | Chat session identifier |
| `memory_type` | `varchar` | Category (preference, fact, context) |
| `memory_text` | `text` | The stored fact |
| `memory_vector` | `vector(256)` | pgvector embedding for similarity search |
| `created_at` | `timestamptz` | When created |
| `last_recalled_at` | `timestamptz` | Last time recalled |
| `sentiment_score` | `double precision` | Memory sentiment |
| `mood_tag` | `varchar` | Associated mood |

### `cultural_references` — 1 row
Scraped cultural context from Pitchfork, podcasts, etc.

| Column | Type | Description |
|--------|------|-------------|
| `id` | `bigint` (PK) | Auto-increment |
| `artist_name` | `varchar` | Referenced artist |
| `source_type` | `varchar` | Source (pitchfork, podcast, trap_radio) |
| `source_url` | `text` | Original URL |
| `reference_text` | `text` | Extracted text |
| `extracted_at` | `timestamptz` | When scraped |
| `active` | `boolean` | Whether still relevant |

### `enrichment_jobs` — the enrichment pass ledger (0 rows until a pass runs)
Written by every enrichment pass, from every trigger (roadmap **G-6**:
``src/spotify_ai/enrichment/pass_ledger.py``).  Each row carries ``status``
(``completed`` / ``partial`` / ``failed``) and, in ``result``, the pass's own
accounting — ``rows_in``, ``rows_out``, ``cost_usd`` (with ``cost_source``),
``duration_seconds`` and ``verdict`` — so an errored pass is readable without a
log.  ``/jobs`` reads this table and ``learning_runs`` back.  The table is
repurposed rather than dropped: KI-010 records that verdict.

| Column | Type | Description |
|--------|------|-------------|
| `job_id` | `varchar` (PK) | Unique job identifier |
| `status` | `varchar` | pending / running / completed / failed |
| `mode` | `varchar` | all / lyrics / cultural / vibe |
| `limit_tracks` | `integer` | Max tracks to process |
| `started_at` | `timestamptz` | Job start time |
| `completed_at` | `timestamptz` | Job end time |
| `result` | `jsonb` | Output data |
| `error` | `text` | Error message if failed |

---

## Auth (2 tables)

### `spotify_tokens` — 0 rows (not yet populated)
Spotify OAuth token storage for API calls.

### `followed_users` — 9 rows
Spotify users the account follows.

| Column | Type | Description |
|--------|------|-------------|
| `id` | `integer` (PK) | Auto-increment |
| `username` | `text` (UNIQUE) | Spotify username |

---

## Data Import Sources

All data comes from three main sources:

| Source | Format | Content |
|--------|--------|---------|
| **Spotify Extended History** | NDJSON (BigQuery), ZIP (JSON arrays) | Full streaming history 2009-2026 with track URIs, timestamps, platform data |
| **Spotify Account Data** | ZIP (JSON) | YourLibrary (saved tracks/albums/artists), Playlists (41 files), StreamingHistory (older format, name-only matching) |
| **Skiley Exports** | CSV + JSON | AI-generated playlists with full audio features per track |
| **BigQuery CSV** | CSV | Audio features extracted from Google BigQuery |
| **Spotify Parquet** | Parquet | Same extended history in Parquet format (no new data vs NDJSON) |

### Import scripts

| Script | Purpose |
|--------|---------|
| `scripts/import_single_skiley_file.py` | Import audio features from one Skiley file (parallel-safe) |
| `scripts/import_skiley_playlists.py` | Import Skiley playlists as user_playlists + playlist_tracks |
| `scripts/import_spotify_playlists.py` | Import Spotify-format playlists from account data ZIP |
| `scripts/fill_missing_audio_features.py` | Monolithic feature backfill from all available sources |

---

## pgvector Usage

The database uses the `vector` extension (v0.8.0) for two embedding types:

| Column | Dimensions | Table | Purpose |
|--------|-----------|-------|---------|
| `feature_vector` | 12 | `track_features` | Audio feature similarity queries |
| `memory_vector` | 256 | `conversation_memory` | Semantic memory recall |
| (planned) `semantic_vibe_vector` | 128 | `semantic_vibe_vectors` | LLM-generated vibe embeddings |

**pgvector operations**: Cosine similarity (`<=>`) for track recommendations and memory recall. Index: IVFFlat for feature_vector (planned), no index yet on memory_vector (0 rows).

---

## Key Design Decisions

1. **spotify_uri as natural key**: Tracks, artists, and albums use Spotify URIs as unique keys — allows dedup across import sources without ID conflicts.

2. **Separate features table**: `track_features` is 1:1 with `tracks` but kept as a separate table because not all tracks have features and the vector column benefits from separate storage.

3. **No composite PK on listening_history**: `(ts, track_id)` is the logical unique key but not enforced via constraint — insertion uses application-level dedup with `ON CONFLICT DO NOTHING` on a surrogate id column.

4. **Denormalized analytics**: `daily_listening`, `hourly_patterns`, `platform_usage`, and `artist_affinity` are pre-computed aggregations refreshed by the analytics pipeline, not materialized views.

5. **Cloud-provider-agnostic**: All DB access goes through abstract `DatabaseClient` interfaces in `src/spotify_ai/db/abstract/` — supports 5 cloud providers without code changes.
