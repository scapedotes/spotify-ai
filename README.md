# Spotify AI Analytics

My personal Spotify analytics and listening-memory platform. It holds my full
streaming history in PostgreSQL, learns from it, and answers questions about it
in natural language — then keeps learning from every play, like and playlist it
syncs.

The goal is not a dashboard. It is a system that starts with a complete copy of
my listening history (every play, track URI, audio features, dates) and then
grows a model of my taste over time: RAG memory of conversations, per-track
audio-feature vectors, vibe embeddings, and feedback loops from what I actually
listen to next.

## Data status — measured 2026-09-26

The learning tables (`app_feedback`, `taste_profiles`, `taste_snapshots`,
`learning_runs`, `sync_state`, `chat_sessions`, `chat_messages`,
`semantic_vibe_vectors`, `cultural_references`) fill from the scheduled jobs
rather than an import — see `docs/personalization-learning-loop.md` for their
current counts.

Verified against the live Cloud SQL instance (`spotify-ai-db`, PostgreSQL 17.11):

| Table | Rows | Notes |
|---|---|---|
| `listening_history` | 271,613 | 2009-02-17 → 2026-09-25 (17.6 years); the live sync appends new plays |
| `tracks` | 79,909 | 54,047 of them played at least once |
| `artists` | 17,698 | |
| `albums` | 41,755 | |
| `track_features` | 79,560 | 99.6% of the catalog, 99.4% of played tracks, covering 99.7% of plays |
| `user_playlists` | 791 | |
| `playlist_tracks` | 271,436 | every membership in the export is present |
| `saved_tracks` | 7,807 | Liked Songs |
| `saved_albums` | 3,740 | |
| `followed_artists` | 93 | |
| `followed_users` | 9 | |
| `semantic_vibe_vectors` | 0 | LLM-generated, not yet run |
| `conversation_memory` / `cultural_references` | 0 | |

Per-track fields on `tracks`: `duration_ms` 79,495 · `historical_skip_ratio`
54,047 (every played track, avg 0.273) · `album_completion_rate` 79,909
(all tracks, avg 0.910) · `lyrical_sentiment_score` and
`cultural_relevance_tags` still empty — those are LLM enrichment, not data.

Plays per year: 2009 161 · 2010 3,096 · 2011 722 · 2012 3,676 · 2013 4,161 ·
2014 2,765 · 2015 199 · 2016 12,341 · 2017 32,120 · 2018 26,899 · 2019 39,493 ·
2020 18,456 · 2021 18,202 · 2022 20,701 · 2023 27,955 · 2024 25,113 · 2025 22,180 ·
2026 13,323 (to 14 July).

Every year matches the archive's deduplicated count exactly — `scripts/reconcile_history.py`
re-derives that comparison and reports `0` duplicates and `0` unaccounted rows.

**The last 343 played tracks (826 plays, 0.3% of all plays)** have no features and
no duration. This is not an import failure: every one of them is written as the
literal string `null` in all five `Missing AF Batch` exports and in every other
feature file on disk, so the backfiller rejects them as incomplete (the target
columns are NOT NULL). They are not missing from Spotify — `GET /v1/tracks/{id}`
answers **200** for all twelve most-played ones, in the regular catalogue. The gap
is Spotify's own endpoint restriction: with this app's client-credentials token
`/v1/tracks` and `/v1/artists` return 200 while `/v1/audio-features` and
`/v1/audio-analysis` return **403**, and Skiley is evidently hitting the same wall.
No other Spotify app exists on this host — the one credential pair found anywhere
in the filesystem is identical to this repo's (`d947d0ef…`).

Two routes could close the last 0.3%:

1. Re-export the playlists that hold them from Skiley and hope the second attempt
   is not also `null` — `Release Radar Archive` alone holds 280 of the 343.
2. Fetch them from a third-party Spotify-shaped service. `ReccoBeats`
   (`GET https://api.reccobeats.com/v1/audio-features?ids=<spotify-id>`, free, no
   auth) returns values for the exact tracks Skiley nulled — but they are
   ML-derived estimates, not Spotify's numbers, so they must be marked as a
   different provenance rather than mixed silently into the same columns.

## Keeping the history true to the archive

A Spotify account can hold several export generations, and they do not agree on
timestamps: the same play appears as `2013-01-05 16:36:34+00:00` in one and
`2013-01-05T16:36:33Z` in another — one second apart, so `(ts, track_id, ms_played)`
does not collide and a naive import doubles the table. Loading the newest archive
next to the older generation's rows produced exactly that: 88,383 near-duplicate
pairs, all 1–2 s apart, and **zero** rows unique to the older export. Keep the
newest generation, drop the rest:

```bash
uv run python scripts/reconcile_history.py --dry-run   # sample the pairs, change nothing
uv run python scripts/reconcile_history.py --execute   # keep the archive's play set
```

Import and reconciliation together:

