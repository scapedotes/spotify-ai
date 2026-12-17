# Spotify AI Analytics

A personal Spotify analytics and listening-memory platform. It holds a full streaming history in
PostgreSQL, learns a taste model from it, and answers questions about it in natural language — then
keeps learning from every play, like and playlist it syncs.

The goal is not a dashboard. It is a system that starts with a complete copy of the listening
history (every play, track URI, audio feature, date) and grows a model of taste over time:
conversation memory, per-track audio-feature vectors, vibe embeddings, and feedback loops from what
the owner actually listens to next.

> **Status — 2026-12-15 (v0.3.0 / Focused Overhaul, live on `https://spotrecap.com`).**
> Local WSL2 (`:8765` → `https://spotrecap.com`) now ships the complete **Chatbox Orchestrator, Hindsight Migrations & Full Spotify Control** overhaul on branch `feat/chatbox-hindsight-spotify-control`:
> - **Chatbox & Dual-Model Picker:** Inline **Provider**, **Primary Model** (full catalog per provider), **2nd / Fallback Model** (automatic retry on failure), and **Reasoning Depth** (`Fast`/`Balanced`/`Deep`) right inside the composer on both Desktop (`1440×900`) and Mobile (`380×844`), plus searchable model picker modal and 25-turn rolling context compaction.
> - **Full Spotify Control & Inline Cards:** 13 playback actions (`play`, `pause`, `resume`, `next`, `previous`, `seek`, `shuffle`, `repeat`, `queue`, `transfer`, `devices`, `volume_up`, `volume_down`), playlist `create`/`add_tracks`/`remove_tracks`/`reorder_tracks`, `toggle_liked_song`, and inline `.chat-spotify-card` confirmations + recovery buttons (`Select device`, `Connect Spotify`, `Open in Spotify ↗`) when Spotify rejects a command.
> - **Hindsight Migration `024` & 3-Mode Inspector:** Idempotent `migrations/024_hindsight_memory_sync.sql` (+ non-destructive rollback) with `lifecycle.hindsight_sync_state` runtime tracking, **274/274** legacy memories backfilled with 768-dim pgvector embeddings (`0` nulls) and sentiment scores (`0` nulls), plus `Memory Vault` CRUD/Merge, `Live Log`, and 60fps Canvas `Visual Graph`.
> - **Dynamic Now-Playing Suggestions:** `GET /api/chat/suggestions` pins live currently-playing track & active device actions on both welcome and post-turn rails.
> - **Insights, Discovery & Latency:** Interactive Taste Drift Explorer (`/api/insights/taste-drift`), 42-cell Listening Velocity Heatmap, 5-axis Audio-Feature Radar, Smart Vibe Presets, `/recommend` history fallback, per-app TTL caching on `/api/spotify/player/state` & `/saved`, Appwrite HTTP 402 180s cooldown, and Developer Mode (`Ctrl+Shift+D`) gating.
> - **Local vs. AWS VPS (`13.61.87.11` / `spotrecap.cloud`):** See [`audit/local-vs-vps-comparison.md`](audit/local-vs-vps-comparison.md) for the side-by-side audit, scores, and deployment upgrade plan.
>
> **Previous release (v0.2.0):** `master` was deployed on `https://spotrecap.cloud` (AWS EC2 + RDS) through migration `023_spotify_account.sql`. Historical evidence remains in [`PROGRESS_REPORT.md`](PROGRESS_REPORT.md), [`ROADMAP.md`](ROADMAP.md), [`HANDOVER_REPORT.md`](HANDOVER_REPORT.md), and [`CRITIC_REPORT.md`](CRITIC_REPORT.md).

## Quick start

### Prerequisites

| Tool / thing | Needed for | Check |
|---|---|---|
| `uv` (with a Python 3.14 toolchain) | everything; `requires-python = ">=3.14"` and `.python-version` pin the interpreter | `uv --version` |
| Docker (Desktop or engine) | **only** the throwaway dev database of path A below | `docker compose version` |
| `cloud-sql-proxy` | **only** the real database of path B (Cloud SQL has a private IP, so it is not directly routable from this host) | `cloud-sql-proxy --version` |
| a `.env` | **only** path B — the keys are named below and the names are listed in [`.env.example`](.env.example) | — |

