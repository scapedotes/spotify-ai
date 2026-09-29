# Deploying Spotify AI to Cloud Run (europe-north2)

The image is one artifact serving both the API and the 12 server-rendered pages
(`src/spotify_ai/web/pages.py`), so there is no separate frontend to deploy.

```
deploy/gcp/
├── Dockerfile        # python:3.14-slim runtime, `gcp` extra, fastembed model baked in
├── build-local.sh    # build locally (streams the context out of WSL)
├── cloudbuild.yaml   # build + push + deploy in Cloud Build
└── README.md         # this file
```

## Prerequisites (already provisioned)

| Thing | Value |
| --- | --- |
| Project | `project-a6cd5f66-cb83-4cbd-a21` |
| Region | `europe-north2` (Stockholm) |
| Cloud SQL | `spotify-ai-db`, private IP `10.21.0.3`, database `spotify`, user `spotify_ai` |
| Artifact Registry | `europe-north2-docker.pkg.dev/project-a6cd5f66-cb83-4cbd-a21/spotify-ai` |
| Secrets | `spotify-db-password`, `appwrite-api-key`, `spotify-app-api-key`, `spotify-client-secret`, `session-secret`, `session-password` |
| Runtime SA | `965165278348-compute@developer.gserviceaccount.com` (holds `secretmanager.secretAccessor` on all six) |

Add a secret value (never on a command line — pipe it, so it stays out of the
shell history and out of any log):

```bash
printf '%s' "$NEW_VALUE" | gcloud secrets versions add spotify-db-password --data-file=-
```

## Build

Local build (a smoke test of the Dockerfile; Docker Desktop lives on Windows and
its WSL bind-mount shim resolves `/home/hoffe/...` to an empty directory, hence
the streamed context):

```bash
deploy/gcp/build-local.sh spotify-ai:gcp
```

