# How this was built — the evidence trail

Every claim in this file points at a commit, a command or a measured artefact. Where a claim
cannot be reproduced from the repository alone, it says what it depends on (the database behind
the Cloud SQL proxy, a deployed URL, or a phone).

## 1. Where the plan came from

- **`ROADMAP.md`** (v3.1, 2026-09-26) is the plan of record. v2 is preserved verbatim in
  **`docs/roadmap-history.md`**, and its historical item ids (`P0-*`, `U-*`, `E-*`…) are
  deliberately excluded from the cross-reference check — an archive's references are not live
  references (`scripts/check_doc_refs.py`).
- **`docs/known-issues.md`** is the defect register: every entry was reproduced against the running
  system on 2026-09-26 with the command that shows it. Raw evidence: audit output under
  `~/.hermes/cache/scratch/audit.json` (outside the repo; the register quotes what it showed).
- **`ops/agentic/state/plan.json`** carries each item's `why`, `acceptance`, `effort` and
  `verify_on_deploy`, extracted from the roadmap; `worklog.json` records what each finished item's
  commit was, and `status.json` the campaign's running total.

## 2. How the work ran, and why that changed

The campaign first ran under `ops/agentic/driver.py`: it read the plan, dispatched one brief at a
time, and respawned itself through a watchdog cron. That was stopped on the owner's instruction —
the work had to be visible, and an autonomous respawner is not auditable — so the driver, its
watchdog cron and a crash-looping `pm2` process were all halted, and the campaign continued from
the Hermes CLI with parallel subagents. The plan, register and state files were never replaced, so
the bookkeeping is continuous across the change: `ops/agentic/CLI_SESSION.md` is the session log
that replaced the driver's log.

## 3. What landed, and what proves it

| Item | Commit | The artefact that proves it |
| --- | --- | --- |
| A-3 | `0116180` | `scripts/env_check.py --local/--cloud/--compare` prints the 12 named facts with a declared tolerance |
| A-4 | `1d90e7b` | `scripts/dev_up.sh` + a compose Postgres 17 + pgvector service + a committed fixture |
| A-6 | `5aba965` | The deployed smoke run asserts the SQL behind the answer, plus the checker's own test |
| A-7 | `3a954d6`, `c7da7d3`, `b2c6f7d` | Isolated worktree suite 1423 passed / 10 skipped / 0 failed; live proof: with `DATA_ANCHOR_DATE` unset the anchor derives to the newest play and `top_artists(30d)` returns rows |
| B-1 | `919f562`, `a0d14eb` | Token + component sheets, a gallery, and an ad-hoc-CSS ratchet pinned at 273 colour / 925 spacing literals that fails when a literal is injected |
| I-15 | `4422585` | `CHANGELOG.md` keyed by image tag, asserted against the deployed revision by `tests/test_changelog.py` |
| A-12 | `e8055aa` | The 390×844 journey over all 12 pages, 51 e2e tests passing, four fault-injection self-tests, and the JSON artefact `tests/e2e/artifacts/journey-*.json` naming every page |
| A-8 | `8cdbdd9` | A production boot with a bogus database host and no anchor refuses with `MissingDataAnchorError`; the same break in development boots degraded |
| I-11 | `3ca0c14`, `40bff11` | 19 tests; live `--status` lists 13 forward migrations and 3 rollbacks; `--dry-run` applies 0 statements; a bare run on a populated, unledgered database is refused |
| A-10 | `320660e` | 13 smoke-assertion tests pass where 5 failed; the 380 px check is no longer vacuous |
| B-3 | `3ee7e7a` | Manifest with real 192/512/maskable icons; a worker that never caches `/api/`, versions its cache and retires older ones |
| B-9 | `abe4b35` | Onboarding from live queries; dismissal persisted server-side in `sync_state` |
| I-4 | `f510091` | `check_doc_refs.py` PASS, and `test_doc_freshness.py` checking every documented count against the database (63 clean skips against a dead host, 68 passing) |
| B-10 | `32b3325` | Idempotence, resume-after-crash and coverage-against-the-95 %-bar tests for the vibe backfill |

Batches were gated as a whole: the full offline suite reached **1713 passed, 13 skipped, 0 failed**
in 5 m 29 s, with the e2e suite run separately (51 passed).

## 4. Incidents, and what each one changed

- **Unclean WSL/Docker shutdowns truncate files to zero bytes** — it breaks `pg0` state, editable
  installs and Postgres locks. Recovery runbook: `MESH_RECOVERY_RUNBOOK.md`.
- **A power-cut killed every subagent mid-write** — the owner's answer (save continuously) is now
  mechanical: `~/.hermes/scripts/roadmap_checkpoint.sh` snapshots the whole working tree to the
  side branch `wip/checkpoint` and pushes it, so a crash costs at most the bytes since the last
  checkpoint. Item commits stay clean on the feature branch.
- **A leaked `GIT_DIR`** — one subagent's deploy-shim exported `GIT_DIR`/`HOME` to isolate git
  against a probe repository, and it leaked into the orchestrator's shell, silently re-pointing git
  at an empty repo (which briefly looked like "the repository was reset"). The checkpoint script now
  unsets those variables and briefs forbid exporting them.
- **A crash loop that had been running unattended** — the `pm2` `9router` process had restarted
  itself thousands of times while spawning `npm install`; it was stopped rather than left alone.
- **The harness's own false positive** — the A-12 journey first failed on the browser's automatic
  `/favicon.ico` 404 and on requests the harness itself cancelled by navigating away. Cancelled
  requests are now advisories, console errors are attributed to the page whose script raised them,
  and the fixture server answers the favicon, so the clean control page stays clean.
- **A guard that existed only in a docstring** — I-11 documented that applying to a populated,
  unledgered database is refused; the code would have re-run all thirteen migration files. Fixed in
  `40bff11` and proved against the live database.

## 5. Defects this process found, rather than assumed

- Four real mobile layout defects, measured by the A-12 journey at 390 px: `/chat` 16 px,
  `/explore` 134 px, `/compatibility` 6 px, `/system-status` 27 px wider than the viewport. They are
  recorded in `KNOWN_MOBILE_DEFECTS` (`tests/e2e/test_mobile_journey.py`) so a newly broken page
  fails the journey, and roadmap item **B-5** owns fixing them.
- The re-migration risk above (I-11), and the vacuous 380 px smoke check (A-10).

## 6. Reproducing the evidence

```bash
# offline suite (no database needed for most of it)
uv run pytest -q -p no:cacheprovider --ignore=tests/e2e

# the mobile journey, against a locally running app on 127.0.0.1:8765
APP_BASE_URL=http://127.0.0.1:8765 uv run pytest -q -p no:cacheprovider tests/e2e/

# the register's checks
uv run python scripts/check_doc_refs.py
uv run python scripts/apply_migrations.py --status    # and --dry-run

# the environment's own facts
uv run python scripts/env_check.py --local
```

The database-backed checks need the Cloud SQL proxy on `127.0.0.1:5432`
(`cloud-sql-proxy project-a6cd5f66-cb83-4cbd-a21:europe-north2:spotify-ai-db --port 5432`); without
it they skip with a stated reason rather than passing on nothing. The deployed-URL halves of A-10,
A-12 and I-15 remain owner-gated: they need a deploy, which this campaign never performs itself.