`uv sync` is the only install step in either path; `uv run …` never needs an activated venv.

### Path A — a self-contained local stack (no `.env`, no cloud, no proxy)

One command brings up a throwaway database **and** serves the app:

```bash
uv sync                    # install the Python deps (Python 3.14)
bash scripts/dev_up.sh     # docker compose db → bootstrap → migrations → fixture → serve
```

What it does, in order:

1. Starts **PostgreSQL 17 + pgvector** in Docker (`pgvector/pgvector:pg17`, service `db` in
   [`docker-compose.yml`](docker-compose.yml)). The host port defaults to **5433**
   (`DEV_DB_PORT` overrides it) — never 5432, so the stack cannot reach a real database that
   happens to occupy the default port. Credentials are fixed dev values (`devuser` / `devpassword`,
   database `spotify`), committed on purpose: this container holds only the fixture.
2. Creates the base schema (`scripts/bootstrap_schema.py`) and applies every file in `migrations/`
   in order (`scripts/apply_migrations.py`). Both are idempotent.
3. Loads the **committed dev fixture** `tests/fixtures/dev_fixture.csv`
   (`scripts/seed_dev_fixture.py`), so a clean checkout renders real pages and real numbers:
   16 plays, 14 tracks, 4 artists, between 2026-01-12 and 2026-03-31.
4. Serves the app at **http://127.0.0.1:8765** (uvicorn, `spotify_ai.api.main:create_app`,
   `--factory`).

Paths 3 and 4 are the whole local configuration: `dev_up.sh` exports `CLOUD_PROVIDER=aws` plus the
six `RDS_*` variables and an `LLM_PROVIDER=proxy` placeholder, and starts uvicorn itself. The AI
rail stays unconfigured locally — `/health` reports `ai_available: false` there while every data
page still works. The script's own check that the fixture landed: `/health` answers 200 and
`/api/stats` shows the fixture's 16 plays (a direct `curl` to `/api/*` is answered `401` whenever
`API_KEY` is set, which is why that check is done from a page in the browser rather than the
command line).

`--no-serve` stops before the uvicorn step (useful when the Playwright suites will point their own
server at the same database). `docker compose -f docker-compose.yml down -v` is the off-switch.

> **Not verified in this repository state:** `scripts/dev_up.sh` was not executed while writing
> this document — the work session that produced it is not allowed to run `docker`. It is
> documented from the script itself, which is the only authority on it; the commands inside it are
> the same ones that *were* run individually (bootstrap, migration runner, fixture seed are
> exercised by `tests/test_dev_up.py` and `tests/test_import_script.py`).

### Path B — the real database, through the Cloud SQL Auth Proxy

Cloud SQL sits on a private IP. The documented local route to it is the proxy on
**127.0.0.1:5432**:

```bash
cloud-sql-proxy --credentials-file <service-account.json> --port 5432 \
  project-a6cd5f66-cb83-4cbd-a21:europe-north2:spotify-ai-db
```

Then copy the example environment file and fill it in:

```bash
cp .env.example .env      # then edit it
uv run uvicorn spotify_ai.api.main:create_app --factory --host 127.0.0.1 --port 8765
```

The dev server does **not** use `--reload`: template, static and Python edits need a restart.

`.env` keys, **by name only** — never put a value in a document or a commit:

* Database. Either provider works; the DSN is derived from `CLOUD_PROVIDER`:

  | `CLOUD_PROVIDER` | keys |
  |---|---|
  | `google` (what the deployment uses) | `GCP_HOST` (`127.0.0.1` for the proxy), `GCP_PORT`, `GCP_DB`, `GCP_USER`, `GCP_PASSWORD`, `GCP_PROJECT_ID`, `GCP_REGION` |
  | `aws` (what `dev_up.sh` and CI use) | `RDS_HOST`, `RDS_PORT`, `RDS_DB`, `RDS_USER`, `RDS_PASSWORD`, `RDS_REGION` |

