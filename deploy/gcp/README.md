# Deploying SpotRecap to Cloud Run (europe-north2)

The image is one artifact serving both the API and the server-rendered pages
(`src/spotify_ai/web/pages.py`), so there is no separate frontend to deploy.

```
deploy/gcp/
├── Dockerfile                 # python:3.14-slim runtime, `gcp` extra, fastembed model baked in
├── cloudbuild.yaml            # build + push + deploy in Cloud Build
├── jobs.sh                    # 10 Cloud Run Jobs + Cloud Scheduler triggers
├── verify_deploy.sh           # A-5 post-deploy assertions
├── extract_service_env.py     # copies the service's env/secrets to the jobs
├── scale.env                  # pool-sizing inputs
├── monitoring.sh              # alert policies (A-9)
├── cloudsql_schedule.sh       # guarded Cloud SQL start/stop tools
├── cloudsql_restore_drill.sh  # backup restore drill
└── README.md
```

## Live topology (migrated 2026-12-29)

| Thing | Value |
| --- | --- |
| Project | `project-fd9154a1-b4b1-47b5-8d2` |
| Region | `europe-north2` (Stockholm) |
| SpotRecap Cloud Run | `https://spotify-ai-uousjhgyea-ma.a.run.app` (2 vCPU / 2 GiB, min 0, max 3, timeout 3600 s) |
| Hindsight Cloud Run | `https://hindsight-uousjhgyea-ma.a.run.app` (2 vCPU / 4 GiB, min 0, max 1) |
| Cloud SQL | `spotify-ai-db`, private IP `10.75.0.3`, public IP `34.51.234.151`; databases `spotify` and `hindsight`; user `spotify_ai` for the app |
| Artifact Registry | `europe-north2-docker.pkg.dev/project-fd9154a1-b4b1-47b5-8d2/spotify-ai/app` |
| Runtime SA | `spotify-ai-run@project-fd9154a1-b4b1-47b5-8d2.iam.gserviceaccount.com` |
| Hindsight SA | `hindsight-run@project-fd9154a1-b4b1-47b5-8d2.iam.gserviceaccount.com` |
| Scheduler SA | `spotify-ai-scheduler@project-fd9154a1-b4b1-47b5-8d2.iam.gserviceaccount.com` |
| Export bucket | `gs://project-fd9154a1-b4b1-47b5-8d2-exports` |
| LiteLLM proxy (Heroku EU) | `https://spotrecap-litellm-67da2061f8ac.herokuapp.com` |
| n8n (Heroku EU) | `https://spotrecap-n8n-0f25b3ff98bc.herokuapp.com/` |

Secret Manager names bound to Cloud Run (never commit values):
`spotify-db-password`, `hindsight-db-password`, `hindsight-database-url`,
`spotify-client-id`, `spotify-client-secret`, `appwrite-api-key`,
`spotify-app-api-key`, `proxy-token`, `opencode-go-api-key`, `redis-url`.

The app and Hindsight share one Cloud SQL instance. Cloud SQL has backups + PITR
on, `max_connections=150`, and a 20 GiB disk. The restored `spotify` database has
27 applied migrations, including `027_roadmap_v7_perf_and_memory.sql` and all six
performance indexes. Migrated VPS dumps are kept at
`gs://project-fd9154a1-b4b1-47b5-8d2-exports/backups/`
(`spotify-app-20261229.sql.gz`, `hindsight-20261229.sql.gz`).

## Build and deploy

```bash
# From the repository root; requires gcloud auth for project-fd9154a1...
bash scripts/deploy.sh
```

`scripts/deploy.sh` runs Cloud Build (`deploy/gcp/cloudbuild.yaml`), waits for the
revision to be Ready, checks the image tag, runs `deploy/gcp/verify_deploy.sh`,
runs `smoke/test_deployed.py`, then re-points the Cloud Run Jobs at the new image.
The service stays **IAM-private** (anonymous requests get 403); reach it with:

```bash
gcloud run services proxy spotify-ai --region=europe-north2 \
  --project=project-fd9154a1-b4b1-47b5-8d2 --port=8081
```

Direct build:

```bash
gcloud builds submit --config deploy/gcp/cloudbuild.yaml \
  --project project-fd9154a1-b4b1-47b5-8d2 --substitutions=_TAG=$(git rev-parse --short HEAD) .
```

## Local database access via the Cloud SQL Auth Proxy

```bash
cloud-sql-proxy --credentials-file <service-account.json> --port 15432 \
  project-fd9154a1-b4b1-47b5-8d2:europe-north2:spotify-ai-db
```

Then set `CLOUD_PROVIDER=google`, `GCP_HOST=127.0.0.1`, `GCP_PORT=15432`,
`GCP_DB=spotify`, `GCP_USER=spotify_ai`, `GCP_PASSWORD` from Secret Manager.
Apply migrations with `uv run python scripts/apply_migrations.py`.

## Runtime configuration

Plain env vars (see `cloudbuild.yaml`): `CLOUD_PROVIDER=google`, `GCP_HOST=10.75.0.3`,
`GCP_PORT=5432`, `GCP_DB=spotify`, `GCP_USER=spotify_ai`, `GCP_PROJECT_ID`,
`GCP_REGION=europe-north2`, `LLM_PROVIDER=proxy`, `PROXY_MODEL=spotify-chat`,
`PROXY_ENDPOINT=https://spotrecap-litellm-67da2061f8ac.herokuapp.com/v1/chat/completions`,
`LLM_BACKGROUND_PROVIDER=openai_compatible`, `LLM_BACKGROUND_ENDPOINT` (same LiteLLM URL),
`LLM_BACKGROUND_MODEL=spotify-chat`, `CLOUD_STORAGE_PROVIDER=google`,
`GCP_STORAGE_BUCKET=project-fd9154a1-b4b1-47b5-8d2-exports`,
`HINDSIGHT_URL` / `HINDSIGHT_API_URL=https://hindsight-uousjhgyea-ma.a.run.app`,
`HINDSIGHT_BANK=spotify-ai`, `SPOTIFY_REDIRECT_URI=https://spotrecap.com/api/spotify/callback`,
`LEARNING_SCHEDULER_ENABLED=false`, `ENRICHMENT_SCHEDULER_ENABLED=false`.

