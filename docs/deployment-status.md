# Deployment status

The **current** production deployment is the 2026-12-15 release (§ Current deployment below). The
Google Cloud record that follows was read from the live project with `gcloud` or probed over HTTPS
on 2026-09-26, re-measured 2026-09-30, and is **retired** — it is kept because a deployment record
that hides its own retirement teaches nothing. Project `project-a6cd5f66-cb83-4cbd-a21`, region
`europe-north2` (Stockholm). This file is the *state*; the *plan* is `docs/gcp-deployment-plan.md`
and the *work* was roadmap Phase 0.

> **Re-measured the same day, after the Phase 0 pass.** The revision, the image tag, the runtime
> identity and the egress setting all changed (see the table and the "Fixed" section below). The
> chat on the deployed URL now answers with real numbers, and `scripts/deploy.sh` verifies that
> automatically on every deploy.


## Production deploy record (2026-12-28)

- `spotrecap.com` / `spotrecap.cloud` are served by the onecom VPS (`164.37.124.101`, `cloud-server-10763069`) from `/home/ubuntu/repos/my-repo`: Traefik → `127.0.0.1:8770` systemd **user** unit `spotify-ai.service`.
- Deployed revision: `master` @ `ecd8df4` (PR #20 merge, 2026-12-28). Production `origin` is `https://github.com/spotrecaps/spotify-ai.git`, local `master` tracks `origin/master`, and the `gh` CLI on onecom is authenticated as the `spotrecaps` account (not `devtailer`).
- Future deploys (run on onecom): `cd /home/ubuntu/repos/my-repo && git pull --ff-only origin master && ~/.local/bin/uv sync && systemctl --user restart spotify-ai.service`, then verify `curl -s https://spotrecap.com/health` returns `{"status":"ok","db_available":true,"ai_available":true}`.
- Note: the migration ledger still lists `023_semantic_memory_service`, `024_hindsight_memory_sync` and `025_chat_and_query_perf_indexes` as pending because the `spotify_ai` DB role cannot `CREATE SCHEMA`; all required tables, columns and indexes from those files are already present in production (verified 2026-12-28).

## Current deployment (verified 2026-12-18)

**Live topology (2026-12-18):** production is served directly by the onecom VPS
`cloud-server-10763069` (`164.37.124.101`). The WSL reverse-SSH relay is stopped and disabled;
both `spotrecap.com` and `spotrecap.cloud` resolve to onecom and hit Traefik (`:80/:443`) →
`0.0.0.0:8770` systemd user `spotify-ai.service` (`enabled`, `active`).

| Target | Serves | Verified | Evidence |
|---|---|---|---|
| `https://spotrecap.com`, `https://spotrecap.cloud` | onecom VPS `164.37.124.101` (`cloud-server-10763069`), Traefik → `127.0.0.1:8770`, `spotify-ai.service` in `/home/ubuntu/repos/my-repo` | 2026-12-18 | `/health` → `{"status":"ok","db_available":true,"ai_available":true}`; `/chat` and `/discover/liked` → 200; service active/enabled, local relay `spotrecap-cloud-relay.service` disabled |
| `spotrecap-origin` mirror (not DNS-targeted) | AWS EC2 `52.23.169.220` (`i-0e9edaa1f8cec1a8c`, Amazon Linux 2023), nginx mirror → `https://spotrecap.com` | 2026-12-18 | HTTP/HTTPS `/health` 200; legacy broken `:8081` configs archived in `/etc/nginx/conf.d/backup-origin/` |
| `cloudy` automation replica (`164.37.124.45`, order `10764095`) | Tailscale `100.74.24.115`; n8n + Hindsight + Hermes + VS Code Web + T3 + OpenCode + Copilot bridge/mobile | 2026-12-18 | n8n `/healthz` 200 and 10/10 workflows active; Tailscale `:8446/:8447/:8452/:8458` → 200; bridge chat completion OK; VS Code workbench loads |
| WSL local app | systemd `spotrecap-local.service` → `127.0.0.1:8770`; local-only dev origin | 2026-12-18 | `/health` 200 |

**Fleet controls (2026-12-18):** both one.com VPSes have 12 GB swap (`/swapfile` 4 GB +
`/swapfile2` 8 GB, persisted in `/etc/fstab`); fail2ban sshd jail; UFW `22/tcp` ALLOW (no
rate-limiting `limit` rule); sshd `/etc/ssh/sshd_config.d/00-vps-hardening.conf`
(`PasswordAuthentication no`, `MaxAuthTries 3`, `LoginGraceTime 20`, `MaxStartups 10:30:60`);
`ssh.service.d/99-oom.conf` (`OOMScoreAdjust=-1000`); systemd and Docker memory limits persisted
(n8n 1536M/2560M swap, postgres 512M/1024M, Hermes 1G/1.5G, Hindsight 2G–2.5G, Copilot bridge
768M); Tailscale Serve on cloudy binds `:8446/:8447/:8452/:8458` only so Dokploy Traefik owns
`:80/:443`. Both one.com VPSes host GitHub Actions runners (`cloudy-vps` labels
`vps-runner,cloudy`; `onecom-vps` label `vps-runner`): repo variable
`RUNNER_LABEL=vps-runner` routes `deepseek-dynamic-workflow.yml`, and `TESTS_RUNNER_LABEL=cloudy`
pins `tests.yml` to cloudy (port 5432 free for service containers; onecom has local postgres on
`127.0.0.1:5432`). Unset the variables to fall back to `ubuntu-latest`.

**Historical note (2026-12-15):** the previous release was `app:e8b3bd6` and `spotrecap.com`
was served through the WSL app via the EC2 `:8081` reverse tunnel. That relay and the EC2 `:8081`
backend are retired; the historical record below is kept. The Appwrite `team_read_only` 402 remains
blocked.

**Open work (2026-12-16 audit):** `TASK-001`–`TASK-011` of `NEXT_TASKS_TO_BEGIN.md` — all 11
complete and verified locally on `feat/next-tasks-execution`; 0 open. The 20/20 / 100 % overhaul-campaign record of 2026-12-15 predates
this audit and does not cover it. This branch has not been deployed; the deployed revision above
remains the last recorded deploy.

**Latency/memory benchmarks (TASK-009, 2026-12-16):** `scripts/benchmark_chat.py` reports
revision-pinned percentiles for cold start, time to first token, total turn, tool time, memory
source and provider fallback. The hermetic local baseline is recorded at
`audit/task-009/benchmark-local.json` (revision `b5bd788`, clean tree); live numbers are opt-in via
`uv run python scripts/benchmark_chat.py --base-url <deployed-url> --runs 10 --warmup 2
--expected-provider <primary> --output audit/task-009/benchmark-live.json`. No live deployed
benchmark has been recorded in this pass, so no latency claim is made for production.

**Repository state (2026-12-16):** `master` has advanced past the deployed `e8b3bd6` through
`86c21b2`/`ec7ab75`. Those commits are recorded here as repository state only — no deploy or
verification has been recorded since 2026-12-15, so no target is claimed to run them.

## What exists

| Resource | State |
|---|---|
| Cloud Run service `spotify-ai` | Ready. Canonical URL `https://spotify-ai-rhstl3e6ra-ma.a.run.app`. |
| Revisions | `spotify-ai-00013-q27` (**final GCP revision — deployment retired 2026-12-15**, image tag `app:c7e4f35` = the `master` merge commit I-2 deployed), `spotify-ai-00012-hj9` (image tag `app:0454ec6`, the branch's last deploy and the revision A-13's cold start was measured on), `spotify-ai-00010-2ff` (image tag `app:24e3d6e` — the stale revision A-5 replaced), …, `spotify-ai-00002-ghp` (image tag `app:11dc1f9`, the original stale one). Re-read 2026-09-30 with `gcloud run revisions list --service spotify-ai --region europe-north2`; `deploy/gcp/verify_deploy.sh` fails the deploy if the running tag is not `HEAD`'s short SHA. |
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

## A-5 · the deploy assertion, run by the deploy itself (verified 2026-09-30)

`scripts/deploy.sh` now runs `deploy/gcp/verify_deploy.sh` **unconditionally** — no flag skips it —
after the revision reports Ready and before the Cloud Run Jobs are re-pointed, so a deploy cannot be
called green while any of A-5's three criteria is false. Measured on the deployed URL 2026-09-30
(revision `spotify-ai-00012-hj9`, image tag `app:0454ec6` = `HEAD`):

```
PASS  deployed image tag matches HEAD's short SHA — running …/spotify-ai/app:0454ec6 (tag 0454ec6), expected tag 0454ec6
PASS  GET /favicon.ico answers 307 — HTTP 307, expected 307
PASS  the deployed chat.js contains its fix marker — HTTP 200, 35978 bytes, 1 occurrence(s) of 'failed to handle SSE event'

all A-5 assertions passed against https://spotify-ai-rhstl3e6ra-ma.a.run.app (tag 0454ec6)
```

The same command run against the revision A-5 replaced (`app:24e3d6e`) failed the first line and
named both tags — which is the point: KI-002 was a stale revision nothing checked. The egress flag
A-5 pairs with the redeploy lives in `deploy/gcp/cloudbuild.yaml` and on the live service
(`run.googleapis.com/vpc-access-egress=private-ranges-only`, KI-021), and the service carries
`minScale` unset → 0 with `maxScale=3`, `startup-cpu-boost=true`. The same assertions ran green on the
**master** deploy that made this the deployed truth (I-2): image tag `app:c7e4f35`, revision
`spotify-ai-00013-q27`.

**Three defects in the deploy's own gate had to be fixed before any run could be green** (all in
`smoke/test_deployed.py`, each now pinned offline by `tests/test_smoke_deployed_engine.py`): the chat
check read an httpx *streaming* response's `.text`, which raises `ResponseNotRead` — a `StreamError`,
not an `HTTPError`, so it escaped the check's handler and failed the run with a traceback; the
SQL-shape check demanded a literal `" FROM "` and rejected the model's own multi-line
`SELECT SUM(plays) AS total_plays\nFROM daily_listening;`; and the 380 px browser check navigated with
no `Authorization` header, so a service behind Cloud Run IAM answered 403 and the criterion could
never pass. With those fixed, `bash scripts/deploy.sh` exits 0: A-5's assertions pass, all eight smoke
checks pass, and the nine Cloud Run Jobs are re-pointed at the new tag.

