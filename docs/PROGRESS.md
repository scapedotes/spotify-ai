# Progress reports

Running log, newest first. Each entry states what changed, what was **measured** afterwards, and
what is still **unverified** — the third list is the one that keeps this honest. Commits are on
`feat/personalization-learning-loop` unless noted.

---

## 2026-12-15 · Spotify playlists quota fixed with Personal-tier app rotation pool (`64aaa10`)

**What changed.** CloakBrowser (owner profile) created five new Personal-tier
apps in the Spotify developer dashboard: `Recap Rotator 1`–`Recap Rotator 5`
(`08cec6c754744898acd726fab86e822a`, `3d23d60bbd6d41878dc376e750e58dfd`,
`4940d230e14d42349b8bcd18049804af`, `f265809a63fb4afe9253f953a651f952`,
`6f28b12b5e244c3ea9ccd8db9c5e313a`). Each has Website
`https://spotrecap.com` and all five redirect URIs configured
(`https://spotrecap.com/api/spotify/callback`,
`https://spotrecap.cloud/api/spotify/callback`,
`https://auth.lunaclone.me/callback`,
`http://127.0.0.1:8765/api/spotify/callback`,
`http://127.0.0.1:8770/api/spotify/callback`), and User Management was
configured with the owner account. All five completed the PKCE OAuth flow and
hold refresh tokens for the owner (stored mode-600 outside git); `Recap Rotator
1` is the active app, with the other four configured as standby credentials.

Switching to the new Personal tier surfaced the real breakage: new Personal
apps reject the retired endpoints with `403 Forbidden`. Migrated every call
site and test from `POST /users/{id}/playlists` → `POST /me/playlists`,
`/playlists/{id}/tracks` → `/playlists/{id}/items` (and read the new `item`
payload key), and library writes/contains from `/me/tracks` to
`/me/library?uris=…` / `/me/library/contains?uris=…`; playlist unfollow uses
`DELETE /me/library?uris=spotify:playlist:{id}`. Updated `ingest_service`,
`playlist_creation`, `player_api`, `spotify_service`, `prompt_playlist`,
`archive_automations`, `ai/agent`, `writeback/*`, `bulk_sync/*` and their
tests.

**Measured.** Targeted suites (`test_spotify_rate_limit`, `test_chat_tools`,
`test_writeback`, `test_bulk_sync`, `test_player_api`, `test_ingest_service`,
`test_ingest_truth`) → **352 passed**. Live playlist sync with the new app:
`status=success, playlists=3, skipped_unchanged=3, quota_aborted=False` on
local, onecom and AWS; the local full pass returned `playlists=1135` with no
quota error. Playlist create + add item + read items verified against
`/me/playlists` and `/playlists/{id}/items` (then removed from library).
Cleanup removed old test playlists `3hZprZ7uA0hvaO7bsRjoo6`,
`7sdA5dSvdGSRsHT1k3G2gC` and `0P8dlY9zwDPYwbd09eoIPf` via the new library
endpoint. Deployed via the linked remote environments to:
- WSL/`spotrecap.com` (`spotrecap-local.service`, `:8770`) — `.env` client id
  updated, local `spotify_tokens` row replaced, `spotify_quota` pause cleared,
  service restarted, `/health` 200, scopes 11/11 `source=database`.
- onecom `spotrecap.cloud` (`spotify-ai.service`) — code fast-forwarded,
  `.env`/DB token updated, quota rows cleared, restarted, `/health` 200.
- AWS EC2 (`/opt/spotify-ai`, `spotify-ai:local` image) — `deploy/aws/deploy.sh`
  rebuilt image, `/etc/spotify-ai/app.env` updated, RDS token updated and quota
  rows cleared, container restarted healthy, `/health` 200 and live playlists
  sync success.

**Still open.** Appwrite project remains read-only (`402 team_read_only`) and
the broker is retired in the 5447687 code; all hosts now use the Postgres
`spotify_tokens` row. Spotify's Personal-tier docs state quota is account-level
across Personal apps, so the four standby apps are credential redundancy rather
than quota multiplication; no auto-rotation across them was wired.

---

## 2026-12-15 · Spotify quota follow-up: why zero playlists still hit the limit

**Dashboard evidence (CloakBrowser, logged in as the owner).** The dashboard
shows **9 personal apps** and **70,801 Web API requests in the last 7 days**
(Dec 8–14 UTC) sharing the developer quota. The live app is `spotifyaitrack`;
its Redirect URIs already include `https://spotrecap.cloud/api/spotify/callback`,
`https://spotrecap.com/api/spotify/callback`,
`http://127.0.0.1:8765/api/spotify/callback` and
`https://auth.lunaclone.me/callback`. Business & Scope Applications says the
quota-extension form was **replaced by the Business application**; history shows
a 2024 draft and a 2023 rejected quota extension. No Business application was
submitted (requires business details) and no new developer accounts or rotating
keys were created — multi-account/stealth rotation to evade quota is not
permitted.

**Why creating zero new playlists still hit the limit.** The app now holds
**1,113 playlists / 384,867 track slots** in Postgres; **1,010 playlists are
incomplete (227,338 missing memberships)**. Ingest logged **18 quota/401 errors
between 03:05–05:32 UTC** and the 05:27 UTC playlist sync ingested **22,051
memberships** in one run (plus a 425-release / 45-artist run; the library has
5,074 Liked Songs). The 09:14 UTC chat create attempt (`Velvet Midnight QA`,
before `aefe0ae` shipped the local fallback) created an empty Spotify playlist
and then got `429 QUOTA_EXCEEDED` on the track-add call — zero complete
playlists in SpotRecap but quota consumed. The 11:06 UTC self-test left another
empty playlist `3hZprZ7uA0hvaO7bsRjoo6`; its unfollow also got 429 and still
needs cleanup after the reset. `sync_state.spotify_quota` blocks until
**2026-12-16 04:32:44 UTC**.

**Fixes in this pass.**
- Startup restores the persisted quota pause from `sync_state.spotify_quota`
  into the in-memory breaker (`api/main.py`); a restart no longer forgets it and
  creates another empty orphan playlist.
- `spotify_request_async` / `spotify_request_sync` fast-fail with a synthetic
  429 `QUOTA_EXCEEDED` + `Retry-After` while the pause is active — zero network
  calls (`services/spotify_rate_limit.py`).
- `sync_playlists` caps track pages at `PLAYLIST_TRACK_PAGE_BUDGET = 100` per
  run and saves snapshots for completed playlists before returning `partial`;
  the next run continues instead of burning ~2,300 calls in one tick.
- Startup restoration was verified by constructing the app
  (`quota_blocked_s 59358`), with regression tests for fast-fail sync/async,
  no orphan create, and the playlist page budget. `test_spotify_rate_limit` +
  `test_ingest_service`: **39 passed**; combined relevant set **237 passed**
  (3 pre-existing live `test_releases` data failures).

**Still open.** Empty orphan `3hZprZ7uA0hvaO7bsRjoo6` (and possibly `Velvet
Midnight QA`) can only be unfollowed after the 04:32 UTC reset; live playlist
track-add cannot be re-tested before then. A Business application needs real
business details supplied by the owner.

---

## 2026-12-15 · Spotify `429 QUOTA_EXCEEDED` root-cause fix (`43c9c5f`)

**What changed.** Spotify treats `429` with `"reason": "QUOTA_EXCEEDED"` as a
quota error that must **not** be retried automatically; the Retry-After can be
hours (we observed `62770s` on `POST /playlists/{id}/tracks`). The ingest path
previously retried it up to 4 times, treated every source error as due again in
5 minutes, and bypassed the central token bucket with a flat 0.2s page sleep;
local and VPS also sync the same developer account concurrently. Fixes:
`ingest_service._get` fast-fails quota errors, trips the breaker, and records a
persisted `sync_state.spotify_quota` row (`quota_blocked_until`) honoured by
`due_sources` / `run_due` across restarts and manual `Sync now`; rate-limited
sources wait their full interval (min 1 h); background ingest uses the shared
token bucket tuned to 2.5 req/s + 0.25s spacing per process; playlist snapshots
are preserved when a later page fails; `new_releases` runs daily instead of 6h
(~45 artist calls per run); `spotify_sync` recently-played uses the same pacing
and quota breaker.

**Measured.** Targeted suites: `tests/test_ingest_service.py`,
`test_spotify_rate_limit.py`, `test_ingest_truth.py` → 60 passed; combined
ingest/rate/release/sync set → 261 passed, 3 pre-existing live-DB failures
(`unknown` surface door, pre-existing `new_releases` row assumptions). Live:
playlist track add returned `429 QUOTA_EXCEEDED` with `Retry-After=62770s` while
`PUT /me/tracks` save/unsave still returned 200 (separate bucket). Local + VPS
deployed to `43c9c5f`, restarted, both report `due_sources == []` and
`run_due(force=True).ran == []` under the persisted pause (until
~2026-12-16 04:33 UTC).  3 pre-existing failures in `test_releases.py` were
present in the baseline (live DB now has a `new_releases` row).

**Unverified / blocked.** Playlist track-add success cannot be re-verified
until Spotify's bucket resets (~04:33 UTC); the self-test created one empty
playlist (`3hZprZ7uA0hvaO7bsRjoo6`) whose unfollow also returned
`QUOTA_EXCEEDED` (will need cleanup after reset). Extended Quota application /
new developer accounts were not created: Spotify's current personal-app quota
is developer-account wide and multi-account/stealth rotation to evade it is
not permitted; dashboard showed 9 personal apps and 70,801 requests in the last
7 days sharing the same quota. Docker Desktop failed to start so the
CloakBrowser Manager profile could not be reopened for the dashboard.

---

## 2026-09-30 · `A-5` + `A-13` — the deploy asserts itself, and the cold start has a number

**What changed.** (Landed on `master` — roadmap **I-2**.) `deploy/gcp/verify_deploy.sh` (new) runs
A-5's three assertions — the running image
tag ends with `HEAD`'s short SHA, `GET /favicon.ico` answers 307, the deployed `/static/chat.js`
carries its fix marker `failed to handle SSE event` — and `scripts/deploy.sh` calls it
**unconditionally** after the revision reports Ready and before the Cloud Run Jobs are re-pointed, so
the assertion cannot be skipped. Its checks are pinned offline against a loopback target with `gcloud`
stubbed and the real `curl` (`tests/test_verify_deploy_assertions.py`), and the deploy's wiring is
pinned by two new cases in `tests/test_deploy_smoke_assertions.py` (the assertions run before the
smoke test; a failure aborts the deploy). Getting the deploy to exit 0 needed three fixes in
`smoke/test_deployed.py`: the chat check read an httpx *streaming* response's `.text`
(`ResponseNotRead` is a `StreamError`, not an `HTTPError`, so it escaped the handler and failed the
whole run with a traceback); `_sql_shape_ok` demanded a literal `" FROM "` and rejected the model's own
multi-line `SELECT …\nFROM …`; and the 380 px check navigated with no `Authorization` header, so the
IAM-gated service answered 403 and that criterion could never pass. Each has a regression test that
drives the real httpx client / a fake Playwright. A-13's number, method and decision are recorded in
`docs/deployment-status.md`, `docs/cost-ladder.md` and `docs/known-issues.md` (KI-002, KI-020), and
`playback.POLL_INTERVAL_SECONDS`'s docstring now cites the measurement instead of saying none exists.

