# CLI session log — the roadmap campaign, run visibly

The autonomous `ops/agentic/driver.py` loop is **paused by design** (it respawned itself through a
watchdog cron; that cron is now paused too). Work continues from the Hermes CLI, with parallel
subagents, and every item is verified by the orchestrator before it is recorded.

Rules of this mode:

- Subagents edit **disjoint file sets** per item; the orchestrator commits and runs the full suite.
- Each finished item is recorded with `~/.hermes/scripts/roadmap_mark.py` so `status.json`,
  `worklog.json` and the Telegram milestone reporter stay truthful.
- `~/.hermes/scripts/roadmap_checkpoint.sh "<note>"` commits, logs and pushes — run after every item
  and before any long operation, because this host has been power-cut mid-campaign.

Verification baseline (pre-existing, unchanged by this session): 1407 passed, 10 skipped, 0 failed.

## Landed

- **A-7** — `DATA_ANCHOR_DATE` derived from the newest play, lazily. Commits `3a954d6`, `c7da7d3`,
  `b2c6f7d`. Isolated full suite at that commit: 1423 passed, 10 skipped, 0 failed. Live database:
  unset variable derives `2026-09-26`; `top_artists(30d)` → 5 rows, first `('My Chemical Romance', 22)`.
- **B-1** — design tokens + component set + gallery. Commits `919f562`, `a0d14eb` (the ad-hoc-CSS
  ratchet: 273 colour / 925 spacing literals pinned as a ceiling). Full suite: 1452 passed, 0 failed
  (that run also collected a subagent's in-flight test file, hence the higher count).
- **I-15** — `CHANGELOG.md` keyed by image tag, tied to the deployed revision by
  `tests/test_changelog.py`. Commit `4422585`.
- **A-12** — the mobile journey harness, 390×844: walks all twelve app pages, records console
  errors, failed subresources and horizontal overflow into a JSON artifact that names every page
  visited, with four fault-injection self-tests proving it bites (a clean control page must not
  trip anything). Commit `e8055aa`; e2e suite 51 passed. It immediately found four **real**
  mobile defects: `/chat` 16 px, `/explore` 134 px, `/compatibility` 6 px and `/system-status`
  27 px wider than the 390 px viewport — recorded in `KNOWN_MOBILE_DEFECTS` so a new regression
  fails the journey while these stay visible. `B-5` is the roadmap item that fixes them.
- **A-8** — fail-fast startup validation. Commit `8cdbdd9`. Proven: with a bogus database host and
  `DATA_ANCHOR_DATE` unset, `APP_ENV=production` **refuses** with `MissingDataAnchorError` naming
  the variable, while `APP_ENV=development` boots and reports degraded mode.
- **I-11** — ordered, idempotent, interrupt-safe migrations with a ledger and a schema-drift guard.
  Commits `3ca0c14`, `40bff11`. 19 tests; live `--status` lists 13 forward migrations and 3
  rollbacks, `--dry-run` applies 0 statements. The second commit closes a hole the docstring
  promised and the code did not implement: a bare run would have re-applied all thirteen files to
  live tables, and now refuses and points at `--baseline`.
- **A-10** — the deploy smoke assertions are honest: 13 pass where 5 failed. Two real bugs fixed
  rather than papered over (a vacuous 380 px layout check caused by serving `/dashboard` as
  `text/plain`, and wrong revision comparisons). Commit `320660e`.
- **B-3** — installable PWA. Commit `3ee7e7a`. Manifest declares standalone display and real
  192/512/maskable icons; the worker caches only the app shell and static assets, gives `/api/`
  and cross-origin requests no `respondWith()` at all, serves HTML network-first, versions the
  cache name and retires older versions on activate.
- **B-9** — first-run onboarding screen. Commit `abe4b35`. Facts come from live queries; the
  dismissal is server state (`sync_state` source `onboarding`), not a cookie, and a failed flag
  read means "first run" rather than a 500.
- **I-4** — doc freshness as a test. Commit `f510091`. `check_doc_refs.py` fails on an unresolved
  cross-reference, an orphaned known-issue id and a malformed brief row; `test_doc_freshness.py`
  checks every documented count against the database with `env_check`'s one-day tolerance, names
  the document and line when stale, and skips with a stated reason when the database is
  unreachable (verified: 63 clean skips against a dead host, 68 passing). Stale numbers were
  corrected in the documents, never in the assertion.
- **B-10** — resumable, idempotent vibe-vector backfill. Commit `32b3325`. A re-run adds nothing
  for tracks that already have vectors, a crash loses at most the in-flight batch, coverage is
  measured against the 95 % bar instead of assumed, tokens and cost are logged per run, and a
  broken ledger never fails the run.

## In flight

- **B-5** (mobile layout pass — the item that fixes A-12's four defects), **I-5** (error taxonomy
  and correlation ids), **C-15** (the audio-feature gap) and **I-7** (README and architecture
  docs), dispatched on deepseek-v4.1 with disjoint file ownership.

## Found by this session's own tools, not by assertion

- Four real mobile defects (above), which the harness now guards against.
- I-11's missing adoption guard: a bare `apply_migrations.py` run on the live database would have
  re-applied thirteen migration files. Fixed in `40bff11` and proven against the live database.

- 2026-09-27 14:29 CEST — crash recovery: config set to deepseek-v4.1 for subagents; A-10/A-12 partial work parked; session log started — HEAD `0ddb5f4` on `feat/personalization-learning-loop`
- 2026-09-27 14:42 CEST — A-12 committed e8055aa: journey harness verified (51 e2e passed, 12 pages, 4 defects found); I-15+A-12 recorded, 9/98 — HEAD `622f35a` on `feat/personalization-learning-loop`
- 2026-09-27 14:55 CEST — A-8/I-11/A-10 committed (8cdbdd9, 3ca0c14, 320660e); I-11 adoption guard added — feature `40bff11`, snapshot `6a131a5`
- 2026-09-27 15:02 CEST — wave 2 verified and committed: B-3/B-9/I-4/B-10; 16/98; B-5/I-5/C-15/I-7 dispatched — feature `11a0744`, snapshot `2a65910`
- 2026-09-27 15:04 CEST — I-8 landed (evidence trail); 17/98 — feature `d5dc451`, snapshot `d721731`
- 2026-09-27 15:29 CEST — 20% milestone reported to Telegram (msg 11845); I-5/C-15/I-14/I-8 landed; 20/98 — feature `b56ee3b`, snapshot `18211b0`
- 2026-09-27 15:36 CEST — KI-023 registered + doc corrections; 21/98 — feature `b784548`, snapshot `afdb0de`
- 2026-09-27 15:52 CEST — B-5 committed (mobile layout); KI-024 registered; 22/98 — feature `f5cdacc`, snapshot `3b50230`
- 2026-09-27 15:54 CEST — doc re-measure: database-architecture + deploy README; KI-025; 22/98 — feature `d607d44`, snapshot `9956b5e`
- 2026-09-27 15:56 CEST — C-1 foundation: one period selector (module + tests + live proof); KI-024 extended — feature `6498dff`, snapshot `5989402`
- 2026-09-27 15:58 CEST — KI-026 registered (poisoned session read as first run); 22/98 — feature `e42d4a9`, snapshot `b4fffae`
- 2026-09-27 16:28 CEST — B-2 + B-6 committed; KI-027/028/029 registered; browser file moved out of the plain suite; 24/98 — feature `dcdf298`, snapshot `9deb2b3`
- 2026-09-27 16:38 CEST — KI-029 fixed: documented-count gate honest again; 1825 passed / 0 failed; 24/98 — feature `7ed0c00`, snapshot `df9d962`
- 2026-09-27 18:15 CEST — C-1 wiring + KI-026 + KI-029 fixed; 5 agents running — feature `949a889`, snapshot `9ac658d`


## Wave 7 (2026-09-27, evening) - three defects fixed, two items advanced but NOT finished

Five agents on deepseek-v4.1-flash, files disjoint, verified by the main worker before commit
(a subagent's "done" is a claim, not a result).

Commits:
- `e10783e` **KI-022 fixed** - one `_connect_args(dsn)` bounds every engine (`db_connect_timeout_seconds`,
  default 5 s). Proof at the artifact level: `scripts/failure_drills.py --report` now prints
  `[honest] database unreachable` where it printed `[LIES]`, and bound=300 against the drill's
  BLACKHOLE_HOST never answers (the pre-fix behaviour). The real hang was in `settings.py`'s anchor
  probe, not `session.py`.
- `5342a49` **KI-024 fixed** - the enrichment suite is offline; 147.27 s -> 0.38 s, and a non-vacuity
  test fails if any pass falls back to a live producer.
- `bcf1d07` **KI-027 fixed** - the Spotify action opens the track (15/15 rows on `/insights`, 0 search
  URLs, checked against each row's own `spotify_uri`).
- `951a23a` **B-7 partial** - theme resolved server-side before first paint (+ a real B-1 defect: the
  light block never applied at all).
- `3e0963f` **I-9 partial** - generated, drift-checked typed Python client; `--check` OK at 73 operations.
- `0c40b66` briefs; `61f99a2` drill record.
- Test isolation: the last three browser tests moved out of `tests/` (KI-028 recurrence - they gated
  only on "something is listening on :8765", so any dev server left up poisoned a sibling's run; that
  is what three agents reported as failures in files they never touched).

Gate: **1988 passed, 10 skipped, 0 failed** - no ignores besides `tests/e2e`, and the formerly
hanging `tests/test_enrichment_pipeline.py` is included.

Not finished, deliberately not ticked:
- **B-7** needs the choice stored on the profile (it is a per-browser cookie today; `base.html`
  already outranks the cookie with a context var, so the remainder is a `sync_state` row plus one
  POST route in `pages.py`) and the unclaimed tokens need contrast work (`--color-text-muted`
  3.06:1 light / 2.51:1 dark, B-1's `--color-accent` 2.48:1).
- **I-9** meets "a test asserts the generated client is current", but its headline is a *frontend*
  contract and the frontend still builds URLs by hand (13 `fetch('/api/...')` in templates, plus
  `chat.js`). The generated client is Python; adopting it in Jinja+vanilla JS needs a decision -
  a TS/JSDoc layer, or restating the item as a Python-side contract.

Campaign: 24/98 = 24.5 % (unchanged - three known issues closed, two items advanced).
- 2026-09-27 18:36 CEST — wave 7: KI-022/024/027 fixed, B-7 + I-9 advanced; gate 1988 passed 0 failed — feature `bcce5a5`, snapshot `e92b0a1`
- 2026-09-27 18:43 CEST — C-1 done (25/98); control verified live; wave 8 agents still running — feature `c22af8d`, snapshot `b118294`


## Wave 8 (2026-09-27, late) - two roadmap items finished, one defect closed

Three agents (B-7 remainder, C-2, KI-023) on deepseek-v4.1-flash, verified before commit: the five
non-e2e test files they named ran for real (289 passed), the contrast table was re-measured from
their own script, and the migration refusal was re-read from their output.

Commits:
- `0d318ca` **B-7 done** - the theme choice is a sync_state row on the profile (plain form POST to
  /theme, read per render, same-origin-only redirect target), and every claimed surface pairing now
  passes AA: light muted 3.06:1 -> 5.11:1, dark muted 2.51:1 -> 5.21:1, light accent 2.48:1 -> 5.21:1.
  One pairing stays below AA and is written down as an exemption, not claimed: dark muted on the
  input surface is the ::placeholder rule in components.css, which the item does not own.
- `6ef0100` **C-2 done** - the stats home, period-aware. artist_affinity is deliberately not read (a
  global rolling matview cannot answer a window - the roadmap's own caveat), the genre query moves off
  NOW() onto the data anchor, every row carries :period_days, and stats_home() reads its window off the
  compiled statement rather than echoing the caller. Live rows per period, 7d/30d equal by data. 78
  tests + 5 Chromium; the /insights wiring is mine and is in this commit.
- `45e7929` **KI-023 closed** - a first run against a populated, unledgered database refuses and names
  --baseline (measured: exit 1 naming 008 and 44 rows), --allow-destructive exists as the explicit
  override, --baseline's latent InvalidRequestError is fixed, and --check-drift now compares live
  against a from-scratch rebuild golden too and fails loudly if it cannot rebuild. After migration 013
  the two schemas agree on 25 tables / 198 columns / 48 constraints / 69 indexes; the one remaining
  difference is a column ordinal, recorded with its reason.
- `e616bd4` lint (my E402 debt from C-1), `498a645` briefs + this log, plus an unused-import fix.

Gate on the committed tree: **2124 passed, 10 skipped, 0 failed** (only tests/e2e ignored); the
deliverable subsets re-run after the commits: 316 passed. `ruff check src scripts tests` clean.

Caveats recorded rather than smoothed over:
- **B-7's cross-device claim has no browser-level proof.** It is unit-level: a POST writes the row and
  a second client with no cookie renders it. A browser test would need the owner's real database and a
  clear-state the row does not have; the first attempt wrote a real row and broke later runs.
- **C-2's /insights route change was mine**, not the agent's (it did not own pages.py); its own test
  pinned the contract, which made it a wiring job.
- **KI-023's ledger rows were written and then deleted** by the agent while demonstrating --baseline;
  the live bookkeeping is back to as-found so the trap stays reproducible. The one irreducible
  difference (conversation_memory.memory_vector's ordinal) is documented, not papered over.
- **History blemish:** `0d318ca` contains C-2's /insights wiring (my attempt to split the shared
  pages.py produced an invalid intermediate, which the next commit corrected). HEAD is the truth; the
  tree at every commit after `6ef0100` is green.

Campaign: **27/98 = 27.6 %**.
- 2026-09-27 19:14 CEST — wave 8: B-7 + C-2 done, KI-023 closed (27/98); gate 2124 passed 0 failed — feature `67128d8`, snapshot `192e7d7`

## Wave 9 & 30% Milestone (2026-09-27, night) — three items + one defect closed, 30% reached

Delivered, verified and committed:
- `633930c` **KI-025 closed** — service worker served from root `/sw.js` via dedicated route in `main.py`
  with `Service-Worker-Allowed: /` and `Cache-Control: no-cache`. `base.html` registers `/sw.js` and
  unregisters legacy `/static/sw.js`. Cache bumped to v2. 32 unit + 5 Playwright tests passed.
- `5f11678` **C-3 done** — Mood map: energy × valence with named quadrant counts (Happy, Angry, Sad, Chill)
  computed in SQL, explicit denominator stating excluded tracks lacking audio features (363 on live).
  Tappable quadrant filtering, period selector integrated. 57 unit/live + 6 Playwright tests passed.
- `8d31a7d` **I-12 done** — Streaming lifecycle: heartbeats every 15s (configurable), client-abort handling
  with socket disconnection detection, connection accounting registry visible on `/api/system/status`,
  and 3600s Cloud Run ceiling clamp (default 3300s). 27 tests passed.
- `ff10929` **C-4 done** — Genre bars with period applied. Proved ranking changes on real data across periods
  (30d leads with emo/pop punk, 1y leads with darkwave, all-time leads with underground hip hop). Bar widths
  proportional to peak (100% top). 6 tests in `tests/test_genre_bars.py` passed.
- `11846` **30% Milestone Report sent to Telegram** (@hermes_jofc7qdtpet4cp3j_bot to chat 980200810).

Full offline gate: **2223 passed, 10 skipped, 0 failed**. `ruff check` clean repo-wide.
Campaign: **30/98 = 30.6%**.
- 2026-09-27 21:45 CEST — 30% milestone reported to Telegram (msg 11846); C-4 landed; 30/98 (30.6%) — feature `ff10929`, snapshot `476a109`
- 2026-09-27 22:00 CEST — C-7 landed; 31/98 (31.6%); iteration budget increased to 500 — feature `6d1d494`, snapshot `d2d2766`
- 2026-09-28 06:05 CEST — wave 11 landed (C-8, E-9, G-7, A-11, I-13, B-8) plus the C-7 stub fix and the C-8 live-test engine fix; 38/98 (38.8%); offline gate 2542 passed with one order-sensitive live test since fixed — feature `f663ee3`
- 2026-09-28 06:25 CEST — 40% milestone reported (msg 1892); E-10 (bcff318) and H-2 (a8f4607) cherry-picked from their worktrees; 40/98 (40.8%); campaign target set to 100% (AGENTIC_TARGET_PCT)
- 2026-09-28 06:25 CEST — environment trap: the terminal session is shared with wave children, so a child left PYTHONPATH=<worktree>/src in it and bare `uv run pytest` in the main checkout silently tested another tree; pin PYTHONPATH on every command

## Close-out: wave 12/13 review, finish, commit, pause (2026-09-28, morning)

The Hermes session died twice under this campaign (a segfault inside a spawned
`pytest`, which takes the agent process with it).  The campaign state is on disk,
so nothing was lost: this section is the review that followed, and the campaign is
now **paused by flag** (`ops/agentic/state/PAUSE`).

Landed and reviewed this wave — each verified in its own worktree, then
cherry-picked onto `feat/personalization-learning-loop`:

- **E-10** `bcff318`, **H-2** `a8f4607` — the deep-link builder and the ingest-health
  banner (verified 101 + 47).
- **C-5** `569b6a9`, **G-4** `7afbdd3`, **H-6** `93f6166` — playback history, the weekly
  digest job + page, the cost line (verified 140 + 256 + 139).
- **I-3** `0967ef3`, **I-6** `59d8ceb` — property tests with a coverage floor, pinned
  images with a pool derivation (90 + 97).
- **H-8** `a52e854`, **E-11** `1663cd0` — cost guardrails (alerts at 50/80/100 %, a
  spend brake that fails open, `spotify-ai cost`, `GET /api/system/cost`) and the
  endpoint-disposition sweep with its anti-recurrence guard.
- **D-1** `5262252`, **F-9** `897fa4e`-class, **F-11** `496f67f` — the library grid,
  memory write-back with provenance, and the memory page's journal.  D-1 and F-11
  are the two whose children were killed by the crash; both were **finished here**
  (see below).

Merge decisions worth recording, because each kept both sides' real work:

- `base.html` / `test_tab_nav.py`: the Library tab keeps D-1's `/library` href *and*
  C-5's `/history` in its path list.  The page ratchet moved 14 → **16**: this wave
  added `/history`, `/digest` and `/library`, and the comment now names all three.
- `analytics/schemas.py`: D-1's change was purely additive (114 insertions, no
  deletions), so HEAD's file took the append rather than a marker strip — the
  conflicting hunk cut through class bodies and a strip would have produced an
  invalid module.
- `api_client/generated.py`: three items each merged a header counting only their own
  branch's paths.  Regenerated from the assembled app instead (`78 paths /
  81 operations`), which is what the file's own docstring demands.
- F-11's page test asserted `"outside the last 3 nights"` as a contiguous string
  while the template wrapped that sentence; the template now emits it on one line.

Finishing work done here (children killed mid-edit): F-9's last commit was
uncommitted in its worktree (the named ingest source plus two ratchet tests) and
F-11's was a 3-file in-flight edit whose own test failed; both were completed,
re-run green in their worktrees, and committed there before the cherry-pick.

Three integration ratchets fired only once the wave was assembled — a ratchet is
written against a tree, and the tree moved.  All three are fixed in `8f38aeb`:
property tests for the seven builders D-1/C-5/F-9 added (I-3's ratchet), the pool
test's fixture (I-6 — it cleared the exported pair but not the checkout's `.env`,
so the CLI saw the pinned 5/5), and `GET /api/system/cost` joining E-11's
disposition record.

A fourth failure the full gate found, and the only one that was the *application's*
rather than a test's: `tests/test_digest_page.py`'s live round trip failed in the
suite and passed alone (`'66 plays' in html` — the page rendered its shell with an
empty `<main>`).  The cause is in the lifespan, not the test: the engine is
module-level, so the connection a previous `TestClient`'s event loop pooled is
reused by the next app's startup probe, raises "attached to a different loop", and
`app.state.db_available` stays `False` — every page then renders the
`db_offline` banner for a database that is perfectly reachable.  `tests/test_web_pages.py`
before `tests/test_digest_page.py` reproduces it in 15 s.  `main.py` now disposes the
pool before probing (a no-op in production, where the pool is empty at boot).

Environment traps found while doing this, worth knowing before the next wave:

- The terminal session is **shared with the children**: a child left
  `PYTHONPATH=<worktree>/src` and a pinned `DB_POOL_SIZE`/`DB_MAX_OVERFLOW` pair
  exported in it.  Every command from here on pins `PYTHONPATH` and unsets the pair.
- Worktrees do **not** get the main checkout's untracked `.env`, so their live tests
  cannot authenticate; each worktree now has a symlink to it (alongside `.venv`).
- The Cloud SQL proxy dies with the session (it was a child of it).  Its restart
  command is in the runbook, and a dead proxy is what a "live" test failing with
  `password authentication failed` or `Connect call failed` actually means.
- A stale `driver.lock` from the previous session blocks a future run; it was
  cleared.  `AGENTIC_TARGET_PCT=100` is now exported from `~/.bashrc`, so the goal
  survives the driver's own default of 60.

Still open, deliberately not built during the pause:

- **H-8 → G-4 hook**: the guardrail's `digest_cost_section()` is not attached to the
  weekly digest's cost section.  Both items are now on one branch, so the deferral's
  reason is gone; it is a small, deliberate follow-up (`digest line` is already the
  right shape — it is what `spotify-ai cost` prints).
- B-8's two moderate axe rules (`region` on `/` and `/dashboard`, `heading-order` on
  four pages), the deployed-half checks for every item, and the owner-only items
  A-5, A-9, A-13, I-2.
- 2026-09-28 12:19 CEST — wave 15 dispatched: 10 parallel subagents (deepseek-v4.1) in per-item worktrees — B-4 C-6 C-14 D-2 E-1 F-13 G-6 H-1 I-1 I-10; ruff-format gate fixed and pushed to GitLab so the pipeline can reach pytest/e2e — feature `8382281`, snapshot `4f3ae91`

## 2026-09-28 15:53 CEST — campaign resumed after the 13:31 crash; wave 16 re-dispatched

The 2026-09-28 13:31 crash had two halves, and both are identified rather than guessed:

- **The provider.** `opencode-go` returned `APIConnectionError` / `httpx.ConnectError` at 13:31–13:32
  (`~/.hermes/logs/errors.log`), and the Hermes gateway process that owned the wave-16 children exited
  **UNCLEANLY** at 13:32:56. The ten children were its descendants, so they died with it — all ten
  worktrees sat at the base SHA `7abd6d4` with zero commits. A separate name-resolution failure
  (`Failed to resolve 'oauth2.googleapis.com'`) appears at 15:31; DNS and `opencode.ai` answer normally
  now (measured: `curl https://opencode.ai` → 200 in 0.71 s).
- **What survived.** Wave 15's ten items are all committed on `feat/personalization-learning-loop`
  (`B-4 1894903`, `C-6 f42dc0c`, `C-14 766e917`, `D-2 7abd6d4`, `E-1 5543bb7`, `F-13 f2dea73`,
  `G-6 9262279`, `H-1 cb33b15`, `I-1 09f6fb1`, `I-10 6c3ce38`). The ledger had never been told, so
  `plan.json`/`status.json` were stale by ten items; both are corrected here — the campaign is
  **60/98 workable (61.2 %)**, not 50/98.

Resumed, in this order: the Cloud SQL proxy restarted first (it had died with the session, and a dead
proxy is what a "live test failing with `password authentication failed`" actually means — verified:
PostgreSQL 17.11, 271,650 plays); then wave 16 re-dispatched as ten parallel children into the same
worktrees and the same briefs; then, while they run, the red GitLab pipeline.

**The red pipeline, diagnosed and fixed (`c10acd5`).** Pipeline `2889455016` (ref `wip/F-5`, sha
`7abd6d4`) reported `42 failed, 3557 passed, 27 errors`, and every failure had one cause that is not in
the application: **GitLab gives project/group CI/CD variables higher precedence than a job's own
`variables:` block**, which is the reverse of what `.gitlab-ci.yml` assumed. The project carries
`CLOUD_PROVIDER=google` plus a masked `GCP_HOST=127.0.0.1` and `GCP_PASSWORD`, so the job built a
*Google* DSN at the loopback where GitLab publishes the `pgvector` service — async paths reached an
**unseeded** database (`relation "listening_history" does not exist`) and sync paths, built through the
Google branch, got `Connection refused`. `scripts/ci_test_env.sh` (new) now pins the whole test
environment with runtime `export`s — the only mechanism that beats an ambient CI variable — matching
`.github/workflows/tests.yml`'s `env:` block exactly, including `RDS_HOST=localhost` so the live smoke
suite skips for the reason it documents. Sourcing it also applies the repository's own migrations to
the empty service database, because the selection's DB-backed tests assert against the schema; the
GitHub pytest job got the same step so the two runners stay in parity
(`scripts/ci_gate_contract.py` → `RESULT: PASS`, gate commands unchanged; 31/31 contract tests green).

**Still unverified at the time of writing:** whether the new pipeline is green (pushed as `c10acd5`;
the run is the measurement, not a projection), whether Duo's Code Review flow reviews the merge
request, and every one of the ten children's claims until their branches are cherry-picked and the full
suite runs serially here.

## 2026-09-28 19:55 CEST — resumed; the wave-16 branches integrated, the wave-17 four dispatched

**What "opencode-go stopped handling the request" actually was, measured.** The endpoint answers:
`https://opencode.ai/zen/go/v1/chat/completions` with the key from
`~/.local/share/opencode/auth.json` returns **HTTP 400 `MissingSessionID`** — `"Request is missing
x-opencode-session and cannot be routed efficiently"` — for both `deepseek-v4.1-flash` and
`glm-5.3-flash` when called with curl. The CLI sends that header; a bare API call does not. So the
provider was up (`https://opencode.ai/zen/v1/models` → 200 in 0.61 s) while anything that talked to it
*without* the CLI's session header got a 400, and a session that tears down mid-flight leaves exactly
the 13:31 signature the previous entry recorded. The throughput ceiling is the other half: ten
concurrent children on one session is what the owner measured as throttle.

**The tree was mid-cherry-pick and nobody knew.** `git status` showed `CHERRY_PICK_HEAD` set with
`src/spotify_ai/db/queries.py` and `tests/test_queries_property.py` unmerged — the D-4 sequence
(`f6e3f43`, `4a82996`, `b1a4dec`) had been interrupted after its first commit. D-4 is now landed
(`b8872f9`, `62836ee`, `44278c3`), then C-12 (`f06cecd`, `68d1e92`, `cfc6079`, `f68d995`) and C-13
(`9e50207`, `b13192f`, `b14bda2`, `9a651e4`, `eb832cb`, `b47a97f`, `f3cd32d`). C-10 and F-5 were
already on the branch from an earlier pass, so all four wave-16 branches are now in.

**Four defects the assembly exposed, all fixed and all measured:**

1. **The ratchet fired, as the skill predicts.** E-2's four builders (`similar_seed`, `similar_tracks`,
   `most_played_seed_tracks`, `vibe_vector_coverage`) have their behaviour tests in
   `tests/test_similar_songs.py`, but `tests/test_queries_property.py`'s completeness ratchet scans
   *that* module for each builder's call — so the merged tree was red (2 failed) while E-2's own tree
   was green. `96a744a` adds the property tests and registers the two seed-shaped builders among the
   argument-requiring ones: **194 passed**.
2. **A cross-item name collision that would have been a runtime `TypeError`.** C-12's
   `year_in_review()` calls `year_review.window_label(year)`, but C-11 landed
   `def window_label(start, end)` into the *same module*, which shadows the import; both call sites
   passed a single `int`. Aliased to `year_window_label`. This is the class of defect a per-item
   worktree cannot see.
3. **A cherry-pick anchor that landed inside a model.** C-12's 106 schema lines went in *inside*
   `LibraryPlaylist`'s body, stripping its fields; every page rendering a library card raised and the
   response was a bare `Internal Server Error` — 56 failures across `tests/test_track_filters.py`.
   Fixed in `b619103`; `test_track_filters` 49 passed, `test_library_grid` 38, `test_year_review` 95.
4. **`ruff format --check` was still red in CI**, on the two files whose formatting fix was left
   uncommitted here — the local `--check` was reading the working tree, not the pushed commit.

**Wave 17 dispatched as four, not ten.** `D-5` (playlist merge/split/order/shuffle/dedupe), `E-4`
(explore genres), `E-6` (releases), `D-10` (covers) — one item, one worktree, one brief
(`ops/agentic/briefs/w17-*.md`), all four in ONE `delegate_task` call so they run concurrently. The
children were created from `96a744a`, i.e. *before* the `schemas.py` fix, so each was steered with the
measured fact and `git cherry-pick b619103` rather than left to rediscover it.

**GitLab Duo is the reviewer, not a decoration.** `duoWorkflowStatusCheck` →
`enabled: true, foundationalFlowsEnabled: true, remoteFlowsEnabled: true`; 19 catalog items are
configured; MR !1's notes show a Duo review per push (17:37Z "found nothing to comment on", and a
review session opened at 17:50Z for `b619103`). Its two earlier findings are fixed (CI pg16→pg17,
one owner for the bootstrap→migrate pair); three remain open and are recorded in `docs/ci.md`,
including the honest one: **Duo reports the MR diff as truncated**, so "Duo reviewed the MR" is a
weaker claim than it sounds and shrinking the diff is the fix.

**Still unverified:** each of the four children's claims until its branch is cherry-picked and the
offline suite runs serially here (it cannot be trusted while four children share the cloud database —
two runs during dispatch segfaulted in `markupsafe._speedups` under that load and one hit the 180 s
pytest timeout, and both files pass in isolation).

## 2026-09-28 22:05 CEST — wave 18 dispatched as **two**, and the red pipeline was part real

**Why two.** Ten children killed the provider. `errors.log` holds 33 `error_type=APIConnectionError`
lines, and in the crash window they arrive one every ~25 s (13:31:53 → 13:43:28) while ten
`_chat_run_agent` threads are in flight; the `429`s cluster where concurrency was high (15:25–15:26Z,
then again 20:25–21:23Z while wave 17's four children ran). Two is the shape that keeps the provider
healthy; four is the most this host has sustained without a 429, and ten is measured to fail.

**The provider itself was checked, not assumed.** `curl` against `https://opencode.ai/zen/go/v1`
returns **400 `MissingSessionID`** with no `x-opencode-session` header and **200** with one, and
OpenCode's own docs now say every request must carry a stable session id. The installed build
(`v0.21.4+…g6d42313`, `agent/opencode_affinity.py`) already sends it — `OPENCODE_SESSION_HEADER`
plus `opencode_session_headers()` — so nothing needed changing, and the header is *not* what broke
the campaign. The 13:31 and 15:23 failures are the ten-way storm, not a missing header. Verified
read-only; no credential was touched and no key was printed.

**Infrastructure was down and is up again.** No listener on 5432: the Cloud SQL proxy had died with
the crashed session. Restarted as a tracked process; `select version()` reports **PostgreSQL
17.11**, `listening_history` **271,676** plays. The wave-17 children had been running against a
dead proxy at the end, which is why several of their live assertions never ran.

**Wave 17's four children all died mid-item; their work was salvaged and left unintegrated.**
`wip/D-5`, `wip/E-4`, `wip/E-6`, `wip/D-10` each carry two commits — the `b619103` cherry-pick (the
same patch as `HEAD`'s, so cherry-picking the salvage commit alone will not conflict in
`analytics/schemas.py`) plus a `wip(ID): salvage the interrupted work` commit holding 987–1,656
lines of implementation. None of it is tested, wired or marked done. **Wave 18** therefore dispatches
**D-5** and **E-4** — the two with the most complete salvage — as two children on their existing
worktrees, with `ops/agentic/briefs/w18-*.md` carrying a *what already exists in your worktree*
section so the child finishes ~1,200 lines instead of rewriting them.

**Nine of the pipeline's 80 failures are real defects, not CI's environment — fixed in `95e5c21`.**
The classification came from running the suspects on this tree against the live database: the
live-data assertions do fail differently, but these nine fail here too, and each was left behind by
an item that landed *after* the file it broke.

1. `src/spotify_ai/api_client/generated.py` was one generation behind the app: C-10's
   `GET /api/insights/session` was in `create_app().openapi()` and missing from the checked-in
   client, so the freshness gate (6 tests) was right. Regenerated through the generator — 78 paths /
   81 operations → **79 / 82**, `--check` now says `is current`. Never hand-edited.
2. `tests/test_system_routes.py` patched `system_routes.global_query_cache`, which I-10's flush no
   longer consults (it goes through `caching.invalidate_all` so the button and the registry cannot
   disagree about what "flush" means). Two tests were watching a collaborator the route had stopped
   using and read `0` against their own `5`. They now patch the real one and assert the documented
   shape (`cleared_entries` as the total, `cleared_by_cache`, `generation`).
3. `tests/test_action_row.py` asserted the literal `"import track_actions with context"`;
   `insights.html` imports `track_actions, chart_provenance with context`. The macro *was* shared —
   the assertion was over-literal, so it now parses the import and asserts the rule it exists for.

`87 passed, 0 failed` over the three files (`uv run --no-sync pytest`, `.venv/bin` on `PATH` — the
api-client tests shell out to `ruff`, so a bare `.venv/bin/python -m pytest` reads 4 failures that
are purely missing-`PATH` noise; measured both ways).

**Two honest corrections to the campaign's own record.** (1) The "Verification baseline: 1407
passed, 0 failed" at the top of this file is **stale** — nine tests were failing on this tree before
this session, hidden by the delta-against-base method every `PROGRESS.md` entry uses ("this item adds
no failure"). The delta method is sound for attributing a regression and blind to a standing one.
(2) The remaining ~71 pipeline failures are the CI environment: a schema-only service database with
no live data (`test_*_live.py`, `TestLive*`, ~55 tests), no browser for `test_deploy_smoke_assertions`
and the `e2e` job's sync-Playwright-inside-a-loop errors, no `trivy` in the image, and the pgvector
`typmod` difference (10 vs 11) that makes the recorded schema hash un-matchable in CI. Making those
green — either a seeded service database or a `live` marker the unit gate deselects — is what **I-2**
owns, and it is now the largest single blocker left.

**GitLab.** Mirrored with `bin/spotify-gitlab-sync.sh` (**rc=0**, `gitlab master == github master`),
MR !1 carries the new commit. `glab duo cli` was installed (**v9.25.0**) and driven headless —
`glab duo cli --yes run --workflow-type chat --goal …` — for an independent pass over `95e5c21` and
over the failure taxonomy above; its report lands in
`/home/hoffe/.hermes/cache/scratch/duo_review.txt`. Duo's standing complaint about MR !1 is
unchanged and still true: it sees ~7.6 % of a 165-commit diff, so its review of *this* commit is the
first one in the campaign that is not a sample.

**Still unverified.** Every claim the two children make, until `wip/D-5` and `wip/E-4` are
cherry-picked here and the suite runs serially. Both items append to `src/spotify_ai/db/queries.py`,
so that integration is expected to conflict and will be resolved hunk by hunk. Nothing was deployed;
`A-5`/`A-9`/`A-13`/`I-2` remain owner-gated.


## Wave 20 — resumed 2026-09-28T21:02:38Z: two children on the salvaged items, and GitLab's real state

**Why the previous session "lost" the provider.** It did not lose it to a bad model or a missing
header. Ten parallel children on one OpenCode Go key is the measured failure shape — the campaign's
own record already says so (2 is the shape that keeps the provider healthy, 4 is the ceiling this
host has sustained, 10 fails). The provider is healthy right now: `https://opencode.ai/zen/go/v1`
returns **200** both with and without an `x-opencode-session` header, so the earlier
`APIConnectionError` storm was load, not auth. Wave 20 therefore dispatches **exactly two** children.

**Where the campaign actually stands.** `ops/agentic/state/plan.json` was stale by two items: the
wave-18 children finished **D-5** (`48682d8`, the studio editing block) and **E-4** (`c53eb81`, explore
genres), and both are on `feat/personalization-learning-loop` with their test files
(`tests/test_playlist_studio.py`, `tests/test_genre_explore.py`, `tests/test_genre_bars.py`,
`tests/test_genre_provenance_service.py`). The record is corrected: **72/102 = 70.6 %**, target 60 %.

**Orchestrator baseline before dispatch** — the four D-5/E-4 test files plus the property ratchet,
run in the main checkout:
`403 passed, 0 warnings, 0 failed in 125.16s`. Green. The two wave-19 children had never been
verified, so this is the first green reading that covers their work.

**Wave 20 = the two items wave 19 dropped.** Both wave-19 children (D-10, E-6) were killed mid-item
by the 2026-09-28 host crash. Their salvage is on their own branches and is substantial — `wip/D-10`
carries `7defa38` (652 lines: the covers store, migration `015_playlist_covers.sql` + rollback, the
`PlaylistCover` model with its check constraint, the `web/covers.py` renderer) and `wip/E-6` carries
`88bcd5f` (881 lines: `services/releases.py` and ~317 lines of builders in `db/queries.py`). Neither
has a test file and neither is reachable from a page or a route. Both worktrees are clean and import
from their own `src/` (`PYTHONPATH=$PWD/src` verified), their `.env` and `.venv` symlinks are in
place, and the Cloud SQL proxy is listening on 127.0.0.1:5432 (PostgreSQL 17.11). The wave-19 briefs
were copied in as `BRIEF.md` — they are untracked in the main checkout, so they do **not** propagate
to a worktree on their own; that is a gap worth remembering for every future wave.

**The discovery that changes I-2: GitLab CI has never run this repository's tests.** Every job in
every recent pipeline on `spotrecaps-group/spotify-ai` — `ruff-check`, `ruff-format`, `pytest`,
`e2e` — fails with `ci_quota_exceeded`, checked on pipelines `2891021182`, `2890985515` and
`2890953885`. Not one assertion has ever executed on a GitLab runner. Combined with GitHub Actions
being refused before its first step over a $0 budget (KI-013), the repository has **no working
remote CI at all**, and `scripts/ci.sh` — which the campaign already treats as the local authority —
is not a workaround, it is the only gate that exists. The `-m "not live"` deselection gap that
GitLab Duo reports for `.gitlab-ci.yml` (`pytest` runs `--ignore=tests/e2e --ignore=smoke` with no
marker selection, so every `@pytest.mark.live` test runs against the empty service database) is
therefore real but currently unobservable: fixing it changes nothing until minutes exist. It is
recorded, not fixed, and it belongs to I-2.

**GitLab Duo: consulted, and two of its three verdicts are wrong.** `glab duo cli` (v9.25.0, driven
headless) reviewed `95e5c21` last session; its report is
`/home/hoffe/.hermes/cache/scratch/duo_review.txt`. Its findings were re-derived against a live,
seeded tree this session rather than trusted:

- `tests/test_action_row.py:26` carries `from __future__ import annotations`, which AGENTS.md line 69
  forbids — **true**, but not this commit's doing and not one file's problem: **37 files** under
  `src/` and `tests/` carry it. The rule is unenforced; the honest fix is a ruff rule (`FA100`), not a
  37-file sweep inside a feature wave. Recorded.
- `tests/test_db_timeouts.py` + `tests/test_failure_drills.py` "assert degradation when the DB is
  down, but the DB is up, so they are real defects that fail on any tree with a database" — **false**.
  Measured here, database up and seeded: `16 passed in 30.34s`. They bring their own RFC 5737
  blackhole and their own subprocess; they do not care what CI's database is doing.
- `tests/test_digest_page.py` + `tests/test_weekly_digest.py` "skip only on connection error, so they
  fail on a schema-only database" — **false on a seeded tree**. Measured: `43 passed in 12.82s`.

Duo is useful as an independent reader of a *diff*; its environment taxonomy is not evidence and must
be measured before it is recorded. Two of its three "real defect" verdicts did not survive contact
with the suite.

**Still open, and still the owner's.** `A-5` (redeploy from the branch), `A-9` (log-based alerts),
`A-13` (cold start) and `I-2` (green run + master as truth) are unchanged and blocked on the owner.
Nothing was deployed and nothing was pushed this wave; the two children commit to `wip/D-10` and
`wip/E-6` only.


## Wave 20 continued — 2026-09-28T22:13:43Z: D-10 landed, Duo reviewed it, and a standing red gate found

**D-10 is landed and verified.** The child finished the wave-19 salvage and made three commits on top
of it; all four cherry-picked onto `feat/personalization-learning-loop` with **no conflicts**:
`41a577c` (the salvage — covers store, migration 015, the `PlaylistCover` model, the renderer),
`1fd36a7` (the picker route + `playlist_cover.html`), `d375bef` (`tests/test_playlist_covers.py`,
1254 lines), `da67c2c` (the AI-cover deferral in `docs/image-inspiration-inventory.md`). Verified
here: **342 passed, 0 failed** over the covers tests plus the six files its `pages.py` change could
break. Campaign is **73/102 = 71.6 %**.

**The one test that failed first was the infrastructure, not the code.** `test_a_playlist_that_is_not_there_is_a_404`
read `200 == 404`. The cause was the **Cloud SQL proxy wedged**: 36 sockets stuck in `CLOSE-WAIT`,
every connect timing out after 5 s, and the route deliberately answers 200 rather than 404 when a read
*failed* ("a database that could not be asked is not proof that a playlist is gone"). The proxy was
killed and restarted (271,676 rows in 0.93 s afterwards) and the test passes in 1.59 s. **This is the
second wave this campaign has had poisoned by a dead proxy.** Any live-test failure must be checked
against a bare `select 1` before it is recorded as a defect.

**GitLab Duo reviewed the change — and this time it was worth reading.** Its four findings on
`c53eb81..ae1b503`, each re-derived here rather than taken on its word:

1. `reset_playlist_cover` (`pages.py:1755`) discards `clear_cover`'s bool, so a playlist with no row
   is told its cover was reset. **Code-accurate.** On *this* database the observed answer is
   `store-unavailable`, because the live DB has **no `covers` schema** (015 is deliberately
   unapplied) — the wrong-answer path is real only where 015 exists.
2. `choose_album_cover` answers `not-candidate` for a playlist that does not exist. **Confirmed by
   measurement:** `POST /playlist/987654/cover/album` → `303` → `?result=not-candidate`.
3. `_cover_picker_state` reads the stored choice twice on the error path — Duo itself said the logic
   is correct and it is: recorded as fragility, not a defect.
4. `ck_playlist_covers_source_shape`'s `album` branch constrains `image_data`/`image_mime` but not
   `image_bytes`. **Confirmed by reading the SQL** — an invariant the constraint documents but does
   not enforce, unreachable through the application.

All four are reachable only by crafting a request; the picker page itself 404s correctly for a missing
playlist (measured). Recorded as **KI-030**, owned by D-10's row in the roadmap. Duo's honesty was
better this run too: it listed six things it explicitly could **not** verify rather than guessing.
Its earlier environment taxonomy is still the reason every claim gets measured.

**A standing red gate nobody had recorded.** `tests/test_doc_freshness.py` reads **22 failed, 114
passed** on this tree, and it is not activity noise and not caused by this session's edits — the
documented counters have fallen behind the database:

| Claim | Documents say | Database has | Where |
|---|---|---|---|
| plays | 271,618 | **271,676** | README.md:22,246,268 · ROADMAP.md:64,124 · known-issues.md:230 |
| tracks | 84,185 | **84,218** | README.md:247,273 · ROADMAP.md:64,68,125,212 · known-issues.md:174,417 · memory-strategy.md:24 |
| played tracks | 54,068 | **54,097** | README.md:247 · ROADMAP.md:64,125 · known-issues.md:179 |
| featureless played | 362 | **390** | README.md:250,284 · ROADMAP.md:147,367 · known-issues.md:416 |
| dataset end | 2026-09-27 | **2026-09-28** | README.md:246 |

This is the same class the previous session's "honest correction" warned about — a standing failure
hidden by the delta-against-base method every `PROGRESS.md` entry uses. It is **not fixed here**: it
is a mechanical refresh of 22 claims across four documents, it belongs to **I-4**, and folding it into
D-10's commit would conflate two unrelated changes. It is recorded so the next green-run claim cannot
quietly exclude it. `scripts/check_doc_refs.py` itself reports **PASS** (after KI-030 was given an
owner — the gate refuses a register entry no roadmap item cites).

**Pushed.** `gitlab` and `origin` both at `ae1b503`, MR !1 head matches. Nothing deployed; the app
runs locally on **http://localhost:8765** (and **http://100.119.23.61:8765** over the tailnet) against
the live database.


## Wave 21 — 2026-09-29T00:02:56Z: five items landed, and the suite measured against a base

**Landed (78/102 = 76.5 %), pushed to gitlab and origin at `95756fa`:** `80da0b9` E-6 (ported, not
cherry-picked), `42b4463`+`a0e2aea` D-7, `c73e4c7` E-5, `64b0d2c`+`8c95218` D-3, `f80fde7` D-8, and
`95756fa` the integration repair.

**Every conflict was resolved by hand, and the dangerous pattern is now understood.** The registries —
`sw.js` `OFFLINE_SURFACES`, `surfaces.py` `SURFACES`, both test ratchets — each had two sides adding
their own entry, which is safe to keep both of. The trap is a file where two constructs share ONE
closing line: `schemas.py` had two classes whose docstrings both closed on the same `"""`, and
`test_offline_states.py` two nested dict entries sharing seven closing lines. A keep-both resolution
there emits one closer for two constructs — **it compiles**, and `py_compile` alone passed on a wrong
resolution three times in this session. What caught it: counting route decorators (59 → 62, exactly
D-8's three routes), counting registrations, and reading the shared segment before splitting it.
Two earlier attempts are recorded in the transcript: one duplicated an entire module tail while
compiling cleanly, one left `SURFACES` with an unmatched `)`.

**Two verification gaps the children's own runs missed.** D-3 shipped `create_similar_source_tracks`
and `create_similar_candidates` with no property tests, so the ratchet was red; its report claimed
"1245 passed, 0 failed over my tests plus every module I touched" and that file was not among them.
D-8's `playlist_export_rows` registry entry and its import were lost when its duplicate copy of E-6's
test class was dropped in the merge. Both fixed in `95756fa`; the ratchet reads **232 passed**.

**The full suite cannot be run as one process on this host, and that predates this wave.** It
segfaults (exit 139) at garbage-collection time — once mid-test in `test_analytics_service.py`, once
during collection, once on the first 28 files. Measured against the pre-wave base `3ab11c8` in a
throwaway worktree, with the same file set: **the base segfaults on all three attempts too**, and its
first-28-file chunk gives **the same 4 failed and 16 errors** the current tree gives. So the crash and
those 20 results are the environment, not the wave. Run in six chunks the current tree reads: chunk 1
4 failed / 956 passed / 16 errors (identical at base; the wave adds ~93 passing tests), chunk 2
**22 failed** (the `test_doc_freshness.py` counters, I-4's), chunk 3 641 passed clean, chunk 5 1 failed
that does not reproduce on a re-run, and chunks 4 and 6 crashed — chunk 4 re-run clean at **856
passed, 3 skipped**. Net: no failure is attributable to this wave, and the standing red remains the 22
documented counters.

**GitLab Duo's first review of this wave failed on a server-side session conflict** ("GitLab Duo is
already responding to this chat in another tab"), not on the diff: no local duo process existed, the
collision was GitLab's own session state, and the run aborted with exit 1 after 4673 log lines. A
retry was launched. Its one partial observation was checked and is a false alarm: `services/unknown.py`
uses the slug `unknown` while `surfaces.py` and `sw.js` register `unknown-tracks` — but those are two
different registries with different naming conventions, exactly as E-4 has hub slug `genres` and
surface `genre-explore`. The retry's brief says so explicitly so it does not re-report it.


## Wave 22 close-out, and what GitLab Duo found in it — 2026-09-29 (continuation session)

**Wave 22 was landed but not recorded.** E-7, E-8, F-1, F-4, F-7 and G-3 are committed on the
feature branch and pushed (`a946d02`), yet `ops/agentic/state/worklog.json` held no entry for any of
them, so the campaign read **78/102** while the tree already held **84/102**. Recorded in this session:
**84/98 workable = 85.7 %**. The state directory is gitignored, so that accounting lives on this host
and not in the repository — a wave that lands without its `worklog.json` entry is invisible to the
next session's arithmetic.

**The assembled tree found one gap G-3's own run could not.** `setlist_catalogue_candidates` shipped
with no property tests and no `BUILDERS_REQUIRING_ARGUMENTS` entry, so `tests/test_queries_property.py`
read **2 failed** on the assembled tree while G-3's own run was green — the wave-21 D-3 pattern a
second time, which is why the ratchet exists. Repaired in `8ad121d`; the ratchet reads **251 passed**.
The other two failures in that run were not the tree's: a live page test that passes alone (load), and
nothing else.

**GitLab Duo's review of wave 22 did finish** — the previous session's retry wrote **797 KB** to
`/home/hoffe/.hermes/cache/scratch/duo_review_w22.txt` and produced three findings. Each was
re-derived against the code rather than taken on trust, and **two are false positives**:

| Finding | Verdict |
|---|---|
| `except TypeError, ValueError:` in `mood_dj.py` / `lrclib.py` is Python-2 syntax that catches only `TypeError` | **WRONG.** PEP 758 (Python 3.14) makes the parenthesised-free tuple clause legal and equivalent; verified on the project interpreter (**3.14.0**): `int('x')` under that exact clause is caught. The form is also the house style at **11 pre-existing call sites**, none of them wave-22 code, so churning the two it named would be reformatting files the wave never touched. No change. |
| `setlist_catalogue_candidates` compares `lower(btrim(name))` against a key that `normalize_name` NFKC-folds, casefolds and **apostrophe-folds** | **REAL, and fixed.** The statement folds nothing, so a row tagged `Don’t` (U+2019) was not reachable by the folded key `don't`. Measured on the live library: **331 of 84,230** track names and **12 of 19,654** artist names have a `casefold` form that differs from their `lower` one, overwhelmingly for this reason. |
| `rebuild.py`'s `feedback_rows` INNER JOIN silently drops feedback for deleted tracks | **NOT REACHABLE.** `app_feedback.track_id` is `REFERENCES tracks(id) ON DELETE SET NULL`, so a deleted track nulls the column, and the query already filters `track_id IS NOT NULL` on purpose. Live check: **0** orphaned rows of 125 carrying a `track_id`. The INNER JOIN is redundant, not lossy. No change. |

**The F-2 fix (`_sql_spellings`, this session's second repair commit).** Every artist, title and prefix
key is now sent in the spellings the statement can actually see: the folded key *plus* one per
apostrophe character that fold knows about (derived from `_APOSTROPHES`, so the two tables cannot
drift). The statement stays a superset and every decision stays in Python, where both sides go through
`normalize_name`. **Honest scope:** the *mechanism* touches 331 names, but naming an artist usually hid
it — that branch fetched the row anyway. The reachable miss is a **title-only line**, and only where
the statement's title branch is the way in; the live test therefore asserts the statement's own
contract (the folded key alone does not reach the U+2019-tagged row 520; the shipped key list does)
rather than a matcher outcome, because a title-only line needs a *unique* title match and this title is
held six times over. Verified failing before the fix (`520 not in {599, 4912, 7983, 36203, 70394}`) and
passing after, with `tests/test_setlist_creator.py` at **58 passed**.

**Wave 23 dispatched: six items, one worktree and one branch each** — D-9, F-12, F-2, F-3, G-1, H-9 —
from base `66c4e18`, with the wave-23 briefs' hand-written notes restored after a re-run of
`roadmap_wave_worktrees.py` had stripped them. Two things were corrected at dispatch: the briefs all
claimed "019 is reserved for you", which collides at cherry-pick time, so each item was given its own
number (**018** D-9, **019** F-12, **020** G-1, **021** H-9, **022** F-2, **023** F-3); and each child
was told the I-3 ratchet is the one that bites. Six children, not ten — ten throttles the provider into
fallback models.

**One environment observation worth keeping.** With six children testing at once the Cloud SQL Auth
Proxy began failing `psycopg2 ... connection timeout expired`, and `db-g1-small` is a shared-core
instance: parallel live tests are not merely flaky, they can time out the connection itself.

**F-12's child died on a provider rate limit, with nothing committed — and its own summary is not
trustworthy.** `sa-1-e4f54227` ran 2,475 s, then failed with `HTTP 429 ... gpt-4.1-mini in
swedencentral` — the session's model had fallen back to an Azure tier that throttles, which is the
failure mode the six-child cap exists to avoid. It left **no commits** on `wip/F-12` and a
1,100-line uncommitted diff over 16 files (it deletes `scrapers/billboard.py` and
`scrapers/spotify_viral.py`, adds `scrapers/spotify_listeners.py`, rewrites the cultural tests and
the page). **Its worktree is left in place as evidence, deliberately unreviewed and unmerged.**

Its final report says the fork was decided on the measurement that "`cultural_references` held 1 row
and `enrichment_jobs` was empty, matching the register and KI-010" — and *that is false*. The live
table holds **383 rows** (`SELECT count(*) FROM cultural_references`, the same query the gate uses;
365 of them `source_type = 'spotify_listeners'`), and its own transcript shows it reading 366. The
item's first horn — "grows past 100 with provenance" — is therefore at least partly satisfied on row
count already, and the real question is whether those rows' provenance is genuine. A `retire`
decision taken on "1 row" would have deleted a populated surface. F-12 stays **open** and is to be
redone single-agent, re-measuring before choosing.

**It did touch the live database, but only its own rows.** Three `DELETE` statements ran with the
scope `source_type IN ('billboard_chart','pitchfork_bnm') AND extracted_at >= '2026-09-29'` —
"rows this session created with a headline/album title as the artist: 40" (deleted 40), then 17 rows
from a pass it had just run plus one mis-counted ledger row. Every deletion was scoped to rows that
same session wrote; the count is stable at 383 and nothing pre-existing was removed. Worth copying
for the next wave: a child that tests a *writer* against the live database must scope its cleanup by
what it created, and it must say so.


## Wave 23 — 2026-09-29: five of six landed, and the two failures were reporting failures

**Landed (89/98 = 90.8 %, up from 84/98).** Cherry-picked onto
`feat/personalization-learning-loop` in this order, each item's own commits:

| Item | Commits |
|---|---|
| F-3 now-playing strip + Connect transport | `9fbf921` |
| F-2 chat context chip | `fad58cc`, `fee101e` |
| G-1 Discover Daily | `6ae5df4`, `30d669c` |
| H-9 lifecycle windows + audited erasure | `cd0e2b8` |
| D-9 write-back behind A-11's scope check | `ec04cfb`, `c74c615`, `bce0198` |
| *(integration repair)* | `010191d` regenerate the api client for F-2's schema change |

**Two children failed to *report* while their work was fine.** F-3's worker stalled with the transcript
lost — it had written a complete, correct item (verified here: real PUT/POST Connect verbs,
`available_controls()` as one function both the strip and the route call, a state read-back after every
modify *including rejected ones*, transfer-only when no device is active, the two card deep-links, and
`POLL_INTERVAL_SECONDS = 30` documented as the repository default because A-13 never produced a number),
and its 67 tests passed on review. The orchestrator reviewed and committed it. F-12's is the real
failure and is recorded above.

**One conflict, resolved deliberately.** G-1's third commit (`130a6ea`) independently found and fixed
the same G-3 property-ratchet gap `8ad121d` had already fixed from the feature branch. Its two halves
were a frozenset entry and a 5-test class, both already present with wider coverage, so `git checkout
HEAD -- tests/test_queries_property.py` followed by `git cherry-pick --skip` was the correct resolution
rather than a merged duplicate. This is the shared-closing-line trap again: the two sides' purity tests
shared their `== first` tail, so resolving by hand would have been the risky path.

**The assembled tree found one gap no item's own run could.** F-2's `context` field changed the OpenAPI
request model, so `tests/test_api_client.py` read **3 failed** on the merged tree while all six children
were green on their own branches — the same class as wave 22's `a946d02`. Repaired in `010191d`:
regenerated the client (86 operations) and updated the test that pins `ChatQueryRequest`'s optional
keys to name `context`. Worth noting both F-2's and H-9's reports correctly diagnosed the *other*
pre-existing red (G-3's unregistered builder) and declined to edit another item's file — the hard rule
worked as intended.

**Verification of the assembled tree, not the branches:** the nine wave test files **407 passed, 0
failed**; api-client + endpoint dispositions + api security + offline states + offline budget + migrations
+ doc freshness + schema reconciliation **214 passed, 2 skipped**; `scripts/check_doc_refs.py`
**RESULT: PASS**. The Playwright module F-2 extended (17 tests, 4 new) is outside the default
selection and was run by its worker; it is not re-run here.

**Open after this wave:** F-12 (redo single-agent), every item's deployed-URL half, H-9's migration 021
not yet applied to the live database, H-9's erasure table list (deliberately narrow pending an owner
decision), and A-9's notification actually existing rather than being a log convention.

---

## Wave 23 — the six items, F-12 by hand, and Duo's review of the merge

**Landed:** D-9, F-2, F-3, G-1, H-9 as their workers left them (reviewed, cherry-picked, tested on the
assembled tree), and F-12 landed by the orchestrator alone after its worker died on a provider 429.

**F-12 is the instructive one, twice over.** Its worker's report measured the cultural layer at one row
and would have deleted `cultural_references` as an empty surface; the live table holds **383 rows over
381 artists**, every row with the `source_url` it was read from and the `reference_text` as published,
so the item was a *producer* gap, not a data gap. A failure whose report is wrong is more dangerous than
one that reports nothing, and the orchestrator's re-measure was the only thing standing between that
false premise and a deleted surface. The additive half — `scrapers/spotify_listeners.py`, the monthly
listener chart, registered first in `ScraperService` — was reviewed and landed; its two scraper
deletions were not, because deleting working sources is not what "fill or remove the *empty* surface"
asks. KI-010's "one row" was false and is rewritten.

**Duo reviewed `9e5b3c4..fb63bea` and found three things; two were real and are fixed in `e3ee488`.**
Both real ones are the same defect read twice: `engine.remove_batches` grouped `plan.order` — the
`ORDER_SAMPLE_LIMIT` rows cut for the page — and `verify.verify_remove` then confirmed against the same
cut. A removal of more than 50 positions therefore sent the first 50 and reported
`ok=True` ("no removed row is still in place") for a playlist the rest were still sitting in, which is
the exact inverse of D-9's own clause. Reachable without an exotic playlist: the dedupe rule removes
every repeat of a uri, so importing one large playlist twice plans 60+ removals. The plan now carries
`removal_rows` — uncut, empty for operations that remove nothing — and both readers use it; the verifier
also refuses to confirm from a plan holding only the sample. **Proven load-bearing, not assumed:** with
the two readers reverted the three new tests fail, including the one asserting against that false
confirmation, and pass with the fix.

**Duo's third finding is recorded rather than patched.** The erasure endpoint catches
`ErasureAuditUnavailable` only, so a database failure *during* the deletes answers 500 with a traceback
and no `audit_id`. It is not a violated claim: `request_erasure` marks the audit row `failed` with the
error text and re-raises, so the evidence of the attempt survives and nothing is silent. The honest fix
is a typed exception carrying the audit id (so the response can name the row) rather than a blanket
`except Exception` in a destructive route, which would hide real bugs behind a friendly 503. Follow-up
for the owner: H-9's deferral list.

**The counts moved again, mid-hour, and that is the interesting part.** The 19:35 refresh went green and
a single library sync then imported in bulk (albums +657, `playlist_tracks` +8,144, tracks +738, artists
+569, playlists +90), pushing six counters past the gate's tolerance within the hour. The six were
refreshed to their settled values (sampled a minute apart, identical) with the two percentages that
follow from the track denominator: feature coverage **94.46 → 93.64 %**, vibe coverage **0.59 → 0.58 %**.
**Recorded for the owner, not changed unilaterally:** the tolerance is "one day of *plays*" (35), which
is the right rule for play counters but wrong for library counters, which move by hundreds to thousands
per sync. Either they get a tolerance of their own or the documents state them as dated readings.
Widening a gate is the owner's call, so the numbers were refreshed instead.

**Verification of the assembled tree:** wave files + api security + web pages + offline states +
property ratchets + migrations **566 passed**; `tests/test_doc_freshness.py` **136 passed**;
`scripts/check_doc_refs.py` **PASS**.

**Open after this wave:** every item's deployed-URL half; H-9's migration 021 not applied to live;
H-9's narrow erasure table list; the erasure 500-without-audit-id hardening above; and the
library-counter tolerance question.

---

## F-10 — memory lifecycle, landed alone, and Duo's review of it

**Landed in four commits, all four acceptance clauses, no subagents.** `de4cb7e` the rules
(`dedupe_key`, `merge_target`, `decayed_importance`, `decay_targets`) in `ai/memory/lifecycle.py` —
the seam F-11's docstring had already reserved for this item; `90bd9f3` the ledger
(`lifecycle.memory_entry`, migration 022 + rollback, `find_by_key`/`merge_memory`); `290ca74` the
sweep and a `memory-sweep` CLI command; `dafd079` the browser's date and confidence filters.

**Where the state went, and why not on the table.** The obvious home was columns on
`conversation_memory`. That table is in `public`, which `expected_schema_hash.txt`,
`expected_rebuild_hash.txt` and the live-vs-rebuild reconciliation all pin, so adding columns would
have failed that guard on any database where the migration is unapplied — precisely the state H-9's
021 is in. A table in the `lifecycle` schema, beside 021's `data_erasure_log`, is invisible to a
guard that covers `public` only. Retirement stayed where F-11 put it: one home, one truth.

**Two defects found during the work, one by a test and one by Duo.**
The first was mine and the *live* tests found it: with 022 unapplied the merge lookup raised, and
because it shares a connection with the write it was optimising, the write then failed with "current
transaction is aborted" — three live write-back tests went red. The lookup now rolls its own session
back, reads as "no candidates" (the pre-F-10 behaviour) and stops retrying an absent ledger.
The second is Duo's, from its review of `e3f82ce..290ca74`: `_is_missing_ledger` treated *any* error
naming `memory_entry` as "migration not applied", so a check-constraint or FK violation would latch
merging off for the life of the process — a bounded failure made permanent and silent. Fixed in
`c3568a4`, with five of the new assertions failing against the old predicate. Duo's suggested fix
(require `"does not exist"` too) also lost the missing-*schema* case, so the predicate requires a
missing-object error **and** the ledger or schema name.

**Duo's other five priorities were clean**, and recorded as clean rather than re-litigated: merging
cannot write into a retired or superseded row; the sweep cannot retire a protected, already-retired,
superseded or recently-recalled row; the decay boundary and evidence clock are exact; 022 touches no
`public` object, its rollback is narrower than it, and the ORM mirrors every column, type,
nullability, default, FK action and index; and the CLI separates "ran and found nothing" from
"could not run" by exit code.

**Open, and the reason F-10 is `done_local` rather than deployed:** 021 + 022 are not applied to the
live database, so merging and sweeping are inert there until the owner runs them. This is not
untested code — the migration's DDL was executed against the live schema inside a rolled-back
transaction (both FK actions, the check constraint and both indexes confirmed, then discarded), the
rules and the sweep are asserted against fakes, and the filters run against real rows — but no claim
is made that a memory has actually merged or been swept in the live store.

**Progress:** 91/98 (92.9%). Next: the four remaining queued items (F-6, G-2, G-5, H-3, H-4, H-5, H-7)
and the four owner-only ones (A-5, A-9, A-13, I-2).