## A-13 · the measured cold start, and the min-instances decision

Measured against revision `spotify-ai-00012-hj9` (the deployed shape: 2 vCPU / 2 GiB,
`concurrency=40`, `minScale` unset → 0, `maxScale=3`, `startup-cpu-boost=true`). **Method:** stop all
traffic (nothing polls this service — no uptime check exists), let the instance scale to zero, then
time the *first* request with `curl -w '%{time_total}'`; the cold start is confirmed from Cloud Run's
own log line rather than inferred from the latency.

| Sample | Idle window (UTC) | First request `GET /health` | Immediately after (warm) |
|---|---|---|---|
| 1 | 22:31:21 → 22:52:21 (21 min) | **5.273 s** | 0.205 s |
| 2 | 22:53:58 → 23:14:59 (21 min) | **4.108 s** | 0.130 s |
| warm baseline (10 samples) | — | — | 0.130–0.304 s |

The commands that produced them (each request re-mints the token; the two idle windows ran
unattended):

```bash
URL=https://spotify-ai-rhstl3e6ra-ma.a.run.app
TOKEN=$(gcloud auth print-identity-token --audiences=$URL)
curl -s -o /dev/null -w '%{time_total}\n' -H "Authorization: Bearer $TOKEN" "$URL/health"
gcloud logging read 'resource.type="cloud_run_revision"
  AND resource.labels.service_name="spotify-ai"
  AND textPayload=~"Starting new instance"' \
  --limit=5 --freshness=1h --format='value(timestamp,textPayload)'
```

