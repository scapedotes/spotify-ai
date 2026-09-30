# Known issues — the defect register

> **Fix pointers remapped, 2026-09-26.** The `Fix.` line of each entry below names the roadmap item
> that owns it. Those ids were re-pointed from roadmap v2's scheme (`P0-*`, `P1-*`, `U-*`, `E-*`,
> `S-*`, `R-*`) to **v3.1's** scheme (`A-*`…`I-*`) so that `scripts/check_doc_refs.py` can assert
> every entry has an owner. v2 itself is preserved verbatim in `docs/roadmap-history.md`, whose
> historical ids are deliberately **excluded** from that check — an archive's references are not live
> references.

Every entry below was reproduced against the running system on **2026-09-26** and
carries the command that shows it. Nothing here is inferred from reading code alone
unless the entry says so. Raw evidence: `/home/hoffe/.hermes/cache/scratch/audit.json`,
`routes.json`, `db_gaps.json`.

Severity: **P0** = the app cannot be called "deployed and working" until it is fixed ·
**P1** = wrong behaviour or a real gap a user will notice · **P2** = hygiene, cost or
coverage · **N/A** = checked, not a defect (recorded so it is not re-reported).

---

## P0 — blocks the deployed product

### KI-001 · The deployed chat cannot answer any question
- **Symptom.** On Cloud Run every chat question returns, as the assistant's answer:
  `Failed to generate a SQL query: boto3 is not installed. Install it with: uv pip install 'spotify-ai[ai]'`.
- **Evidence.** `POST https://spotify-ai-rhstl3e6ra-ma.a.run.app/api/chat/query` with the
  API key, body `{"question":"How many plays did I have in September 2026?","show_sql":false}` →
  `HTTP 200` in 13.6 s, stream: `{"type":"intent","content":"query_db"}` →
  `{"type":"text","content":"Failed to generate a SQL query: boto3 is not installed…"}` → `{"type":"done"}`.
- **Root cause.** The deployed revision sets `LLM_PROVIDER=proxy`, which resolves to
  `proxy_endpoint` — a LiteLLM/9Router process on the WSL host with no route from Cloud Run
  (`src/spotify_ai/config/settings.py:399`, `src/spotify_ai/ai/client.py:138,179`). The client then
  fails over to the Bedrock adapter, which raises `RuntimeError("boto3 is not installed…")`
  (`src/spotify_ai/ai/abstract/aws_bedrock.py:57-64`) because the Cloud Run image is built with
  `--extra gcp`, not `--extra aws` (`deploy/gcp/Dockerfile`).
- **Impact.** Pages and analytics work in the cloud; the product's core feature does not.
- **Fix.** Roadmap **A-6**: make Vertex the cloud rail. **Correction, verified in source
  2026-09-26:** `google_vertexai` *does* implement `invoke_with_tools` (line 107) and `stream`
  (line 192); its `NotImplementedError` fires only when the `vertexai` SDK is absent, and
  `deploy/gcp/Dockerfile` builds with `--extra gcp`, which pins `google-cloud-aiplatform>=1.73.0`.
  The work is therefore to *prove* the rail at runtime — `system_prompt` is appended to `contents`
  as a bare string instead of being passed as a system instruction, and tool-call ids are
  synthesised from the function name (`id=getattr(fc, "name", "")`, line 178) — and then set
  `LLM_PROVIDER=google_vertexai` on the deployed revision.
- **Status.** Open. Already documented as a known gap in `deploy/gcp/README.md`.

### KI-002 · The deployed revision predates every fix from this session
- **Evidence.** `gcloud run revisions list` → `spotify-ai-00002-ghp` created
  `2026-09-26T05:29:39Z`, image tag `app:11dc1f9`. `git log --all | grep 11dc1f9` → **no such
  commit in this repository**. Deployed `/static/chat.js` (21,794 bytes) contains **0** occurrences of
  the fix marker `failed to handle SSE event`; `GET /favicon.ico` → **404**.
- **Impact.** The browser-side chat renderer that was repaired today is not what users get; the
  genre, export, allowlist and favicon fixes are all absent.
- **Fix.** Roadmap **A-5**: rebuild and redeploy from the branch, tag the image with the commit
  SHA, and assert the tag matches `HEAD` after deploy.
- **Status: fixed and asserted 2026-09-30.** The deployed tag is `HEAD`'s short SHA and
  `deploy/gcp/verify_deploy.sh` — run by `scripts/deploy.sh` on every deploy, with no flag that
  skips it — fails the deploy if the tag, the `/favicon.ico` 307 or the chat.js fix marker is ever
  wrong again. Measured: `app:0454ec6` (35978-byte chat.js, 1 occurrence of the marker), against
  `app:24e3d6e` which the same command caught as stale. See `docs/deployment-status.md` § A-5.

### KI-003 · There is no way for a human to use the deployed app
- **Evidence.** `gcloud run services get-iam-policy spotify-ai` → `{"etag":"ACAB"}` (no invoker
  bindings). Unauthenticated `GET /` → **403 Forbidden** from Google's front end. With
  `Authorization: Bearer $(gcloud auth print-identity-token)` → **200** and a dashboard that renders
  real numbers (271,613 plays). There is no IAP and no page-level login: the middleware only
  guards `/api/*` (`src/spotify_ai/api/security.py`), so the HTML pages carry no authentication of
  their own.
- **Impact.** The deployment is either unreachable (public) or usable only from a machine with
  `gcloud` credentials. The owner cannot open it in a browser.
- **Fix.** Roadmap **A-1**: IAP (or an equivalent identity layer) in front of the service, then
  decide whether the pages need their own session.
- **Note.** Locking the service at the edge is *correct* while the pages are unauthenticated — the
  personal listening history must not be public.

### KI-004 · Background work stops when the instance scales to zero
**Status: fixed 2026-09-26 (verified by running a schedule, not just a job).**

- **Evidence.** `spec.template.metadata.annotations['autoscaling.knative.dev/minScale']` is empty
  (default 0) with `maxScale=3`; the enrichment/learning tick is an in-process scheduler
  (`LearningScheduler`, `ENRICHMENT_SCHEDULER_ENABLED`).
- **Impact.** Ingest, enrichment and taste recomputation only run while a request happens to keep an
  instance alive. In the cloud the "continuous learning loop" is effectively dormant.
- **Fix.** Roadmap **A-9**, done: four Cloud Run Jobs (`spotify-ai-ingest`, `-enrich`, `-taste`,
  `-snapshots`) run `spotify-ai job <name>` — a new headless CLI entrypoint — from the same image as
  the service, and four Cloud Scheduler triggers (`Europe/Stockholm`, 30 min / 1 h / nightly) call
  the regional Cloud Run Admin API with OAuth as `spotify-ai-scheduler`. Both in-process schedulers
  are now explicitly `false` on the service. Setup is reproducible: `deploy/gcp/jobs.sh`.
- **Two gaps found by executing, not by reading:**
  1. the jobs first carried the image from *before* `spotify-ai job` existed and exited 2 on an
     argparse error — a job definition is only as good as the image it points at, and nothing
     updates it automatically, so `jobs.sh` now re-points them at the current tag on every run;
  2. **a Cloud Run Job does not inherit the service's VPC egress.** Without an explicit
     `--network/--subnet/--vpc-egress=private-ranges-only` the job cannot reach Cloud SQL's private
     address — the same class of gap as KI-021, in the opposite direction (that one blocked Google
     APIs, this one would have blocked the database).
- **Verified.** `gcloud run jobs execute spotify-ai-snapshots` → succeeded 1 / failed 0 in 11.47 s,
  container exit 0, logs `{"status": "success", "items_processed": 18}`; then
  `gcloud scheduler jobs run spotify-ai-snapshots` → a **new** execution
  (`spotify-ai-snapshots-jm2kq`) also succeeded, which is the part that proves the *schedule* works.
  Idempotent by measurement: three local runs of `job snapshots` left `taste_snapshots` at 19 rows
  and added exactly one `learning_runs` row each.

