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