The log confirms both were genuine cold starts, at the second the request arrived (and the app is
serving ~3.6–5.0 s after the instance start):

```
2026-09-29T22:52:21.253163Z  Starting new instance. Reason: AUTOSCALING - … or no existing capacity for current traffic.
2026-09-29T22:52:25.813062Z  INFO:     Started server process [1]
2026-09-29T23:14:59.033835Z  Starting new instance. Reason: AUTOSCALING - … or no existing capacity for current traffic.
2026-09-29T23:15:02.331897Z  INFO:     Started server process [1]
```

**The number: 4.1–5.3 s from zero (2 samples, mean 4.7 s), against 0.13–0.30 s warm.** The cold start
is paid once per idle period — the instance then stays warm for the next requests of the session —
not once per request.

**The min-instances decision, and its price, live in `docs/cost-ladder.md`** (§ *A-13's decision and
its monthly line*): `minScale=0` stays, because one warm instance costs ≈ **$25/month** over the
≤ $20/month target on its own, while the measured penalty is 4–5 s on the first interaction after an
idle period. **The trigger that would flip it is a page budget that bounds a cold start —
`docs/performance-budget.md` (H-1) explicitly does not bound one** ("nothing here bounds a cold
start"), so this record states the number and names the threshold as H-1's to set rather than
inventing one.

**The now-playing poll interval: 30 s, and only while the tab is visible**
(`playback.POLL_INTERVAL_SECONDS`; the trigger is
`hx-trigger="load, every 30s [document.visibilityState === 'visible']"`). A locked or backgrounded
phone sends **nothing** — when the phone locks, the page becomes hidden and polling stops, so an idle
instance is never kept awake and never woken by the strip while the owner is not using the app. The
first refresh after an unlock is the request the owner's own action already requires (the resume or
reload that shows the strip), so the poll adds no wake of its own; when that lands on a
scaled-to-zero instance it is the 4–5 s above, once per idle period. 30 s also matches the
dashboard's stats bar and sits inside the 300 s cache TTL (I-10). If a future page budget bounds a
cold start below 4–5 s, the answer is warmth (`minScale=1`), not a shorter interval.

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