### KI-005 · Exports had nowhere to go (and the reason was not the one recorded)
**Status: fixed 2026-09-26 (verified end to end).**

- **Evidence — and a correction.** The register said the storage layer "falls back to `/tmp` paths".
  It does not: there is no `/tmp`, `tempfile` or `gettempdir` reference anywhere in
  `src/spotify_ai/cloud/` or in the analytics service, and the UI's `GET /api/export` builds its CSV
  in a `StringIO` and streams it, so it never touched a disk at all. What `CLOUD_STORAGE_PROVIDER=local`
  actually did was **fail outright**:

  ```
  ValueError: Unsupported cloud storage provider: 'local'
  ```

  so any path that constructed a storage client in the deployed revision raised instead of writing
  anywhere. (Reproduced 2026-09-26 with `CLOUD_STORAGE_PROVIDER=local` against the current code.)
- **Impact.** The durable export path — `export_analytics_csv`, which the CLI drives — could not run
  in the deployment at all, and the register's account of why was wrong, which is how it stayed
  open: "it writes to `/tmp`" invites a shrug, "the provider name is invalid" does not.
- **Fix.** Roadmap **D-8**, done: bucket `project-a6cd5f66-cb83-4cbd-a21-exports`
  (`europe-north2`, uniform access, public access prevention enforced, lifecycle delete after 30 days
  for `spotify-ai/exports/`), the dedicated runtime SA granted `roles/storage.objectAdmin` **on that
  bucket only**, and the service switched to
  `CLOUD_STORAGE_PROVIDER=google` + `GCP_STORAGE_BUCKET` + `GCP_STORAGE_PROJECT_ID`
  (revision `spotify-ai-00007-ldr`; smoke test still 6/6). Downloads are **V4 signed URLs**
  (`signed_download_url`, new on the client, service and facade, printed by
  `spotify-ai cloud export --signed-url-ttl`), which is the only way out of a bucket that enforces
  public access prevention.
- **Verified, not assumed.** `spotify-ai cloud export` wrote a 271,613-row, 35,362,026-byte CSV plus
  a summary JSON to `gs://…-exports/spotify-ai/exports/`; the signed URL fetched it with **no
  credentials and no session** — HTTP 200, 35,362,026 bytes, `cmp` byte-identical to the stored
  object. Two real defects surfaced only because it was run: a single-request upload of 34 MiB died
  with `Connection aborted: The write operation timed out` (now 8 MiB resumable chunks with a 600 s
  request ceiling), and the key round-trip double-prefixed the path to
  `spotify-ai/spotify-ai/exports/…` (prefixing is idempotent now).

### KI-006 · `DATA_ANCHOR_DATE` is unset in the cloud
- **Evidence.** Not present in the deployed env list; `src/spotify_ai/config/settings.py:253`
  defaults it to `None`, and `AnalyticsService(data_anchor_date=…)` is threaded through
  `web/pages.py:79`, `api/analytics_routes.py:44`, `cli/main.py:38`.
- **Impact, now measured.** Endpoints that default to "the current month" return empty. Measured
  2026-09-26 against Cloud SQL: with no anchor bound, the trailing-30-day window held **0 plays**,
  because the SQL fell back to `CURRENT_DATE` and the dataset ends 2026-09-25.
- **Fix.** Roadmap **A-7**, done the second way — derived, not configured. Fixed 2026-09-26 in
  `src/spotify_ai/db/queries.py`: the five trailing-window queries fall back to
  `(SELECT MAX(anchor_play.ts) FROM listening_history anchor_play)` instead of the wall clock, so no
  environment variable can rot. Re-measured after the change, same call, no anchor configured:
  `top_artists(period_days=30)` → `[('My Chemical Romance', 21), ('Frayser Boy', 5), ('Agoria', 2)]`
  and `daily_trend(days=30)` → 30 rows ending 2026-09-25. Nine tests pin it, one per query
  asserting no trailing window anchors on the clock.

---

## P1 — wrong behaviour or visible gaps

### KI-007 · The rate limiter is keyed by IP alone, so its categories interfere
- **Evidence.** `src/spotify_ai/api/security.py:185-224`: `self._buckets: defaultdict[str, TokenBucket]`
  is indexed by `client_ip` only, while `_resolve_limit(path, settings)` returns a *different*
  capacity per category (analytics 60, chat 30, enrichment 10 — `settings.py:257-259`). The dispatch
  path then mutates the shared bucket in place:
  `if bucket.capacity != limit: bucket.capacity = limit; bucket.refill_rate = limit / 60`.
- **Impact.** One bucket serves all three categories: whichever category was used last decides the
  capacity for the next request, so a chat burst silently lowers the analytics budget (and vice
  versa). `self._buckets` also grows without bound.
- **Fix.** Roadmap **I-6**: key by `(category, client)`, bounded LRU, and tests per category.

### KI-008 · The limiter cannot see the real client behind a proxy
- **Evidence.** `client_ip = request.client.host if request.client else "unknown"` (line 220) with no
  `X-Forwarded-For` handling; behind Cloud Run/IAP every request arrives from the same front end.
- **Impact.** In the cloud the "per-IP" budget becomes one **global** budget: one user's dashboard
  polling can 429 everyone else. (Locally the 429s observed during the audit were the limiter
  working correctly against a deliberate 49-request burst.)
- **Fix.** Roadmap **I-6**: trust the platform's forwarded headers (uvicorn `--proxy-headers`
  / `FORWARDED_ALLOW_IPS`), then key on the resolved client.

### KI-009 · Semantic vibe vectors cover 0.48 % of the catalog
- **Evidence.** `SELECT count(*), count(DISTINCT track_id) FROM semantic_vibe_vectors` → **408 / 408**
  rows for **84,968** tracks in `tracks`.
- **Impact.** Vibe search, vibe-based pick scoring and any 128-d similarity feature are computed over
  408 tracks. A query like "dark rainy night drive" answers from a sample of the library, not the
  library.
- **Fix.** Roadmap **B-10**: batch-embed the played catalog (54,122 distinct played tracks) as a
  background job with a cost estimate before it runs. Landed 2026-09-27: the scheduled, resumable
  job exists (`src/spotify_ai/jobs/vibe_backfill.py`, `spotify-ai job vibe-backfill`) and reports
  its own coverage — on that date **408 of 54,068 played tracks, 0.7546 %**, against a 95 % bar, so
  the number is now measured rather than assumed. The ≥95 % run itself is owner-gated (it spends
  real embedding budget); its token counts are recorded as `usage_source='estimated'` because the
  LLM client returns text without a usage object.

### KI-010 · The cultural layer is filled with provenance (F-12)
- **Evidence (re-measured 2026-09-29).** `SELECT count(*) FROM cultural_references` → **383**
  (365 `spotify_listeners`, 17 `pitchfork_bnm`, 1 `pitchfork`), **381 distinct artists**, extracted
  2026-09-26 → 2026-09-29, and **every row** carries a `source_url` and the `reference_text` it was
  read from. The original entry's number (one row) was taken from the register rather than the
  database, and the schema note was right: the table has neither `status` nor `source`, only
  `artist_name` / `source_type` / `source_url` / `reference_text` / `extracted_at` / `active`.
- **Impact (what it was).** The "Cultural Discovery" page had essentially nothing to show, and the
  enrichment pipeline that was supposed to fill it was not producing rows.
- **Fix (landed, roadmap F-12).** The *fill* horn, not the retire horn. The reason nothing filled it
  is that the wired sources cannot name this library's artists: Billboard's and Pitchfork's feeds are
  *news* lists whose "artist" is a split of the headline, and Spotify's own chart page is a
  JavaScript app whose HTML carries no rows. The source that does match — Spotify's monthly-listener
  ranking as published in plain HTML by kworb.net — is now a scraper
  (`src/spotify_ai/enrichment/scrapers/spotify_listeners.py`, registered first in `ScraperService`),
  and it stores a row only for an artist the catalogue holds, only with that artist's own page URL
  as provenance, and nothing at all when the page cannot be fetched or parsed.