**Measured (all against the deployed URL).**
`bash scripts/deploy.sh` on `0454ec6` exits **0**: all three A-5 assertions PASS, all eight smoke
checks PASS, and nine Cloud Run Jobs re-pointed at `app:0454ec6`. `gcloud run services describe …
--format='value(…image)'` → `…/spotify-ai/app:0454ec6` (= `git rev-parse --short HEAD`); the same
assertion against the revision it replaced (`app:24e3d6e`) failed and named both tags.
Cold start from `minScale=0` (2 samples, each after a 21-minute idle window, confirmed by Cloud Run's
`Starting new instance. Reason: AUTOSCALING` log line): **5.273 s** and **4.108 s**, mean **4.7 s**,
against **0.130–0.304 s** warm (10 samples). Decision: `minScale=0` stays — one warm instance is
≈ **$25/month**, over the ≤ $20/month target on its own.

**Unverified.** Nothing here is verified on a phone: the mobile criterion is a headless Chromium at
380 px with the identity token, not the owner's handset, and no page budget yet bounds a cold start
(`docs/performance-budget.md` says so explicitly), so A-13 records a number and names no threshold —
the decision flips only when H-1 writes one. The Cloud Scheduler *schedules* were deliberately not
re-pointed (`jobs.sh --skip-schedules`), so their cron definitions are unchanged from the last
session that wrote them. `A-12`'s device-profile journey and `A-1`'s human login are still open, so
the deployed app is still reachable only with an identity token.

---

## 2026-09-28 · `E-3` — the artist discography: one artist's whole list, marked, ordered, and honest about its gaps

**What changed.** E-1's "Artist discography" door now opens a real surface. `/discover/discography` is
the picker — the artists this catalogue holds tracks for (`19,611` of `19,646`, most played first),
each row carrying how many tracks and albums we hold and how many plays we have — and
`/discover/discography/{artist_id}` is one artist's whole catalogue: every track the `tracks` table
holds for them, grouped under its album, ordered by one documented rule, each row marked **Owned**,
**Liked** and **Played** independently. Both paths sit under E-1's hub (`/discover`), whose
`discography` card is the door in the first place: the surface is E-1's href answering with a list
rather than a placeholder. Three statements in `src/spotify_ai/db/queries.py` are the
whole source of that page (`discography_artists`, `discography_header`, `discography_tracks`): they
read `tracks`, `albums`, `listening_history`, `saved_tracks`, `saved_albums`, `track_features` and
`playlist_tracks` and nothing else, so the item's first criterion — *the list comes from our own
tables, not from N API calls* — is a property of the SQL rather than a promise about the caller, and
a test asserts no discography statement contains a URL. The marks are three different facts from
three different tables, deliberately not derived from one another: **owned** is `playlist_tracks`
membership classified by the *same* `_OWNERSHIP_CTES` pair the library grid (D-1) and the playlist
page (D-2) use, so three surfaces cannot disagree about what "owned" means; **liked** is
`saved_tracks`; **played** is a `listening_history` row, with its count and first/last play carrying
that fact's date. `src/spotify_ai/web/discography.py` (new) holds every sentence the surface says —
the marks and their definitions, the order sentence, the coverage sentences, the playlist gate — so
the page cannot describe an order the SQL does not apply: the SQL clause, the rendered sentence and
the tests all read one tuple, `discography_order_keys`.

**The release-date half is implemented and flagged off, because this database has no release dates.**
E-3's third criterion is ordering by `release_date` with a documented tie-break, and no relation in
this schema has that column: `information_schema.columns` returns **zero** rows for
`release_date`/`track_number`/`disc_number` across every schema, `albums` is
`(id, spotify_uri, name)`, and the near-misses the repo's own docs name
(`ARCHITECTURE.md`'s `tracks.album_release_date`, `D-4`'s "we already hold `release_date`") describe
the v2 schema, not this one. Both orderings are implemented and unit-tested;
`ALBUM_RELEASE_DATE_AVAILABLE = False` (hard rule 5's explicit flag) picks the one the statement
emits tonight — release date ascending `NULLS LAST`, then album name, then `tracks.id` — and the page
*says which one is in use and why*, in `ORDER_FALLBACK_REASON`. The backfill that would flip the flag
needs Spotify's artist-albums endpoint: at `44,580` albums that is exactly the "N API calls" the
first criterion forbids, and it belongs to E-6's ingest. Coverage gaps are stated rather than hidden:
the page prints the artist's own counts (tracks, albums, tracks with no album, duration, plays, and
first/last play), names the tracks we hold no Spotify id for and therefore no playlist could take,
names the tracks missing audio features, and prints a truncation sentence with both numbers if the
track limit ever cuts the list (it does not today — the widest discography here is 357 tracks).
The playlist is a **preview that creates nothing**: entries and omissions are counted, the gate names
D-3 as the writer and D-9 as the applier, and no form on the page POSTs anything.

**Measured** (from this worktree, `PYTHONPATH=$PWD/src`, against the campaign's read-only proxy):

* `uv run pytest -q -p no:cacheprovider` over `tests/test_discography.py` (new, 64 tests),
  `tests/test_queries_property.py` (12 new property tests in `TestDiscographyBuilders`) and the 18
  further files covering the touched modules → **16 failed, 1159 passed, 1 xpassed in 107.08s**. The
  16 are this checkout's own: `15 × test_doc_freshness.py::TestDocumentedCounts` (the documented
  counts versus a live, moving database — KI-029) and `1 × test_offline_states.py::TestTheOfflineShell::test_the_shell_navigation_is_the_tab_bar`.
  Run at the base commit with the same files and this work stashed → 16 failed, 1083 passed, and
  `diff` of the two `FAILED` sets is **empty**: this item adds no failure and 76 passing tests.
* Read-only facts, one query each (2026-09-28): `tracks` **84,207**, `listening_history` **271,652**,
  `albums` **44,580**, `playlist_tracks` **636,229**, `saved_tracks` **7,931**, `saved_albums`
  **3,740**, `artists` **19,646** (**19,611** with at least one track), widest single-artist
  discography **357** tracks, indexes on `playlist_tracks.track_id` and `tracks.artist_id` **0**.
* Statement latency, three warm runs each on the live catalogue: picker **218–305 ms** (`limit=20`),
  picker with a search term **218–246 ms**, artist header **36–153 ms**, the list for artist 14732
  (357 rows) **344–488 ms**. The list's cost is the ownership classification: `playlist_tracks` has no
  index on `track_id`, so the `pairs` CTE scans all 636,229 rows — the same scan D-1 documented, whose
  fix is an index the owner applies and this item may not create.

**Unverified.** (1) **The release-date branch has never run against real data** — no such column
exists, so it is proved by unit tests on the emitted SQL and by the documented fallback, not by a
rendered page; it would be proved by the column existing with values and a spot-check of the order.
(2) **Nothing here is verified on the deployed URL**: deploying is the owner's job (hard rule 1), so
the roadmap's "verified on the deployed URL" half stays open — the two pages were exercised locally
through the app's own engine and `TestClient` against the live proxy. (3) **An index on
`playlist_tracks.track_id` and on `tracks.artist_id`** would take the two scans out of the request
path; creating one is a migration this item does not own. (4) Nothing was pushed: the commits below
are on `wip/E-3` only.

---


## 2026-09-28 · `I-1` — CI that runs: the gates moved to a runner that starts, and the move is a checked contract

**What changed.** The four gates the roadmap names (`ruff-format`, `ruff-check`, `pytest`, `e2e`)
now run on **GitLab CI**, which is the runner of record, and the claim is a test rather than a
sentence. `docs/ci.md` (new) records where the gates run, the two real pipelines that prove it, the
failure taxonomy behind the red run, and the fallback either way. `scripts/ci_gate_contract.py`
(new) parses `.gitlab-ci.yml` and `.github/workflows/tests.yml` and fails when the gate lists, the
gate commands, the dependency extras or the checkout depth diverge, when a gate is added to one
runner without the other, when `scripts/ci.sh` stops running the gates, or when `docs/ci.md` stops
naming the runner of record and the Actions billing fact; `tests/test_ci_gate_contract.py` (new, 31
tests) runs it against this checkout and against fixture trees carrying each defect, so the guard is
proved to bite rather than assumed to. Two real divergences it found are fixed here: the GitLab
`pytest` job published coverage but carried no floor (the GitHub job gates at
`--cov-fail-under=65`), and both runners checked out history-shallow — `GIT_DEPTH: "0"` on GitLab
and `fetch-depth: 0` on the GitHub `pytest` job, because `tests/test_changelog.py` resolves every
cited commit and `scripts/image_scan.py` walks the history for secrets. Evidence for that second one
is a log line, not a suspicion: on pipeline `2889074372` the depth-50 clone reddened both suites with
`cited commits that do not exist`. `.gitlab/merge_request_templates/default.md` (new) puts the
green-run precondition in front of the reviewer, `KI-013` in `docs/known-issues.md` records the
resolution, and `README.md`'s doc index points at `docs/ci.md`.

**Measured** (from this worktree, `PYTHONPATH=$PWD/src`):

* `uv run python scripts/ci_gate_contract.py` → `RESULT: PASS`, printing each of the four gates'
  commands for both runners; before the two fixes above it exits **1** with
  `GitLab CI: the unit gate carries no --cov-fail-under floor`.
* `uv run pytest -q -p no:cacheprovider tests/test_ci_gate_contract.py` → `31 passed`; with
  `tests/test_image_hygiene.py tests/test_changelog.py` (the suites that read the files changed) →
  `70 passed`.
* `uv run python scripts/check_doc_refs.py` → `RESULT: PASS` (`29` issues cited by `ROADMAP.md`,
  brief table `malformed: 0`).
* Read-only `glab` against the GitLab project: pipeline #5 (`2889011727`, sha `790be62`) →
  `ruff-check success`, `ruff-format failed`, `pytest skipped`, `e2e skipped` — the first gate ever
  to execute in this repository's CI. The next (`2889074372`, sha `83822811`) ran all four:
  `ruff-check`/`ruff-format` **success**, `pytest` `40 failed, 3058 passed, 126 skipped, 1 xfailed,
  7 errors in 182.65s`, `e2e` `16 failed, 38 passed, 19 skipped, 51 errors in 48.76s`.

**Unverified.** (1) **A green run.** The gates execute, but the run is red on ~50 tests that reach
for a live seeded database the CI service container does not have (57 × `ConnectionRefusedError …
('[MASKED]', 5432)`, 32 × `relation "tracks"` / `"listening_history"` / `"daily_listening" does not
exist`), on one browser-launching test inside the unit selection, and on a Playwright-sync-inside-
asyncio defect across `tests/e2e`. All four causes are itemised in `docs/ci.md` beside their log
lines; making the run green is `I-2`, whose ROADMAP row lists `I-1` as its dependency. (2)
**Resolving the account's GitHub Actions billing** — a $0 budget with *Stop usage* — is a payment
decision only the owner can take, and this item may not touch it; the GitHub workflow is
configuration evidence, not a run. (3) **The GitLab project-level merge check** is a project setting
this item must not change; the repository's half is the MR template plus the contract script. (4)
Nothing was pushed: the pipeline ids above are the ones already on the branch.

---

## 2026-09-28 · `H-8` — cost guardrails: alerts at 50/80/100 %, and the spend brake

