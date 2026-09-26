# Spotify AI on Google Cloud — Deployment Plan

> Working document, not committed. Written after a full read of the repo at
> commit `b1365e5` (master, 2026-08-09) plus live inspection of the target GCP
> project. Region/edition/extension facts verified against current Google docs;
> prices are list prices at time of writing — re-check with the pricing
> calculator before committing.
>
> Local clone: `/home/hoffe/repos/spotify-ai`

---

## 1. What the app actually is (evidence from the repo)

A single-process, server-rendered **personal Spotify analytics + conversational
AI platform**. It is not a toy: 38k lines of Python, 965 test functions across
77 files, 0.7.0, with a shipped security-hardening pass.

| Dimension | Reality |
|---|---|
| Runtime | Python 3.14 + `uv`, FastAPI + uvicorn |
| Frontend | Jinja2 templates (13 pages) + HTMX 2.0 + inline-SVG charts + one 3,152-line CSS file. **No build step, no npm, no SPA.** |
| Backend | 13 API route modules, 13 intent handlers, SSE chat stream, ~24 raw-SQL query functions, 4 materialized views |
| Database | PostgreSQL 17 + pgvector 0.8.x — **required, not optional** |
| Vector columns | `track_features.feature_vector` Vector(12), `semantic_vibe_vectors.semantic_vibe_vector` Vector(128), `conversation_memory.memory_vector` Vector(768, HNSW, cosine) |
| Embeddings | `fastembed` BAAI/bge-base-en-v1.5 (768-d), in-process ONNX |
| Actual data volume | tracks 80,208 · track_features 80,171 · artists 42,269 · albums 100,992 · listening_history 305,657 · playlist_tracks 653,494 · user_playlists 1,775 · saved_tracks 7,807 (`docs/data-import-status.md`) → **~1.2M rows, well under 1 GiB** |
| Time span | 2009 → March 2026 |
| Cloud abstraction | 3 layers × 5 providers already implemented (DB / LLM / cloud storage), env-var selected |
| Deployment artifacts today | `Dockerfile` (multi-stage, ~190 MB), `docker-compose.yml` (redis + app), `deploy/oci/*` only. **No `deploy/gcp/` exists** — the repo's own audit lists it as a pending task. |

**Verified zero-code-change facts**

- `src/spotify_ai/db/session.py::_get_async_dsn()` handles any provider that
  isn't `aws`/`oracle` as `postgresql+asyncpg://user:pass@host:port/db`, and
  `Settings.get_db_config()` returns `gcp_host/gcp_port/gcp_db/gcp_user/
  gcp_password` for `CLOUD_PROVIDER=google`. So **`CLOUD_PROVIDER=google` works
  on the default engine path today** — no refactor needed for a plain Postgres
  endpoint.
- `migrations/001_schema_expansion.sql` already runs
  `CREATE EXTENSION IF NOT EXISTS vector;` — the pgvector bootstrap is in-repo.
- `scripts/apply_migrations.py` applies 001→008 in order over
  `async_session_factory`, so it works against any reachable Postgres.

**Verified blockers / rough edges found during the scan**

1. `src/spotify_ai/config/settings.py` builds the Vertex AI LLM config, but
   `src/spotify_ai/ai/abstract/google_vertexai.py::invoke_with_tools()`
   raises `NotImplementedError` (line 123). **`LLM_PROVIDER=google_vertexai`
   will break every tool-calling handler.** Keep `LLM_PROVIDER=proxy`.
2. `session.py` hardcodes `pool_size=50, max_overflow=50` for both sync and
   async engines. Cloud SQL `max_connections` is derived from instance memory;
   shared-core tiers are small (≈25–50). 50 connections × N Cloud Run instances
   will exhaust them.
3. **No base-schema creation path exists.** Migrations 001+ only `ALTER TABLE
   tracks …` — the 22 base tables must be created once (ORM `Base.metadata.
   create_all`) before migrations run. This is the single biggest provisioning
   gotcha.
4. `BackgroundScheduler` runs enrichment in-process. On Cloud Run with
   request-based billing, CPU is throttled to ~0 between requests, so scheduled
   enrichment will silently not run.
5. The `Dockerfile` builds with `uv sync --frozen --no-dev --extra aws` — wrong
   extra for GCP (`--extra gcp` pulls `google-cloud-storage` +
   `google-cloud-aiplatform`); `fastembed`'s ONNX model also downloads at first
   use (~hundreds of MB) unless baked into the image.
6. Committed secrets (private repo, but still): Appwrite API key `standard_…`
   in `tmp_deploy.py`, `tmp_deploy2.py`, `spotify-ai-job-tmp/*.py`; a Spotify
   client secret in `tmp_deploy.py` / `spotify-oauth-function/main.py`; a
   literal DB password in `scripts/import_workflow.sh`. **Rotate before the
   service becomes publicly reachable.**