- **Verdict on `enrichment_jobs` (G-6, 2026-09-28): it becomes the enrichment pass ledger.** The table
  is repurposed, not dropped. `EnrichmentPipeline.run_all` — the one door the CLI (`spotify-ai
  enrich`), `POST /api/enrich`, the in-process enrichment timer and the learning loop all come
  through — now records one row per pass, with rows in, rows out, cost, duration and a verdict
  (`ok` | `partial` | `failed`) plus the error text on the passes that fail
  (`src/spotify_ai/enrichment/pass_ledger.py`). `POST /api/enrich` hands the job id it created to the
  pass, so the row the caller polls *is* the ledger row rather than a second one beside it, and a row
  cannot be left claiming `running`. Cost is the delta of the process's own LLM meter across the pass
  and is labelled `cost_source: telemetry-delta` — an estimate, not a provider invoice; the monthly
  cost report still sums `learning_runs.details->>'cost_usd'`, which this item does not change.
  The learning family keeps recording in `learning_runs`, and the learning loop no longer writes a
  `learning.enrich` row for the same pass (`_run_recorded(..., record=False)`): one pass, one row.
  `GET /jobs` (roadmap **G-6**, `src/spotify_ai/web/templates/jobs.html`) reads both tables back and
  shows the last ten runs of every job with their deltas and the last run of every job with its
  verdict. So the "nothing writes to it" half of this entry is closed — the table earns its keep from
  the next pass the app runs — while the `cultural_references` half stays with **F-12**.
  Verified locally: `tests/test_pass_ledger.py` and `tests/test_job_runs.py` (70 tests) drive the
  write path and the page against fake sessions; the "≥ 1 row in the deployed table" half is an
  owner-side check and is left open with the deployed-URL half of G-6.

### KI-011 · Played artists with no genres, and the Spotify ceiling behind it
- **Evidence.** `artists`: 20,223 total, 5,080 attempted (`genre_synced_at`), **3,269 with genres**
  (3,231 before F-13's second source; as of 2026-09-28). Of artists with ≥5 plays, **1,587** still
  have no genres (1,620 before the first second-source passes; 1,572 left in the queue) — they were
  attempted and Spotify returned an empty genre list.
- **Impact.** Genre-driven pages (genres dashboard, taste genre affinity, mood/vibe framing) are
  correct but thin for exactly the niche artists that make the listening history interesting.
- **Fix.** Roadmap **F-13** ships the second source (MusicBrainz key-less, Last.fm/Discogs behind the
  same interface and a key) with a `genre.genre_source_cache` that is rate-limit aware and resumable,
  and `genre.artist_genre_source` — one provenance row per (artist, genre), so every genre row says
  where it came from. Still open: drain the queue to the target, which is a bounded pass
  (`spotify-ai second-genres --limit N`, ~1 request/second) rather than a code change.

### KI-012 · Documentation has drifted from the database
- **Evidence.** `docs/database-architecture.md` states `listening_history` = 294,095 rows,
  `artists` = 42,269, `conversation_memory` = 0 rows, `semantic_vibe_vectors` = 0 rows. Measured
  2026-09-30: **271,744 / 20,223 / 106 / 497**. `ARCHITECTURE.md` claims "590+ unit tests across 59 files";
  the repository has **88** test files and the suite reports **1,225 passed**. It also documents a
  `user_playlists.owner` column that does not exist.
- **Impact.** Every new reader (including a future agent) starts from wrong numbers.
- **Fix.** Roadmap **I-4**: a doc-freshness check that compares the documented counts with a live
  query, run in CI.

### KI-013 · CI has never run — twice over
**Status: the configuration half is fixed; the runs are now refused by the account, not by us.**

- **Evidence, configuration half.** `.github/workflows/tests.yml` fired on `push`/`pull_request` to
  `master|main` only, and this work was on `feat/personalization-learning-loop`. Its **format step
  would also have failed**: re-measured 2026-09-26, `uv run ruff format --check` rewrote 30 files on
  the branch's tip (the pinned ruff targets Python 3.14 and applies PEP 758 parenthesis-free
  `except` clauses). There was no coverage step, and the unit job collected `tests/e2e` — 44 tests
  that need a browser and could only error there.
- **Evidence, execution half (found 2026-09-26, after the trigger was fixed).** The first run this
  branch ever produced — `36259297669`, on push, four jobs in 4 s — reports on *every* job:

  ```
  The job was not started because recent account payments have failed or your spending
  limit needs to be increased. Please check the 'Billing & plans' section in your settings
  ```

  Zero steps ran. Checked against the whole repository: **all 7 runs ever created here failed the
  same way**, and the six on `master` sat ~6 h before failing, which is what a queued job that will
  never be allocated looks like. So the earlier diagnosis ("the workflow only fires on master")
  explained why *this branch* had none, but not why `master`'s were red: **no Actions job has ever
  executed for this repository**, and the green suite has never been corroborated by GitHub.
- **Impact.** A merge gate claimed by the repository does not exist. Locally-green is the only
  signal there has ever been, and the branch's own format/lint/test state went unchecked — which is
  exactly how four stale e2e assertions (below) survived in a suite described as passing.
- **Fix.** Roadmap **I-1**. Landed: the workflow now fires on every branch and PR (with
  `merge_group`, `workflow_dispatch`, a concurrency group), measures coverage and publishes it to
  the run summary plus an artifact, and runs `tests/e2e` in its own job with Chromium installed;
  `scripts/ci.sh` mirrors the same gates for local use — measured against it 2026-09-26:
  `1246 passed, 13 skipped` (127 s, coverage 71 %) plus `46 passed` for `tests/e2e`, exit 0.
  **Still the owner's: the account's GitHub Actions billing** — a payment / spending-limit problem
  only the account owner can clear (the budget is $0 with *Stop usage* on, so every Actions run is
  still refused before its first step). The GitHub workflow is evidence of intent, not of a run.
  **Also blocking the third criterion of P0-9:** "the branch is protected by the check" is
  unavailable on this repository — `gh api repos/devcloner/my-spotify-app/branches/master/protection`
  returns *"Upgrade to GitHub Pro or make this repository public"*, and the account is on the free
  plan with a private repo. That is a spending/visibility decision for the owner, not a task.
- **Resolved on the runner half (2026-09-28, item I-1).** The same four gates — `ruff-format`,
  `ruff-check`, `pytest`, `e2e` — now run on **GitLab CI**, which is the runner of record:
  <https://gitlab.com/n01005459-group1/spotify-ai/-/pipelines>. The ported pipeline's first run
  (id `2889011727`, sha `790be62`) **executed a job for the first time in this repository's CI**:
  `ruff-check` succeeded, and `ruff-format` failed naming two real files — a gate working, not a
  gate missing. The gates' equivalence across the two runners is machine-checked by
  `scripts/ci_gate_contract.py`, and [`ci.md`](ci.md) documents the fallback either way;
  `scripts/ci.sh` remains the local mirror.
- **Same session, a third defect: the workflow installed the wrong environment.** `uv sync` with no
  flags installs neither the provider SDKs nor the sentiment stack, so **115 of the suite's tests
  cannot even import**: measured 2026-09-26 after a plain `uv sync`, `49 failed, 1131 passed, 13
  skipped, 66 errors`, all of it `No module named 'boto3' | 'oci' | 'dashscope' | 'google.genai' |
  'vertexai' | 'vaderSentiment'`. The extras exist and are declared (`aws`, `oracle`, `gcp`,
  `alibaba`, `ai`), and `google-genai` — the SDK of the rail the deployment actually runs — reaches
  the environment only through the `gcp` extra (`google-cloud-aiplatform` depends on it). So the
  workflow could not have been green even with a working runner, and a green local run depended on
  extras someone had installed by hand. CI and `scripts/ci.sh` now `uv sync --all-extras`, and
  `tests/test_vertex_rail_shaping.py` skips with a reason when the SDK is absent instead of failing.
