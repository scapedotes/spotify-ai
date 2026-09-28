# Deployment status — Google Cloud, measured 2026-09-26

Everything below was read from the live project with `gcloud` or probed over HTTPS on
2026-09-26. Project `project-a6cd5f66-cb83-4cbd-a21`, region `europe-north2` (Stockholm).
This file is the *state*; the *plan* is `docs/gcp-deployment-plan.md` and the *work* is
roadmap Phase 0.

> **Re-measured the same day, after the Phase 0 pass.** The revision, the image tag, the runtime
> identity and the egress setting all changed (see the table and the "Fixed" section below). The
> chat on the deployed URL now answers with real numbers, and `scripts/deploy.sh` verifies that
> automatically on every deploy.


## What exists

| Resource | State |
|---|---|
| Cloud Run service `spotify-ai` | Ready. Canonical URL `https://spotify-ai-rhstl3e6ra-ma.a.run.app`. |
| Revisions | `spotify-ai-00010-2ff` (**current**, image tag `app:24e3d6e` = `feat/personalization-learning-loop`'s tip), `spotify-ai-00009-8xc`, `spotify-ai-00004-shc` (image tag `app:9f2a04e`), …, `spotify-ai-00002-ghp` (image tag `app:11dc1f9`, the stale one). **Corrected 2026-09-26 22:15 CEST** — three documents in this set named three different "current" revisions (`00004`, `00009`, `00010`) with no reconciliation; this line is now the single measured value, re-read with `gcloud run revisions list --service spotify-ai --region europe-north2`. |
| Request timeout | **3600 s** — set for SSE chat streams. |
| Scaling | `minScale` unset (→ 0), `maxScale` 3. |
| Ingress | `all`. |
| Service account | **`spotify-ai-run@project-a6cd5f66-cb83-4cbd-a21.iam.gserviceaccount.com`** with `cloudsql.client`, `aiplatform.user`, `secretmanager.secretAccessor`, `logging.logWriter`. The project default compute SA (see KI-015) is no longer attached. |
| IAM invoker policy | **Empty.** Only project-level owners can invoke (verified: SA identity token → 200, anonymous → 403). |
| Cloud SQL | `spotify-ai-db`, POSTGRES_17, RUNNABLE, `db-g1-small`, ZONAL, 20 GB, backups **on**, PITR **on**, deletion protection **on**, private IP `10.21.0.3`. |
| DB connectivity | VPC egress **`private-ranges-only`** on network/subnet `default`, so `GCP_HOST=10.21.0.3` works and no `/cloudsql` socket patch is needed. It *was* `all-traffic`, which also sent every Google API call into a subnet with `privateIpGoogleAccess=False` and no NAT — so no model call could ever leave the container (KI-021). |
| Artifact Registry | `europe-north2-docker.pkg.dev/project-a6cd5f66-cb83-4cbd-a21/spotify-ai/app`. |
| Secrets | `GCP_PASSWORD`, `APPWRITE_API_KEY`, `API_KEY`, `SPOTIFY_CLIENT_SECRET` injected as Secret Manager references. |
| Build path | `deploy/gcp/cloudbuild.yaml` (Cloud Build builds the image — the WSL host has no Docker daemon, and the fastembed model download happens inside Google's network). |
| OAuth broker | `https://auth.lunaclone.me` (Appwrite function, separate from this deployment). |

Deployed environment variables (values as configured; secrets are references):

```
CLOUD_PROVIDER=google      GCP_HOST=10.21.0.3        GCP_PORT=5432
GCP_DB=spotify             GCP_USER=spotify_ai       GCP_PROJECT_ID=project-a6cd5f66-cb83-4cbd-a21
GCP_REGION=europe-north2   LLM_PROVIDER=google_genai CLOUD_STORAGE_PROVIDER=google
GCP_STORAGE_BUCKET=project-a6cd5f66-cb83-4cbd-a21-exports   RATE_LIMIT_TRUST_FORWARDED_HEADERS=true
LEARNING_SCHEDULER_ENABLED=false   ENRICHMENT_SCHEDULER_ENABLED=false   # scheduling is Cloud Run Jobs + Cloud Scheduler (P0-4)
GCP_VERTEXAI_LOCATION=global   GCP_VERTEXAI_MODEL_ID=gemini-3.7-flash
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
- **Chat / NL→SQL, verified on the deployed URL 2026-09-26.** `POST /api/chat/query` for *"How many
  plays do I have in total?"* streams `intent: query_db`, then
  `sql: SELECT SUM(plays) AS total_plays FROM daily_listening;`, then an answer containing
  **271,613 plays**. The smoke test reproduces this on every deploy and fails if the answer carries
  no number or leaks rail error text.
- Deployed figures match the local database (the deployment reads the same Cloud SQL instance).

## Fixed since the audit (all re-verified on the deployed URL)

1. **Chat / NL→SQL.** Was `LLM_PROVIDER=proxy` (a LiteLLM process on the WSL host Cloud Run cannot
   reach) with the Bedrock failover unavailable in the `--extra gcp` image, so every question
   answered `Failed to generate a SQL query: boto3 is not installed…`. Now `google_genai` on Vertex,
   and it answers. Two prerequisites had to land with it: the runtime identity needed
   `roles/aiplatform.user` (KI-015) and the service needed a route to Google APIs at all (KI-021).
   → **KI-001**, roadmap **P0-1: done (verified on the deployed URL)**.
2. **The deployed code is stale.** The image tag is now this branch's tip, the smoke test asserts it
   on every deploy, and `/favicon.ico` redirects. → **KI-002**, **P0-2: done**.
3. **`DATA_ANCHOR_DATE` unset.** Not set — *derived* instead: the five trailing-window queries fall
   back to the newest play in the dataset (`MAX(anchor_play.ts)`), so no configured date can rot.
   Measured: the trailing 30 days held 0 plays before, 30 rows after. → **KI-006**, **P0-6: done**.
4. **No post-deploy verification.** `scripts/deploy.sh` now builds, deploys, waits for Ready,
   asserts the running image tag, and runs `smoke/test_deployed.py`; measured against the stale
   revision it failed 3 of 6 checks (tag, chat number, rail error) and it now passes 6/6.
   → **P0-10: done**.
5. **Exports.** `CLOUD_STORAGE_PROVIDER=local` raised `ValueError: Unsupported cloud storage
   provider: 'local'` — the register's "falls back to `/tmp`" was wrong (there is no `/tmp` write in
   the storage layer, and the UI export streams from memory). Now `google` storage with bucket
   `…-exports` (public access prevention enforced, 30-day lifecycle on the export prefix) and V4
   signed downloads. Verified: a 35,362,026-byte export was written, then fetched by an
   **unauthenticated `curl`** — HTTP 200, byte-identical to the stored object. → **KI-005**,
   **P0-5: done**.
6. **Background work.** It ran on in-process asyncio timers, so with scale-to-zero it only ticked
   while an instance happened to be alive. Now four Cloud Run Jobs (`spotify-ai-{ingest,enrich,taste,
   snapshots}`) on four Cloud Scheduler triggers, running the new headless `spotify-ai job <name>`;
   setup in `deploy/gcp/jobs.sh`, both in-process schedulers explicitly `false`. Verified by forcing
   the snapshots schedule: a new execution ran and succeeded in 11.47 s. → **KI-004**, **P0-4: done**.
7. **The rate limiter.** One bucket per client address, retuned to whichever limit arrived last, and
   blind to forwarded headers — in the cloud that is one global bucket for the internet. Now a
   bucket per `(category, client)`, the forwarded client address behind a declared proxy, a bounded
   LRU map and a real `Retry-After`; `RATE_LIMIT_TRUST_FORWARDED_HEADERS=true` is set on revision
   `spotify-ai-00007-ldr`. → **KI-007/KI-008**, **P0-7: done** (verified by tests, not yet by a
   real client's forwarded address).

## What still does not work in the cloud (re-verified 2026-09-26)

1. **No human access path.** Anonymous → 403; identity token → 200. No IAP, no page login: a person
   with a browser and no terminal still cannot use the app. → **KI-003**, roadmap **P0-3**.
2. **Nothing alerts.** Four `status='error'` rows sit in `learning_runs`; no uptime check, no log-based
   alert. → **KI-014**, roadmap **P0-11**.
4. **Nothing has ever run in CI** — not on this branch (the trigger was missing) and not on
   `master` either: every Actions job in this repository is refused before its first step over the
   account's billing, and branch protection is unavailable on a private repo on the free plan.
   → **KI-013**, roadmap **P0-9**.

## A-11 · the owner's Spotify scopes, machine-checked

The Spotify account runs through the Appwrite broker (`https://auth.lunaclone.me`), which holds the
token pair, and the broker's contract had never been verified from Cloud Run. The eleven scopes
Phases D and E need are now compared against the token's own `scope` string by the app:

* `GET /api/spotify/broker-status` — the broker's state plus the granted/missing table for all
  eleven scopes (`scope_report.scope_rows`), which capability each one enables, and the explicit
  plan degrade while one is missing;
* `GET /api/spotify/scope-probe` — reads the owner's token, refreshes it only when it must (or when
  `?refresh=true` asks), calls Spotify `/v1/me`, and reports what came back: display name, product,
  status, and the granted scopes;
* `GET /api/spotify/me` — the owner's profile through the same token path (broker first, the stored
  PKCE row second), so a green `/me` and a green probe are the same token;