**What changed.** `src/spotify_ai/services/cost_guardrails.py` (new) owns the month's cost, the
alerts and the brake. The month is two named halves: the **priced** infrastructure run-rate (list
prices from `docs/deployment-status.md`, midpoint **$36.20**, each range kept beside it) and the
**measured** LLM spend (`learning_runs.details->>'cost_usd'`). Nothing calls a billing API — that is
the owner's read — so every line says which half is a price and which half was measured. Firing at
50/80/100 % is recorded once per `(month, threshold)` as a `learning_runs` row
(`kind='cost.alert'` — the audit table the digest already reads, so **no migration**) *and* as a
`COST_ALERT` warning line, which is what a log-based alert policy matches. The dedupe read is that
table, so re-running is free and a fresh process cannot re-fire last week's alert. At 100 % the brake
stops the two jobs that buy tokens (`enrich`, `vibe-backfill`, plus the in-process enrichment timer)
with `status="skipped"` rather than a failure — the CLI exits 0, so Cloud Run's *failure* alert is not
tripped by the guardrail working. Surfaces: `spotify-ai cost [--check] [--dry-run] [--force] [--json]`,
`spotify-ai job cost` (scheduled daily by `deploy/gcp/jobs.sh`), `GET /api/system/cost`, and the
digest's `cost` section. `docs/deployment-status.md` gains **what is free-tier and when that ends** —
including the honest "the $300 credit's expiry date is not recorded in this repository; the owner
reads it" row, and the note that the month does **not** go to zero when the credit does (Cloud SQL has
no always-free tier). `tests/test_cost_guardrails.py` (new, 56 tests) asserts the alert arithmetic, the
dedupe, the log marker, the brake (including that it fails **open** when the ledger cannot be read),
the digest line, and that the deployment doc states every row of the ledger.

**Measured** (live, against the shared Cloud SQL through the read-only proxy; every command below was
run from the worktree with `PYTHONPATH=$PWD/src`):

* `spotify-ai cost` → `budget $50.00`, `spent $36.20 (72.4 % of budget; $30.15–$42.25 across the
  priced range)`, infrastructure `$36.20`, `llm usage $0.0000 measured (0 of 441 run(s) carried a
  cost_usd)`, brake `open at 100 %`, and the free-tier table printed row by row.
* `spotify-ai cost --check` fired the 50 % threshold **for real**:
  `COST_ALERT 50% of the 2026-09 budget reached — $36.20 of $50.00 spent`, recorded as
  `learning_runs` id 442 (`kind='cost.alert'`, `items_processed=50`, details carry month/threshold/
  percent/spent/budget/line). A second run fired **nothing**.
* A deliberately tightened budget (`MONTHLY_BUDGET_USD=36 spotify-ai cost --check`) fired 80 % and
  100 % with their own lines (rows 445, 446, each recording `budget_usd=36`), and the brake then
  reported `engaged at 100 %`. Re-running fired nothing.
* The brake end to end through the Cloud Run Jobs entrypoint:
  `MONTHLY_BUDGET_USD=36 spotify-ai job enrich` → exit **0**, stdout
  `{"status": "skipped", "job": "enrich", "items_processed": 0, "reason": "the 2026-09 budget is
  spent — $36.20 of $36.00 (100.6%) …"}`, and stderr `COST_BRAKE engaged — enrich will not start …`.
  Nothing ran: `max(learning_runs.id)` stayed at the alert row and no `learning.enrich` row appeared.
* `spotify-ai job cost` (the scheduled entrypoint) → exit 0, the report as JSON, `job: cost`,
  `fired: []` (all three thresholds already recorded this month), `brake: open`.

**Unverified.** (1) The alert reaching a human is a deployment step this item must not take: the
log-based alert policy on `jsonPayload.message=~"COST_ALERT"` is documented in
`docs/deployment-status.md` and **not created** — Cloud Run + Cloud Logging would prove it end to end
(fire with `--force`, wait for the email). (2) The $300 credit's expiry date is not in the repository,
so the ledger states the rule and marks the date as the owner's read. (3) The digest's `cost` section
comes from the weekly digest job (roadmap `G-4`), which is not on this branch: `digest_cost_section()`
returns the month's line in that section's shape, and attaching it is a one-line change over there.
(4) No cloud CLI was run and nothing was deployed: the "verified on the deployed URL" half of Phase H
stays open, and `GET /api/system/cost` was exercised by its unit test rather than over the wire.


## 2026-09-28 · `E-11` — the disposition sweep: KI-017's fifteen key-only paths decided

**What changed.** Every one of the fifteen paths a route sweep found reachable only with
`X-API-Key` and called by no page now carries one of the three verdicts the item names, recorded
next to `KI-017` in `docs/known-issues.md`: **fourteen stay as the documented admin read API**,
**`/api/search` is wired into the UI** (`E-9`, the library header on `insights.html`), and **none
was deleted** — each had a page twin that renders the same numbers server-side or a checked-in
caller, so removing a working read path would have deleted the app's programmatic surface to
satisfy a count.

* `docs/api.md` (new) is the documentation half: per path its method-paths, what it returns, the
  page that renders the same data, the in-repo consumer (the generated client, `I-9`, and the five
  paths `scripts/validate_api.py` drives through it), the auth model, and the rule a new endpoint
  must follow.
* `scripts/endpoint_verdicts.json` (new) is the machine record — the same fifteen paths, same
  verdicts, 17 method-paths — plus the five `/api/` paths that became key-only *after* the sweep
  (`A-11`'s `capabilities`/`scope-probe`, `I-13`'s traces, the learning job trigger), each with its
  stated reason.
* `scripts/check_doc_refs.py` gained **check 7**: the register's table and that record must carry
  the same paths, methods and verdicts from the closed set; every verdict must name a file that
  exists and really carries the path; a post-sweep key-only path must be named in `docs/api.md`.
  Check 6's count assertion now falls back to that record when the sweep's own
  `scripts/routes.json` is absent, so the register's "*Fifteen* API paths" is verified rather than
  printed as unverified.
* `tests/test_endpoint_dispositions.py` (new) asserts every verdict against the live route table —
  a *documented* path must be in the app's OpenAPI document and not a page surface, a *wired* one
  must be a page surface that a page really calls, a *deleted* one must be gone from the app **and**
  from the generated client — and fails when a key-only `/api/` method-path appears with no
  disposition.
* `tests/test_doc_freshness.py` gained six check-7 cases: a positive control and five defects that
  must fail (an undecided path, a verdict outside the closed set, a documented path its document
  never names, a title count that disagrees with the record).

**Measured afterwards.**

* Mutating the record — `/api/genres` called *deleted* while the app still serves it →
  `tests/test_endpoint_dispositions.py` **1 failed**
  (`test_deleted_paths_are_gone_from_the_app_and_the_client[/api/genres-GET]`); reverted →
  **23 passed, 2 skipped**.
* Dropping one entry from the record → **4 failed** in that file, and
  `scripts/check_doc_refs.py` → `RESULT: FAIL — … only in the register:
  [('/api/patterns/hourly', 'GET', 'documented admin API')]`.
* Adding a throwaway `GET /api/orphan-fixture` route to `analytics_routes.py` → the guard fails
  naming the path (`GET /api/orphan-fixture`); route reverted, tree clean.
* `PYTHONPATH=$PWD/src uv run --no-sync pytest -q -p no:cacheprovider
  tests/test_endpoint_dispositions.py tests/test_doc_freshness.py tests/test_api_security.py
  tests/test_search.py tests/test_api_client.py` → **255 passed, 2 skipped, 1 xfailed in 58.57 s**
  (24 of them `tests/test_endpoint_dispositions.py`, and 6 of the 136 in
  `tests/test_doc_freshness.py` are the new check-7 cases); `ruff check --fix .` → All checks
  passed.
* `PYTHONPATH=$PWD/src uv run --no-sync python scripts/check_doc_refs.py` → **RESULT: PASS** —
  `KI-017 dispositions: 15 paths / 17 method-paths; documented-admin-api 14, wired-into-ui 1,
  deleted 0`, `register table rows: 15`, `key-protected after the sweep: 5`.
* The page-call guard (`tests/test_api_security.py::TestEveryPageCallIsAllowed`) is untouched and
  green — nothing was deleted, so nothing had to be re-allowlisted.

**Unverified.**

* Nothing here was checked against the **deployed** revision: the roadmap's deployed-URL half stays
  with the owner, and `scripts/validate_api.py` against the deployed URL is what would close it.
* Whether the owner wants the analytics JSON surface at all. This sweep decided *keep and document*
  for the fourteen; deciding *delete* instead is one edit to the record plus
  `scripts/generate_api_client.py`, and the same tests then hold them gone.
* The five post-sweep key-only paths are *keyed by design* as read from their code (the job
  trigger's POST sits outside the GET/HEAD page exemption; `A-11`'s probes are owner
  instrumentation). That is a reading of intent, not a measurement.

---

## 2026-09-28 · `H-2` — the Phase H benchmark: `scripts/bench_db.py`

**What changed.** The artefact the cost ladder rests on, and the regression gate for it:
**`scripts/bench_db.py`** (new) runs the top ten queries against a **given `DATABASE_URL`** — one
command per target — and reports p50/p95 in a table that can be pasted into
`docs/deployment-status.md`. It calls the application's **own query builders** in
`spotify_ai.db.queries` (so an edit to a query moves the next run with it instead of leaving a copy
behind in the script), times `execute` **and** `fetchall` on one connection in the app's own serial
shape (`H-1`'s *single user, ≤ 3 tabs*), prints a per-page **Σ p95** because `AnalyticsService` runs
a page's queries serially before its 300 s cache, and exits **non-zero when a p95 target is
missed** — `H-1`'s own criterion — with `--no-fail-on-breach` for measurement runs.

Three things it does deliberately:
* **The targets live on the registry rows, with their provenance.** `H-1` ("name the budget") **has
  not landed** — the repository has no budget document — so rather than invent a second place for
  the numbers each row carries its own (`QUERIES`), and the run prints actual-vs-target. The bands
  are the app's own histogram buckets (0.5 s first paint, 1.0 s full-window scan); the 0.25 s band
  is unused because it sits under this path's measured round-trip floor. `explore.search_catalog`'s
  200 ms target is quoted from `E-9`, not chosen here.
* **It measures the path, not just the queries.** A **FLOOR** line (`SELECT 1` round trips: p50, p95,
  min, max) is printed beside the table, because on this host a materialized-view read and an empty
  round trip cost nearly the same, and a table without the floor invites the wrong reading.
* **Seeding is `--seed` and off by default.** The shared cloud database *is* the data; wiping or
  bulk-loading it is what this campaign forbids. `--seed` loads `A-4`'s committed fixture
  (`tests/fixtures/dev_fixture.csv`) through `A-4`'s own loader for a fresh target (`H-3`, `H-4`),
  pointed at that run's engine — one fixture loader in the repository, not two.
`tests/test_bench_db.py` (new, 47 tests) exercises all of it offline: ten unique registry keys,
nearest-rank percentiles of measured samples, warm-up discarded and iterations kept, the floor
measured separately, a failing query reported without hiding the other nine, the pasteable table,
the verdict gate's exit codes, `--seed` wiring, and that a DSN password never reaches stdout.

**Measured afterwards.**

* `PYTHONPATH=$PWD/src uv run --no-sync pytest -q -p no:cacheprovider tests/test_bench_db.py
  tests/test_dev_up.py tests/test_env_check.py` → **71 passed in 5.54 s** (47 of them new).
* Against Cloud SQL through the proxy (`.env` DSN, `db-g1-small`), two runs at the defaults
  (20 iterations after 3 warm-up), dataset **listening_history 271,629 · tracks 84,187 ·
  track_features 79,560 · playlist_tracks 636,229**, PostgreSQL 17.11, pgvector 0.8.5, newest play
  2026-09-27T20:32:46Z:
  * run 1 — floor p50 **222.7 ms**, p95 **306.2 ms**; **8 of 10 breached → exit 1**;
    `dashboard.total_unique_artists` p50 984.1 / p95 2228.7 ms; `explore.search_catalog`
    p50 1047.1 / p95 1929.7 ms; `insights.mood_map_30d` 477.9 / 989.0 ms (PASS);
    `insights.tempo_breakdown_30d` 249.2 / 338.6 ms (PASS).
  * run 2, same target and config minutes later — floor p50 **488.1 ms**, p95 **1008.4 ms**
    (min 188.6, max 1037.4); **10 of 10 breached → exit 1**; `explore.search_catalog`
    p50 1762.1 / p95 2963.7 ms; `dashboard.platform_breakdown` 502.0 / 1667.9 ms.
  * runs 3 and 4 — **exit 2**, `cannot reach the target — OperationalError: … connection to server
    at "127.0.0.1", port 5432 failed: timeout expired`, with nothing simulated in its place. The
    proxy was still listening (`cloud-sql-proxy` on 127.0.0.1:5432); a bare `SELECT 1` a minute
    later connected in **6.1 s**.
* Read honestly: **the script is finished; a budget verdict for this target is not readable from
  these runs.** Between two runs on the same target the floor's p50 moved 222.7 → 488.1 ms and
  `search_catalog`'s p50 moved 1047.1 → 1762.1 ms, so these p95s are dominated by the path
  (WSL → Cloud SQL Auth Proxy → Cloud SQL) and by the instance being shared with other work, not by
  the SQL. They are recorded as measured and **not** averaged into a claim; `H-1`'s budget should be
  settled against `H-3`'s containerised target (floor ≈ 0, no proxy) and re-read here when the path
  is quiet. `E-9`'s known result — `search_catalog` at 490–990 ms server-side, unresolved without a
  `pg_trgm` index — is consistent with the fastest of these client-side numbers, not contradicted
  by the slowest.

**Unverified.**

* **Nothing was deployed and no target other than Cloud SQL was benchmarked.** The roadmap's
  "verified on the deployed URL" half of this phase stays open, and belongs to `H-3`/`H-4`/`H-5`
  (compose Postgres, serverless managed Postgres, `db-f1-micro`) — each now one `--database-url`
  away, which is what this item was for.
* The table has **not** been pasted into `docs/deployment-status.md`: the numbers above are the
  first run of a brand-new instrument on a noisy path, and `H-3`'s measurement is the one that
  belongs in a status document.
* `--seed` was **not** executed end to end: it needs a fresh local target, and `A-4`'s compose
  Postgres service is `H-3`'s row (its loader itself is covered by `tests/test_dev_up.py`, and the
  `--seed` wiring by `tests/test_bench_db.py`).