- **Same session, found by making the suite runnable:** `tests/e2e/conftest.py` hardcoded a Chromium
  path inside a CI image's home directory (`/home/ubuntu/.cache/ms-playwright/...`), so the suite
  errored 44 times wherever that path did not exist — including this project's own dev machine.
  With the path resolved properly, 46 e2e tests run and **four assertions turned out to be wrong
  about the pages they describe**: the dashboard Top Artists card was asserted to have `7d/30d/90d/
  1y/All` buttons (it has three, wired to `/dashboard/top-artists?period={7,30,90}`), two insights
  pages locators matched two elements by design and failed Playwright strict mode, and the
  recommendations test read the async recommendation list while assuming it was the seed-track card.
  All four are fixed to assert the real contract, including the htmx wiring.

### KI-021 · The container has no route to any Google API
- **Evidence.** The revision ran with `run.googleapis.com/vpc-access-egress=all-traffic` onto subnet
  `default` (10.226.0.0/20), which has **`privateIpGoogleAccess=False`**, and the project has **no
  Cloud Routers / Cloud NAT**. Every outbound call to a public Google endpoint therefore had nowhere
  to go. Measured on the deployed URL 2026-09-26 with `LLM_PROVIDER=google_genai` correctly set:

  ```
  data: {"type": "intent", "content": "query_db"}
  data: {"type": "text", "content": "Failed to generate a SQL query: All connection attempts failed"}
  ```

  `All connection attempts failed` is httpx, not Vertex — the request never left the container.
- **Impact.** No LLM rail could ever work from this service, whichever provider was configured: it
  also explains why the original `LLM_PROVIDER=proxy` had no chance. It is invisible to `/health`
  and to every page check, which is how it survived a deployment.