* AI rail (required for chat; the rest of the app works without it): `LLM_PROVIDER` plus the keys
  that rail needs — `PROXY_ENDPOINT` / `PROXY_TOKEN` / `PROXY_MODEL` for `proxy`, or
  `GCP_VERTEXAI_PROJECT_ID` / `GCP_VERTEXAI_LOCATION` / `GCP_VERTEXAI_MODEL_ID` (and
  `GCP_PROJECT_ID`, `GOOGLE_APPLICATION_CREDENTIALS`) for `google_genai`.
* App surface: `API_KEY` (gates `/api/*`), `SESSION_SECRET` **and** `SESSION_PASSWORD` (both, to
  turn the browser session gate on), `CORS_ORIGINS` (optional).
* Spotify: `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET`, `SPOTIFY_REDIRECT_URI`,
  `SPOTIFY_BROKER_URL`, and the `APPWRITE_*` keys the broker uses.
* Storage (exports): `CLOUD_STORAGE_PROVIDER` (defaults to `CLOUD_PROVIDER`) plus that provider's
  `*_BUCKET` / `*_PREFIX` pair — `GCP_STORAGE_BUCKET` / `GCP_STORAGE_PREFIX`,
  `S3_BUCKET` / `S3_PREFIX`, and the equivalents for the other providers.
* Scheduling: `LEARNING_SCHEDULER_ENABLED`, `ENRICHMENT_SCHEDULER_ENABLED` (both `true` by default
  *in-process*; the deployment sets both `false` because background work is Cloud Run Jobs there —
  see [Architecture](docs/architecture.md)).

What answering looks like afterwards (measured with this exact command, this checkout):

```bash
curl -s http://127.0.0.1:8765/health
# {"status": "ok", "db_available": true, "ai_available": true}

curl -s -o /dev/null -w '%{http_code} %{redirect_url}\n' http://127.0.0.1:8765/
# 303 http://127.0.0.1:8765/onboarding   ← the B-9 first-run screen owns the app until dismissed

curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8765/signin
# 200     ← the sign-in page always renders; it is only *enforced* when the pair below is set

curl -s -o /dev/null -w '%{http_code}\n' "http://127.0.0.1:8765/api/stats?from_date=2026-09-01&to_date=2026-09-27"
# 401     ← API_KEY is set; a browser page passes the same-origin check instead, curl does not
```

`/signin` is the login path, not `/login`: `/login` is the Spotify OAuth redirect.

### Migrations

`scripts/apply_migrations.py` owns the schema. The three flags that matter when you meet an
existing database live in [`docs/running-locally.md`](docs/running-locally.md); in short:
`--status` shows the ledger against the plan, `--dry-run` lists pending files without applying
them, and `--baseline` records the files as applied **without executing them** (refused unless the
ledger is empty) — which is what an already-migrated database needs. A populated database with no
ledger is refused outright rather than re-migrated.

## Running the tests

The suite is deterministic and offline: [`tests/conftest.py`](tests/conftest.py) pins the API key
off, the Spotify broker URL empty, the learning scheduler disabled and **both** session variables
empty at import time, so a developer's `.env` or shell cannot change what the tests exercise.
`CLOUD_PROVIDER` is deliberately left alone — the database DSN derives from it.

```bash
uv run ruff format && uv run ruff check --fix          # the repository's formatting and lint gates
bash scripts/ci.sh                                     # every gate scripts/ci.sh knows: format, check, ty, pytest, e2e
uv run pytest -q --tb=short --ignore=tests/e2e         # the unit/integration suite
```

Two markers opt into things a checkout does not have. `live` hits real external services; `e2e`
needs a running server and an installed Chromium. The browser suites resolve the browser Playwright
would use and **skip themselves with a reason** when the browser or the server on `:8765` is
missing:

```bash
uv run playwright install chromium      # once
uv run pytest -q tests/e2e
```

A per-test timeout of 180 s is configured (`pyproject.toml`) so a deadlock fails the run instead of
hanging it.

**Measured while writing this document (2026-09-27), with the commands shown:**