Machine check `2026-09-30T19:23:36.872155+00:00`, against `http://127.0.0.1:8765`: probe ok (Spotify `/v1/me` answered 200 for "willexmen", product `premium`).
Token source `broker`; scope string measured: yes; token refreshed by this check: no.

| # | Scope | Unlocks | Roadmap | State |
|---|---|---|---|---|
| 1 | `user-read-private` | Owner profile (display name, country, product) | A-11 | granted |
| 2 | `user-read-email` | Owner profile (display name, country, product) | A-11 | granted |
| 3 | `user-read-playback-state` | What is playing now (playback state, current track) | F-3 | granted |
| 4 | `user-read-currently-playing` | What is playing now (playback state, current track) | F-3 | granted |
| 5 | `user-modify-playback-state` | Transport control (play, pause, skip, queue) | B-6, F-3 | granted |
| 6 | `user-library-modify` | Save albums and tracks to the library | D-7 | granted |
| 7 | `user-follow-modify` | Follow and unfollow artists | D-7 | granted |
| 8 | `playlist-modify-public` | Playlist write-back (create, edit, reorder, delete) | D-9 | granted |
| 9 | `playlist-modify-private` | Playlist write-back (create, edit, reorder, delete) | D-9 | granted |
| 10 | `playlist-read-private` | Private and collaborative playlist read | D-1 | granted |
| 11 | `playlist-read-collaborative` | Private and collaborative playlist read | D-1 | granted |

**11 of 11 required scopes granted**.

Plan degrade while this table stands: D-9 write affordances visible, G-2 available; one re-consent granted.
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

### What is free-tier, and when that ends (roadmap H-8)

The same table as code, in `spotify_ai.services.cost_guardrails.FREE_TIER_LEDGER`, and
`tests/test_cost_guardrails.py` asserts this section and that constant agree — a document that drifts
from the ledger is how a resource is remembered as free after it stopped being free.