- **Fix.** `--vpc-egress=private-ranges-only` (the DB is on a private IP; Google APIs egress the
  normal way), set 2026-09-26 in `deploy/gcp/cloudbuild.yaml` and on the live service, which
  redeployed as revision `spotify-ai-00004-shc` on the same image tag. Covers roadmap **A-6**'s
  prerequisite (the flag is part of **A-5**'s deploy); enabling Private Google Access on the subnet
  or adding Cloud NAT are the alternatives.

### KI-014 · A failing background job notifies nobody
- **Evidence.** `learning_runs` holds four `status='error'` rows from 2026-09-26 10:01–10:31
  (`learning.ingest`, `learning.enrich`, `ingest.playlists`, `ingest.genres`); the newer runs are all
  `success`. Nothing surfaces those rows: no alert, no badge, no email.
- **Impact.** Silent failure is the default for the learning loop — the same class of bug that let a
  broken chat ship for a day.
- **Fix.** Roadmap **A-9**: log-based alert on `status='error'` + a visible "last run" panel.

### KI-015 · Cloud Run runs as the default compute service account
- **Evidence.** `spec.template.spec.serviceAccountName` = `965165278348-compute@developer.gserviceaccount.com`.
  Its roles, read 2026-09-26: `artifactregistry.writer`, `cloudbuild.builds.builder`, `cloudsql.client`,
  `iam.serviceAccountUser`, `logging.logWriter`, `run.admin`, `run.builder`, `storage.objectViewer`.
- **Impact, now measured.** The service holds project-wide default permissions it does not need (it
  needs Cloud SQL access, one bucket, and Vertex) **and it lacks `roles/aiplatform.user`** — so a
  Vertex call from the deployed service fails with 403. Setting `LLM_PROVIDER` alone would not have
  fixed the deployed chat; the identity had to change too, which is why P0-8 and P0-1 land together.
- **Fix.** Roadmap **I-6**: a dedicated SA with narrowly-scoped roles. Created 2026-09-26:
  `spotify-ai-run@project-a6cd5f66-cb83-4cbd-a21.iam.gserviceaccount.com` with `cloudsql.client`,
  `aiplatform.user`, `secretmanager.secretAccessor`, `logging.logWriter`; the revision is pinned to
  it in `deploy/gcp/cloudbuild.yaml`.

### KI-016 · Product memory is nearly empty
- **Evidence.** `conversation_memory`: **19 rows** (12 `observation`, 3 `behavioral_pattern`,
  3 `preference`), all created 2026-09-26. `taste_profiles` v14 (confidence 0.9965, 42,925 sample
  plays) is healthy; `semantic_vibe_vectors` 408 (see KI-009).
- **Impact.** Memory-dependent behaviour (recall in chat, personalisation) has almost nothing to
  recall. The taste model is good; the memory store is not.
- **Fix.** Roadmap **F-5**…**F-11** (the whole memory phase) and `docs/memory-strategy.md`.
- **Progress.** **F-9** landed the write-back on 2026-09-28: the four activity sources now write
  memories automatically, each with provenance (`source`, `observed_at`, `confidence`) recorded
  beside it in `app_feedback` under `signal = 'remember'`.  The register stays open — coverage is
  now a function of the owner using the app, and retrieval quality (F-5) and lifecycle (F-10) are
  still ahead.  `tests/test_doc_freshness.py` gates this counter monotonically, so it can only
  grow; `tests/test_memory_write_back.py` asserts that no write-back row lacks provenance.

---

## P2 — hygiene, cost, coverage

### KI-017 · Fifteen API paths are reachable only with the API key and used by no page
- **Evidence.** Route sweep: `/api/genres`, `/api/search`, `/api/platforms`, `/api/patterns/hourly`,
  `/api/summary`, `/api/top-artists`, `/api/top-tracks`, `/api/trends/daily`, `/api/stats`,
  `/api/gdpr/data`, `/api/spotify/{me,connect,refresh,sync-status,broker-status}` all answer **401**
  to a browser-like request — **15 paths, 17 method-paths** (15 GET, one POST and one DELETE, the
  extra methods being `/api/spotify/refresh` and `/api/gdpr/data`); the page-call guard test
  (`tests/test_api_security.py::TestEveryPageCallIsAllowed`) confirms no template or script calls
  them. `/api/genres` has no caller anywhere in the repo.
- **Impact.** A surface that looks like a product API but is invisible to the product. Either it is
  documentation-worthy admin API or it is dead weight.
- **Fix.** Roadmap **E-11**: classify each as *admin API* (document it) or *wire it into the UI*
  (search, top tracks/artists are obviously useful) or *delete*.
- **Disposition (E-11), decided 2026-09-28.** Every one of the fifteen paths carries one of the
  three verdicts below — **thirteen stay as the documented admin read API** and **two are wired
  into the UI**: `/api/search` by **E-9** (the library header on `insights.html`) and
  `/api/spotify/connect` by the Spotify-connection anchor in `base.html`. **None was deleted.**
  The programmatic API is a product surface in its own right
  (`docs/architecture.md`), each path has either a page that renders the same data server-side or an
  in-repo caller, and deleting a working read endpoint to satisfy a count would have removed that
  surface. The documentation half of the verdict is [`api.md`](api.md), which gives every path its
  auth model, its page twin and its consumer. One correction to the sweep above: "no caller
  anywhere in the repo" is no longer literally true — since **I-9** converted it to the generated
  client, `scripts/validate_api.py` probes five of these paths (`top-artists`, `top-tracks`,
  `stats`, `genres`, `platforms`) with typed methods, and the client itself is generated from this
  app's OpenAPI document.

  | path | method-paths | verdict | evidence |
  |---|---|---|---|
  | `/api/genres` | `GET` | documented admin API | JSON twin of the `GET /dashboard/genres` fragment and the explore bar chart; probed by `scripts/validate_api.py` |
  | `/api/search` | `GET` | wired into the UI | E-9: the library header on `insights.html` fetches it (`static/js/search.js`); a page surface in `api/security.py` |
  | `/api/platforms` | `GET` | documented admin API | twin of the platform split the explore and insights pages render server-side; probed by `scripts/validate_api.py` |
  | `/api/patterns/hourly` | `GET` | documented admin API | twin of `GET /explore/chart?chart_type=heatmap` and the insights page's hour-of-day table |
  | `/api/summary` | `GET` | documented admin API | the dashboard's whole payload in one response, instead of six calls for a key-holding client |
  | `/api/top-artists` | `GET` | documented admin API | JSON twin of the `GET /dashboard/top-artists` fragment; probed through the generated client |
  | `/api/top-tracks` | `GET` | documented admin API | twin of `GET /dashboard/top-tracks` and the explore bar chart; probed through the generated client |
  | `/api/trends/daily` | `GET` | documented admin API | twin of the `GET /dashboard/daily-trend` fragment and the explore line chart; the only surface taking a day count |
  | `/api/stats` | `GET` | documented admin API | arbitrary `from_date`/`to_date` totals, which no fragment takes; the deploy runbook's own curl example uses it |
  | `/api/gdpr/data` | `GET`, `DELETE` | documented admin API | the export and the erasure of the owner's data right; key-only on purpose — the export is the whole dataset and the erasure is irreversible |
  | `/api/spotify/me` | `GET` | documented admin API | named in `README.md`; the token sanity check against Spotify `/v1/me` |
  | `/api/spotify/connect` | `GET` | wired into the UI | the "Connect Spotify" anchor in `web/templates/base.html` (desktop and mobile) is on every page; it is a page surface in `api/security.py` because a top-level navigation cannot carry a key — before that it answered 401 in the browser |
  | `/api/spotify/refresh` | `GET`, `POST` | documented admin API | token rotation for an operator or a job; the UI sync button uses `/api/spotify/playlists/trigger-sync` instead |
  | `/api/spotify/sync-status` | `GET` | documented admin API | the sync engine's state, same handler as the page-wired `/api/spotify/playlists/sync-status` |
  | `/api/spotify/broker-status` | `GET` | documented admin API | named in `README.md` and `docs/deployment-status.md`; broker state plus the granted/missing scope table **A-11** needs |

  The machine-readable record is `scripts/endpoint_verdicts.json` (same fifteen paths, same
  verdicts, same 17 method-paths). Check 7 of `scripts/check_doc_refs.py` asserts this table and
  that record agree and that each verdict names a file which really carries the path;
  `tests/test_endpoint_dispositions.py` asserts every verdict against the live route table — a
  *deleted* verdict must be absent from the app, a *wired* one must be a page surface a page really
  calls — and fails when a key-protected `/api/` path appears with no verdict here. That is the
  mechanism this issue asked for: the next dead endpoint arrives as a red test, not as a 401 nobody
  notices. The deployed half stays open with the rest of the campaign — nothing here was checked
  against the deployed revision.

### KI-018 · 414 played tracks have no audio features — **consciously retired**
- **Evidence.** `track_features` covers 79,560 of 84,968 tracks (93.64 %); the gap that matters is
  the **407 distinct played** tracks with no features, since every feature-driven analysis skips
  them. Measured 2026-09-29 against the live database
  (`uv run python scripts/measure_audio_feature_gap.py`): of **54,115 distinct played** tracks,
  53,708 have features and **407** do not — **0.7523 % of the played catalogue**, affecting
  **920 of 271,712 plays (0.3386 %)**.
- **Why it cannot be closed from Spotify (the measured reason).** All **407** carry a canonical
  22-char `spotify:track:` URI (0 local files, 0 malformed), so they are *fetchable in principle* —
  but the Spotify Web API `GET /v1/audio-features` now answers **HTTP 403 for every id** on this
  app, including tracks that already have features, while `GET /v1/tracks/{id}` still answers 200.
  The endpoint is app-restricted, so the reachable part of the gap via the Spotify path is **zero**
  (`scripts/measure_audio_feature_gap.py --probe` → 20/20 `endpoint_restricted`).
- **Decision (roadmap C-15).** **Retire**, not impute. The gap-filler is in place —
  `spotify_ai.enrichment.audio_feature_backfill.AudioFeatureGapJob`, a resumable, idempotent,
  batch-at-a-time job with per-run accounting in `learning_runs` (`kind="audio_feature.backfill"`)
  — and it closes the gap automatically if access is ever restored; today it reports the 407 as
  unreachable rather than writing anything. The existing `AudioFeatureService` tier-1 (LLM) and
  tier-2 (SHA-256 heuristic) fallbacks are **deliberately not used** here: they would fill the gap
  with fabricated values, corrupting every feature-driven analysis — strictly worse than the
  honest 0.34 % hole.
- **Residual cost.** 407 distinct played tracks / 920 plays = **0.3386 % of plays** carry no
  audio features and never will from this source. Any feature-driven surface (compatibility, mood,
  the 12-D `feature_vector` analyses) must **exclude** these tracks and **disclose** the missing
  fraction rather than silently omitting them: an insight should state "based on 99.66 % of plays;
  407 tracks (0.34 %) lack audio features" so the number is never mistaken for the whole library.
  `docs/roadmap-history.md`'s P2-1 target ("zero played tracks without features") is therefore
  unreachable via Spotify and is superseded by this retirement.
- **Fix.** Roadmap **C-15** (this retirement) — supersedes the earlier "extend
  `scripts/fill_missing_audio_features.py`" note, whose CSV sources cannot supply these ids either.

### KI-019 · Docs claim a dataset end date that is no longer true
- **Evidence.** `deploy/gcp/README.md` says the data "ends 2024-05-05"; the database ends
  **2026-09-30** (`SELECT max(ts) FROM listening_history`).
- **Fix.** Roadmap **I-4** (doc freshness) covers it.

### KI-020 · Cold starts are unbounded at zero
**Status: measured 2026-09-30 — 4.1–5.3 s from zero, 0.13–0.30 s warm; decision kept `minScale=0`.**

- **Evidence.** `minScale` unset. The image bakes the fastembed ONNX model (deliberate, good), but a
  scale-to-zero instance still pays container start + DB pool warm-up.
- **Fix.** Roadmap **A-13**: measure a real cold start, then decide min-instances vs. cost.
- **Measured (2026-09-30).** Two cold starts on the deployed URL, each after a 21-minute idle window,
  confirmed by Cloud Run's own `Starting new instance. Reason: AUTOSCALING` log line: **5.273 s** and
  **4.108 s** (mean 4.7 s), against 0.130–0.304 s warm (10 samples). The cost of removing it
  (`minScale=1`) is ≈ **$25/month** at the deployed shape, over the ≤ $20/month target on its own,
  so the decision is to keep `minScale=0` and record the number. Method, commands and log excerpt:
  `docs/deployment-status.md` § *A-13 · the measured cold start*; the price: `docs/cost-ladder.md`
  § *A-13's decision and its monthly line*.

### KI-022 · A *hanging* database is indistinguishable from a slow page
- **Evidence.** Found by the I-14 failure drill
  (`uv run python scripts/failure_drills.py`, record in `docs/failure-drills.md`). With the
  database **refusing** connections (`GCP_HOST=127.0.0.1 GCP_PORT=1`) the app degrades honestly:
  `/dashboard` answers 200 with an explicit "Database unavailable" state, and the analytics
  endpoint answers through the degrade policy rather than pretending. With the database
  **hanging** (`GCP_HOST=203.0.113.9`, RFC 5737 blackhole — packets route nowhere) the request
  never returns: the whole probe had to be killed at 90 s. Nothing bounds the connect attempt, so
  the user sees a spinner forever and cannot tell a hung database from a slow page.
- **Why it matters.** This is the failure mode a *network* partition produces in practice, and it
  is the one the honest-degradation story does not cover: fast refusal is handled, silence is not.
- **Fix.** Fixed by roadmap **I-14**'s follow-up: the connect attempt is now bounded. Every engine
  in `src/spotify_ai/db/session.py` — and the anchor probe in `config/settings.py` that consumes
  the same DSN — passes driver-appropriate connect arguments from the single `_connect_args`
  definition, billed to `Settings.db_connect_timeout_seconds` (default **5 s**, tunable by
  deployment without a code change). A hanging host now raises within the bound and reaches the
  same explicit "Database unavailable" path the refused case already proves works. Test:
  `tests/test_db_timeouts.py` (blackholed connect gives up; engine carries the bound; refused host
  still degrades honestly).

### KI-023 · Live and a from-scratch rebuild are **not the same schema** — **resolved**
- **Evidence (before).** Measured 2026-09-27 while landing the I-11 migration runner, on the live
  Cloud SQL database (PostgreSQL 17.11, 25 public base tables, 4 matviews). The golden hash recorded
  from live is `03231a6210ec…b0122d9`; building the same database from scratch (ORM bootstrap plus
  all 13 migrations, in a temporary database that was then dropped) produces a **different** hash,
  `6cf39e43bff7…`. The differences:
  - **8 columns are `real` on live but `double precision` from scratch** — `app_feedback.weight`,
    `taste_profiles.{confidence,diversity_score,energy_preference,novelty_preference,valence_preference}`,
    `taste_snapshots.{drift_score,hours}`;
  - `conversation_memory.memory_vector` sits at ordinal **11** on live and **10** from scratch — same
    name, type (`vector`) and nullability: a *position*, not a width;
  - **3 uniqueness guarantees exist only on live** — `uq_listening_history_play`,
    `uq_playlist_tracks_position`, `taste_snapshots_user_id_period_start_period_end_key`.
- **Cause.** `CREATE TABLE IF NOT EXISTS` / `ADD COLUMN IF NOT EXISTS` race the ORM bootstrap, so the
  first definition to run wins. On live the migrations ran first, so `010`'s `REAL` columns and its
  inline `UNIQUE (user_id, period_start, period_end)` won; on a rebuild `create_all` runs first, so
  `010`'s `CREATE TABLE IF NOT EXISTS taste_snapshots` is a no-op and that unique never appears. The
  two named uniques were created out of band.
- **Decision, per difference** (the ORM models are the intent, the live database is the history; for
  these tables migration `010` is the newer, explicit schema authority and live agrees with it):
  - the **8 `real` columns** — keep `real` (live + `010`), converge the rebuild; a `Float` in the ORM
    was never a decision about precision;
  - the **3 uniqueness guarantees** — intended (each encodes a real ingest invariant), converge the
    rebuild;
  - **`memory_vector`'s ordinal** — **not converged**: live carries a ghost column-slot (ordinals 5
    and 10 are holes) from a column dropped out of band before `008` re-added the vector, so the
    vector lands at 11; a rebuild has only the one hole. Irreducible without recreating
    `conversation_memory`, which would destroy its populated vectors.
