# Deployment status — Google Cloud, measured 2026-09-26

Everything below was read from the live project with `gcloud` or probed over HTTPS on
2026-09-26. Project `project-a6cd5f66-cb83-4cbd-a21`, region `europe-north2` (Stockholm).
This file is the *state*; the *plan* is `docs/gcp-deployment-plan.md` and the *work* is
roadmap Phase 0.

## What exists

| Resource | State |
|---|---|
| Cloud Run service `spotify-ai` | Ready. Canonical URL `https://spotify-ai-rhstl3e6ra-ma.a.run.app`. |
| Revisions | `spotify-ai-00002-ghp` (2026-09-26T05:29:39Z, image tag `app:11dc1f9`), `spotify-ai-00001-wgn` (05:23:27Z). |
| Request timeout | **3600 s** — set for SSE chat streams. |
| Scaling | `minScale` unset (→ 0), `maxScale` 3. |
| Ingress | `all`. |
| Service account | `965165278348-compute@developer.gserviceaccount.com` (the project default — see KI-015). |
| IAM invoker policy | **Empty.** Only project-level owners can invoke (verified: SA identity token → 200, anonymous → 403). |
| Cloud SQL | `spotify-ai-db`, POSTGRES_17, RUNNABLE, `db-g1-small`, ZONAL, 20 GB, backups **on**, PITR **on**, deletion protection **on**, private IP `10.21.0.3`. |
| DB connectivity | Direct VPC egress (`--vpc-egress=all-traffic`, network/subnet `default`), so `GCP_HOST=10.21.0.3` works and no `/cloudsql` socket patch is needed. |
| Artifact Registry | `europe-north2-docker.pkg.dev/project-a6cd5f66-cb83-4cbd-a21/spotify-ai/app`. |
| Secrets | `GCP_PASSWORD`, `APPWRITE_API_KEY`, `API_KEY`, `SPOTIFY_CLIENT_SECRET` injected as Secret Manager references. |
| Build path | `deploy/gcp/cloudbuild.yaml` (Cloud Build builds the image — the WSL host has no Docker daemon, and the fastembed model download happens inside Google's network). |
| OAuth broker | `https://auth.lunaclone.me` (Appwrite function, separate from this deployment). |

Deployed environment variables (values as configured; secrets are references):

```
CLOUD_PROVIDER=google      GCP_HOST=10.21.0.3        GCP_PORT=5432
GCP_DB=spotify             GCP_USER=spotify_ai       GCP_PROJECT_ID=project-a6cd5f66-cb83-4cbd-a21
GCP_REGION=europe-north2   LLM_PROVIDER=proxy        CLOUD_STORAGE_PROVIDER=local
SPOTIFY_BROKER_URL=https://auth.lunaclone.me         SPOTIFY_REDIRECT_URI=https://auth.lunaclone.me/callback
APPWRITE_ENDPOINT=https://fra.cloud.appwrite.io/v1   APPWRITE_PROJECT_ID=69e55525003b3a548682
APPWRITE_DATABASE_ID=lunaclone
```

## What works in the cloud (verified today)

- `GET /health` (with an identity token) → `{"status":"ok"}`.
- `GET /dashboard` → **200**, 165,472 bytes, and the rendered page contains real figures
  (`271,613` total plays — the same number the local database reports, so the deployment reads the
  same Cloud SQL instance).
- `GET /api/system/status` with `X-API-Key` → live telemetry (`database.total_queries=12`,
  `avg_duration_ms=27.09`, `cache.active_entries=7`).
- Static assets, templates, the whole analytics surface, the scheduler's bookkeeping tables.

## What does not work in the cloud (verified today)

1. **Chat / NL→SQL.** `LLM_PROVIDER=proxy` points at a LiteLLM/9Router process on the WSL host that
   Cloud Run cannot reach; the failover lands on the Bedrock adapter, which is not installed in the
   `--extra gcp` image, so every question is answered with
   `Failed to generate a SQL query: boto3 is not installed…`. → **KI-001**, roadmap **P0-1**.
2. **The deployed code is stale.** The image tag `11dc1f9` is not a commit in this repository; the
   deployed `chat.js` predates today's renderer fix; `/favicon.ico` 404s. → **KI-002**, roadmap **P0-2**.
3. **No human access path.** Anonymous → 403; identity token → 200. No IAP, no page login. →
   **KI-003**, roadmap **P0-3**.
4. **Background work is dormant at scale-to-zero** (in-process schedulers). → **KI-004**, **P0-4**.
5. **Exports are not durable** (`CLOUD_STORAGE_PROVIDER=local`). → **KI-005**, **P0-5**.
6. **`DATA_ANCHOR_DATE` unset.** → **KI-006**, **P0-6**.
7. **Rate limiting is per-IP and proxy-blind** — in the cloud that collapses to a single global
   bucket. → **KI-007**, **KI-008**, roadmap **P0-7**.

## Cost posture (list prices, europe-north2)

| Item | Estimate |
|---|---|
| Cloud SQL `db-g1-small`, ZONAL, 20 GB SSD + backups | ≈ **$30–40 / month** (instance ≈ $25–30, storage ≈ $3, backups ≈ $2–4) |
| Cloud Run (traffic of one person; 3600 s timeout, max 3 instances) | ≈ **$0–2 / month** at current volume; scale-to-zero means idle costs nothing |
| Artifact Registry (one ~1.5 GB image + layers) | ≈ **$0.15 / month** |
| Cloud Build (a few minutes per deploy) | free tier (120 min/day) covers it |
| Egress (a few hundred MB/month) | < **$0.10** |
| **Total** | **≈ $35–45 / month**, dominated by Cloud SQL |

A small VM is *not* in this table because nothing in the plan needs one — see
`docs/memory-strategy.md` for the one case where a VM would be justified (hosting the LLM proxy)
and why Vertex-native is the cheaper answer.

## Redeploy procedure (what Phase 0 will automate)

```bash
# 1. build + push with a real tag
gcloud builds submit --config deploy/gcp/cloudbuild.yaml \
  --project project-a6cd5f66-cb83-4cbd-a21 \
  --substitutions=_TAG=$(git rev-parse --short HEAD)

# 2. deploy the new image
gcloud run deploy spotify-ai --region europe-north2 \
  --image europe-north2-docker.pkg.dev/project-a6cd5f66-cb83-4cbd-a21/spotify-ai/app:$(git rev-parse --short HEAD)

# 3. prove it, don't assume it
smoke/test_deployed.py             # does not exist yet — roadmap P0-10
```

Gaps in that procedure today: the tag is not verified against `HEAD` afterwards, and there is no
post-deploy smoke test, which is exactly how a stale revision and a dead chat rail both went
unnoticed.