Secret bindings (`--set-secrets`): `GCP_PASSWORD`, `APPWRITE_API_KEY`, `API_KEY`,
`SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET`, `PROXY_TOKEN`,
`LLM_BACKGROUND_API_KEY`.

Deliberate choices:

- **No `--allow-unauthenticated`.** The app has no user accounts of its own; a
  public URL would expose listening history to anyone who guesses it. Use the
  proxy above until the public access decision for `spotrecap.com` is made.
- **`--timeout=3600`** because `/api/chat` streams over SSE.
- **`--concurrency=40`, `max-instances=3`** keeps the derived DB pool within
  `max_connections` (see `scale.env` and `src/spotify_ai/config/pool_sizing.py`).
- **`--vpc-egress=private-ranges-only`** with `--network=default --subnet=default`
  reaches Cloud SQL's private IP; all traffic would break Google API calls unless
  Private Google Access / NAT exists.
- **`--min-instances=0`** (scale-to-zero); cold starts include ONNX model load
  from the baked image.

## Background jobs and Hindsight

```bash
bash deploy/gcp/jobs.sh
```

Creates/updates 10 Cloud Run Jobs and their Cloud Scheduler triggers in
`europe-west1` (`Europe/Stockholm`). To re-point jobs after a deploy without
touching schedules, pass `--skip-schedules` (what `scripts/deploy.sh` does).

Hindsight runs as a second Cloud Run service (`hindsight`), using the `hindsight`
database on the same Cloud SQL instance. It needs 4 GiB (2 GiB OOMs while loading
local embeddings/reranker models) and `--ingress=all` with unauthenticated access
so Cloud Run-to-Cloud Run calls work (the app client does not mint IAM tokens).
First recall after idle can take ~50 s; the app times out fast and falls back to
pgvector until Hindsight is warm.

## Verification

```bash
bash deploy/gcp/verify_deploy.sh --tag "$(git rev-parse --short HEAD)" \
  --url https://spotify-ai-uousjhgyea-ma.a.run.app
uv run python smoke/test_deployed.py --tag "$(git rev-parse --short HEAD)" \
  --url https://spotify-ai-uousjhgyea-ma.a.run.app
```

Smoke test needs `API_KEY` (from Secret Manager `spotify-app-api-key`) in the
environment or in the local `.env`. Also check `/health` (`db_available` and
`ai_available`), `/api/system/status` (`db_connected`, `llm_provider=proxy`,
`llm_model=spotify-chat`), and Hindsight `/health`.

## Heroku sidecars (EU)

- **LiteLLM proxy** — `spotrecap-litellm`, Standard-2X dyno, slim LiteLLM image
  with `spotify-chat`, `spotify-chat-cheap`, `spotify-chat-pro` aliases on
  OpenCode Go. `PROXY_TOKEN` uses Secret Manager `proxy-token`.
- **n8n** — `spotrecap-n8n`, Standard-2X dyno, Heroku Postgres `essential-0`,
  Heroku Key-Value Store `mini`. Webhook/editor base URL:
  `https://spotrecap-n8n-0f25b3ff98bc.herokuapp.com/` (set
  `REPLICA_N8N_BASE_URL` / `CLOUDY_N8N_BASE_URL`). KV URL is in Secret Manager
  `redis-url`; the app does not consume Redis yet.

## DNS cutover for `spotrecap.com` (not applied yet)

Current DNS points `spotrecap.com` and `www.spotrecap.com` A → `164.37.124.101`
(onecom VPS). To move to Cloud Run:

1. Verify `spotrecap.com` ownership in the new Google account and create Cloud
   Run domain mappings for `spotrecap.com` and `www.spotrecap.com` → `spotify-ai`.
2. Replace the apex records:
   - `spotrecap.com` A: `216.239.32.21`, `216.239.34.21`, `216.239.36.21`, `216.239.38.21`
   - `spotrecap.com` AAAA: `2001:4860:4802:32::15`, `2001:4860:4802:34::15`, `2001:4860:4802:36::15`, `2001:4860:4802:38::15`
   - `www.spotrecap.com` CNAME: `ghs.googlehosted.com`
3. Keep `spotrecap.cloud` on the VPS until the new domain verifies.
4. Decide access: Cloud Run is IAM-private today; for public cutover either allow
   unauthenticated access (and set `SESSION_SECRET` / `SESSION_PASSWORD` to enable
   the owner login gate) or front it with an authenticated proxy.

Spotify OAuth redirect URI: `https://spotrecap.com/api/spotify/callback`
(`/api/spotify/login` emits it; built-in PKCE flow, broker disabled).

## Estimated monthly cost

GCP ≈ **$33–40/month** (Cloud SQL `db-g1-small` ~$25.55 + 20 GiB SSD ~$3.40 +
backups/PITR; Cloud Run scale-to-zero; 10 scheduler jobs). Heroku ≈
**$108/month** (LiteLLM Standard-2X $50 + n8n Standard-2X $50 + Postgres
Essential 0 ~$5 + Key-Value Store Mini $3); the `$300` Heroku credit lasts
~2.8 months. LLM provider usage is billed separately through LiteLLM.