* `GET /api/spotify/capabilities` — which affordances the measured scopes enable, with the **stated
  reason** for each one that is hidden (`profile`, `now_playing`, `transport`, `library_write`,
  `follow_write`, `playlist_write`, `playlist_read`).

The table below is **written by `scripts/spotify_scope_status.py` from that check, never by hand**:

```bash
uv run python scripts/spotify_scope_status.py --url <service url>   # e.g. the local 127.0.0.1:8765
```

Missing scopes `hide` the affected affordance rather than fail it: the B-6 dual-action row's primary
action renders as *OPEN ON SPOTIFY* while `user-modify-playback-state` is absent, `/api/spotify/capabilities`
states why, and a Spotify write (`POST /api/spotify/playlists/export`) is refused with that reason
when the token is *measured* missing `playlist-modify-*` — that is D-9's write affordance, hidden.
One re-consent (the write and transport scopes in a single authorization request) is the owner's to
execute. Whether it has landed is not a matter of opinion: the table below, written by the check,
names the re-consent's own state — and while `playlist-modify-*` is absent, D-9's write affordances
hide and G-2 is marked blocked.

<!-- A-11:scope-table:start -->
<!-- Generated by `scripts/spotify_scope_status.py` — do not edit by hand. -->

Machine check `2026-09-28T02:33:25.540031+00:00`, against `http://127.0.0.1:8765`: probe ok (Spotify `/v1/me` answered 200 for "willexmen", product `premium`).
Token source `broker`; scope string measured: yes; token refreshed by this check: no.

