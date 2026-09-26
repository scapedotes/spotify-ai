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

Verified against the live Cloud SQL instance (`spotify-ai-db`, PostgreSQL 17.11):

| Table | Rows | Notes |
|---|---|---|
| `listening_history` | 239,486 | 2010-05-03 → 2025-03-13 (14.9 years, 7,377 h) |
| `tracks` | 46,276 | |
| `albums` | 23,645 | |
| `artists` | 10,741 | |
| `track_features` | 36,559 | 79.0% of tracks; all 9 float features + 12-dim `feature_vector` |
| `semantic_vibe_vectors` | 0 | LLM-generated, not yet run |
| `conversation_memory` | 0 | |
| `cultural_references` | 0 | |
| `user_playlists` / `saved_tracks` / `followed_artists` | 0 | not yet imported |

**Two gaps remain.**

1. **History ends 2025-03-13.** The newest export on disk is dated 2025-03-15, so
   nothing after that exists locally: a fresh Spotify export is needed for the
   2025-03 → 2026-09 span (~18 months).
2. **9,717 tracks (21%) have no audio features,** carrying 35,464 plays. They are
   spread across every year (4,191 of them played in 2024). Spotify's audio-features
   data is not in the streaming-history export; it was joined from separate
   Skiley-style exports, which predate the most recent listening.

Reproduce with:

```bash
uv run python scripts/import_extended_csv.py --csv <Streaming_History_Audio_*.csv>
uv run python scripts/backfill_audio_features_from_csv.py --source <features.csv>
```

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
uv run pytest -v --tb=short
```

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