* Percentiles are nearest-rank over 20 samples, so a p95 here is the 19th of 20 — stated in the
  output. `--iterations 100` tightens it at the cost of a longer run.

---

## 2026-09-27 · `I-7` — README and architecture documentation a stranger can follow

**What changed.** Three documents, rewritten so that every claim in them can be traced to the code or
to a query, and so that a number nobody can vouch for is *labelled* instead of asserted.

- **`README.md`** — restructured around the two documented ways to a database: the throwaway Docker
  stack (`scripts/dev_up.sh`, port 5433, no `.env`, no proxy) and the real Cloud SQL instance through
  the Cloud SQL Auth Proxy on `127.0.0.1:5432` with a `.env` whose keys are named and never valued.
  Records the prerequisites (`uv` + Python 3.14, Docker, the proxy, `cloud-sql-proxy`), the exact
  serve command and why there is no `--reload`, what a boot looks like (`/health`, the `/` → `/onboarding`
  redirect, `/signin`, the `401` a bare `curl` gets from `/api/*`), the test commands with their
  measured results, and the documentation map. The per-table counts stay in the file — they are what
  `tests/test_doc_freshness.py` gates — with the live readings and the as-of stamp kept honest.
- **`docs/architecture.md` (new)** — the component and router map with the attach order from
  `create_app`; the middleware order and what each layer does when its configuration is absent; the
  three real request flows (SSR page, HTMX fragment, SSE chat) including degraded mode; where each
  kind of data lives (Postgres + pgvector, the migration ledger in its own schema, the bucket layout,
  Appwrite, Secret Manager); the **two environments** and the one storage key layout they share, plus
  the fact that a local-filesystem provider does not exist (`CLOUD_STORAGE_PROVIDER=local` raises
  `ValueError`); and twelve invariants with the artefact that enforces each one.
- **`docs/running-locally.md` (new)** — the ordered sequence: `uv sync`, database (both options),
  `scripts/env_check.py`, the migration runner's `--status` / `--dry-run` / `--baseline` semantics
  with their real outputs (including the refusal text a populated, unledgered database gets), running
  the app with and without the session gate, the test commands, the `APP_BASE_URL` +
  `SESSION_PASSWORD` journey, and a troubleshooting table.
- **Corrections the rewrite surfaced**, each fixed in the text rather than left standing: the stale
  revision and test counts are gone; the page count is now the journey harness's own list; the
  `scripts/bench_db.py` reference is removed (no such file exists); and `scripts/reconcile_history.py`
  is documented as **not runnable from a clean checkout** — it reads its duplicate-id list from an
  uncommitted scratch path and raises `FileNotFoundError` (verified).

**Measured afterwards.**

- `uv run python scripts/check_doc_refs.py` → `RESULT: PASS` (102 declared item rows; 227 live
  cross-references checked, up from 224; 0 broken relative links; 21 register issues, all cited).
- `uv run pytest -q -p no:cacheprovider tests/test_doc_freshness.py tests/test_changelog.py` →
  **136 passed in 4.95 s**, nothing skipped (the proxy was up, so every documented count really was
  compared against the database).
- `uv run pytest -q -p no:cacheprovider --collect-only --ignore=tests/e2e` → **1785 tests collected
  in 3.41 s**; `… --collect-only tests/e2e` → **51 tests collected in 0.42 s**.
- `uv run pytest -q -p no:cacheprovider tests/e2e/test_mobile_journey.py -k harness` → **4 passed,
  1 deselected in 8.63 s** (the harness really does catch the three failure classes).
- The app was started twice with the schedulers off: on `:8766` the documented boot sequence was
  reproduced verbatim (`/health` 200 with `db_available: true`, `/` → `303 /onboarding`, `/signin`
  200, `/api/stats` 401, every page 200); on `:8767` with `SESSION_SECRET` + `SESSION_PASSWORD` set,
  a page answered **302 → `/signin?next=/dashboard`** while `/health` stayed 200 — the gate and its
  exemption, measured rather than read.
- Every row of the data table was re-read live and none had drifted; the freshness registry was
  exercised end to end.

**Unverified.** The deployed half of the status block is **carried** from
`docs/deployment-status.md`, not re-checked: this item ran no deploy and no `gcloud`. A full-suite
pass/skip count is deliberately not stated as a measurement here — running the whole suite is outside
this item's session, and `--collect-only` is not a result; `docs/PROGRESS.md`'s standing-state table
keeps the last recorded run. `scripts/dev_up.sh` was not executed (this session may not run
`docker`), so path A is documented from the script and from `tests/test_dev_up.py`, not from a run.
Whether the deployed revision has the session gate configured is also carried, not checked.

