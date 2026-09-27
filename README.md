# Spotify AI Analytics

My personal Spotify analytics and listening-memory platform. It holds my full streaming history in
PostgreSQL, learns from it, and answers questions about it in natural language — then keeps learning
from every play, like and playlist it syncs.

The goal is not a dashboard. It is a system that starts with a complete copy of my listening history
(every play, track URI, audio features, dates) and grows a model of my taste over time: conversation
memory, per-track audio-feature vectors, vibe embeddings, and feedback loops from what I actually
listen to next.

> **Status, 2026-09-26.** The local app is healthy and the test suite is green — `1246 passed,
> 13 skipped` with the extras installed, plus `46 passed` for `tests/e2e`, coverage 71 % (see
> `docs/PROGRESS.md`; the previously documented 1,225 did not reproduce, and 1,219 was the figure
> for a venv that happened to have the optional SDKs installed). The Google Cloud
> deployment **answers questions with real numbers again**: revision `spotify-ai-00004-shc` runs the
> image built from this branch, and `scripts/deploy.sh` verifies it after every deploy with
> `smoke/test_deployed.py` (all six checks pass). What is still missing there: a human access path
> (no IAP — a browser still gets 403), schedulers that run outside a live instance, durable exports,
> alerting, and CI. Those gaps are itemised with evidence in
> [`docs/known-issues.md`](docs/known-issues.md) and are Phase 0 of
> [`ROADMAP.md`](ROADMAP.md). Measured state of the deployment:
> [`docs/deployment-status.md`](docs/deployment-status.md).

## What works today, and what does not