| # | Scope | Unlocks | Roadmap | State |
|---|---|---|---|---|
| 1 | `user-read-private` | Owner profile (display name, country, product) | A-11 | granted |
| 2 | `user-read-email` | Owner profile (display name, country, product) | A-11 | granted |
| 3 | `user-read-playback-state` | What is playing now (playback state, current track) | F-3 | granted |
| 4 | `user-read-currently-playing` | What is playing now (playback state, current track) | F-3 | granted |
| 5 | `user-modify-playback-state` | Transport control (play, pause, skip, queue) | B-6, F-3 | granted |
| 6 | `user-library-modify` | Save albums and tracks to the library | D-7 | granted |
| 7 | `user-follow-modify` | Follow and unfollow artists | D-7 | **missing** |
| 8 | `playlist-modify-public` | Playlist write-back (create, edit, reorder, delete) | D-9 | granted |
| 9 | `playlist-modify-private` | Playlist write-back (create, edit, reorder, delete) | D-9 | granted |
| 10 | `playlist-read-private` | Private and collaborative playlist read | D-1 | granted |
| 11 | `playlist-read-collaborative` | Private and collaborative playlist read | D-1 | granted |

**10 of 11 required scopes granted** — missing: `user-follow-modify`.

Plan degrade while this table stands: D-9 write affordances visible, G-2 available; one re-consent pending for `user-follow-modify` — owner action, once: open /api/spotify/connect and approve the write and transport scopes in the single consent screen.
<!-- A-11:scope-table:end -->

**What this does not prove.** The check reads whichever URL it is pointed at. Read from a deployed
`spotify-ai` revision it verifies the deployed service's token path; read from a local run it
verifies the same broker document the deployment reads, but not that Cloud Run reaches the broker.
That half stays the owner's: run the command above with `--url https://spotify-ai-rhstl3e6ra-ma.a.run.app`
after the next deploy and paste the output into this section.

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
scripts/deploy.sh                  # build, deploy, wait, assert the tag, smoke test
scripts/deploy.sh --skip-smoke     # build + deploy only
```

It tags the image with `git rev-parse --short HEAD`, warns when the tree is dirty (because then the
tag does not describe everything in the image), waits for `Ready`, fails if the running image is not
the tag it just built, and then runs `smoke/test_deployed.py`. The manual equivalent, if you need it:

```bash
gcloud builds submit --config deploy/gcp/cloudbuild.yaml \
  --project project-a6cd5f66-cb83-4cbd-a21 \
  --substitutions=_TAG=$(git rev-parse --short HEAD)
uv run python smoke/test_deployed.py --tag $(git rev-parse --short HEAD)
```

A deploy-only change (an env var, a flag such as the egress fix above) does not need a rebuild:
`gcloud run services update spotify-ai --region europe-north2 <flag>` creates a revision on the same
image, and the smoke test's tag check then passes unchanged.