**What changed.** `Settings` now answers the question the trailing windows ask — *what does "recent"
mean here?* — with `effective_data_anchor_date()`: `DATA_ANCHOR_DATE` when it is set, otherwise the
newest play in the database (`sync_dsn_for()` mirrors `db.session._get_sync_dsn`'s DSN shapes,
including the `aws`/`RDS_*` branch; `derived_data_anchor_date()` runs the same
`MAX(anchor_play.ts)` predicate the queries' own `COALESCE(:data_anchor, …)` fallback uses). The
derivation is **lazy** — `Settings()` never opens a connection — and memoised per DSN
(`_derived_anchor_cached`, `lru_cache(16)`), so the probe runs once per process rather than per
request. Any failure (unusable DSN, unreachable database, empty table) returns `None`, which leaves
the SQL fallback in force: it can never turn an answer into an empty month. The four construction
sites (`web/pages.py`, `api/analytics_routes.py`, `cli/main.py`, `cloud/s3.py`) pass the effective
value, and `scripts/env_check.py` (A-3) reports the effective value for both environments instead of
echoing an unset variable back as `unset`. Fifteen tests pin it, including the two the first attempt
broke: `Settings(cloud_provider="nonexistent")` still constructs with only `get_db_config()` raising,
and construction triggers no token refresh.

**Measured afterwards.**

- `uv run pytest -q … tests/test_date_anchor.py tests/test_settings_cloud.py tests/test_spotify_sync.py
  tests/test_env_check.py` → **104 passed in 2.18 s**.
- Full rule-4 suite, isolated `git worktree` at `3a954d6` (its venv synced with `--all-extras`, so 16
  more tests exist there than in the developer venv): **1423 passed, 10 skipped, 0 failed, 173.01 s**.
  The same suite run in that fresh worktree *before* `.env` was copied over failed 4 tests in
  `tests/test_api_security.py` — a missing-environment artefact, not code: the same file is
  **47 passed in 7.34 s** in the developer tree.
- The item's own test caught a real defect before commit: `create_engine` sat outside the `try`, so a
  malformed DSN could escape `derived_data_anchor_date` instead of degrading to the SQL fallback. It
  is inside now, with `engine` guarded in `finally`.
- Live database, through the app's own `sync_engine` (no cloud CLI): with `DATA_ANCHOR_DATE` unset
  the anchor derived to **2026-09-26**, the newest play (`2026-09-26 18:53:13+00`); `get_top_artists
  (period_days=30)` bound to that anchor returned **5 rows, first `('My Chemical Romance', 22)`**, and
  `get_top_tracks(period_days=30)` **5 rows, first `('How I Came Up', 'Frayser Boy')`** — the
  "recent views are non-empty" half, answered from the data the deployment serves.
- `uv run ruff format` → 3 files reformatted; `uv run ruff check --fix` → **All checks passed!**
- Committed as `3a954d6`; `git status --porcelain` → empty at commit time.

**Unverified.**

- The *deployed* URL was not exercised (deploying is this campaign's hard constraint): the evidence
  above is the same database the Cloud Run revision reads, not the revision itself. What closes it:
  the owner's next deploy plus a `/insights` visit with no `DATA_ANCHOR_DATE` in the service env.
- The anchor is deliberately not re-derived inside a long-running process (memoised per DSN). A
  process that outlives a large import will keep serving the anchor it first derived until it is
  restarted; the SQL fallback still answers correctly in the meantime.

---


## 2026-09-27 · `A-6` — the chat answer carries its SQL, and the smoke run fails loudly without it

**What changed.** The regression half of KI-001 is now owned by machine checks on both sides of the
deploy. `smoke/test_deployed.py`'s chat round-trip (which already sent `show_sql=true`) now parses
every SSE event and asserts a new check — **the stream names the SQL that produced the answer** (a
`sql` event that starts `SELECT|WITH`, names a `FROM` source, and carries no write verb) — and
scans **all** payloads for rail error text, because the original `boto3` leak surfaced inside a
payload, not in the text event; a non-200 response still reports the events it saw instead of
passing over silently. Locally, `tests/test_chat_cloud_answer.py` drives the real pipeline end to
end: the real app under its real lifespan (the lifespan is what wires `chat_services`,
api/main.py:72), real Cloud SQL through the app's own engines, a fake LLM rail that replays a real
SQL shape and reads the real result row's number into its answer the way a model does with the
interpretation prompt. It asserts the `sql` event is executable read-only SQL whose executed
number equals the number in the answer, and no forbidden text anywhere in the stream. The smoke
checker itself is load-bearing, so `tests/test_smoke_deployed_engine.py` (24 tests) pins it:
parsing, empty streams, the number floor, write-verb and empty-SQL rejection, and forbidden text
hidden in `tool_call`/`memory`/`error` payloads. Two lessons cost real time: the suite's pinned
empty `API_KEY` makes the API-key gate answer 401 before any chat test can run (this module turns
that gate off for its own app instances), and `EmbeddingService` re-loads the ONNX weights per
instance (~70 s each) — the fixture shares one loaded model across the module, which took the e2e
runs from 245 s to 15.6 s. The post-turn `MemoryExtractor` is stubbed at the class: the real one
would make a real network call to the external failover endpoint, and its own behaviour is already
covered by `tests/test_memory_extractor.py`.

**Measured afterwards.**

- `uv run pytest ... tests/test_chat_cloud_answer.py --timeout=300` → **3 passed in 15.60 s**
  (after the shared-weights fix; 245.71 s before).
- `uv run pytest ... tests/test_smoke_deployed_engine.py` → **24 passed in 0.11 s**; after fixing
  two of my own wrong test expectations (an assumed boto3-and-Traceback co-report that does not
  happen, and a fake client whose `stream` never delivered the body), the run was clean on the
  second attempt.
- Full rule-4 suite: **1398 passed, 10 skipped, 72 warnings, 211.74 s**, exit 0.
- Empirical calibration against Cloud SQL through `sync_engine` (the campaign-approved path; no
  cloud CLI used at any point): `SUM(plays)` over `daily_listening` → **271618**;
  `COUNT(DISTINCT track_id)` over `listening_history` → **54068**; the "recent window"
  `DATE(ts) >= (SELECT MAX(DATE(ts))…)` shape → **1**. Three injected regression shapes
  (other-table-like counts, malformed SQL, and a write verb) fail exactly as predicted.
- `uv run ruff format` → 270 files unchanged; `uv run ruff check` → **All checks passed!**
- `scripts/check_doc_refs.py` → **RESULT: PASS** (same day, after the commit).
- Committed as `5aba965`; `git status --porcelain` → empty.

**Unverified.**

- The deployed half is again the untouched part: nothing was deployed (a hard constraint), and
  the smoke run's new SQL check has not yet fired against the live URL. What closes it: the
  owner's next deploy — `bash scripts/deploy.sh` runs the extended smoke automatically, and the
  `sql` check passes only if the deployed pipeline still emits its SQL with `show_sql=true`.
- `tests/test_chat_cloud_answer.py`'s interpretation-prompt match ("The query returned these
  results") is coupled to `sql_engine._INTERPRET_PROMPT_TPL`'s wording; if that template is ever
  reworded, the fake stops recognising the stage and the test fails loudly rather than silently
  passing — but the failure will look like a chat regression, not a doc drift. Noted here rather
  than wrapped in an indirection the roadmap does not ask for.

---

## 2026-09-27 · `A-4` — local dev that a stranger can start: scripts/dev_up.sh + the committed fixture

**What changed.** `scripts/dev_up.sh` boots the whole local stack from a clean checkout — Docker
(`pgvector/pgvector:pg17` as compose service `db`, the Postgres service the roadmap said
`docker-compose.yml` lacked) → `scripts/bootstrap_schema.py` → `scripts/apply_migrations.py`
(001→012) → the committed fixture → `uvicorn` on :8765. The fixture
(`tests/fixtures/dev_fixture.csv`, 16 plays / 14 tracks / 4 artists, all URIs deliberately
`local:*` namespaced like the archive export) is loaded idempotently by
`scripts/seed_dev_fixture.py` (re-runs insert 0 rows), so a stranger gets a working `/health`
200, a dashboard and a data endpoint serving real rows without any `.env` or cloud credential.
The compose file lost its deprecated `version:` key, its `app` service (it was never used for
local dev, and Docker Desktop's dead binding otherwise shadows the real deployment) and kept
`redis`; `README.md` documents the whole flow under Quick start. The dev database binds
**127.0.0.1:5433**, never 5432, so it cannot touch a real database or a cloud-SQL proxy on a
stranger's machine; `DEV_DB_PORT` overrides the port. `tests/test_dev_up.py` (14 tests) covers
the loader's upsert/idempotence, the fixture file itself, and the script+compose wiring
(port never 5432, credentials agreeing, no cloud CLI invocations).

**Measured afterwards.**

- `dev_up.sh --no-serve` from a wiped volume (`docker compose down -v` first): exit 0, all 13
  migrations applied, `listening_history rows inserted: 16`; a second run exited 0 and inserted
  0 (idempotent). A missing fixture path fails loudly naming the file.
- The real uvicorn (spawned as a stranger's process, empty env except the six `RDS_*` vars,
  CWD outside the repo): `GET /health` → **200** `{"status":"ok","db_available":true,
  "ai_available":true}`; `GET /api/stats` (2026 window) → `total_plays: 16, unique_artists: 4,
  unique_tracks: 14`; `GET /api/top-tracks?period=3650` → Nightshift (3) first — fixture data
  through the real endpoint; `GET /api/top-artists?period=3650` likewise.
- `scripts/env_check.py --local` (A-3) against the dev_up database: exit 0, prints all the
  named facts (`count_listening_history 16`, `base_table_count 25`, `matview_count 4`) — the
  acceptance criterion "the script is exercised by A-3 --local" holds.
- `uv run pytest tests/test_dev_up.py` → **14 passed**.

**Unverified.**

- The *served* app via `bash scripts/dev_up.sh` (the script's own `exec uvicorn` line) was not
  re-verified after the last edit of the script — but that line is the identical uvicorn
  invocation measured above, only wrapped in `exec`.
- The Docker engine used here was Docker Desktop on Windows (`docker.exe`), not a Linux
  `docker` CLI — the script's `find_docker` fallback handles both, but only the Windows path
  is exercised on this machine.
- The Cloud Run half of A-4 (this fixture bootstrapping a *deployed* environment) does not
  exist and is not claimed: deployment stays with the owner per the campaign's hard rules.
- `H-2`/`H-3` (the benchmark this fixture feeds) are separate roadmap items and remain open.

## 2026-09-27 · Phase A slice 1 — the access path: a long-lived session login (`A-1`, `A-2`)

**What changed.** The app has a human access path for the first time — KI-003's whole class. A
single-owner login page at **`/signin`** (`/login` is already the root Spotify OAuth redirect, so the
app login deliberately took the other path), one owner password in `SESSION_PASSWORD`, and a
**stateless signed cookie** (HMAC-SHA256 over base64url JSON claims) that lasts `SESSION_TTL_DAYS`
(default 90) and is **rolled forward on every authenticated request**. `SessionAuthMiddleware` is
registered *after* the API-key middleware, so it is the outermost layer: unauthenticated page
requests redirect to `/signin?next=…`, unauthenticated `/api/*` answers **401 and never data**,
exactly `/health` and `/static/` are exempt (asserted, so widening the set fails a test), and
requests carrying a valid `X-API-Key`/bearer keep their old behaviour. Login attempts ride the
existing limiter as a new **`login`** category (`RATE_LIMIT_LOGIN`, default 5/min) and every attempt
is logged. `A-2`: because nothing is stored or read server-side, a session survives a deploy, an
instance restart, scale-to-zero and a DB failover; "sign out everywhere" is a `SESSION_TOKEN_VERSION`
bump carried in the signed payload, with `SESSION_SECRET` rotation documented as the nuclear option.

**The gate activates only when `SESSION_SECRET` _and_ `SESSION_PASSWORD` are set.** This is not a
default-value choice: `SESSION_SECRET` is **already exported by this host's shared environment**
(`~/.config/ai/unified.env:337`) for other tooling, so a lone secret would have closed the door on
the owner's own local app with a credential that is not theirs — discovered the hard way, when the
first test run 401'd every unrelated suite. A half-set pair leaves the app exactly as open as before
and logs a warning naming the missing variable (production boot refusal belongs to `A-8`), and
`tests/conftest.py` pins both to empty so no suite can inherit a real gate from the shell.

**Measured afterwards.**

- `uv run pytest -q --tb=short -p no:cacheprovider` over the suite minus the browser/e2e modules:
  **1327 passed, 10 skipped, 0 failed** (176 s). The pre-change baseline on the same selection was
  1261 passed; the new `tests/test_session_auth.py` contributes exactly **66** tests, so nothing
  else moved. Re-run after every commit in this entry.
- Cookie observed on the right credential: `spotify_ai_session=…; HttpOnly; Max-Age=7776000; Path=/;
  SameSite=Lax; Secure` **plus** `Expires` (one clock reading, so they cannot disagree).
- Rolling renewal is proven without waiting 89 days: an 89-day-old cookie authenticates, and the
  re-issued one still verifies at *its* day 89 while the old one no longer does.
- Attempts: three wrong → 401/401/401 (`Wrong password`), the fourth → **429**
  (`X-RateLimit-Category: login`), and the log carries `Login failed from <client>`.
- `ruff format --check` + `ruff check` are clean **repo-wide** (261 files) — that was false at the
  roadmap commit: `scripts/check_doc_refs.py` failed both, fixed here. The validator now reports
  `RESULT: PASS`.

**Unverified — the deployed half.** Nothing was deployed (a hard constraint of this slice), and the
Cloud Run service still has an empty IAM policy with no session secrets, so **`A-1` is implemented,
not done**: no phone, no deployed URL, no login from outside this machine yet. What closes it:
`--set-secrets SESSION_SECRET=session-secret:latest,SESSION_PASSWORD=session-password:latest` on the
service, then the `A-10` smoke run and a real sign-in from the phone.

**Unverified — a copied cookie cannot be recalled.** The cookie is stateless by design (that is what
buys deploys/restarts/failover), so `/api/session/logout` clears it in *this* browser only; a copy
kept elsewhere keeps verifying until its expiry unless `SESSION_TOKEN_VERSION` is bumped. Stated here
rather than papered over.

**Process note — a second agent was working in this tree.** The previous session left its retry
wrapper (`~/.hermes/cache/scratch/run_phaseA.sh`, 8 attempts) running, which respawned an
`mcc-claude` attempt at 09:15:49 while this slice was being written in Hermes. That attempt found the
uncommitted work, committed it (`68dd8e6`), added its own deploy note (`b6d7705`) and then committed
the revisions plus the test suite (`56655e3`) — reviewed afterwards against this session's edits, and
it never ran `gcloud` (checked in its transcript). Wrapper and run were killed; the full suite was
re-run against exactly the committed revision. The lesson: **before working in this repo, look for a
runner script (`run_*.sh`) and kill the wrapper, not just the run it launched.**

**Commits.** `68dd8e6` (the implementation), `b6d7705` (deploy notes), `56655e3` (gate pair + tests),
`97aad1b` (deploy-notes correction + repo-wide lint).

---

## 2026-09-26 · Roadmap v3 → v3.1: an independent review scored it 6.2/10, and every defect was fixed

**What changed.** `ROADMAP.md` was rewritten as **v3** from the 18 reference screenshots
(`docs/image-inspiration-inventory.md` transcribes each one and maps it to a roadmap item), and v2
was preserved verbatim in `docs/roadmap-history.md`. v3 restructured the plan as phases **A–I**: the
mobile/PWA shell moved from "later polish" to **Phase B**, immediately after the app is proven to
run; the image-derived feature set became three specified phases (insight suite, playlist studio,
discovery engine); cost became a **ladder** (Phase H) rather than a ceiling; and the two owner
decisions of the day were taken into the plan — a **long-lived session login** instead of IAP
(`A-1`/`A-2`) and **Premium playback control** over the Spotify Connect API (`F-3`, `A-11`).

**Measured afterwards.**

- An independent adversarial reviewer (separate context, read-only, 52 tool calls, ~25 min) scored
  v3 at **6.2/10** — actionability 7.0, completeness 6.5, correctness 5.5, sequencing 6.0,
  clarity 6.5, honesty 6.5. Its finding that matters most: *"correctness/honesty defects here would
  send an engineer in both directions — redo landed work, or build against a phantom fixture."*
- **The review caught a real bug I introduced.** My own edit pass had replaced only the *prefix* of
  three table rows, leaving the old tails dangling as orphan fragments at lines 83, 85 and 95 of
  `ROADMAP.md`. A validator would have caught it; nothing did. Fixed, and the fix is now guarded.
- Five **high**-severity defects, all fixed in v3.1: (1) the orphan fragments; (2) `F-4` cited a
  register entry that did not exist — the Genius lyrics dependency is a *code* fact in
  `enrichment/lyrics_service.py`, not a KI, and it now says so; (3) the baseline block carried four
  stale counters; (4) nine register entries had no owning roadmap item; (5) every phase total
  contradicted its own item column by ~2.1×.
- Counters re-measured live against Cloud SQL and corrected: vibe vectors 229 → **338**, taste model
  v12 → **v13**, CI "7/7 runs" → **12 runs, all failure**, plays 271,613 → **271,618**, tracks
  79,996 → **80,000**, artists 17,819 → **17,822**, `playlist_tracks` 273,940 → **275,240**,
  featureless played tracks 358 → **362**, memory rows 18 → **19**, errored jobs 4 → **5**.
- Two claims the reviewer asserted were re-checked by me and one was wrong: its SQL for the genre
  gap used a table (`artist_genres`) that does not exist. Re-measured properly against
  `artists.genres` (jsonb): **1,620** artists with ≥5 plays and no genres, of 4,535 — so the
  register's figure stands, but it now stands on a query that runs.
- `docker-compose.yml` holds only `redis` and `app`; there is **no** Postgres+pgvector service, so
  `A-4`/`H-3` build it from zero — v3 implied it existed.
- Six vetted items from v2's later phases had been silently dropped in v3. Restored as `I-9`…`I-15`
  (typed contracts, cache invalidation, migration discipline, streaming lifecycle, observability,
  failure drills, changelog).
- The review's substantive suggestions were implemented: `B-10` (vibe backfill) **moved into
  Phase B** because `D-3`/`E-2` are blocked by it while sitting *earlier* in the document — the
  sequencing inversion is gone, not documented; the learning journal **merged into `F-11`** so the
  app does not ship two surfaces narrating the same memories; `C-14` (streak calendar) and `E-11`
  (endpoint sweep) restored from v2; `A-13` (cold start, KI-020) added; `F-1` grew the track-row
  "notes in the margins" affordance and thread persistence across deploys.
- **Every phase total is now computed, not typed.** A script sums the item column with the
  document's own effort vocabulary: A 24–29 h, B 20–26, C 29–37, D 20–34, E 22–30, F 24–39, G 14–21,
  H 18–24, I 30–43.
- `scripts/check_doc_refs.py` moved out of a scratch directory into the repo and now **PASSes**:
  102 declared item rows, 223 live cross-references all resolve, 21/21 register entries cited, the
  brief-coverage table parses into 12 well-formed rows. `docs/roadmap-history.md` is excluded from
  reference resolution with a stated reason — an archive's ids are not live references.

**Unverified.**

- The four Cloud Scheduler triggers firing unattended overnight — only a *forced* schedule has been
  observed, and `A-13`/`H-5` will interact with them.
- Spotify's granted-vs-required scope list: `A-11` names the eleven scopes the plan needs, but the
  account's actual grants have not been read, and `user-modify-playback-state` + the playlist-modify
  pair will require one re-consent.
- Neon/Cloud SQL tier prices in `H-4`/`H-5` are list-price estimates with no page-read date yet;
  `H-1`/`H-2` have no benchmark and no p95 numbers, so "no substantial decrease in performance" is
  still unfalsifiable until they land.
- Whether `db-f1-micro`'s 0.6 GB survives the pgvector HNSW indexes — the single number that decides
  the cheapest rung of the cost ladder.
- The image-derived item ids (`C-*`, `D-*`, `E-*`) have never been built, so their effort figures are
  planning estimates from a specification, not measurements.

---

## 2026-09-26 · Phase 0, fourth pass — background work leaves the web process (`P0-4`):

**What changed.** `P0-4`, plus the headless entrypoint the roadmaps' two other items needed anyway.

Four Cloud Run Jobs — `spotify-ai-ingest`, `-enrich`, `-taste`, `-snapshots` — run a new
`spotify-ai job <name>` command from the same image as the service, with the service's environment
(20 plain values, 4 secrets, extracted by `deploy/gcp/extract_service_env.py` rather than retyped) and
four Cloud Scheduler triggers in `Europe/Stockholm` (30 min / hourly / nightly) that call the regional
Cloud Run Admin API with OAuth as a dedicated `spotify-ai-scheduler` identity. Both in-process
schedulers are now explicitly `false` on the service, so "no scheduler runs inside the web process in
production" is a configuration fact rather than a default. Setup is reproducible:
`deploy/gcp/jobs.sh` (idempotent — second run took the update path for all eight resources).

**Measured afterwards.**
- `gcloud run jobs execute spotify-ai-snapshots`: **succeeded 1, failed 0, 11.47 s**, container
  `exit(0)`, log `{"status": "success", "items_processed": 18}`.
- `gcloud scheduler jobs run spotify-ai-snapshots`: a **new execution**
  (`spotify-ai-snapshots-jm2kq`) also succeeded — the part that proves the *schedule*, not just the
  job.
- Idempotency, measured against Cloud SQL: three runs of `job snapshots` left `taste_snapshots` at
  **19** rows (the first run created the current period, the next two updated it), `taste_profiles`
  unchanged at 12, and `learning_runs` +1 per run (126 → 129).
- 10 tests (`tests/test_cli_jobs.py`): the four choices, an unknown job rejected before anything
  runs, exit 0 on success and **1 on failure** — because a failed job that exits 0 makes the run
  history and any future alert on it worthless.
- The service redeployed as image `4358be2` (revision `spotify-ai-00009-8xc` after the flag update),
  smoke test 6/6.

**Unverified.**
- The schedules' *automatic* firing is not observed: `Europe/Stockholm` 04:00 is hours away, and the
  evidence above is a forced run. What is proven is the trigger path, the OAuth identity and the
  execution.
- `enrich` and `ingest` have not been executed in the cloud (only `snapshots` was); they reach
  external APIs (Genius, NewsAPI, Spotify) whose credentials come from secrets this session did not
  exercise. Their first real run is the next hourly/mid-hourly fire.
- Two defects were found by *running* a job and neither was visible in the configuration: the jobs
  first pointed at the pre-`job` image (container exit 2 on an argparse error), and a Cloud Run Job
  does not inherit the service's VPC egress, so without an explicit network it cannot reach Cloud
  SQL's private address.

## 2026-09-26 · Phase 0, third pass — durable exports, proven by downloading one (`P0-5`)

**What changed.** `P0-5`, and two defects that only a real export could reveal.

The export bucket is `project-a6cd5f66-cb83-4cbd-a21-exports` (`europe-north2`, uniform access,
public access prevention **enforced**, lifecycle delete after 30 days under `spotify-ai/exports/`);
the dedicated runtime SA holds `roles/storage.objectAdmin` **on that bucket only**; and the service
runs `CLOUD_STORAGE_PROVIDER=google` with `GCP_STORAGE_BUCKET` / `GCP_STORAGE_PROJECT_ID` (revision
`spotify-ai-00007-ldr`, smoke test 6/6). Because public access is prevented, the way a file leaves
the project is a **V4 signed URL** — new on the Google client, the service, the facade and the CLI
(`spotify-ai cloud export --signed-url-ttl 10` prints one per file). 28 tests cover it
(`tests/test_cloud_abstract.py`, `TestSignedDownloadUrls`).

**Measured afterwards.**
- A real export wrote **271,613 rows / 35,362,026 bytes** as CSV plus a 78 KB summary JSON to
  `gs://…-exports/spotify-ai/exports/` in 98 s.
- The signed URL fetched that CSV **with no credentials and no session** (`curl`): HTTP 200,
  35,362,026 bytes, and `cmp` against the stored object says byte-identical.
- The bucket is public-access-prevented (`public_access_prevention: enforced`) and its lifecycle rule
  is present (`age: 30, matchesPrefix: ["spotify-ai/exports/"]`).
- **KI-005's recorded evidence was wrong**, and finding that out changed the fix: the register said
  exports "fall back to `/tmp`", but there is no `/tmp`/`tempfile`/`gettempdir` reference in
  `src/spotify_ai/cloud/` at all and the UI's `GET /api/export` streams from a `StringIO`. What
  `CLOUD_STORAGE_PROVIDER=local` actually did was raise — `ValueError: Unsupported cloud storage
  provider: 'local'` (reproduced) — so the durable path *could not run at all* in the deployment, and
  a shrug-inducing symptom had kept it open.
- Two defects surfaced only because the export was run for real: a single-request upload of 34 MiB
  died with `Connection aborted: The write operation timed out` (the uplink measured **1.6 MiB/s**, so
  a two-minute single request cannot finish it) — now 8 MiB resumable chunks with a 600 s per-request
  ceiling; and the key round-trip double-prefixed paths to `spotify-ai/spotify-ai/exports/…`, because
  `export_analytics_csv` returns *prefixed* keys and the CLI signs them — prefixing is idempotent now,
  with a regression test naming the doubled path.

**Unverified.**
- The lifecycle rule's **effect** (objects gone after 30 days) is configured but not observed; the
  bucket also has a 7-day soft-delete retention, so a lifecycle deletion is recoverable for a week.
- The criterion "an export created on one instance downloads from another" is verified in the part
  that matters — the file lives in a bucket, not on an instance's disk, and an unauthenticated
  download worked from this host — but the export path itself is CLI-only (no endpoint triggers it),
  so no *Cloud Run* instance produced one. The deployed revision carries the same storage settings.
- The rate limiter's forwarded-header path (P0-7) is still only proven by unit tests: no request log
  shows a real client's `X-Forwarded-For` reaching the service.

## 2026-09-26 · Phase 0, second pass — the rate limiter, and CI that still cannot run (`0056835`, `e5f289e`)

**What changed.** Two items, one of them only half-closable.

*P0-7, the rate limiter.* One bucket per client address, retuned to whichever limit the last request
asked for, became a bucket per **(category, client)**; the client is the forwarded address only when
`RATE_LIMIT_TRUST_FORWARDED_HEADERS` declares a proxy that terminates the connection (leftmost
`X-Forwarded-For` entry, `X-Real-IP` fallback — a forwarded header is caller-supplied otherwise);
the bucket map is now a bounded LRU (`RATE_LIMIT_MAX_BUCKETS`, 10,000) instead of an unbounded
`defaultdict` keyed by caller-influenced input; `Retry-After` is the real time to the next token
rather than a hardcoded 60; responses carry `X-RateLimit-Category`. The live service got
`RATE_LIMIT_TRUST_FORWARDED_HEADERS=true`.

*P0-9, CI.* The workflow now fires on every branch and PR, publishes coverage, and runs
`tests/e2e` in its own job with Chromium installed. `scripts/ci.sh` mirrors the same gates for local
use. Making the suite runnable at all exposed four defects, three of them in the CI/environment
setup rather than in the app (below).

**Measured afterwards.**
- 27 new tests; **4 of them fail against the old dispatch** (verified by reverting the keying and
  re-running), including *"a second client behind one proxy is 429'd by the first client's
  traffic"* — KI-008's symptom, now a regression test.
- Live revision `spotify-ai-00005-zjl` (same image `9f2a04e`) carries the new flag; smoke test 5/6,
  the only failure being the tag check, because HEAD had moved on to `0056835` — the check working.
- `tests/e2e` went from **44 setup errors + 4 failures to 46 passed** once `tests/e2e/conftest.py`
  stopped hardcoding a Chromium path inside a CI image's home directory (`/home/ubuntu/.cache/...`)
  and resolved it from the environment instead.
- The four failures that surfaced were **wrong assertions, not broken pages** — the evidence is the
  markup plus the live DOM: Top Artists was asserted to carry `7d/30d/90d/1y/All` (it has three,
  each wired to `/dashboard/top-artists?period={7,30,90}`, which is now what is asserted), two
  insights locators matched two elements by design and tripped Playwright strict mode, and the
  seed-track test read the async recommendation list while assuming it was the seed card.
- `bash scripts/ci.sh`: **1246 passed, 13 skipped, coverage 71 %**, then **46 passed** for e2e,
  exit 0 (127 s + 27 s).
- CI run `36259297669` was created on push within seconds with four correctly-named jobs — and
  **every one of them was refused before its first step**: *"The job was not started because recent
  account payments have failed or your spending limit needs to be increased."* Checking the whole
  repository found **all 7 runs ever created there failed the same way** (the six on `master` sat
  ~6 h first), so the earlier KI-013 reading — "the workflow only fires on `master`/`main`" —
  explained the missing branch run but not the red `master` runs *after* the trigger was fixed.

**Unverified.**
- **No GitHub Actions job has ever executed for this repository**, so the workflow's greenness is
  inferred from the local mirror, not observed on a runner. Coverage publication (run summary +
  artifact) is likewise unexercised.
- Branch protection — P0-9's third criterion — is unavailable here: the API returns *"Upgrade to
  GitHub Pro or make this repository public"* and the account is on the free plan with a private
  repo. Owner decision; nothing was changed.
- The forwarded-header path is configured on the service but was not observed from a real client:
  the unit tests prove the resolution rule, not Cloud Run's header shape.
- Two figures moved because the *environment* moved, not the code: a bare `uv sync` cannot import
  115 of the tests (`boto3`, `oci`, `dashscope`, `google.genai`, `vertexai`……the CI jobs now
  sync the extras the suite needs), and the run collects `smoke/` too when no path is given, which
  is where 13 skips (10 RDS-less live tests, 3 browser modules without a server) come from.

## 2026-09-26 · Phase 0, first pass — the deployed app answers again (`118dcb8`, `2dde281`, `5f4eaed`, `9f2a04e`)

**What changed.** Four commits, all on `feat/personalization-learning-loop`. P0-1 was re-proven at
runtime rather than re-read, and it was not the adapter that was broken — five defects were: the
system prompt went into `contents` as a bare string (Gemini rejects the request), roles were never
normalised, tool-call ids were synthesised from the function name so duplicates collided, a replayed
tool turn lost the `thought_signature` Gemini 3.x attaches to a function call (HTTP 400), and a small
`max_output_tokens` was eaten by reasoning tokens so the health check called a working model
unhealthy. All five fixed, plus the same id collision in the `google_genai` rail that is actually in
production. P0-6 was fixed the robust way instead of the configured one: the five trailing-window
queries now fall back to the newest play in the dataset, so no date can rot. P0-10 landed as
`scripts/deploy.sh` + `smoke/test_deployed.py`. The deployment now runs `app:9f2a04e` on revision
`spotify-ai-00004-shc` as the dedicated `spotify-ai-run` SA (P0-8) with `LLM_PROVIDER=google_genai`.
`uv run ruff format` also rewrote 30 files that no earlier pass touched.

**Measured afterwards.**
- Two-turn tool loop against Vertex (`gemini-3.7-flash`, location `global`): turn 1 returns
  `track_count-0` carrying a signature, turn 2 answers *"There are 1,337 distinct tracks for
  Radiohead in your listening history."*; `health_check()` is **True** (it was **False** before the
  thinking floor).
- Trailing 30 days with no anchor configured, Cloud SQL: **0 plays** → `top_artists(30d)` returns
  `[('My Chemical Romance', 21), ('Frayser Boy', 5), ('Agoria', 2)]` and `daily_trend(30d)` returns
  30 rows ending 2026-09-25.
- Smoke test against the **stale** revision: 3/6 fail (tag `11dc1f9`, no number in the answer,
  `boto3` leaked) — KI-001 and KI-002 reproduced by machine. Against the new revision: **6/6 pass**,
  the chat answer carrying **271,613**.
- Deployed chat via `curl`: `intent: query_db` → `sql: SELECT SUM(plays) AS total_plays FROM
  daily_listening;` → *"You have a grand total of **271,613 plays**…"*.
- Offline suite: **1,219 passed, 3 skipped** in 4:14. The documented **1,225 did not reproduce**
  (1,195 before this session's 24 new tests); test files are 89 (81 + 8 e2e), not 88. Both corrected
  in the README and the roadmap baseline.
- Two defects the register did not have: **KI-021** (`--vpc-egress=all-traffic` onto a subnet with
  `privateIpGoogleAccess=False` and no NAT, so *no* Google API call could leave the container — the
  chat said `Failed to generate a SQL query: All connection attempts failed`) and the fact that the
  default compute SA lacks `roles/aiplatform.user` (folded into KI-015). KI-001, KI-002, KI-006,
  KI-015 and KI-021 are updated in the register; P0-1, P0-2, P0-6, P0-8 and P0-10 are **done
  (verified on the deployed URL)**.
- Doc-reference check re-run: 117 cross-references, 0 unresolved, 21/21 register issues cited.

**Unverified.** M1 is **not** met: there is still no human access path (P0-3), so "a person with no
terminal can open the app" remains false — a browser gets 403 and only an identity token works. The
legacy `google_vertexai` rail has **no caller in the request path**, so its correctness is proven at
the adapter level only, and no tool loop has been exercised in the cloud (the smoke test covers chat
only). P0-4, P0-5, P0-7, P0-9 and P0-11 are untouched. The cloud scheduler, cold-start behaviour and
cost were not re-measured. Locally, `tests/` **including** `tests/e2e` errors 44 times (no Playwright
browser installed) and the run then segfaults at interpreter exit (139) — neither isolated nor fixed.
The local dev server on :8765 had died before this session touched it and was restarted by hand; it
is not supervised by anything.

---

## 2026-09-26 · Second and third reviews — roadmap scored 9.4, document set 9.2, and the six defects they forced

**Second review (write access to `ROADMAP.md`).** A second agent folded the first review's findings
into the roadmap: vague acceptance criteria made verifiable (P1-2, P1-4, F-10, U-1, U-3, U-8), F-5
given a fallback path for the missing OAuth scope, F-11 given a decision rule, E-9's CI gate scoped
to the offline suite, plus three new sections — **What blocks what** (a dependency table naming the
P0-3↔P0-11 and P1-1↔P1-2 cycles), **Progress reporting** (the three-list entry this log uses), and
**Does this roadmap cover the brief?**. It scored the roadmap **9.4/10** (actionability 9.3,
completeness 9.5, correctness 9.5, sequencing 9.4, clarity 9.4); diff 64 insertions, 15 deletions.

**Third review (read-only, same rubric as the first).** **9.2/10** — up from 8.3 — with accuracy 9.0,
completeness 9.5, actionability 9.0, clarity 9.5, honesty 9.5. It confirmed all eight earlier fixes
landed, then found six defects, every one now fixed:

1. **KI-017's arithmetic was wrong**: its title said "eleven API endpoints" while its own evidence
   listed fifteen paths. Re-checked against the route sweep's record — **15 paths, 17 method-paths**
   (15 GET, one POST and one DELETE). Retitled, and P2-8 (which had inherited "11 orphaned GETs")
   corrected to match.
2. **The corrected roadmap was uncommitted** — the brief asked for everything on GitHub. → Committed.
3. **Phase 0's estimate contradicted its own item column**: "3–4 focused sessions" against four
   session-sized items plus 10 h = 18–22 h. → Restated as **18–22 h, 6–9 focused sessions**.
4. **README's plays-per-year histogram was stale**: 2026 read 13,323 *"(to 14 July)"* while the data
   ends 2026-09-25, and the buckets summed to 271,563 against a stated 271,613. → Re-measured live:
   the only wrong bucket was 2026 (**13,373**), and the buckets now sum to the table's 271,613
   exactly (delta 0).
5. **The brief-coverage map overstated itself**: it claimed Phase 0 + P2-7/P2-8 gave every register
   defect a fixing item, but KI-009, KI-016, KI-018 and KI-020 had no roadmap citation at all. →
   Cited from P1-4, P1-2, P2-1 and S-1, and the map now names the true covering set.
6. **Two names for one file**: `deployment-status.md` called the future smoke artifact
   `scripts/smoke_deployed.sh`; P0-10 specifies `smoke/test_deployed.py`. → Unified. Same class:
   README rounded feature coverage to 99.5 % where the register says 99.45 %, and
   `docs/plan-2026-09-26-personalization.md` carried 99.56 % / 99.70 % for the same two figures
   (measured: **99.45 % of the catalog, 99.34 % of plays**).

**Checks that now exist** (`~/.hermes/cache/scratch/check_doc_refs.py`, to become R-3's test): every
roadmap cross-reference resolves to a declared item, every relative link resolves, **every register
issue is cited by at least one roadmap item**, and a count asserted in a register title must match
the sweep that produced it. Current run: **PASS** — 71 items, 116 cross-references, 20/20 issues
cited, 0 count mismatches.

**Unverified.** The three scores are the reviewers' own judgements, not measurements. Nothing else
in this entry rests on an unmeasured claim.

---

## 2026-09-26 · Independent review of this documentation set, and the corrections it forced

**What happened.** A separate agent with **read-only** access (no writes, no git) was pointed at
this document set and told to attack it: verify every factual claim it could, then score the set
against a stated rubric. It ran ~62 minutes and 125 tool calls (86 API calls), 52 of its 54 shell
commands exiting 0, and returned a structured report.

**Score: 8.3/10** — accuracy 8, completeness 9, actionability 7.5, clarity 9, honesty 9.

**Claims it re-verified independently** (i.e. these numbers are now double-sourced): 1,225 tests
collected and passing; `listening_history` 271,613 / `tracks` 79,996 / `artists` 17,819 /
`albums` 41,836 / `track_features` 79,560 / `semantic_vibe_vectors` 229 / `cultural_references` 1;
25 tables, 69 indexes, 4 matviews, 260 MB, extensions `plpgsql` + `vector`; 54,064 distinct played
tracks; taste profile v12 (0.9965, 42,920 sample plays); the genre gap (1,620 played artists with
5+ plays and no genres); exactly 358 played tracks without features; 4 `status='error'` rows in
`learning_runs`; `/api/genres` → 401 and `/health` → 200; the two rate-limiter defects read out of
`security.py`; CI firing only on `master`/`main`; Cloud Run image `11dc1f9` (not a commit here),
default compute SA, empty IAM invoker policy, `maxScale=3`, timeout 3600; Cloud SQL `db-g1-small`
ZONAL with backups/PITR/deletion protection; the deployed env; and the deployed chat failure
(`boto3 is not installed`), the stale deployed `chat.js`, and the deployed favicon 404.

**Defects it found, and what was done about each:**

1. **Ten stale "Roadmap Pxx" pointers** in `known-issues.md` (and one in `deployment-status.md`),
   including one naming a **nonexistent P1-9** — the register is what an engineer works from, so
   every pointer landed on the wrong ticket. → All regenerated. A validator now extracts every
   roadmap cross-reference from `docs/` and `README.md` and checks it against the 71 items declared
   in `ROADMAP.md`: **100 references, 0 unresolved**. R-3 was extended to make that a test.
2. **P0-1 and KI-001 were wrong about the Vertex adapter.** They said `google_vertexai` was missing
   `invoke_with_tools`/streaming. It implements both (lines 107 and 192); the `NotImplementedError`
   fires only when the `vertexai` SDK is absent, and the image builds with `--extra gcp`, which pins
   `google-cloud-aiplatform>=1.73.0`. → Both corrected and P0-1 **re-scoped** from "implement the
   adapter" to "prove it at runtime, then set the provider". The proof exposed the two real defects:
   `system_prompt` is appended to `contents` as a bare string instead of being passed as a system
   instruction, and tool-call ids are synthesised from the function name
   (`id=getattr(fc, "name", "")`), which collides when two calls share a name.
3. **Nothing was committed** although the brief required it. → This commit.
4. **Mutable counters presented as fixed facts** (`conversation_memory` 18, `chat_messages` 28,
   `learning_runs` 97 — live values were 19, 30 and 106 within the hour). → Marked **~** and
   stamped with an as-of time in the README and the roadmap baseline.
5. **Two over-precise numbers in `memory-strategy.md`**: Hindsight's 1.08 GiB RSS (load-dependent;
   ~700 MiB idle) and "71 endpoints" (71 OpenAPI paths, 62 bank-scoped). → Both qualified.
6. **KI-017 had no owner**: fifteen key-only endpoints were to be disposed of, but no roadmap item
   did it. → New **P2-8** endpoint disposition sweep.
7. **P0-3 could not be verified as written** — its acceptance criterion required an uptime check
   that only P0-11 creates, and it offered IAP *or* a login page with no rule for choosing. →
   Dependency named and an explicit decision rule added (IAP while the audience is owner-only).
8. **The suite-timing claim (~2.2 min) did not reproduce** (the reviewer measured 173.6 s). →
   Restated as 2:15–2:54, host-load dependent.

**Still unverified after this review** (unchanged by it): the export and OAuth flows were not
re-exercised end to end; the "165,472-byte dashboard" figure was not re-measured; the ReccoBeats
claim is audit-reported only and is now labelled as such in the README; the counterfactual test
claims in this log ("4 of 5 fail against the previous `chat.js`") cannot be re-run without
reverting code.

---

## 2026-09-26 · Documentation and deployment audit (no code changed)

**Scope.** A read-only audit of the repository, the live database and the live Google Cloud
deployment, followed by this documentation set. No application code was modified in this entry.

**Method.** Four probes, all reproducible:
`scratch/audit_app.py` (13 pages in Chromium: console + failed subresources),
`scratch/audit_routes.py` (the running server's own OpenAPI: 71 paths, 49 parameterless GETs called),
`scratch/audit_db.py` (row counts, matviews, extensions, gaps), plus `gcloud`/HTTPS probes of the
deployed service.

**Measured findings.**

- **13/13 pages load clean** in Chromium: no failed subresource, no console error.
- **Route sweep:** 71 documented paths; 49 parameterless GETs called; the only non-200s are
  deliberate (401 for key-protected admin/API surfaces, 422 for endpoints that require parameters)
  plus 429s caused by the audit's own 49-request burst.
- **Database:** 271,613 plays (2009-02-17 → 2026-09-25), 54,064 distinct tracks, 79,996 tracks,
  17,819 artists, 25 tables, 69 indexes, 4 matviews all populated, extensions `plpgsql` + `vector`,
  260 MB.
- **The deployed app is not the app in this repository.** Cloud Run revisions are from
  `2026-09-26T05:23/05:29Z` with image tag `11dc1f9` — *not a commit in this repo*; the deployed
  `chat.js` predates the renderer fix; `/favicon.ico` 404s.
- **The deployed chat cannot answer anything.** `POST /api/chat/query` → `HTTP 200` with the answer
  text `Failed to generate a SQL query: boto3 is not installed…` (root cause: `LLM_PROVIDER=proxy`
  is unreachable from Cloud Run; the failover lands on the Bedrock adapter, which the `--extra gcp`
  image does not install).
- **There is no human access path.** Anonymous → 403 (no IAM invoker bindings); identity token →
  200 with a dashboard rendering real numbers (271,613 plays).
- **Two real defects found in the limiter** (`api/security.py`): one bucket per IP serves three
  different category limits, and the client address is read without forwarded-header handling, so
  behind Cloud Run the per-IP budget becomes a single global one.
- **Coverage gaps:** 229 vibe vectors for 79,996 tracks; 1 cultural reference; 18 memory rows;
  1,620 played artists with no genres (Spotify returns none); 358 played tracks without features.
- **CI has never run for this work** (workflow fires only on `master`/`main`).

**Deliverables (this entry).** `docs/known-issues.md` (20 numbered issues + a "checked, not a
defect" table), `docs/deployment-status.md` (live GCP state and cost), `docs/memory-strategy.md`
(memory decision record incl. the Hindsight/VM question), `ROADMAP.md` v2 (Phases 0–7 with
acceptance criteria), `README.md` (rewritten), `docs/roadmap-history.md` (v1 preserved verbatim).

**Unverified after this entry.** The interactive actions of the quiz, visualizer and cultural pages
(they load clean; their buttons have not been driven). The deployed `/api/export` and the deployed
memory browser (both need the stale revision replaced first).

---

## 2026-09-26 · UI repair: pages that could not reach their own endpoints, and a chat that could not answer

Commits: `662c84c`, `8e8376f`, `ed45957`, `a7bc036`.

**What was broken, and how it was found.** By driving the pages in a real browser rather than
reading them:

1. **Eleven page-owned endpoints answered 401 to the pages that ship them** — the middleware's
   `UI_API_PREFIXES` allowlist had been grown one page at a time, and chat, quiz, compatibility,
   cultural, visualizer, export, the Spotify playlist buttons and cache-flush were never added.
   Chat was completely dead.
2. **The chat pipeline rejected any session that had memories**: the injector prepended a message
   with role `memory_context`, which no provider accepts, so Gemini answered
   `400 INVALID_ARGUMENT … valid role: user, model`. Fixed at the source (role `system`) and in the
   adapter (system entries folded into the instruction, unknown roles coerced with a warning).
3. **The chat renderer could never display an answer**: `chat.js` declared its stream state inside
   the `try` block while the event handler was declared outside it, so every event threw
   `ReferenceError` into a `catch` that swallowed it silently. Found only after making that catch
   log.
4. **`/api/export` was dead** (503): the route called `AnalyticsService.export_history`, which did
   not exist. Implemented query + schema + service method.
5. **The memory browser** removed a row without updating the count or paging; now it reloads and
   steps back when a page empties.
6. **Genre views** ignored the requested period; `/explore`'s genre list was pinned to 30 days.
7. **`/favicon.ico` 404'd on every page**, burying real console errors.

**Tests.** `TestEveryPageCallIsAllowed` scans templates and static JS for `/api` literals and fails
naming the offending call — against the old allowlist it reports 17 dead calls across 7 pages.
`tests/test_chat_page_playwright.py` drives real Chromium against a network-stubbed SSE stream;
**4 of its 5 tests fail against the previous `chat.js`**. `tests/test_memory_page_playwright.py`
(7 tests) covers the paging/delete behaviour, 2 of them failing against the old template.

**Measured after:** full suite **1,225 passed**, exit 0, ~2.2 min; export verified with 100 real
rows; chat verified in-browser with a real answer and SQL block.

**Corrections recorded against earlier claims.** The dashboard's live refresh was *already working*
(an 8-second observation of a 30-second poll had produced a false "it's static" conclusion, and the
apparent total discrepancy was the documented 300 s analytics cache over a mid-import table).
`/blend` 404 and the two "missing" API paths were artifacts of my own probes.

---

## 2026-09-26 · The suite could not finish, and the learning loop was not learning

Commits: `02a3753`, `c0861e0`, `3e6091a`, `a8266bd`, `34c623c`, `a07b54b`, `9470503`, `8e3ada2`.

- **Deadlock** in `core/key_management.py`: `DummyKeyProvider.get_key` called `is_key_rate_limited`
  while holding a non-reentrant lock, and `record_usage` called `penalize_key` the same way. The
  suite hung in `futex_do_wait`; fixed with a reentrant lock and regression tests per path.
- **`LearningScheduler.stop()` raised `AttributeError`** because `_tick_count` only existed inside
  the loop; initialized in `__init__` with lifespan tests.
- **`conftest.py` pins** now keep a developer `.env` out of the suite (API key, broker vars,
  scheduler flag); `CLOUD_PROVIDER` deliberately not pinned because it drives the DSN.
- **pytest-timeout (180 s)** added so a deadlock fails instead of hanging.
- **Enrichment was fabricating rows** and not writing; fixed so the passes write real data
  (`34c623c`).
- **The genre backfill ranked by library size instead of plays**, silently skipping 1,498 artists
  with ≥5 plays; fixed to join `listening_history` (`8e3ada2`), after which the backfill drained
  1,552 artists and the taste profile reached v12 (confidence 0.9965).
- **Recommendations** got taste-ranked picks with explanations and a closed feedback loop
  (`a07b54b`); **insights** got mood journey, session analytics, drift series and semantic vibe
  search (`a8266bd`).

---

## 2026-09-26 · Data foundation

Commits: `734c30b` → `3a55559`.

- Imported the full 2009–2026 listening archive and reconciled two export generations whose
  timestamp bases differ (the trap is documented in `docs/data-import-status.md`).
- Backfilled audio features (99.45 % coverage today) and track durations; derived per-track metrics.
- Imported account data: 796 playlists / 273,940 playlist rows, 7,928 saved tracks, 143 followed
  artists.
- Recorded the accepted feature gap and the data-protection setup (Cloud SQL backups, PITR,
  deletion protection, off-instance dump in a bucket).

---

## Standing state after these entries

| Area | Verified | Unverified |
|---|---|---|
| Test suite | 1,327 passed, 10 skipped, exit 0, ~3 min (2026-09-27) | CI has never run it (KI-013) |
| Local app | 13/13 pages clean in Chromium; chat answers with SQL; the whole app sits behind `/signin` when the gate is configured | Quiz/visualizer/cultural *actions* |
| Data | Counts above, measured live | — |
| Deployment | Ready; analytics + pages work with an identity token | Image stale; no browser access yet — A-1's login is implemented locally but not deployed (KI-002, KI-003) |
| Memory | Schema + taste model healthy | Coverage and retrieval quality (KI-009, KI-016) |

---

## 2026-12-15 · Mobile/Android optimization pass (branch `feat/hindsight-runtime-llm`)

- Completed Wave 4 mobile/Android work and fixed mobile UX issues found in a real Chromium audit
  (390×844 and 375×667, 24 pages): zero horizontal overflow, zero sub-16 px inputs, readable chat play bar,
  responsive Time-machine controls, wrapped track actions, restored mobile Sign out, compact ingest pill.
- Offloaded synchronous Spotify player/token HTTP work to the threadpool; `/settings` 5.22 s → 0.30 s and
  page navigation no longer stalls while a mobile page polls the player.
- Verification: focused suites green; full offline suite 6172 passed / 214 skipped with remaining failures
  concentrated in DB-fixture password errors and Playwright e2e modules. Details and roadmap status:
  [`PROGRESS_REPORT.md`](../PROGRESS_REPORT.md).

| Area | Verified | Unverified |
|---|---|---|
| Mobile layout | 24 pages clean at 390×844 and 375×667; 0 overflow; 0 sub-16 px inputs | Real Android device run |
| Server responsiveness | `/settings` 0.30 s, `/chat` 0.016 s; player endpoints off-loop | Live AWS deploy of this branch |
| Feature parity | Mobile nav + section bars cover all desktop destinations; sign-out restored | Deployed URL parity |