```bash
uv run python scripts/import_extended_csv.py --csv <per-year export>.csv
uv run python scripts/backfill_audio_features_from_csv.py --source <features>.csv
uv run python scripts/backfill_track_durations.py --source <features>.csv
uv run python scripts/import_account_archive.py --source-dir "<export>/Spotify Account Data"
uv run python scripts/derive_track_metrics.py
```

`scripts/import_account_archive.py` fills playlists, Liked Songs, saved albums,
followed artists and followed users. The stock `scripts/import_playlists.py`
does the same job one row per statement, which over the Cloud SQL proxy runs at
roughly 20 rows/s (~4 hours for 340k playlist items); the archived version batches.

Source exports (Spotify extended streaming history + audio-feature joins) are
enumerated with their coverage in `docs/data-import-status.md`.

## Architecture

```
CLI (spotify-ai)          FastAPI + Jinja2/HTMX web UI          Cloud Run
query / recommend         /dashboard /chat /insights            (GCP)
import / enrich           /memory /recommend /explore
                          /visualizer /cultural /quiz
        │                          │                                │
        └──────────────┬───────────┴────────────────┬───────────────┘
                       ▼                            ▼
              AI subsystem                Enrichment pipeline
              13 intent handlers           lyrics → cultural → vibe
              SSE chat streaming           → track stats → sentiment
              RAG memory (pgvector)        background scheduler
                       │                            │
                       └────────────┬───────────────┘
                                    ▼
                     PostgreSQL 17 + pgvector 0.8
                     17 tables · 4 materialized views · HNSW indexes
```

**Stack**: Python 3.14 · FastAPI · SQLAlchemy 2.0 (sync + async) · PostgreSQL +
pgvector · HTMX/Jinja2 (no JS build step) · pytest + Hypothesis.

## Repository layout

```
src/spotify_ai/          the application
  ai/                    LLM client, intent classifier, router, 13 handlers, RAG memory
  api/                   FastAPI app factory + REST/SSE/OAuth routers
  analytics/             AnalyticsService, schemas, cache, telemetry
  cli/                   `spotify-ai` command line
  config/                pydantic-settings (env-driven)
  core/                  key management, shared types
  db/                    ORM models, session, 24 queries, importer, matviews
  enrichment/            audio features, lyrics, cultural, vibe vectors, sentiment
  services/              Spotify OAuth/sync, Appwrite broker, scheduler, quiz, compatibility
  web/                   Jinja2 templates, HTMX partials, CSS/JS
migrations/              001–009 SQL migrations
scripts/                 schema bootstrap, importers, audio-feature fill, verification
deploy/gcp/              Dockerfile, Cloud Build pipeline, deploy scripts
spotify-oauth-function/  Appwrite Function — the live Spotify OAuth broker
smoke/                   live-DB smoke tests
tests/                   unit, property (Hypothesis) and Playwright e2e suites
docs/                    schema reference, import ledger, GCP runbook, design specs
```

## Quick start

```bash
uv sync                                  # Python 3.14
cp .env.example .env                     # then fill in values
uv run uvicorn spotify_ai.api.main:create_app --factory --host 127.0.0.1 --port 8765
```

Local database access goes through Cloud SQL Proxy:

```bash
cloud-sql-proxy --credentials-file ~/.gcp/hermes-vertex.json --port 5432 \
  project-a6cd5f66-cb83-4cbd-a21:europe-north2:spotify-ai-db
```

CLI (same code paths as the API):

```bash
uv run spotify-ai --help
uv run spotify-ai analytics stats
uv run spotify-ai query "what did I overplay in 2019?"
uv run spotify-ai recommend "something like Jessica Pratt"
uv run spotify-ai data import <path-to-extended-streaming-history>
```

Checks:

```bash
uv run ruff format && uv run ruff check --fix
uv run pytest -q --tb=short tests/ --ignore=tests/e2e   # 1225 passed in ~2.5 min
```

The suite is deterministic and offline: `tests/conftest.py` pins the API key
off, the Spotify broker URL empty and the learning scheduler disabled, so a
developer's `.env` cannot change what the tests exercise. `CLOUD_PROVIDER` is
deliberately left alone — the database DSN derives from it.

Two markers opt into things that need more than a checkout: `live` (real
external services) and `e2e` (a running server and an installed Chromium).
`tests/test_oauth_playwright.py` resolves the browser Playwright would use and
skips itself when the browser or the server on `:8765` is missing (with both
present the 19 e2e tests run and pass), so

```bash
uv run playwright install chromium      # once, to actually run the e2e flow
uv run pytest -q tests/test_oauth_playwright.py
```

is the way to exercise the real OAuth redirect. A per-test timeout of 180 s is
configured so a deadlock fails the run instead of hanging it.

## Data pipeline

Import order (each step is idempotent):

```bash
uv run python scripts/bootstrap_schema.py            # 22 base tables
uv run python scripts/apply_migrations.py            # 001–009
uv run python scripts/import_extended_csv.py --csv <extended_history.csv>
uv run python scripts/import_audio_features.py       # Spotify audio-features API
uv run python scripts/fill_missing_audio_features.py # backfill from local exports
uv run python scripts/verify_import.py               # row counts + coverage audit
```

