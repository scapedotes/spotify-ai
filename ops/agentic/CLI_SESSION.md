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