| Resource | Free tier? | When it ends |
|---|---|---|
| Cloud SQL for PostgreSQL | no | no free tier — billed from the moment the instance exists |
| Cloud Run | yes | never ends — the free allowance renews monthly, permanently |
| Cloud Build | yes | never ends — 120 build-minutes per day |
| Artifact Registry | no | no free tier — ≈$0.15/month at this image size |
| GCS, Secret Manager, Cloud Scheduler, Logging | yes | never ends — trivial volumes stay inside the free allowances |
| $300 welcome trial credit | yes | 90 days after the billing account was activated, or when the credit is exhausted — whichever comes first |

The row that matters is the last one. **The credit's expiry date is not recorded in this repository**
— writing a date nobody read would be worse than saying so — and the credit is what has been paying
the first row. Reading it is the owner's step (this item runs no cloud CLI on purpose): the billing
account is `01C4AA-F0AA64-279BD6`, `gcloud billing accounts describe 01C4AA-F0AA64-279BD6` shows the
account, and the balance and expiry are on the console's Credits page. Paste the date into that row
when you read it.

Note what happens when it expires: the month does **not** go to zero. Cloud SQL has no permanent
always-free tier, so the floor is the ≈$30–40/month instance line — which is the whole reason the
alerts below exist before the credit, not after the first invoice.

### Cost guardrails: alerts at 50/80/100 %, and the spend brake (roadmap H-8)

```bash
uv run spotify-ai cost                    # the month's number, read-only
uv run spotify-ai cost --check            # fire the thresholds the month has crossed
uv run spotify-ai cost --check --dry-run  # say what would fire, record nothing
uv run spotify-ai job cost                # the same check as a Cloud Run Job
```

`deploy/gcp/jobs.sh` schedules `spotify-ai job cost` daily at 06:00 Europe/Stockholm, so the check
runs whether or not anyone opens the app.

* **The month's cost** is the list prices above (each range's midpoint: **$36.20** for the table as
  written) plus the month's *measured* LLM spend (`learning_runs.details->>'cost_usd'`). It is an
  estimate with named parts, not an invoice: nothing in the app calls a billing API, so the report
  says which half is a list price and which half was measured. On 2026-09-28 the measured half was
  **$0.00 across 441 background runs** — `vibe-backfill` is the only job that writes a `cost_usd`, and
  its work was already done — so the line reads "no costed run this month (0 of 441 run(s) carried a
  cost_usd)" instead of a confident zero. The infrastructure line is where the money is; that is the
  point of measuring it.
* **Fired on purpose, once each, on 2026-09-28.** `spotify-ai cost --check` fired the 50 % threshold
  at the $50 budget (`COST_ALERT 50% of the 2026-09 budget reached — $36.20 of $50.00 spent`) and,
  with the budget temporarily tightened to $36, 80 % and 100 % — three `learning_runs` rows
  (`kind='cost.alert'`), each recording the `budget_usd` in force when it tripped, and each with its
  log line. Re-running fired nothing. Those three rows are in the ledger now, so a report today lists
  `fired [50, 80, 100]`; that is the record of the check having been exercised, not a claim about the
  $50 budget.
* **A firing leaves two artefacts, and both are checkable after the fact.** One `learning_runs` row
  per (month, threshold) with `kind='cost.alert'` — the audit table the digest and the UI already
  read, so this needed no migration — and one `COST_ALERT` warning line in the service log. Because
  the dedupe read is that table, re-running the check is free and a fresh CLI run cannot re-fire last
  week's alert.
* **Turning the line into a message is the owner's step (one command).** Create a log-based alert
  policy on the filter `jsonPayload.message=~"COST_ALERT"` (the jobs' output is JSON; use
  `textPayload=~"COST_ALERT"` for a plain-text sink) and point it at your email. The app side is
  done and the filter is stable; creating the policy is a deployment action, so it is not done here.