7. `README.md` is a leftover "Parallel Test Example" stub that contradicts every
   other doc and `pyproject.toml`. Documentation hygiene, not a deployment
   blocker.
8. The API is unauthenticated by default (`AuthRateLimitMiddleware` is a no-op
   unless `API_KEY` is set) with `CORS: *`. Their own AGENTS.md says "personal
   tool — don't expose publicly".

---

## 2. Decision: which Google Cloud database

### Verdict: **Cloud SQL for PostgreSQL 17, Enterprise edition, region `europe-north2` (Stockholm), with pgvector.**

Reasoning, in order of weight:

1. **Only a Postgres-compatible managed engine can run this app unchanged.**
   The recommendation engine, RAG memory, and vibe search are built on
   Postgres-specific `<=>` cosine operators over HNSW indexes, plus 4
   materialized views and ~24 `TextClause` queries. The repo's own
   `docs/checker-audit-report.md` says it plainly: "pgvector is
   PostgreSQL-only — Oracle Autonomous DB and Alibaba PolarDB cannot run the
   recommendation engine, memory subsystem, or vibe vector search."
2. **Cloud SQL supports pgvector 0.8.5 on PostgreSQL 13+**, so every vector
   column (12-d, 128-d, 768-d HNSW) works, and `google_ml_integration` is there
   if you later want in-database embeddings via Vertex AI.
3. **`europe-north2` (Stockholm) supports Cloud SQL for PostgreSQL on both
   shared-core and dedicated-core machine types**, and Cloud Run is available
   in the same region — single-region, single-digit-ms app↔DB latency, closest
   region to the user. `europe-north1` (Finland) also works and already hosts
   this project's Cloud Run function.
4. **Cost matches the workload.** ~1.2M rows / <1 GiB / one user. Shared-core
   is enough; dedicated 1 vCPU gives headroom. AlloyDB's cheapest footprint is
   several times that for performance this dataset cannot use.

| Candidate | Works with the app? | Verdict |
|---|---|---|
| **Cloud SQL for PostgreSQL 17 + pgvector** | Yes — drop-in, default code path already supports `CLOUD_PROVIDER=google` | **Chosen.** Start `db-g1-small`, move to `db-custom-1-3840` if needed |
| AlloyDB for PostgreSQL | Yes (pgvector-compatible, plus ScaNN) | Not now. Min footprint is disproportionate to <1 GiB of data. Its 30-day free trial cluster is the cheap way to *measure* whether you ever need ScaNN. Upgrade path only. |
| BigQuery | No for the app; yes as an add-on | Cannot host transactional writes or HNSW. Excellent **mirror** for `listening_history` analytics/BI later (1 TiB/month free query). |
| Firestore / Datastore | No | Document store; no SQL, no pgvector, no materialized views |
| Spanner | No | No pgvector; Graph/SQL dialect rewrite; wrong cost model for one user |
| Cloud SQL for MySQL | No | No pgvector, SQL dialect differences |
| Self-managed Postgres on GCE | Yes | Rejected: patching and backups for no benefit at this size |
| Cloud SQL Enterprise Plus | Yes | Rejected for now. Buys managed connection pooling, read pool, data cache — only revisit if `max_connections` becomes the binding constraint |

**Why not Cloud SQL Enterprise Plus / AlloyDB yet:** both add 20–100% to the
bill to solve problems this dataset does not have. The one real risk with plain
Enterprise edition is connection exhaustion (see blocker 2), and that is a
config fix, not an edition purchase.

---

## 3. Target architecture

```
                    ┌──────────────────────────────────────────┐
   user (SE)  ────► │  Cloud Run (europe-north2)               │
                    │  spotify-ai  —  FastAPI + Jinja2 + SSE   │
                    │  Dockerfile → Artifact Registry          │
                    │  min-instances 0, timeout 3600 (SSE)     │
                    └──────┬───────────────┬───────────────────┘
                           │               │
        Direct VPC egress  │               │  Vertex/Gemini or
        (no connector)     │               │  existing LiteLLM proxy
                           ▼               ▼
        ┌──────────────────────────┐   ┌───────────────────────┐
        │ Cloud SQL PostgreSQL 17  │   │  Cloud Run Job:       │
        │ pgvector 0.8.x           │◄──│  spotify-ai enrich    │
        │ private IP only, 10 GiB  │   │  (Cloud Scheduler)    │
        │ backups + PITR           │   └───────────────────────┘
        └──────────────────────────┘
                           ▲
   Secret Manager ─────────┘   GCS bucket (cloud export)   Cloud Build (CI/CD)
```

Component map:

| Need | GCP service | Notes |
|---|---|---|
| Frontend + backend | **Cloud Run** (single container) | Jinja2 + static are served by the same FastAPI process; no separate hosting, no CDN required |
| Image registry | **Artifact Registry** (`europe-north2`) | `gcf-artifacts` already exists in `europe-north1`; create a clean repo |
| Database | **Cloud SQL for PostgreSQL 17** + pgvector | See §2. Private IP, no public IP |
| DB connectivity | **Direct VPC egress** | No Serverless VPC Access connector needed. Zero app changes: `GCP_HOST=<private ip>` |
| Alternative connectivity | cloud-sql-proxy **sidecar** on `127.0.0.1:5432`, or Cloud SQL socket volume mount | Sidecar is zero-code-change; socket mount needs a DSN patch (asyncpg `connect_args={"host": "/cloudsql/…"}`) |
| Secrets | **Secret Manager** | DB password, Spotify client id/secret, `API_KEY`, enrichment keys. Mounted as env vars so `Settings` picks them up unchanged |
| Embeddings | bake `fastembed` model into the image | Removes the multi-hundred-MB cold-start download |
| Enrichment | **Cloud Run Jobs** + **Cloud Scheduler** | Replaces the in-process `BackgroundScheduler`; `spotify-ai enrich …` already exists as a CLI |
| Exports | **Cloud Storage** | `CLOUD_STORAGE_PROVIDER=google`, `GCP_STORAGE_BUCKET=…`; `spotify-ai cloud export` already supports GCS |
| CI/CD | **Cloud Build** trigger on `master` | `deploy/cloudbuild.yaml` |
| Observability | Cloud Logging + Monitoring + uptime check on `/health` | `/health` already returns 503 when DB or AI service is down — use it as the probe |
| Access control | `API_KEY` + `CORS_ORIGINS`, optional IAP / Cloud Run invoker IAM + domain mapping | Spotify OAuth redirect URI must be updated to the final HTTPS URL |

---

## 4. Cost model

List prices at time of writing (Cloud SQL Enterprise, on-demand, Tier-1 rates:
vCPU $0.0413/h, memory $0.007/GiB-h, SSD $0.000232877/GiB-h ≈ $0.17/GiB-month,
backups ≈ $0.08/GiB-month).

| Item | Config | ≈ / month |
|---|---|---|
| Cloud SQL (lean) | `db-g1-small` shared core, 10 GiB SSD, no HA | **~$25** (Google's own pricing example shows $9.37 for the smallest shared-core tier in `us-central1`) |
| Cloud SQL (comfortable) | `db-custom-1-3840` (1 vCPU / 3.75 GiB), 10 GiB SSD | **~$51** ($30.15 vCPU + $19.16 memory + $1.70 storage) |
| Cloud SQL HA | add a standby | ×2 on compute — not needed for a personal tool |
| Backups | automated + PITR, a few GiB | ~$1 |
| Cloud Run | 1 vCPU / 1 GiB, scale to zero | **$0–5** for personal traffic; free tier covers 2M requests + 360k GiB-s + 180k vCPU-s per billing account |
| Cloud Run, always-warm | min-instances 1 with instance-based billing | ~$25 (0.5 vCPU) to ~$45 (1 vCPU) — only if cold starts annoy you |
| Artifact Registry | one image | <$1 |
| GCS / Secret Manager / Cloud Scheduler / Logging | trivial volumes | <$1 |
| **Realistic total** | lean + scale-to-zero | **~$15–35 / month** |
| **Realistic total** | comfortable + warm | **~$60–80 / month** |

Levers: 1-year commitment (−25%) / 3-year (−48%) on Cloud SQL compute if it
stays 24/7; or schedule instance stop/start for a demo-only deployment; the
$300 trial credit and the existing `Gemini block - 170 USD` budget already
cover the project. Cloud SQL has no permanent always-free tier — that is the
one line item you cannot zero out.

**Budget coupling warning:** the org-level hard block disables
`aiplatform` + `generativelanguage` when the Gemini budget trips. If the app
runs with `LLM_PROVIDER=google_vertexai`, an LLM-heavier month can take the
whole app's AI surface down. Keeping `LLM_PROVIDER=proxy` (your LiteLLM /
9Router pool) decouples DB hosting from the Gemini budget.

---

## 5. Phased plan

### P0 — Pre-flight (local, ~15 min)

Already true: `gcloud` SDK 586.0.0 installed, `hermes-vertex@project-a6cd5f66-cb83-4cbd-a21`
authenticated with `roles/owner`, billing account `01C4AA-F0AA64-279BD6` open,
project ACTIVE.

Missing APIs (verified: `sqladmin` and `compute` are **not** enabled):

```bash
gcloud services enable sqladmin.googleapis.com compute.googleapis.com \
  run.googleapis.com artifactregistry.googleapis.com secretmanager.googleapis.com \
  cloudbuild.googleapis.com cloudscheduler.googleapis.com vpcaccess.googleapis.com
```

Also rotate the leaked credentials (blocker 6) and decide the final hostname
(custom domain via Cloud Run domain mapping, or the default `*.run.app`).

### P1 — Provision the database (~30 min)