`scripts/fill_missing_audio_features.py` matches rows by track URI first, then
ISRC, then normalised name+artist, so feature coverage can be maximised from the
existing CSV/JSON exports without hitting the Spotify API.

## Spotify authentication

Spotify OAuth is brokered by an Appwrite Function at `https://auth.lunaclone.me`
(function `spotify-oauth`, project `69e55525003b3a548682`). It owns the Spotify
client credentials, runs PKCE and stores the token pair in Appwrite, so the
Spotify dashboard only ever needs one redirect URI:
`https://auth.lunaclone.me/callback`.

| Broker route | Purpose |
|---|---|
| `/login` | 302 to `accounts.spotify.com/authorize` with PKCE S256 |
| `/callback` | Exchanges the code, stores the token pair |
| `/refresh` | Refreshes the stored access token |
| `/me` | Calls Spotify `/v1/me` with the stored token |

The app consumes it via `GET /api/spotify/connect`, `/api/spotify/broker-status`
and `/api/spotify/me`; `services/appwrite_broker.py` reads and refreshes tokens
and falls back to the Postgres `spotify_tokens` row when Appwrite is unset.
Environment: `SPOTIFY_BROKER_URL`, `APPWRITE_ENDPOINT`, `APPWRITE_PROJECT_ID`,
`APPWRITE_API_KEY`, `APPWRITE_DATABASE_ID`, `APPWRITE_TOKENS_COLLECTION_ID`,
`SPOTIFY_REDIRECT_URI`. To connect an account, open
`https://auth.lunaclone.me/login`.

## Learning and memory

The layer that makes this more than an analytics dashboard:

| Component | What it learns |
|---|---|
| `ai/memory/` (extractor, store, scorer, injector) | Durable facts from chat, stored as 768-d pgvector embeddings and re-injected into later prompts |
| `enrichment/vibe_vector_service.py` | 128-d vibe embedding per track, for semantic similarity retrieval |
| `db/models` `feature_vector` | 12-d audio-feature vector per track (needs the audio-feature backfill) |
| `ai/recommender.py` + `ai/cold_path_promotion.py` | Hybrid pgvector + LLM recommendations, with promoted cold-path candidates |
| `enrichment/sentiment_service.py`, `services/vibe_quiz_service.py` | Listening sentiment and self-reported vibe, used to steer taste matching |
| `services/spotify_sync.py` + `background_scheduler.py` | Continuous play-history sync, so new listening keeps flowing in |
| `services/ingest_service.py` | Recently-played, liked songs, playlists, follows, top items and artist genres, each with a `sync_state` cursor and a `learning_runs` audit row |
| `services/taste_engine.py` | Versioned taste profile: recency-decayed plays, audio-feature means/spreads, explicit feedback, mood mix, context patterns, novelty and diversity; per-period snapshots with drift |
| `services/recommend_service.py` | Taste-ranked picks with per-track explanations and two lanes (new ground / familiar); explicit feedback bends the ranking immediately |
| `services/insight_service.py` | Mood journey, listening sessions, drift series and semantic vibe search |
| `services/learning_scheduler.py` | Runs ingest → enrich → taste → snapshots on their own timers |

Architecture, measured numbers and the decisions behind them:
`docs/personalization-learning-loop.md`.

## Deployment

Google Cloud: Cloud SQL for PostgreSQL (pgvector) in `europe-north2` on private
IP, the app as one Cloud Run service with Direct VPC egress, Secret Manager for
credentials, Artifact Registry + Cloud Build for images, and Cloud Run Jobs with
Cloud Scheduler for enrichment. Deployed revision verified serving
`/api/stats` and `/api/top-artists`. Full plan, sizing, costs and runbook:
`docs/gcp-deployment-plan.md`; deploy assets: `deploy/gcp/`.

## Documentation

| File | Contents |
|---|---|
| `ARCHITECTURE.md` | Subsystem map, protocol boundaries, extension points |
| `docs/database-architecture.md` | Schema reference, vector indexes |
| `docs/data-import-status.md` | Import ledger, source exports, coverage gaps |
| `docs/gcp-deployment-plan.md` | Google Cloud plan and runbook |
| `docs/personalization-learning-loop.md` | The learning loop: rails, ingest, taste model, recommendations, insights, enrichment |
| `docs/superpowers/` | Design specs and plans for the memory/learning subprojects |
| `ROADMAP.md` | Capability roadmap |
| `AGENTS.md` / `CLAUDE.md` | Working agreements for this repo |

## Security

- All credentials come from the environment; `.env` is gitignored and no secret
  belongs in the tree.
- The API is open by default (`CORS: *`, no auth) because it is a personal tool.
  Set `API_KEY` before exposing it anywhere public.
- Spotify tokens never leave the broker; the app reads them server-side only.
- The repository is private.