| Command | Result |
|---|---|
| `uv run pytest -q -p no:cacheprovider --collect-only --ignore=tests/e2e` | `1785 tests collected in 3.41s` |
| `uv run pytest -q -p no:cacheprovider --collect-only tests/e2e` | `51 tests collected in 0.42s` |
| `uv run pytest -q -p no:cacheprovider tests/e2e/test_mobile_journey.py -k harness` | `4 passed, 1 deselected in 8.63s` |
| `uv run python scripts/check_doc_refs.py` | `RESULT: PASS` |
| `uv run pytest -q -p no:cacheprovider tests/test_doc_freshness.py tests/test_changelog.py` | `136 passed` (nothing skipped — the Cloud SQL proxy was up, so the count checks really ran; the run took ~5 s) |

**Unverified.** A full pass/skip count for the whole suite is *not* restated here as a measurement:
running the whole suite is not allowed in the session that wrote this, and the collected counts
above are not a result. The most recent recorded run is in
[`docs/PROGRESS.md`](docs/PROGRESS.md) — **1,327 passed, 10 skipped, ~3 min (2026-09-27)** — with
the standing caveat recorded there: CI has never run the suite (KI-013), so that figure is a
developer-tree reading, not a CI result. The collected count also depends on which optional SDK
extras are installed; `tests/conftest.py` and the workflow both document that a bare `uv sync`
leaves the cloud-adapter tests unable to import their SDKs.

### Coverage and the offline suite's budget (I-3)

Two properties of the offline suite are *checked* rather than remembered, and both are properties of
the whole selection rather than of one module:

- **Coverage has a floor of 65 %**, enforced in `scripts/ci.sh` and in the `pytest` CI job
  (`--cov-fail-under`); the CI job also writes the report to the run summary and uploads
  `coverage.xml`/`htmlcov`. It is a floor, not a target: the last recorded repo-wide reading is
  **71 %** in [`docs/PROGRESS.md`](docs/PROGRESS.md), and this session did not re-measure it (the
  whole-suite run belongs to the campaign driver). What *was* measured here is the money path — the
  query builders — whose number is in the table below.
- **The offline suite has a 5-minute budget**, enforced by
  [`scripts/offline_suite_budget.py`](scripts/offline_suite_budget.py), which runs the same selection
  the campaign driver verifies, times it around pytest (startup included) and exits `2` when a green
  run overran. `scripts/ci.sh` calls it for its `pytest` step, so the budget is enforced where the
  project's other gates run. It prints the counts too, so "the suite is green" and "the suite fits"
  are one line:

```bash
uv run python scripts/offline_suite_budget.py                 # the offline suite, 300 s budget
uv run python scripts/offline_suite_budget.py --budget 240    # a tighter budget, deliberately
uv run python scripts/offline_suite_budget.py --cov-target 65 # the floor alongside the budget
```

**Measured while writing this subsection (2026-09-28):**

| Command | Result |
|---|---|
| `uv run pytest -q -p no:cacheprovider tests/test_queries_property.py --cov=spotify_ai.db.queries --cov-report=term-missing` | `75 passed in 1.18s`; `src/spotify_ai/db/queries.py` **80 %** (144 statements, 29 missed: the unreachable "follows an unbounded bucket" guard, and the async `update_track_audio_features` write, which needs a database) |
| `uv run pytest -q -p no:cacheprovider tests/test_offline_suite_budget.py` | `15 passed in 2.60s` |

**Unverified here.** The repo-wide reading behind the 65 % floor was **not** re-measured in this
session: running the whole offline suite is the campaign driver's job (it serializes it), so the
floor is set under the standing 71 % reading rather than under a fresh one. `scripts/ci.sh`'s full
gate run was not executed for the same reason.

## Data status — measured 2026-09-29

Verified against the live Cloud SQL instance (`spotify-ai-db`, PostgreSQL 17, `europe-north2`),
read locally through the Cloud SQL proxy. Every number below came from a query, not from a previous
document. Counters that grow with use (`conversation_memory`, `chat_sessions`, `chat_messages`,
`learning_runs`) are marked **~** and were read at **2026-09-29 19:35 CEST** — they move within the
hour, which is the point. Those readings are not gated by `tests/test_doc_freshness.py` (a reading is not a claim);
every other number in this table is, against the live database and `scripts/env_check.py`'s
one-day-of-plays tolerance.