```bash
gcloud sql instances create spotify-ai-db \
  --database-version=POSTGRES_17 \
  --edition=ENTERPRISE \
  --tier=db-g1-small \
  --region=europe-north2 \
  --storage-type=SSD --storage-size=10GB --storage-auto-increase \
  --no-assign-ip \
  --network=default \
  --backup --enable-point-in-time-recovery \
  --database-flags=max_connections=100,maintenance_work_mem=262144

gcloud sql databases create spotify --instance=spotify-ai-db
gcloud sql users create spotify_ai --instance=spotify-ai-db --password="$(openssl rand -base64 24)"
```

Notes: `--no-assign-ip` keeps a private-only instance (private services access
on `default`); `maintenance_work_mem=262144` (256 MiB) avoids the classic
"could not resize shared memory segment" failure when building the 768-d HNSW
index. Reserve the password in Secret Manager the moment it is created.

### P2 — Create the schema in the right order (~20 min)

This is the step the repo does not automate end to end:

1. Connect through the Auth Proxy:
   `cloud-sql-proxy project-a6cd5f66-cb83-4cbd-a21:europe-north2:spotify-ai-db`
2. Create the 22 base tables once, from the ORM (they are not in the
   migrations): run a one-liner that imports `spotify_ai.db.models.Base` and
   calls `Base.metadata.create_all(sync_engine)`.
3. Apply migrations in order:
   `CLOUD_PROVIDER=google GCP_HOST=127.0.0.1 uv run python scripts/apply_migrations.py`
   (001 already does `CREATE EXTENSION IF NOT EXISTS vector`).
4. Import the data: `spotify-ai data import` / `scripts/import_real_data.py`
   against the same DSN, then verify counts against `docs/data-import-status.md`
   (tracks 80,208 · listening_history 305,657 · playlist_tracks 653,494).
5. Re-embed the memory vectors if the old 256-d rows are carried over
   (`scripts/reembed_memory_vectors.py` exists for exactly this).

### P3 — Build and deploy the app (~1 h)

Pre-work code changes (small, all in `deploy/gcp/` plus two one-line config
fixes):

- `deploy/gcp/Dockerfile` — copy `Dockerfile`, switch to `uv sync --frozen
  --no-dev --extra gcp`, and add a warm-up `RUN uv run python -c "from
  fastembed import TextEmbedding; TextEmbedding('BAAI/bge-base-en-v1.5')"` so
  the ONNX model is baked in.
- Patch pool sizing: make `pool_size`/`max_overflow` settings-driven instead of
  hardcoded 50/50 in `db/session.py` (so Cloud Run instance count × pool stays
  under `max_connections`).
- `deploy/gcp/cloudbuild.yaml` — build → push to Artifact Registry → `gcloud
  run deploy`.