- **Fix — convergence.** New `migrations/013_reconcile_schema_divergence.sql` narrows the 8 columns to
  `real` when they are `double precision` and (re)creates the 3 uniqueness guarantees, each guarded so
  it is a no-op on live. The one irreducible position is recorded in
  `migrations/known_schema_differences.json`.
- **Fix — the first-live-run trap, made impossible to hit by accident.** The runner's first live
  invocation must be `--baseline`; an unconditional run re-executes `008` (drops and recreates
  `conversation_memory.memory_vector`) and the `001b` backfill. The guard is now **precise**, not
  "refuse every populated schema" (which also refused the legitimate `bootstrap_schema.py` first run
  on an empty database): it refuses only when a pending statement would drop a **populated** column or
  table, names the file, the object and its row count, and names `--baseline` (`--allow-destructive`
  is the deliberate override). A crash in `--baseline` itself — the guard's read-only queries
  autobegan a transaction before the write — was found and fixed in the same change.
- **Fix — the guard can now see the drift it was blind to.** `--check-drift` compares live against
  **two** golden hashes: `expected_schema_hash.txt` (recorded from live) **and**
  `expected_rebuild_hash.txt` (recorded from a from-scratch rebuild, built into a throw-away database
  on every check). A guard that only compares live to a hash recorded from live can never fail for
  this class, by construction.
- **Measured after (2026-09-27).** live `03231a6210ec…b0122d9`; from-scratch rebuild
  `e28b6e36502b…`. Both: 25 base tables, 4 matviews, 198 columns, 48 constraints, 69 indexes.
  **Remaining divergence: 1 column, 0 constraints** — only `conversation_memory.memory_vector`'s
  ordinal position, recorded with its reason. Evidence: a bare run refuses (exit 1) naming `--baseline`
  and `008`'s drop of `conversation_memory.memory_vector` (43 rows); `--baseline` then a bare run
  reports `0 pending`; `--check-drift` passes, and fails naming the column the moment the recorded
  tolerance is removed.

### KI-024 · One test in the suite can hang the whole run
- **Evidence.** `tests/test_enrichment_pipeline.py::TestEnrichmentPipeline::test_run_all_with_tracks[asyncio]`
  does not finish. Reproduced 2026-09-27 while gating an unrelated item:
  `uv run pytest -v tests/test_enrichment_pipeline.py --timeout=40` prints
  `test_run_all_no_tracks[asyncio] PASSED` and then hangs — pytest's own 180 s
  `timeout_method = "thread"` limit fires without a summary, so a full-suite run ends with
  `+++ Timeout +++` and **no pass/fail count at all**. The stack at the timeout is an anyio event
  loop parked in `selector.poll`, i.e. awaiting something that never completes.
- **Cause.** The test constructs `EnrichmentPipeline(lyrics_service=…, cultural_service=…)` and calls
  `run_all(mode="all")`. But `mode="all"` also enables the vibe, scraper and audio passes
  (`src/spotify_ai/enrichment/pipeline.py`, `do_vibe = mode in ("all", "vibe")`), and the pipeline
  builds a **real** producer when one is not injected
  (`self.vibe_vector_service = vibe_vector_service or VibeVectorService(…)`, line 107). The test's
  mocked session answers every query, so the vibe pass finds candidates and calls the live LLM rail —
  a network call with no bounded connect timeout, which in this environment does not answer.
  So the failure is not "the pipeline is broken": it is **a test that only stubs two of the four
  passes, and therefore reaches the network**, where it can hang instead of failing.
- **It is intermittent, not a deadlock.** A gate run earlier the same day that *included* this file
  completed normally — `1713 passed, 13 skipped` — so the outcome depends on what the live endpoint
  does at that moment (answer, refuse fast, or hang). That makes it worse, not better: the same
  command sometimes yields a verdict and sometimes yields none, and only the network decides which.
- **Why it matters.** A hanging test is worse than a failing one: it takes the suite's verdict with
  it, and two different gate runs this session produced "no count" instead of a result because of it.
  It also hides real regressions behind a timeout banner.
- **Fix.** Fixed in `tests/test_enrichment_pipeline.py` (roadmap **B-10** owned the producer): every
  test that runs `mode="all"` now injects a no-op producer for all four non-text passes —
  `noop_vibe_service` (`enrich_track` -> a fixed 12-dim vector), `noop_scraper_service` (`run_all` ->
  an empty `ScraperResult`), `noop_audio_service` (`enrich_track` -> `None`) — plus a no-op
  `track_stats_service` (`backfill` -> 0), so `mode="all"` is still exercised but nothing reaches the
  network. Two non-vacuity tests pin it: one patches every service class in
  `spotify_ai.enrichment.pipeline` to raise on construction and runs `mode="all"` (it fails if any
  pass falls back to a live producer), the other asserts the vibe pass still runs and enriches both
  tracks when a service **is** supplied. The behaviour of the vibe producer itself is already covered
  by `tests/test_vibe_vector_service.py` and `tests/test_vibe_backfill.py`, so stubbing it here costs
  no coverage. Related: **KI-022** is the same missing-timeout class on the database side.

