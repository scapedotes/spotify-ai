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

## In flight / partial when the host power-cut (2026-09-27 ~14:13)

- **A-10** — `scripts/deploy.sh` pre-flight tag check + smoke exit-code handling landed on disk;
  `tests/test_deploy_smoke_assertions.py` had 5 failing expectations. Needs finishing.
- **A-12** — `tests/e2e/journey_harness.py` + `tests/e2e/test_mobile_journey.py` landed on disk;
  skipped for want of a Chromium path, which is the conftest's glob (`chrome-linux/` vs the
  installed `chrome-linux64/`). Needs finishing and verifying.
- **A-8, B-10, I-4, I-11, B-3, B-9, I-7** — dispatched, killed by the power-cut before writing
  anything. Re-dispatched.
- 2026-09-27 14:29 CEST — crash recovery: config set to deepseek-v4.1 for subagents; A-10/A-12 partial work parked; session log started — HEAD `0ddb5f4` on `feat/personalization-learning-loop`