- `deploy/gcp/README.md` — the runbook (the repo's audit already asks for this).

Deploy:

```bash
gcloud run deploy spotify-ai \
  --image=europe-north2-docker.pkg.dev/project-a6cd5f66-cb83-4cbd-a21/spotify-ai/app:latest \
  --region=europe-north2 --allow-unauthenticated \
  --vpc-egress=all-traffic \
  --network=default --subnet=default \
  --cpu=1 --memory=1Gi --concurrency=40 --max-instances=3 \
  --timeout=3600 \
  --set-env-vars=CLOUD_PROVIDER=google,GCP_HOST=<private-ip>,GCP_PORT=5432,GCP_DB=spotify,GCP_USER=spotify_ai,GCP_REGION=europe-north2,LLM_PROVIDER=proxy,PROXY_ENDPOINT=<proxy-url>,PROXY_MODEL=<model>,CLOUD_STORAGE_PROVIDER=google,GCP_STORAGE_BUCKET=<bucket>,API_KEY=<secret>,CORS_ORIGINS=https://<host> \
  --set-secrets=GCP_PASSWORD=spotify-db-password:latest,SPOTIFY_CLIENT_SECRET=spotify-client-secret:latest
```

`--timeout=3600` matters: the chat interface is SSE and long-lived.

### P4 — Background work + storage (~30 min)

- Cloud Run Job wrapping `spotify-ai enrich --mode vibe --limit N`, triggered by
  Cloud Scheduler (replaces `ENRICHMENT_SCHEDULER_ENABLED` in-process ticking).
- GCS bucket + lifecycle rule; set `GCP_STORAGE_BUCKET`; verify
  `spotify-ai cloud export` writes a real object.
- CI: Cloud Build trigger on `master` (ruff format/check + pytest against the
  pgvector service container, then deploy) — the existing
  `.github/workflows/tests.yml` can stay as the GitHub-side gate.

### P5 — Harden and verify

- Rotate every leaked secret; move them to Secret Manager.
- `API_KEY` + `CORS_ORIGINS` set; only `/api/spotify/*` needs to stay
  reachable for the OAuth redirect.
- Update `SPOTIFY_REDIRECT_URI` (currently `https://auth.lunaclone.me/callback`)
  to the deployed URL and register it in the Spotify dashboard.
- Budget alert for Cloud SQL + Cloud Run spend; uptime check on `/health`.
- Backups: confirm automated backup + PITR, and rehearse one restore.

---

## 6. Verification checklist (nothing below counts until it returns real output)

| # | Check | Command / signal |
|---|---|---|
| 1 | DB reachable from a Cloud Run instance | `/health` returns `{"status":"ok","db_available":true}` |
| 2 | pgvector installed | `SELECT extversion FROM pg_extension WHERE extname='vector';` → 0.8.x |
| 3 | Vector search works remotely | top-N vibe-cosine query returns rows, not an error |
| 4 | Row parity with local | track 80,208 · listening_history 305,657 · playlist_tracks 653,494 |
| 5 | HNSW index present | `\d+ conversation_memory` shows `idx_conversation_memory_vector` (hnsw, vector_cosine_ops) |
| 6 | Chat SSE end-to-end | `POST /api/chat/query` streams tokens; memory row appears in `conversation_memory` |
| 7 | Recommendation path | `POST /api/chat/recommend` returns pgvector candidates + LLM re-rank |
| 8 | Connection headroom | `SELECT count(*) FROM pg_stat_activity;` stays well under `max_connections` under load |
| 9 | Background job | Cloud Run Job execution shows Succeeded; `enrichment_jobs` row written |
| 10 | Cold start | time to first byte after scale-to-zero < ~5 s (model baked in) |

---

## 7. Open questions worth deciding before P3

1. Parity vs. two-DB: is Cloud SQL the single source of truth, and does BigQuery
   get a mirror of `listening_history` for BI (free tier covers it)?
2. Public URL or IAP-protected? The app was designed as a personal tool with no
   auth; Cloud Run IAM + IAP changes the Spotify OAuth callback story.
3. Does the LLM rail stay on the local LiteLLM/9Router proxy (needs a reachable
   endpoint from Cloud Run) or move to Vertex AI (needs the `invoke_with_tools`
   fix plus accepting the $170 Gemini budget coupling)?

---

## 9. Spotify OAuth: the Appwrite broker (decided, implemented)

Spotify auth is **already live and brokered outside GCP**, so Google Cloud does
not own it. Verified 2026-09-26 against the live services:

| Fact | Value |
|---|---|
| Broker URL | `https://auth.lunaclone.me` (custom domain, DNS → `appwrite.network`) |
| Backing | Appwrite Function `spotify-oauth`, runtime `python-3.14`, project `69e55525003b3a548682`, region `fra` |
| Endpoint | `https://fra.cloud.appwrite.io/v1` |
| Function routes | `/login`, `/callback`, `/refresh`, `/me` (plus `/` status JSON) |
| Token store | Appwrite database `lunaclone` → collection `spotify_tokens`, document `current` |
| PKCE states | collection `pkce_states` (168 stale documents from 2026-07-26 — safe to purge) |
| Spotify client id | `dcc2df507bde447c93a0199358ca219d`, redirect URI `https://auth.lunaclone.me/callback` |
| Live proof | `GET /login` → 301 to `accounts.spotify.com/authorize` with S256 PKCE; `GET /me` → profile `willexmen` (SE, premium) |

Because the broker already owns the Spotify credentials and the registered
redirect URI, the Spotify dashboard needs no new URI for the GCP deployment.
`CLOUD_PROVIDER=google` has nothing to do with it: the broker never touched AWS
(its store is Appwrite's own database). The AWS reference in the app is the RDS
data warehouse, which Cloud SQL replaces.

### What was implemented (branch `feat/appwrite-spotify-broker`)

| File | Change |
|---|---|
| `src/spotify_ai/services/appwrite_broker.py` | New client: reads `lunaclone/spotify_tokens/current`, refreshes via `<broker>/refresh`, exposes `profile()` |
| `src/spotify_ai/config/settings.py` | `spotify_broker_url`, `appwrite_endpoint`, `appwrite_project_id`, `appwrite_api_key`, `appwrite_database_id`, `appwrite_tokens_collection_id`, `spotify_broker_enabled` |
| `src/spotify_ai/services/spotify_service.py` | `get_valid_access_token()` prefers the broker, falls back to the Postgres row |
| `src/spotify_ai/api/spotify_routes.py` | `GET /api/spotify/connect` (302 → broker login), `GET /api/spotify/broker-status` |
| `.env.example`, `AGENTS.md`, `CLAUDE.md` | Documented the broker variables |

Deployed env for Cloud Run once on GCP:

```
SPOTIFY_BROKER_URL=https://auth.lunaclone.me
APPWRITE_ENDPOINT=https://fra.cloud.appwrite.io/v1
APPWRITE_PROJECT_ID=69e55525003b3a548682
APPWRITE_API_KEY=<Secret Manager: appwrite-api-key>
APPWRITE_DATABASE_ID=lunaclone
APPWRITE_TOKENS_COLLECTION_ID=spotify_tokens
SPOTIFY_REDIRECT_URI=https://auth.lunaclone.me/callback
```

### Broker persist bug — FIXED AND DEPLOYED

The deployed function could not persist refreshed tokens: `_save_token` created
the document with `documentId="current"` on every save, which returns 409
`document_already_exists` once the document exists, so every refresh was
silently dropped and consumers kept reading a stale access token. `GET /me`
still returned a live profile because that handler refreshes in-process without
persisting.

Fixed in `spotify-oauth-function/main.py`: `_save_token` PATCHes
`documents/current` and only falls back to create when the update reports the
document missing; it returns a bool and logs the failure instead of swallowing
it. The same file also had `except json.JSONDecodeError, ValueError:` (Python 2
syntax) — the committed source did not parse, so the repo copy was not the
deployed revision.

Deployed 2026-09-26 as deployment `6ab72f5711bf9cf54c6a` (ready) via
`POST /v1/functions/spotify-oauth/deployments` with the project API key.
Rollback path: re-deploy the previous revision by creating a deployment with
`deploymentId=6a665c4638fedea34c41` and `activate=true` (the status endpoint can
only cancel a build, it cannot reactivate an older deployment).

Verification after deploy:

| Check | Result |
|---|---|
| `GET /` | 200 `{"status":"running"}` |
| `GET /login` | 301 to Spotify authorize, `code_challenge_method=S256` |
| `POST /refresh` then re-read document | `$updatedAt` moved to `2026-09-26T02:35:39.105+00:00`, `expires_at` = now + 3600 s, token length 316 → 363 |
| `GET /me` | profile `willexmen` (SE, premium) |
| App-side `AppwriteSpotifyBroker.get_valid_access_token()` | 363-char token, no refresh needed, no warning |

Still open (unchanged): the 168 stale `pkce_states` documents were left in place
on request.

---

## 10. Google Cloud state as built (2026-09-26)

### Provisioned

| Resource | Value |
|---|---|
| Project | `project-a6cd5f66-cb83-4cbd-a21` (number 965165278348), billing `01C4AA-F0AA64-279BD6` |
| Instance | `spotify-ai-db` — Cloud SQL for PostgreSQL **17.11**, Enterprise edition, `db-g1-small` (shared core, 1.7 GiB), region **europe-north2 (Stockholm)** |
| Storage | 20 GiB SSD with auto-increase, automated backups 02:00, 7 retained, Sunday maintenance window |
| Addresses | private `10.21.0.3` (VPC `default`, private services access range `10.21.0.0/16`) + public `34.51.209.230` with **no authorized networks** (Auth Proxy / IAM only) |
| Database / user | `spotify` / `spotify_ai` (password generated, stored only in `~/.config/ai/unified.env` and the gitignored repo `.env`) |
| Schema | pgvector **0.8.5**, 22 base tables, 4 materialized views (`daily_listening`, `hourly_patterns`, `platform_usage`, `artist_affinity`), 3 HNSW indexes over `feature_vector(12)`, `semantic_vibe_vector(128)`, `memory_vector(768)`, 44 indexes total |
| APIs enabled | `sqladmin`, `compute`, `servicenetworking`, `secretmanager` (plus the pre-existing `run`, `artifactregistry`, `cloudbuild`, `aiplatform`, …) |

### Why the public IP exists

Cloud Run will reach the instance over its **private** IP with Direct VPC
egress (no public exposure, no connector). The public IP is only for
developer/migration traffic from the WSL host, which is not inside the VPC, and
it is firewalled to nothing — with no authorized networks the only way in is
the Cloud SQL Auth Proxy (`/home/hoffe/bin/cloud-sql-proxy`, v2.25.4), which
authenticates with the `hermes-vertex` service account. It can be dropped once
the bulk load is done and all access moves to Cloud Run.

### Runbook used

```bash
# developer tunnel to the instance (background)
/home/hoffe/bin/cloud-sql-proxy --credentials-file ~/.gcp/hermes-vertex.json \
  --port 5432 project-a6cd5f66-cb83-4cbd-a21:europe-north2:spotify-ai-db

# 1. base schema: pgvector + 22 tables (a fresh DB has none — migrations only ALTER)
uv run python scripts/bootstrap_schema.py
# 2. migrations 001 → 008 (indexes, materialized views, PKCE, 768-d memory vector)
uv run python scripts/apply_migrations.py
# 3. listening history from the account export (idempotent, unique index on ts/track_id/ms_played)
uv run python scripts/import_extended_csv.py --csv <extended_spotify_history.csv> --batch-size 1000
# 4. analytics materialised views (the importer now does this itself at the end;
#    run it by hand after any other write path, e.g. a psql COPY)
uv run python -m spotify_ai.db.matviews
```

The four materialised views are **not** maintained by inserts into
`listening_history`. They only change on an explicit `REFRESH`, so a load that
skips step 4 leaves every matview-backed endpoint reporting zeros — the daily
totals inside `/api/stats`, the dashboard's trend/platform/hourly-heatmap
widgets, and artist affinity — while lifetime totals and unique-artist counts
(which read raw tables) look correct. That mismatch is what makes the failure
look like a partial database rather than a stale view. All four views carry a
unique index (`idx_daily_listening_day`, `idx_artist_affinity_id`,
`idx_hourly_patterns_hour`, `idx_platform_usage_platform`), so the refresh runs
`CONCURRENTLY` and does not block readers.

### Data load status

Source: `extended_spotify_history.csv` (59.9 MB, 237,217 rows) found in the
OneDrive rclone mirror; the copies under `OneDrive - lunaclone.me/backup/` and
`.9router/Attachments/` are dehydrated OneDrive placeholders and cannot be read
from WSL. The CSV holds **234,936 play events** with track URIs, 42,707 unique
tracks, 9,919 artists, 21,683 albums.

**Loaded — complete.** `uv run python scripts/import_extended_csv.py --batch-size 2000`
finished in **185 s**: 162,482 events inserted, 72,454 already present, and the
matviews refreshed at the end. Cloud SQL now holds **220,204 listening_history
rows spanning 2010-05-03 to 2024-05-05** (14.0 years, 6,891 hours), 42,707
tracks, 21,683 albums, 9,919 artists; `daily_listening` covers 2,902 days,
`platform_usage` 293 platforms and `artist_affinity` 9,919 artists. The
14,732-event gap between the 234,936 read and the 220,204 stored is
duplicate `(ts, track_id, ms_played)` triples in the export itself.

Two defects surfaced during the load and are fixed:

1. **One round trip per row.** The entity sync passed a list of parameter sets
   to `Connection.execute`, which SQLAlchemy turns into *executemany* — a
   separate INSERT per row. For 42,707 tracks plus 21,683 albums that is ~65,000
   round trips through the Auth Proxy; the run sat in the albums phase for 40
   minutes and had not finished. Chunked multi-row `INSERT ... VALUES` (via
   `_insert_missing`) reduced the whole load to 185 s.
2. **`listening_history.platform` was `VARCHAR(64)`.** Spotify's export writes
   Cast/TV device strings up to 74 chars ("Partner google cast_tv;Chromecast;;…"),
   which aborted the insert with `StringDataRightTruncation` at event ~59,219 of
   234,936. Migration `009_widen_platform.sql` widens it to `VARCHAR(255)`. The
   ALTER also rebuilds `platform_usage`, because the view selects that column and
   PostgreSQL refuses a type change under a dependent rule.

Genre distribution is still empty (`[]`): `genre_hint`/`/api/genres` read the
enrichment tables, and the Spotify genre enrichment step has not been run.

### Verified end to end

Served by `uvicorn` against Cloud SQL through the Auth Proxy (`CLOUD_PROVIDER=google`):

| Check | Result |
|---|---|
| 12 pages (`/`, `/chat`, `/insights`, `/recommend`, `/memory`, `/explore`, `/visualizer`, `/cultural`, `/compatibility`, `/quiz`, `/system-status`) | HTTP 200, HTML, real data |
| 9 HTMX fragments (`/dashboard/*`, `/explore/chart`) | HTTP 200 |
| `POST /api/system/cache/flush` | cleared 19 entries, returned 0.45 s later with fresh numbers |
| `GET /api/stats?from_date=2009-01-01&to_date=2026-09-26` | `220204 plays, 6890.98 hours, 9919 artists, 42707 tracks` |
| `GET /api/top-artists?period=3650&limit=5` | BROCKHAMPTON 2,637 plays, The Smiths 1,680, Freddie Gibbs 1,540, $uicideboy$ 1,530, Kanye West 1,360 |
| `GET /api/stats` (no dates) | 0 plays — correct: it defaults to the current month, which has no rows yet |
| `GET /api/top-artists?period=3650` before the load | `[]` — correct: a trailing 10-year window starts 2016 and the loaded rows were all from 2010 |
| `GET /api/spotify/broker-status` | broker configured, token present |
| `GET /api/spotify/connect` | 302 → `https://auth.lunaclone.me/login` |

`/dashboard` renders 220,204 plays, 6,891 hours, 9,919 artists, 42,707 tracks
and a 14.0-year span, 148.6 KB with 28 inline SVGs and no degraded banner. The
same page was 26.8 KB with only the 3,000-event pilot loaded and the matviews
empty, and 34.8 KB with the pilot but the matviews refreshed — the difference is
entirely the trend/platform/heatmap widgets, which read the matviews.

Two readings of "zero" here are *not* bugs: `/api/stats` without dates defaults
to the current calendar month, and the trailing-period endpoints
(`period` ≤ 3650 days) cannot reach data older than ten years. For an
anchored/back-dated dataset, `DATA_ANCHOR_DATE` (settings → `AnalyticsService`)
moves "today" onto the newest row so those endpoints see the loaded data.

### Still missing in the app

- The explorer's artist/genre/platform selects are accepted by
  `/explore/chart` but ignored: `AnalyticsService` has no per-dimension
  filtering, so the fragment renders the unfiltered series rather than
  pretending to filter. Adding filtered aggregates is the follow-up.
- `/api/spotify/login` (the app's own PKCE flow) returns 500 by design — the
  broker is the supported path; the built-in flow was never exercised on Cloud
  SQL.

## 11. Deployed to Cloud Run (2026-09-26)

### What is running

| Thing | Value |
| --- | --- |
| Service | `spotify-ai`, region `europe-north2`, revision `spotify-ai-00001-wgn` |
| URL | `https://spotify-ai-rhstl3e6ra-ma.a.run.app` (**IAM-protected**, no `--allow-unauthenticated`) |
| Image | `europe-north2-docker.pkg.dev/project-a6cd5f66-cb83-4cbd-a21/spotify-ai/app:latest` (2.1 GB) |
| Resources | 2 vCPU / 2 GiB, concurrency 40, `min-instances=0`, `max-instances=3`, timeout 3600 s |
| Connectivity | Direct VPC egress (`--vpc-egress=all-traffic`, network/subnet `default`) to the Cloud SQL private IP `10.21.0.3` |
| Secrets | `GCP_PASSWORD`, `APPWRITE_API_KEY`, `API_KEY`, `SPOTIFY_CLIENT_SECRET` from Secret Manager |
| Artifacts | `deploy/gcp/{Dockerfile,build-local.sh,cloudbuild.yaml,README.md}` |

No DSN patch was needed: the app's `host:port` DSN works unchanged because the
route is the private IP over VPC egress, not the `/cloudsql` socket mount.

### Verification (real output, not intent)

Through `gcloud run services proxy spotify-ai --region=europe-north2 --port=8081`:

```
GET /            -> HTTP 200, 148633 bytes, degraded banner: 0
                   220,204 plays | 6,891.0 hours | 9,919 artists
                   | 14.0 years | 42,707 tracks
GET /api/stats   -> HTTP 200
   {"total_plays":220204,"total_hours":6890.98,"unique_artists":9919,"unique_tracks":42707}
```

Identical to the local numbers, and the byte count matches the local page exactly
(148,633), so the container is reading the same loaded Cloud SQL data over the
private path. Cloud Run's own logs show `Default STARTUP TCP probe succeeded` and
the two requests above at `200 OK`, with no errors.

The same image was first verified locally against the Cloud SQL Auth Proxy
(`GCP_HOST=host.docker.internal`, published on 8099) before any cloud build ran.

### Facts learned while deploying

- **`.dockerignore` in this repo was broken for any container build**: it
  excluded `uv.lock` (so `uv sync --frozen` cannot resolve) and `*.md` (so
  `COPY README.md` fails). Fixed, with `!README.md` re-included.
- **A manual `gcloud builds submit` has no `$SHORT_SHA`** — it is a trigger-only
  variable. Tagging with it produced `invalid image name ".../app:"`. The
  pipeline now uses a `_TAG` substitution defaulting to `latest`.
- **Cloud Build's service account for this project is the default compute SA**
  (`965165278348-compute@developer.gserviceaccount.com`). Its first
  `gcloud run deploy` inside the build failed with
  `PERMISSION_DENIED: Permission 'run.services.get' denied`; the same command
  from the WSL gcloud succeeded immediately. Explicitly granting
  `roles/run.admin`, `roles/iam.serviceAccountUser` and `roles/cloudsql.client`
  resolved it.
- **`--no-cpu-throttling` is not needed**: SSE streams keep CPU while their
  request is open. Throttling an idle instance is what makes scale-to-zero cheap.
- **Docker Desktop's WSL bind-mount shim resolves `/home/hoffe/...` to an empty
  directory**, so local container builds must stream their context
  (`tar -cf - . | docker build -`) — see `deploy/gcp/build-local.sh`. Also: the
  Windows host port 8080 is already taken (CloakBrowser manager), use another.

### Gaps that remain after this deploy

1. **The LLM rail is unreachable from Cloud Run.** `LLM_PROVIDER=proxy` points at
   the LiteLLM/9Router process on the WSL host with no tunnel, so chat and
   recommendation endpoints fail while pages and analytics work. Either fix
   `invoke_with_tools` in `src/spotify_ai/ai/abstract/google_vertexai.py` and
   move to Vertex, or expose the proxy at a stable URL.
2. **`CLOUD_STORAGE_PROVIDER=local`** — `/api/export` writes inside the instance.
3. **In-process enrichment ticker** only runs while an instance is alive; it is a
   Cloud Run Job + Cloud Scheduler candidate.
4. **`DATA_ANCHOR_DATE` is unset**, so month-defaulted endpoints return zero
   against a dataset ending 2024-05-05.
5. **Public access is undecided.** The service is IAM-only; opening it needs
   `--allow-unauthenticated` plus a decision about the app's `API_KEY` and its
   permissive CORS.