Real image (built inside Google's network, where the fastembed download is fast):

```bash
gcloud builds submit --config deploy/gcp/cloudbuild.yaml \
  --project project-a6cd5f66-cb83-4cbd-a21 .
```

## Run locally against Cloud SQL

The Auth Proxy must be running on the WSL host first:

```bash
/home/hoffe/bin/cloud-sql-proxy --credentials-file /home/hoffe/.gcp/hermes-vertex.json \
  --port 5432 project-a6cd5f66-cb83-4cbd-a21:europe-north2:spotify-ai-db
```

```bash
DOCKER='/mnt/c/Program Files/Docker/Docker/resources/bin/docker.exe'
"$DOCKER" run --rm -p 8080:8080 --env-file .env \
  -e CLOUD_PROVIDER=google \
  -e GCP_HOST=host.docker.internal \
  -e API_KEY=local-smoke \
  spotify-ai:gcp
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/
curl -s -H 'X-API-Key: local-smoke' 'http://127.0.0.1:8080/api/stats?from_date=2009-01-01&to_date=2026-09-26'
```

`host.docker.internal` reaches the WSL host's `127.0.0.1` through Docker Desktop's
localhost forwarding; no Cloud SQL socket path is involved, which is why the app
needs no DSN change to talk to Cloud SQL over TCP.

## Deploy

```bash
gcloud run deploy spotify-ai \
  --image=europe-north2-docker.pkg.dev/project-a6cd5f66-cb83-4cbd-a21/spotify-ai/app:latest \
  --region=europe-north2 --platform=managed \
  --vpc-egress=all-traffic --network=default --subnet=default \
  --set-cloudsql-instances=project-a6cd5f66-cb83-4cbd-a21:europe-north2:spotify-ai-db \
  --cpu=2 --memory=2Gi --concurrency=40 --min-instances=0 --max-instances=3 \
  --timeout=3600
```

Deliberate choices:

- **No `--allow-unauthenticated`.** The app has no user accounts of its own; a
  public URL would expose 16 years of listening history to anyone who guesses it.
  Reach it with `gcloud run services proxy spotify-ai --region=europe-north2
  --port=8081` and browse `http://127.0.0.1:8081`.
- **`--timeout=3600`** because `/api/chat` streams over SSE and a default 300 s
  cutoff kills long conversations.
- **`--concurrency=40`, `max-instances=3`**: the pool is **derived** from those
  two numbers and the instance's `max_connections` (roadmap I-6) — the arithmetic
  lives in `src/spotify_ai/config/pool_sizing.py`, its inputs in
  `deploy/gcp/scale.env`. With `max_connections=100` and 10 connections reserved
  for migrations and admin work: 90 usable ÷ 3 instances = 30 per instance, split
  into `DB_POOL_SIZE=20` (steady state) and `DB_MAX_OVERFLOW=10` (burst), so the
  worst case is 3 × 30 + 10 = 100 ≤ 100. Raise `max-instances` and the pool
  shrinks by itself; the derivation refuses a fleet that does not fit instead of
  over-subscribing the database. Read the numbers in force with
  `spotify-ai pool-plan`.
- **No `--min-instances`**: scale-to-zero, accepting a cold start (the ONNX model
  is in the image, so a cold start is a container start, not a download).

### Connectivity: Direct VPC egress, not the socket mount

`--vpc-egress=all-traffic` with `--network=default --subnet=default` puts the
service on the VPC that private services access already peers with Cloud SQL, so
`GCP_HOST=10.21.0.3` works unchanged. The alternative — mounting `/cloudsql` and
using the Unix socket — needs a DSN patch in `src/spotify_ai/db/session.py`,
which builds `host:port` URLs only.

The Cloud SQL public IP stays firewalled to nothing; it exists only for the
developer proxy path from WSL.

## Environment

Set with `--set-env-vars`: `CLOUD_PROVIDER=google`, `GCP_HOST=10.21.0.3`,
`GCP_PORT=5432`, `GCP_DB=spotify`, `GCP_USER=spotify_ai`, `GCP_PROJECT_ID`,
`GCP_REGION=europe-north2`, `LLM_PROVIDER=proxy`, `CLOUD_STORAGE_PROVIDER=local`,
`SPOTIFY_BROKER_URL`, `APPWRITE_ENDPOINT`, `APPWRITE_PROJECT_ID`,
`APPWRITE_DATABASE_ID`, `SPOTIFY_REDIRECT_URI`.

Set with `--set-secrets`: `GCP_PASSWORD`, `APPWRITE_API_KEY`, `API_KEY`,
`SPOTIFY_CLIENT_SECRET`, `SESSION_SECRET`, `SESSION_PASSWORD`.

`SESSION_SECRET` and `SESSION_PASSWORD` gate the browser behind a login
(`ROADMAP.md` A-1/A-2): the page at `/signin` checks the password and sets a
signed cookie that lasts `SESSION_TTL_DAYS` (default **90**) and is extended on
every visit, so the owner stays signed in across deploys, restarts and long
absences. Two levers end sessions — bumping `SESSION_TOKEN_VERSION` ("sign out
everywhere", the cheap one) and rotating `SESSION_SECRET` (the nuclear option:
every issued cookie **and** every in-flight login dies). **Both values are
required**: with either one missing the gate stays off, every request is served
as before, and the log names the missing variable. That open posture is for
local dev only — `SESSION_SECRET` is a name other host tooling already exports,
which is exactly why one lone variable must never close the app.

## Known gaps after the first deploy

- **The LLM rail is not reachable from Cloud Run.** `LLM_PROVIDER=proxy` points at
  a LiteLLM/9Router process on the WSL host; there is no tunnel into it, so the
  chat/recommendation endpoints fail while analytics and pages work. The
  alternatives are a Vertex provider (needs `invoke_with_tools` in
  `src/spotify_ai/ai/abstract/google_vertexai.py`, currently
  `NotImplementedError`) or a public tunnel to the proxy.
- **Storage is `local`** — in-container `/tmp` for exports, so `/api/export`
  results do not survive an instance restart. Set `CLOUD_STORAGE_PROVIDER=google`
  plus a bucket to make exports durable.
- **In-process enrichment scheduler** (`ENRICHMENT_SCHEDULER_ENABLED`) does not
  run with CPU throttling removed... it does run, but scale-to-zero means it only
  ticks while an instance is alive. Move it to a Cloud Run Job + Cloud Scheduler.
- **`DATA_ANCHOR_DATE` is unset**, so endpoints that default to "this month"
  return zero against a dataset that ends 2026-09-26.