| Table | Rows | Notes |
|---|---|---|
| `listening_history` | 271,744 | 2009-02-17 → 2026-09-30 (17.6 years); the live sync appends new plays |
| `tracks` | 84,968 | 54,122 of them played at least once |
| `artists` | 20,223 | 3,269 with genres |
| `albums` | 45,244 | |
| `track_features` | 79,560 | 93.64 % of the catalog; 414 *played* tracks still lack features |
| `user_playlists` | 1,829 | |
| `playlist_tracks` | 644,387 | |
| `saved_tracks` | 7,932 | Liked Songs |
| `saved_albums` | 3,740 | |
| `followed_artists` / `followed_users` | 143 / 9 | |
| `semantic_vibe_vectors` | 497 | per-track vibe embeddings — 0.58 % of the 84,968-track catalogue, and **0.92 %** of the 54,115 played tracks (the played share is what B-10's 95 % bar measures). See KI-009. |
| `conversation_memory` | **~106** | 45 observation · 4 behavioural pattern · 57 preference |
| `cultural_references` | 383 | per-row provenance (the artist's own page URL and the text read from it); filled by F-12, so the layer is no longer empty (KI-010) |
| `taste_profiles` / `taste_snapshots` | 21 / 21 | newest profile: v21, confidence 0.9961, 42,626 sample plays |
| `learning_runs` | **~1102** | ingest/enrich/taste audit trail; 18 historical errors in the audit trail's own history |
| `app_feedback` | 179 | explicit thumbs up/down that bends the ranking |
| `chat_sessions` / `chat_messages` | **~20 / ~654** | |

Database totals: **25 tables, 70 indexes, 4 materialised views (all populated), extensions
`plpgsql` + `vector`, 309 MB.** Plays per year: 2009 161 · 2010 3,096 · 2011 722 · 2012 3,676 ·
2013 4,161 · 2014 2,765 · 2015 199 · 2016 12,341 · 2017 32,120 · 2018 26,899 · 2019 39,493 ·
2020 18,456 · 2021 18,202 · 2022 20,701 · 2023 27,955 · 2024 25,113 · 2025 22,180 · 2026 13,472
(through 2026-09-30; the buckets sum to the 271,744 in the table above, and the live sync appends).

Two coverage numbers are the ones to watch, because they are the two the memory layer depends on. The
taste model v21, confidence 0.9961 over 42,626 plays — that sample is the plays inside the profile's
lookback window, and the model is rebuilt by the learning loop from listening history plus
enrichment. And the vibe vectors cover 497 of 84,968 tracks: the table and its vector indexes are
healthy, so the coverage gap is the open problem (KI-009), not the schema.

`scripts/reconcile_history.py`
([source](scripts/reconcile_history.py)) applies that rule, but **it is not runnable from a clean
checkout**: it reads the duplicate-id list it should delete from a fixed scratch path
(`~/.hermes/cache/scratch/dedup_delete_ids.json`), which is not committed and is not produced by any
script in this repository. The finding it acted on — 88,383 near-duplicate pairs, **zero** rows
unique to the older export, so nothing unique was lost — is recorded rather than re-verified while
writing this document.

**The last 414 played tracks** have no features and no duration. This is not an import failure:
every one of them is written as the literal string `null` in all five `Missing AF Batch` exports, so
the backfiller rejects them as incomplete (the target columns are NOT NULL). The gap is Spotify's
own endpoint restriction (recorded in the import audit — not re-checked while writing this): with
this app's client-credentials token `/v1/tracks` and `/v1/artists` return 200 while
`/v1/audio-features` returns **403**. Two routes could close it: re-export the
playlists that hold them from Skiley, or fetch them from a Spotify-shaped third party (ReccoBeats
returns values for these tracks (audit-reported; not independently re-verified), but they are ML
estimates and must be marked with a different provenance rather than mixed silently into the same
columns).

### Keeping the history true to the archive

A Spotify account can hold several export generations, and they do not agree on timestamps: the same
play appears as `2013-01-05 16:36:34+00:00` in one and `2013-01-05T16:36:33Z` in another — one second
apart, so `(ts, track_id, ms_played)` does not collide and a naive import doubles the table. Loading
the newest archive next to the older generation's rows produced exactly that: 88,383 near-duplicate
pairs, all 1–2 s apart, and **zero** rows unique to the older export.

The rule that keeps the newest generation: a row whose `(track_id, ts, ms_played)` is an archive key
stays; a row that is not an archive key but has an archive row for the same track within a couple of
seconds is the older export's recording of the same play, and goes.

`scripts/reconcile_history.py` implements that rule, but **as committed it cannot be run from a
clean checkout**: it reads its duplicate-id list from a fixed scratch path
(`~/.hermes/cache/scratch/dedup_delete_ids.json`) that is not committed and is not produced by any
script in this repository, and raises `FileNotFoundError` before touching the database (verified by
running `--dry-run`). The reconciliation it performed — 88,383 pairs collapsed, nothing unique lost
— is recorded here rather than re-run.

Import and reconciliation together:

```bash
uv run python scripts/import_extended_csv.py --csv <per-year export>.csv
uv run python scripts/backfill_audio_features_from_csv.py --source <features>.csv
uv run python scripts/backfill_track_durations.py --source <features>.csv
uv run python scripts/import_account_archive.py --source-dir "<export>/Spotify Account Data"
uv run python scripts/derive_track_metrics.py
```

Source exports (Spotify extended streaming history + audio-feature joins) are enumerated with their
coverage in [`docs/data-import-status.md`](docs/data-import-status.md).

## Architecture

```
CLI (spotify-ai)          FastAPI + Jinja2/HTMX web UI          Cloud Run
query / recommend         /dashboard /chat /insights            (europe-north2)
import / enrich           /memory /recommend /explore           + four Cloud Run Jobs
job <name>                /visualizer /cultural /compatibility  (ingest enrich taste snapshots)
                          /quiz /system-status /onboarding
        │                          │                                │
        └──────────────┬───────────┴────────────────┬───────────────┘
                       ▼                            ▼
              AI subsystem                Enrichment pipeline
              intent router + handlers    lyrics → cultural → vibe
              SSE chat streaming           → track stats → sentiment
              RAG memory (pgvector)        background scheduler
                       │                            │
                       └────────────┬───────────────┘
                                    ▼
                     PostgreSQL 17 + pgvector
                     25 tables · 4 materialised views · 4 HNSW indexes
```

**Stack**: Python 3.14 · FastAPI · SQLAlchemy 2.0 (sync + async) · PostgreSQL + pgvector ·
HTMX/Jinja2 (no JS build step) · pytest + Hypothesis + Playwright · Cloud Run + Cloud SQL on Google
Cloud.

The component map, the request paths through the middleware stack, where each kind of data lives,
the two environments and the invariants a change must not break are in
[`docs/architecture.md`](docs/architecture.md). How to run each piece is in
[`docs/running-locally.md`](docs/running-locally.md).

## Repository layout

```
src/spotify_ai/          the application
  ai/                    LLM client, intent classifier, router, handlers, RAG memory
  api/                   FastAPI app factory + REST/SSE/OAuth routers + the auth middleware
  analytics/             AnalyticsService, schemas, cache, telemetry
  cli/                   `spotify-ai` command line
  cloud/                 the storage facade (`s3.py`) over the provider adapters
  config/                pydantic-settings (env-driven) + startup validation
  core/                  key management, shared types
  db/                    ORM models, session, queries, importer, matviews
  enrichment/            audio features, lyrics, cultural, vibe vectors, sentiment
  jobs/                  the resumable vibe-vector backfill (B-10)
  services/              Spotify OAuth/sync, Appwrite broker, schedulers, ingest, taste,
                         recommendations, insights, quiz, compatibility
  web/                   Jinja2 templates, HTMX partials, CSS/JS
migrations/              13 forward SQL migrations (001, 001b, 002 … 012) + 3 rollbacks + the
                         golden schema hash
scripts/                 schema bootstrap, the migration runner, importers, env_check, dev_up,
                         bench_db (the Phase H benchmark)
deploy/gcp/              Dockerfile, Cloud Build pipeline, deploy scripts, job setup, runbook
spotify-oauth-function/  Appwrite Function — the live Spotify OAuth broker
smoke/                   live-DB smoke tests (`test_deployed.py`)
tests/                   unit, property (Hypothesis) and Playwright e2e suites
docs/                    known issues, architecture, running locally, deployment status,
                         memory strategy, progress, cost notes
```

## Spotify authentication

Spotify OAuth is brokered by an Appwrite Function at `https://auth.lunaclone.me` (function
`spotify-oauth`). It owns the Spotify client credentials, runs PKCE and stores the token pair in
Appwrite, so the Spotify dashboard only ever needs one redirect URI:
`https://auth.lunaclone.me/callback`.

| Broker route | Purpose |
|---|---|
| `/login` | 302 to `accounts.spotify.com/authorize` with PKCE S256 |
| `/callback` | Exchanges the code, stores the token pair |
| `/refresh` | Refreshes the stored access token |
| `/me` | Calls Spotify `/v1/me` with the stored token |

The app consumes it via `GET /api/spotify/connect`, `/api/spotify/broker-status` and
`/api/spotify/me`; `services/appwrite_broker.py` reads and refreshes tokens and falls back to the
Postgres `spotify_tokens` row when Appwrite is unset. `/api/spotify/login` and
`/api/spotify/callback` are deliberately public (a browser navigation and a cross-site redirect
cannot carry an API key).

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

The measured numbers and the decisions behind them:
[`docs/personalization-learning-loop.md`](docs/personalization-learning-loop.md). What memory
should become, and why Hindsight is *not* the answer for the product:
[`docs/memory-strategy.md`](docs/memory-strategy.md).

## Deployment

Google Cloud, `europe-north2`: Cloud SQL for PostgreSQL 17 + pgvector on a private IP, one Cloud Run
service reached over Direct VPC egress, Secret Manager for credentials, Artifact Registry + Cloud
Build for images, four Cloud Run Jobs with Cloud Scheduler for background work.

**Measured state and gaps: [`docs/deployment-status.md`](docs/deployment-status.md)** — that file is
the authority and this one does not restate its numbers. The deploy command is
`scripts/deploy.sh` (build, deploy, wait for `Ready`, assert the running image tag, run
`smoke/test_deployed.py`). Full plan, sizing and runbook:
[`docs/gcp-deployment-plan.md`](docs/gcp-deployment-plan.md); deploy assets: `deploy/gcp/`. What
shipped per image tag: [`CHANGELOG.md`](CHANGELOG.md).

## Documentation

| File | Contents |
|---|---|
| [`ROADMAP.md`](ROADMAP.md) | The roadmap: phases A–I with acceptance criteria, sequencing and open decisions |
| [`PROGRESS_REPORT.md`](PROGRESS_REPORT.md) | Latest progress report: finished/working roadmap items, mobile verification evidence, next steps |
| [`docs/architecture.md`](docs/architecture.md) | Components, request flow, where the data lives, the two environments, the invariants |
| [`docs/running-locally.md`](docs/running-locally.md) | The exact local sequence: database, migrations, app, e2e journey, tests |
| [`docs/known-issues.md`](docs/known-issues.md) | Numbered defect register (21 issues) with repro evidence and severities |
| [`docs/api.md`](docs/api.md) | Every key-only `/api/` path and the verdict E-11 recorded for it — documented admin API, wired into the UI or deleted |
| [`docs/deployment-status.md`](docs/deployment-status.md) | Live Google Cloud state, cost posture, redeploy procedure |
| [`docs/memory-strategy.md`](docs/memory-strategy.md) | Memory decision record (in-app pgvector vs Hindsight vs hybrid; the VM question) |
| [`docs/PROGRESS.md`](docs/PROGRESS.md) | Running progress log, with an explicit "unverified" list per entry |
| [`docs/roadmap-history.md`](docs/roadmap-history.md) | The previous roadmap generations, preserved verbatim |
| [`ARCHITECTURE.md`](ARCHITECTURE.md) | An earlier, longer subsystem map. **Some of its counts predate the current tree** (it names 8 migrations and a smaller test count); read it for the narrative, not for numbers |
| [`docs/database-architecture.md`](docs/database-architecture.md) | Schema reference, vector indexes |
| [`docs/data-import-status.md`](docs/data-import-status.md) | Import ledger, source exports, coverage gaps |
| [`docs/gcp-deployment-plan.md`](docs/gcp-deployment-plan.md) | Google Cloud plan and runbook |
| [`docs/personalization-learning-loop.md`](docs/personalization-learning-loop.md) | The learning loop: rails, ingest, taste model, recommendations, insights, enrichment |
| [`docs/sessions.md`](docs/sessions.md) | What a listening session is: the gap rule and its boundary, the knob that changes it, and the page that lists one (roadmap C-10) |
| [`docs/image-inspiration-inventory.md`](docs/image-inspiration-inventory.md) | Visual inspirations the UI work draws on |
| [`docs/image-and-pool-hygiene.md`](docs/image-and-pool-hygiene.md) | Pinned base images, the image-hygiene scan and its policy, and the derived connection pool (roadmap I-6) |
| [`docs/ci.md`](docs/ci.md) | Where the four gates run and what a green run means: GitLab CI is the runner of record, GitHub Actions is blocked by the account's $0 budget (KI-013), `scripts/ci.sh` is the local fallback (roadmap I-1) |
| [`docs/secret-rotation.md`](docs/secret-rotation.md) | The three credentials the leaked-secret task names: what the history holds, and the owner's rotation procedure |
| [`deploy/gcp/README.md`](deploy/gcp/README.md) | Deploy runbook and the known gaps after the first deploy |
| [`docs/superpowers/plans/`](docs/superpowers/plans/2026-07-16-subproject3-continuous-learning-memory.md) | Design specs and plans for the memory/learning subprojects |
| [`AGENTS.md`](AGENTS.md) | Working agreements for this repository |

## Security

- All credentials come from the environment or Secret Manager; `.env` is gitignored and no secret
  belongs in the tree. **Asserted, not just asked for**: `scripts/image_scan.py` scans the working
  tree and the whole git history for credentials, `scripts/check_image_hygiene.py` scans every file
  the Dockerfiles copy into an image, and both run in the harness (`scripts/ci.sh scan`, the
  workflow's `image-hygiene` job). What the history holds — and the rotation only the owner can
  run — is recorded in [`docs/secret-rotation.md`](docs/secret-rotation.md).
- Base images are pinned by digest, and the images the service ships are scanned for
  vulnerabilities on every run (`docs/image-and-pool-hygiene.md`).
- `API_KEY` guards `/api/*`. Browser calls from the app's own pages are exempted per-endpoint
  (`UI_API_PREFIXES` / `UI_ACTION_API_PATHS` in `src/spotify_ai/api/security.py`) and must prove they
  are same-origin via `Sec-Fetch-Site`; `tests/test_api_security.py` scans the templates and scripts
  so a new page cannot call an endpoint that is not allowed.
- **The browser session gate is opt-in.** `src/spotify_ai/api/session.py` puts a signed,
  stateless cookie in front of every surface — but only when `SESSION_SECRET` **and**
  `SESSION_PASSWORD` are both set, because `SESSION_SECRET` is a name this host's shared environment
  already sets. With either one missing, requests pass exactly as before. `SESSION_TOKEN_VERSION`
  is the revocation switch; `/health` and `/static/` are the only session-exempt paths and both
  exemptions are asserted by `tests/test_session_auth.py`.
- **The deployed revision does not have that gate configured**, so its access path is still Cloud
  Run IAM alone (anonymous → 403). That is KI-003 / roadmap P0-3. **Unverified here** — the claim
  is carried from `docs/deployment-status.md`, not checked in this session.
- Spotify tokens never leave the broker; the app reads them server-side only.
- The repository is private.