| | Verified 2026-09-26 |
|---|---|
| **Works** | background work runs as four Cloud Run Jobs on Cloud Scheduler (proven by a schedule that fired and produced a successful execution) · exports are durable and downloadable without credentials (GCS bucket, 30-day lifecycle, V4 signed URLs; a 35 MB export was written and re-fetched anonymously) · rate limiting is per category per client, not one global bucket · 13/13 pages load in Chromium with no console error and no failed subresource · analytics, insights, recommendations, memory browser, export CSV (100 real rows), OAuth via the Appwrite broker · chat answers questions with real SQL and real numbers (locally) · taste model v14, confidence 0.9965 over 42,925 plays · suite 1246 passed + 13 skipped (coverage 71 %), plus 46 browser e2e tests |
| **Deployed** | `spotify-ai-00004-shc`, image tag `9f2a04e` (this branch) · chat answers with real SQL and real numbers on the deployed URL (271,618 plays verified) · smoke test passes 6/6 · dedicated runtime SA `spotify-ai-run` with `cloudsql.client` + `aiplatform.user` · Vertex rail `google_genai` |
| **Does not work** | No browser access to the deployment (anonymous → 403, no IAP) · no alerting on a failing job · **no CI has ever run** (the account's Actions billing refuses every job) · vibe vectors cover 408 of 84,185 tracks · 1 cultural reference · ~19 memory rows |

## Data status — measured 2026-09-27

Verified against the live Cloud SQL instance (`spotify-ai-db`, PostgreSQL 17, `europe-north2`).
Every number below came from a query, not from a previous document. Counters that grow with use
(`conversation_memory`, `chat_messages`, `learning_runs`) are marked **~** and were read at
**2026-09-27 14:50 CEST** — they had already moved by 18:00, which is the point. Those readings are
not gated by `tests/test_doc_freshness.py` (a reading is not a claim); every other number in this
table is, against the live database and `scripts/env_check.py`'s one-day-of-plays tolerance.

| Table | Rows | Notes |
|---|---|---|
| `listening_history` | 271,618 | 2009-02-17 → 2026-09-26 (17.6 years); the live sync appends new plays |
| `tracks` | 84,185 | 54,068 of them played at least once |
| `artists` | 19,646 | 3,231 with genres |
| `albums` | 44,570 | |
| `track_features` | 79,560 | 94.51 % of the catalog; 362 *played* tracks still lack features |
| `user_playlists` | 1,739 | |
| `playlist_tracks` | 636,229 | |
| `saved_tracks` | 7,928 | Liked Songs |
| `saved_albums` | 3,740 | |
| `followed_artists` / `followed_users` | 143 / 9 | |
| `semantic_vibe_vectors` | 408 | per-track vibe embeddings — 0.48 % of the catalog (see KI-009) |
| `conversation_memory` | **~19** | 13 observation · 3 behavioural pattern · 3 preference |
| `cultural_references` | 1 | the cultural layer is effectively empty (KI-010) |
| `taste_profiles` / `taste_snapshots` | 14 / 19 | newest profile: v14, confidence 0.9965, 42,925 sample plays |
| `learning_runs` | **~304** | ingest/enrich/taste audit trail; 7 historical errors, none since the fixes |
| `app_feedback` | 121 | explicit thumbs up/down that bends the ranking |
| `chat_sessions` / `chat_messages` | **~13 / ~140** | |

Database totals: **25 tables, 69 indexes, 4 materialised views (all populated), extensions
`plpgsql` + `vector`, 304 MB.** Plays per year: 2009 161 · 2010 3,096 · 2011 722 · 2012 3,676 ·
2013 4,161 · 2014 2,765 · 2015 199 · 2016 12,341 · 2017 32,120 · 2018 26,899 · 2019 39,493 ·
2020 18,456 · 2021 18,202 · 2022 20,701 · 2023 27,955 · 2024 25,113 · 2025 22,180 · 2026 13,378
(through 2026-09-26; the buckets sum to the 271,618 in the table above, and the live sync appends).

`scripts/reconcile_history.py` re-derives the archive comparison and reports `0` duplicates and `0`
unaccounted rows.

**The last 362 played tracks** have no features and no duration. This is not an import failure:
every one of them is written as the literal string `null` in all five `Missing AF Batch` exports, so
the backfiller rejects them as incomplete (the target columns are NOT NULL). The gap is Spotify's own
endpoint restriction: with this app's client-credentials token `/v1/tracks` and `/v1/artists` return
200 while `/v1/audio-features` returns **403**. Two routes could close it: re-export the playlists
that hold them from Skiley, or fetch them from a Spotify-shaped third party (ReccoBeats returns
values for these tracks (audit-reported; not independently re-verified), but they are ML estimates and must be marked with a different
provenance rather than mixed silently into the same columns).

## Keeping the history true to the archive

A Spotify account can hold several export generations, and they do not agree on timestamps: the same
play appears as `2013-01-05 16:36:34+00:00` in one and `2013-01-05T16:36:33Z` in another — one second
apart, so `(ts, track_id, ms_played)` does not collide and a naive import doubles the table. Loading
the newest archive next to the older generation's rows produced exactly that: 88,383 near-duplicate
pairs, all 1–2 s apart, and **zero** rows unique to the older export. Keep the newest generation,
drop the rest:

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

Source exports (Spotify extended streaming history + audio-feature joins) are enumerated with their
coverage in `docs/data-import-status.md`.

## Architecture

```
CLI (spotify-ai)          FastAPI + Jinja2/HTMX web UI          Cloud Run
query / recommend         /dashboard /chat /insights            (europe-north2)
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
                     PostgreSQL 17 + pgvector
                     25 tables · 4 materialized views · HNSW indexes
```

**Stack**: Python 3.14 · FastAPI · SQLAlchemy 2.0 (sync + async) · PostgreSQL + pgvector ·
HTMX/Jinja2 (no JS build step) · pytest + Hypothesis + Playwright · Cloud Run + Cloud SQL on Google
Cloud.

## Repository layout

```
src/spotify_ai/          the application
  ai/                    LLM client, intent classifier, router, 13 handlers, RAG memory
  api/                   FastAPI app factory + REST/SSE/OAuth routers + the auth middleware
  analytics/             AnalyticsService, schemas, cache, telemetry
  cli/                   `spotify-ai` command line
  config/                pydantic-settings (env-driven)
  core/                  key management, shared types
  db/                    ORM models, session, queries, importer, matviews
  enrichment/            audio features, lyrics, cultural, vibe vectors, sentiment
  services/              Spotify OAuth/sync, Appwrite broker, schedulers, ingest, taste,
                         recommendations, insights, quiz, compatibility
  web/                   Jinja2 templates, HTMX partials, CSS/JS
migrations/              001–012 SQL migrations
scripts/                 schema bootstrap, importers, audio-feature fill, verification
deploy/gcp/              Dockerfile, Cloud Build pipeline, deploy scripts, deploy runbook
spotify-oauth-function/  Appwrite Function — the live Spotify OAuth broker
smoke/                   live-DB smoke tests
tests/                   unit, property (Hypothesis) and Playwright e2e suites
docs/                    known issues, deployment status, memory strategy, progress, runbooks
```

## Quick start

```bash
uv sync                                  # Python 3.14
cp .env.example .env                     # then fill in values
uv run uvicorn spotify_ai.api.main:create_app --factory --host 127.0.0.1 --port 8765
```

The dev server does **not** use `--reload`: template, static and Python edits need a restart.

### Local dev from a clean checkout (A-4)

One command brings up a throwaway database **and** serves the app — no `.env`, no cloud
project, no `cloud-sql-proxy`:

```bash
uv sync                    # install the Python deps
bash scripts/dev_up.sh     # docker compose db → bootstrap → migrations → fixture → serve
```

What it does, in order:

1. Starts **PostgreSQL 17 + pgvector** in Docker (`pgvector/pgvector:pg17`, service `db` in
   `docker-compose.yml`). The host port defaults to **5433** (`DEV_DB_PORT` overrides it) — never
   5432, so the stack cannot reach a real database that happens to occupy the default port.
   Credentials are fixed dev values (`devuser` / `devpassword` / db `spotify`), committed on
   purpose: this database holds only the fixture.
2. Creates the base schema (`scripts/bootstrap_schema.py`) and applies every file in
   `migrations/` in order (`scripts/apply_migrations.py`). Both are idempotent — re-running the
   script never destroys or duplicates data.
3. Loads the **committed dev fixture** `tests/fixtures/dev_fixture.csv`
   (`scripts/seed_dev_fixture.py`), so the app immediately has something to show: 16 plays,
   14 tracks, 4 artists, between 2026-01-12 and 2026-03-31. The fixture exists so a clean
   checkout renders real pages and real numbers; it is deliberately tiny and can be swapped by
   passing `--fixture <path>` to the seed script or `DEV_DB_PORT` to `dev_up.sh`.
4. Serves the app at **http://127.0.0.1:8765**. `/health` should answer
   `{"status":"ok","db_available":true,"ai_available":…}` — `200` (the LLM rail stays
   unconfigured locally, which `/health` reports as degraded AI availability but the data pages
   all work). A data endpoint proves the fixture loaded:

   ```bash
   curl -s "http://127.0.0.1:8765/api/stats?from_date=2026-01-01&to_date=2026-12-31"
   # → total_plays: 16, unique_artists: 4, unique_tracks: 14
   curl -s "http://127.0.0.1:8765/api/top-artists?period=3650&limit=5"
   ```

   Open http://127.0.0.1:8765/ in a browser for the dashboard — the same fixture plays power
   every page.

`--no-serve` stops before the uvicorn step (useful in CI or when the Playwright suites will
point their own server at the database). `docker compose -f docker-compose.yml down -v` is the
off-switch. The AI/chat features need an LLM endpoint and are intentionally not part of this
local stack — the fixture is what `scripts/bench_db.py` (H-2) seeds from, and
`scripts/env_check.py --local` (A-3) reports for the local side when run with the same six
`RDS_*` variables `dev_up.sh` exports.

Local database access goes through Cloud SQL Proxy (the owner's flow against the *real* database;
A-4's `scripts/dev_up.sh` above needs none of this):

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
uv run pytest -q --tb=short tests/ --ignore=tests/e2e   # 1219 passed, 3 skipped (~2 min)
bash scripts/ci.sh                                      # every CI gate, incl. coverage + e2e
```

The suite is deterministic and offline: `tests/conftest.py` pins the API key off, the Spotify broker
URL empty and the learning scheduler disabled, so a developer's `.env` cannot change what the tests
exercise. `CLOUD_PROVIDER` is deliberately left alone — the database DSN derives from it.

Two markers opt into things that need more than a checkout: `live` (real external services) and `e2e`
(a running server and an installed Chromium). The browser suites resolve the browser Playwright would
use and skip themselves when the browser or the server on `:8765` is missing:

```bash
uv run playwright install chromium      # once
uv run pytest -q tests/test_oauth_playwright.py tests/test_chat_page_playwright.py \
                  tests/test_memory_page_playwright.py
```

A per-test timeout of 180 s is configured so a deadlock fails the run instead of hanging it.

## Data pipeline

Import order (each step is idempotent):

```bash
uv run python scripts/bootstrap_schema.py            # base tables
uv run python scripts/apply_migrations.py            # 001–012
uv run python scripts/import_extended_csv.py --csv <extended_history.csv>
uv run python scripts/import_audio_features.py       # Spotify audio-features API
uv run python scripts/fill_missing_audio_features.py # backfill from local exports
uv run python scripts/verify_import.py               # row counts + coverage audit
```

`scripts/fill_missing_audio_features.py` matches rows by track URI first, then ISRC, then normalised
name+artist, so feature coverage can be maximised from existing CSV/JSON exports without hitting the
Spotify API.

## Spotify authentication

Spotify OAuth is brokered by an Appwrite Function at `https://auth.lunaclone.me` (function
`spotify-oauth`, project `69e55525003b3a548682`). It owns the Spotify client credentials, runs PKCE
and stores the token pair in Appwrite, so the Spotify dashboard only ever needs one redirect URI:
`https://auth.lunaclone.me/callback`.

| Broker route | Purpose |
|---|---|
| `/login` | 302 to `accounts.spotify.com/authorize` with PKCE S256 |
| `/callback` | Exchanges the code, stores the token pair |
| `/refresh` | Refreshes the stored access token |
| `/me` | Calls Spotify `/v1/me` with the stored token |

The app consumes it via `GET /api/spotify/connect`, `/api/spotify/broker-status` and
`/api/spotify/me`; `services/appwrite_broker.py` reads and refreshes tokens and falls back to the
Postgres `spotify_tokens` row when Appwrite is unset. `/api/spotify/login` and `/api/spotify/callback`
are deliberately public (a browser navigation and a cross-site redirect cannot carry an API key).

## Learning and memory

The layer that makes this more than an analytics dashboard:

| Component | What it learns |
|---|---|
| `ai/memory/` (extractor, store, scorer, injector) | Durable facts from chat, stored as 768-d pgvector embeddings and re-injected into later prompts |
| `enrichment/vibe_vector_service.py` | Vibe embedding per track, for semantic similarity retrieval |
| `db/models` `feature_vector` | 12-d audio-feature vector per track |
| `ai/recommender.py` + `ai/cold_path_promotion.py` | Hybrid pgvector + LLM recommendations, with promoted cold-path candidates |
| `enrichment/sentiment_service.py`, `services/vibe_quiz_service.py` | Listening sentiment and self-reported vibe, used to steer taste matching |
| `services/spotify_sync.py` + `background_scheduler.py` | Continuous play-history sync, so new listening keeps flowing in |
| `services/ingest_service.py` | Recently-played, liked songs, playlists, follows, top items and artist genres, each with a `sync_state` cursor and a `learning_runs` audit row |
| `services/taste_engine.py` | Versioned taste profile: recency-decayed plays, audio-feature means/spreads, explicit feedback, mood mix, context patterns, novelty and diversity; per-period snapshots with drift |
| `services/recommend_service.py` | Taste-ranked picks with per-track explanations and two lanes (new ground / familiar); explicit feedback bends the ranking immediately |
| `services/insight_service.py` | Mood journey, listening sessions, drift series and semantic vibe search |
| `services/learning_scheduler.py` | Runs ingest → enrich → taste → snapshots on their own timers (in-process: see KI-004 for why that must become Cloud Run Jobs) |

Architecture, measured numbers and the decisions behind them:
`docs/personalization-learning-loop.md`. What memory should become, and why Hindsight is *not* the
answer for the product: `docs/memory-strategy.md`.

## Deployment

Google Cloud, `europe-north2`: Cloud SQL for PostgreSQL 17 + pgvector on a private IP, one Cloud Run
service reached over Direct VPC egress, Secret Manager for credentials, Artifact Registry + Cloud
Build for images, and (planned) Cloud Run Jobs with Cloud Scheduler for background work.

**Measured state and gaps: `docs/deployment-status.md`.** In short: the service is Ready and its
analytics work with an identity token, but the deployed image is stale, its chat rail is
unreachable, and there is no browser access path yet. Full plan, sizing and runbook:
`docs/gcp-deployment-plan.md`; deploy assets: `deploy/gcp/`.

## Documentation

| File | Contents |
|---|---|
| `ROADMAP.md` | **Roadmap v2** — Phases 0–7 with acceptance criteria, sequencing and open decisions |
| `docs/known-issues.md` | Numbered defect register (20 issues) with repro evidence and severities |
| `docs/deployment-status.md` | Live Google Cloud state, cost posture, redeploy procedure |
| `docs/memory-strategy.md` | Memory decision record (in-app pgvector vs Hindsight vs hybrid; the VM question) |
| `docs/PROGRESS.md` | Running progress log, with an explicit "unverified" list per entry |
| `docs/roadmap-history.md` | Roadmap v1 (phases 1–11), preserved verbatim |
| `ARCHITECTURE.md` | Subsystem map, protocol boundaries, extension points |
| `docs/database-architecture.md` | Schema reference, vector indexes |
| `docs/data-import-status.md` | Import ledger, source exports, coverage gaps |
| `docs/gcp-deployment-plan.md` | Google Cloud plan and runbook |
| `docs/personalization-learning-loop.md` | The learning loop: rails, ingest, taste model, recommendations, insights, enrichment |
| `deploy/gcp/README.md` | Deploy runbook and the known gaps after the first deploy |
| `docs/superpowers/` | Design specs and plans for the memory/learning subprojects |
| `AGENTS.md` / `CLAUDE.md` | Working agreements for this repo |

## Security

- All credentials come from the environment or Secret Manager; `.env` is gitignored and no secret
  belongs in the tree.
- `API_KEY` guards `/api/*`. Browser calls from the app's own pages are exempted per-endpoint
  (`UI_API_PREFIXES` / `UI_ACTION_API_PATHS` in `src/spotify_ai/api/security.py`) and must prove they
  are same-origin via `Sec-Fetch-Site`; a test scans the templates and scripts so a new page cannot
  call an endpoint that is not allowed.
- **The HTML pages themselves have no login.** The deployment is therefore locked at the edge (Cloud
  Run IAM; anonymous requests get 403). Putting a human in front of it needs IAP — KI-003, roadmap
  P0-3.
- Spotify tokens never leave the broker; the app reads them server-side only.
- The repository is private.