* **The brake.** At 100 % the scheduled jobs that buy LLM tokens (`enrich`, `vibe-backfill`, and the
  in-process enrichment timer) return `status="skipped"` *before* spending rather than failing: the
  CLI exits 0 and prints the reason, so Cloud Run's failure alert is not tripped by the guardrail
  working. Interactive requests are deliberately not braked — a person asking one question is not a
  loop. The brake fails **open** if the ledger cannot be read, and says so in its reason: stopping
  the work it protects on a database hiccup would be worse than the bill.
* `GET /api/system/cost` serves the same report live (read-only, `?budget=` to ask "what if"), and
  the digest's `cost` section carries the month's line.

## Redeploy procedure (what Phase 0 will automate)

```bash
scripts/deploy.sh                  # build, deploy, wait, assert (A-5), smoke test
scripts/deploy.sh --skip-smoke     # build, deploy and assert A-5 only
```

It tags the image with `git rev-parse --short HEAD`, warns when the tree is dirty (because then the
tag does not describe everything in the image), waits for `Ready`, fails if the running image is not
the tag it just built, then runs `deploy/gcp/verify_deploy.sh` — A-5's assertions (the tag, the
`/favicon.ico` 307, the chat.js fix marker), which no flag skips — and finally
`smoke/test_deployed.py`. The manual equivalent, if you need it:

```bash
gcloud builds submit --config deploy/gcp/cloudbuild.yaml \
  --project project-a6cd5f66-cb83-4cbd-a21 \
  --substitutions=_TAG=$(git rev-parse --short HEAD)
uv run python smoke/test_deployed.py --tag $(git rev-parse --short HEAD)
```

A deploy-only change (an env var, a flag such as the egress fix above) does not need a rebuild:
`gcloud run services update spotify-ai --region europe-north2 <flag>` creates a revision on the same
image, and the smoke test's tag check then passes unchanged.

## Live topology (updated 2026-12-18)

| Surface | Serves | How to update |
|---|---|---|
| `https://spotrecap.com`, `https://spotrecap.cloud` | onecom VPS (`164.37.124.101`, `cloud-server-10763069`), Traefik → `127.0.0.1:8770`, systemd **user** unit `spotify-ai.service`, checkout `/home/ubuntu/repos/my-repo` | `git pull --ff-only origin master && systemctl --user restart spotify-ai.service` from the VPS |
| `https://vscode.domenode.cloud` | onecom VPS Traefik → `172.17.0.1:8458` (`vscode-web.service`) | `systemctl --user restart vscode-web.service` on onecom |
| `spotrecap-origin` (`52.23.169.220`) | nginx mirror proxy to `https://spotrecap.com` (not DNS-targeted) | edit `/etc/nginx/conf.d/spotrecap-origin.conf`; old configs in `backup-origin/` |
| `cloudy` (`164.37.124.45`) | n8n, Hindsight, Hermes, VS Code Web, T3, OpenCode, Copilot bridge/mobile; Tailscale Serve `:8446/:8447/:8452/:8458`, public n8n via Dokploy Traefik `:80/:443` | follow `README.md` §7 and §Fleet reliability & limits |
| WSL local app | systemd system unit `spotrecap-local.service` → `127.0.0.1:8770` (`scripts/serve_local.sh` exports `.env`) | `sudo systemctl restart spotrecap-local` |

Verified 2026-12-18: both public `/health` endpoints return `{"status":"ok","db_available":true,
"ai_available":true}`, `/chat` and `/discover/liked` return 200, and single-command probes find
onecom, cloudy, and EC2 mirror reachable with 12 GB swap / hardened SSH / persisted memory limits.
The local reverse-SSH relay `spotrecap-cloud-relay.service` is stopped and disabled; production
no longer depends on WSL.

**Blocked:** the Appwrite project `69e55525003b3a548682` answers HTTP 402 `team_read_only`, so the
`spotify-oauth` function could not be redeployed with the token/PKCE permission fix (`e8b3bd6` is in
the repo; `spotify-oauth-function/main.py` is the fixed source). Until the Appwrite organisation
becomes writable again, the live broker keeps the old public collection permissions and the app
cannot persist refreshed Spotify tokens. Redeploy with the procedure in the
`appwrite-spotify-broker` skill once billing is restored.