### KI-025 · The service worker is installed, but it cannot see a page navigation

**Status: fixed 2026-09-27.** The service worker is now served from `/sw.js` via a dedicated route
in `src/spotify_ai/api/main.py` with `Service-Worker-Allowed: /` and `Cache-Control: no-cache`.
`base.html` registers `/sw.js` (scope `/`) and unregisters any legacy `/static/sw.js` registrations.
`CACHE_VERSION` bumped to 2. Pinned by `tests/test_pwa.py::TestTheWorkerIsServedFromTheRoot` and
`tests/e2e/test_pwa_playwright.py`.
- **Evidence.** B-3 registers `/static/sw.js` (`src/spotify_ai/web/templates/base.html`) because the
  worker lives under the `StaticFiles` mount at `src/spotify_ai/web/static/`. A worker's default
  scope is its own directory, and the static mount sends no `Service-Worker-Allowed` header, so the
  registered scope is **`/static/`**, not `/`.
- **Consequence, stated plainly.** Everything that concerns a *navigation* — the network-first HTML
  policy, the cached-copy fallback and the offline notice — is implemented, unit-tested and
  **dormant in production**, because a navigation to `/dashboard` is outside the worker's scope. What
  does work is the part that matters most for correctness: the `/static/` app-shell assets are
  precached and cache-first served, old cache versions are retired on activate, and the `/api/`
  exclusion and the "never cache HTML" rule are enforced in code, so moving the worker cannot
  regress them. Calling B-3 "installable with a conservative cache policy" is accurate; calling it
  "offline-capable" would not be.
- **Fix.** Roadmap **B-3** owns it: serve the same file from the root (one route, plus
  `Service-Worker-Allowed: /`), which turns the dormant paths on. That route belongs to whoever owns
  `src/spotify_ai/web/pages.py`/the app routes — B-3's brief excluded it, which is why it was not
  done. Until then the install prompt path is real (manifest + registered worker) but the
  offline/first-paint guarantees are not, and the deployed-URL half of B-3 remains owner-gated.

### KI-026 · A failed statement poisons the session, and the onboarding gate reads that as "first run"

**Status: fixed 2026-09-27.** `_onboarding_dismissed` now fails *open* — a read that raises
renders the dashboard instead of claiming a first run — and rolls the poisoned session back first
(`_discard_failed_read`), so one bad statement cannot take the rest of the request with it. The
failure is logged with this entry's id. Pinned by
`tests/test_onboarding.py::TestAnUnreadableFlagIsNotAFirstRun` (dashboard renders, the rollback
happened, the log names the cause) alongside the untouched absent-flag case that still redirects.
- **Evidence.** Measured 2026-09-27 on the live database through the Cloud SQL proxy. A connection
  that hits one failed statement is left in an aborted transaction and refuses every subsequent
  statement until it is rolled back:
  `select 1` OK → `select 1/0` raises DataError → the *same* connection then raises
  `InternalError (psycopg2.errors.InFailedSqlTransaction) current transaction is aborted` →
  after `rollback()`, `select 3` works again. So the poisoning is per-connection and clears on a
  rollback, which is why it comes and goes: `pg_stat_activity` showed 0 sessions in that state the
  moment it was measured, and it had been non-zero earlier in the session.
- **The user-visible defect.** The first-run gate added by B-9 reads its flag before rendering the
  dashboard. When that read lands on a poisoned session it fails, the gate logs
  `onboarding flag read failed — treating as first run` and answers `303 → /onboarding` for `/` and
  `/dashboard`. An owner who has already dismissed the screen is shown it again, because
  "the flag says no" and "I could not read the flag" are treated as the same thing. It also makes
  `tests/e2e/test_dashboard.py::TestDashboardPage` red — 8 failures, all of them this redirect.
- **Why it was misread as environmental.** The failure looks like a database problem
  (`InFailedSqlTransaction`), and it goes away on its own. It is not environmental: the poisoned
  session is a *code* path — some statement failed and the session kept being used without a
  rollback — and the redirect is a second, independent code path that turns an unreadable flag into
  a confident wrong answer.
- **Fix.** Roadmap **B-9** owns the wrong answer: distinguish "flag absent" from "flag unreadable",
  failing open to the dashboard (with the failure visible in the response or the log) rather than
  claiming a first run. The session-poisoning half belongs with the read path that keeps a session
  after a failed statement — roll back or use a savepoint before the next statement. Related:
  **KI-024** is the same intermittency pattern in the test suite, and **KI-022** is the same class
  of the database failing quietly instead of loudly.

### KI-027 · "Open on Spotify" opens a search, not the track
- **Evidence.** Live render of `/insights` against the live database on 2026-09-27 (real uvicorn,
  `/health` = `db_available: true`): the page carries **15** action rows and every one of their 15
  Spotify links is a search URL — the first is
  `https://open.spotify.com/search/Amnesia%20Freddie%20Gibbs`. Not one is
  `open.spotify.com/track/<id>`. The macro's deep-link path exists and is asserted at macro level
  with an exact `href`; it is simply never taken by a real page.
- **Cause.** `TopTrackResponse` (and the other track responses the server-rendered lists use) carries
  no track id, so `track_actions` cannot build a track URL and takes its disclosed search fallback.
  The id exists in the database; it is not in the response model the templates receive.
- **Why it matters.** The row's whole point is a second quarry: one action to our own context, one to
  Spotify. A search URL sends the owner to a results page they then have to pick from — the same
  number of taps the row was meant to save, for the most-used action on the page.
- **Fix.** Landed on roadmap **B-6**. `TopTrackResponse` now carries `spotify_id` and `spotify_uri`
  (both optional, defaulting to `None`), `get_top_tracks` selects `t.spotify_uri`, and the service
  turns that URI into a real id — a synthetic `local:`/UUID URI yields `None` instead of a deep link
  to a page that does not exist — so `track_actions` takes its existing deep-link branch with no
  template change, and the search fallback stays for rows that genuinely have no id. Verified on a
  real render (uvicorn on :8768, `/health` = `db_available: true`, 2026-09-27): `/insights` emits
  **15** action rows and **15 / 15** Spotify links are `https://open.spotify.com/track/<id>` — the
  first is `https://open.spotify.com/track/76Tbd4lLod84KshLnI2IkR` for *Amnesia* / Freddie Gibbs, and
  all fifteen ids were checked against the row's own `tracks.spotify_uri`; **0** are search URLs
  (`/explore?chart_type=bar` 20 / 20 and `/dashboard/top-tracks` 10 / 10 the same way). The evidence
  above is the pre-fix state. `tests/test_action_row.py` now pins both the rendered page's exact
  `href` and the fallback for a track with no real id.

### KI-028 · One browser test file was poisoning every test that ran after it
- **Evidence.** Measured 2026-09-27 on the committed tree. `tests/test_ui_routes.py` alone:
  **11 passed**. The same file after `tests/test_mobile_layout.py` in one pytest process:
  **11 failed, 26 passed**, with `RuntimeWarning: coroutine … was never awaited`. A whole-suite run
  with it included: **123 failed, 1728 passed**; with it excluded: **0 failed**. Its file was the
  only variable, and the failures were not in the file itself — they were in whatever ran next.
- **Cause.** `tests/test_mobile_layout.py` drove Playwright's **synchronous** API inside the plain
  pytest process. Playwright's sync API runs its own event loop machinery in the same process, so
  every later asyncio/anyio test — the whole `TestClient`-based route suite, the vibe/backfill
  suites — then fails with "another event loop is running" or a coroutine that is never awaited. It
  was worse than a failing test: it made a green gate impossible and made a *red* one meaningless,
  and it is why two gate runs earlier the same day disagreed about the same tree.
- **Fix.** Roadmap **B-5** owns it: the file now lives at `tests/e2e/test_mobile_layout.py`, because
  `tests/e2e/` is the one suite that is already invoked as its own process (that is why the campaign
  runs the gate with `--ignore=tests/e2e`). Verified after the move: the plain slice is clean
  (`tests/test_ui_routes.py tests/test_vibe_backfill.py tests/test_tab_nav.py
  tests/test_action_row.py` → 86 passed) and the file itself still passes where it belongs
  (`tests/e2e/test_mobile_layout.py` → 26 passed, starting its own server).
- **Rule for this repo.** A test that launches a browser belongs under `tests/e2e/` and must never
  share a pytest process with the plain suite. Any new browser check added under `tests/` will
  silently poison the gate, and the failure will appear in an unrelated file — so a "flake" that
  moves to whichever test runs next is this defect, not flakiness.

### KI-029 · The documented-count gate fails because the app is running, not because a document is stale

**Status: fixed 2026-09-27.** The gate now distinguishes four kinds of claim: counts that only
an import moves stay gated by **equality**; counters the running app increments are gated
**monotonically** (a document states them as of a date, so only a backwards move is a defect);
percentages get a half-point floor; and historical records (an export's row count, a past audit's
measurement) are **presence-checked** rather than compared to a counter they never described.
It caught a real defect on the way: the dataset end had advanced to 2026-09-27 while three
documents still said 2026-09-26. `tests/test_doc_freshness.py` → 131 passed.
- **Evidence.** `tests/test_doc_freshness.py` → **23 failed, 108 passed** on the committed tree on
  2026-09-27, in a fresh process, and all 23 are `test_the_count_agrees_with_the_database`. The same
  file passed (**131 passed**) a few minutes earlier the same session. Nothing in the documents
  changed in between; the database did: `conversation_memory` 19 → **26**, `semantic_vibe_vectors`
  408 → **416**, `learning_runs` 307 → **320**, `chat_messages` 146 → **200**. Those rows were
  written by the application itself — the learning scheduler and the vibe-vector job run in every
  local app this session started, including the ones the test agents started to check their pages.
- **Cause.** The gate compares a documented number with the live number for *equality*, with a
  tolerance that only exists for plays (one day of plays = 5). Counters the running app increments
  have no tolerance, so the test's verdict depends on whether the app happened to tick between two
  runs. It is not testing the document; it is testing whether the machine is idle.
- **Why it matters.** A gate that fails for activity trains everyone to ignore it, which is worse
  than not having it: the *real* stale-number findings it was built for (52 of them, worth having)
  arrive mixed with noise, and a genuine regression in a document would look identical.
- **Fix.** Roadmap **I-4** owns it, and it needs a rule per claim rather than one rule for all:
  - library and schema counts (`tracks`, `artists`, `albums`, `playlists`, `playlist_tracks`, plays
    with its play-day tolerance) stay gated by equality — they only move when data is imported, which
    is exactly the event a stale document should be caught on;
  - counters the app increments while running (`semantic_vibe_vectors`, `conversation_memory`,
    `learning_runs`, `chat_sessions`, `chat_messages`) become monotonic claims — the document states
    a value **as of a date**, and the gate asserts the live value is **not lower** than that, so a
    backfill moving it forward is not a failure but a roll-back of it is;
  - the vibe *percentage* must be computed against the same denominator the sentence uses.
  Related: **KI-023** (the same class of a gate that cannot fail for the drift it exists to catch).

### KI-030 · D-10's cover routes answer wrongly for a playlist that does not exist

**Status: open — low severity, recorded 2026-09-28.** Found by **GitLab Duo** reviewing
`c53eb81..ae1b503` (the D-10 change) and re-derived here against the code and the running app, not
taken on its word. All four are reachable **only by crafting a request**; the picker page itself
404s correctly for a missing playlist (`GET /playlist/987654/cover` → **404**, measured). They are
hardening, not breakage, and none of them blocks D-10's acceptance criteria.

1. **`reset_playlist_cover` ignores whether there was anything to delete.** `pages.py:1755` calls
   `playlist_covers.clear_cover` and discards its `bool`; `clear_cover` (`db/playlist_covers.py:365`)
   returns `False` for a playlist with no row. The route then unconditionally redirects
   `result=reset`, so a playlist that never existed is told its cover "is back to the generated one".
   *Measured here:* the live database has **no `covers` schema** (015 is deliberately unapplied), so
   the same crafted request actually answers `result=store-unavailable`; the wrong-answer path is
   real only where 015 has been applied. **Fix:** use `clear_cover`'s return value — `False` means
   there was nothing to reset, which is a different sentence from "reset done".
2. **`choose_album_cover` answers `not-candidate` for a playlist that does not exist.** `pages.py:1684`
   goes through `is_candidate`, which queries `playlist_tracks` joined to `albums`; no rows match a
   missing playlist, so it returns `False` and the user is told *"That album is not in this
   playlist"*. **Measured:** `POST /playlist/987654/cover/album` → `303` →
   `/playlist/987654/cover?result=not-candidate`. The same shape applies to
   `upload_playlist_cover` (`pages.py:1715`), where the FK violation surfaces as
   `store-unavailable` — *"the database refused the change"* — rather than a 404. **Fix:** resolve
   the playlist's existence once, before the candidate/store logic, and 404 there.
3. **`_cover_picker_state` reads the stored choice twice on the error path** (`pages.py:1513–1525`).
   `_cover_choice_or_none` swallows exceptions and returns `None`, so the code asks the store again to
   tell "no row" from "could not look". The logic is **correct** — after `_discard_failed_read`'s
   rollback the error reproduces and `cover_unavailable` is set — but it depends on the error being
   reproducible. A transient failure that clears on the retry leaves `choice=None` and
   `cover_unavailable=False`, which renders as *"no choice has been stored"* when a choice may exist.
   Recorded as fragility, **not** a defect: Duo itself did not claim it was reachable.
4. **The check constraint is looser than its own comment.** The `album` branch of
   `ck_playlist_covers_source_shape` (`migrations/015_playlist_covers.sql:43–55`, mirrored by
   `COVER_SOURCE_SHAPE` in `db/models/__init__.py`) constrains `album_id`, `image_data` and
   `image_mime` but says nothing about **`image_bytes`**, so a row with `source='album'` and a
   non-null `image_bytes` passes. `_store` always passes `None` there, so the application cannot
   reach it — but the constraint does not enforce the invariant it documents. The ORM model and the
   migration agree, so this is a shared gap, not drift. **Fix:** add `AND image_bytes IS NULL` to the
   album branch — safe only while 015 is still unapplied, since an applied migration's file is
   immutable by the ledger's own rule.

Owner: nobody yet. It is not in any roadmap item's acceptance criteria, so it should be attached to
the next item that touches the cover routes rather than given a wave of its own.

---

## N/A — checked, not defects (do not re-report)

| Checked | Result |
|---|---|
| `GET /blend` → 404 | My own invented URL. The nav's "Blend" entry points at `/compatibility`, which returns 200. |
| 429s during the audit | Correct limiter behaviour against a deliberate 49-request burst (see KI-008 for the *real* limiter bugs). |
| TLS `no alternative certificate subject name` | Wrong hostname form: the canonical URL is `*.a.run.app` (`status.url`), not `*.run.app`. |
| `GET /callback`, `/api/spotify/callback` → 422 | Correct: `code`/`state` are required. Public by design. |
| `GET /api/insights/vibe-search` → 422 | Correct: `q` is required. |
| All 13 pages load with no failed subresource and no console error | Verified in Chromium (see `docs/PROGRESS.md`). |
| Postgres: 25 tables, 69 indexes, 4 matviews populated, extensions `plpgsql`+`vector`, 310 MB | Healthy. |
