# KI-022 - a hanging database must fail instead of hanging forever

Measured defect (docs/known-issues.md, KI-022): with the database host blackholed (packets dropped,
connection neither refused nor answered) the app never answers - no page, no error, no timeout. The
I-14 failure drill proved it with a blackhole probe; a refused host degrades honestly with a
"Database unavailable" page, a hanging one does not.

## Do
1. Add a bounded connect attempt to the engine/session factory in `src/spotify_ai/db/session.py`:
   a `connect_timeout` (and a statement/command timeout if the driver supports it) with ONE definition
   that every engine in that module uses, including `dsn_for()`'s consumers. Choose a small, defensible
   default (a few seconds), document it in the module docstring, and expose it as a setting with that
   default so the deployed service can tune it without a code change.
2. The timeout must reach the SAME honest path the refused case already reaches (the degraded page and
   the app's typed database error), not a new generic 500.
3. Tests: `tests/test_db_timeouts.py` (new). Drive it with a blackholed address so the test proves the
   timeout fires rather than merely asserting a parameter exists. Reuse the drill's constant and probe
   approach from `scripts/failure_drills.py` (`BLACKHOLE_HOST`) rather than inventing a second one. Add
   a test that the parameter is actually present on the engine's connect args (so a refactor cannot
   silently drop it) and one that the refused case still degrades honestly.
4. Update the KI-022 entry's Fix line yourself - this one is yours - to say the connect attempt is now
   bounded, what the default is, and where the test is. Do not touch any other part of that file.

## Ownership (only these paths)
src/spotify_ai/db/session.py, src/spotify_ai/config/settings.py (the single new setting only),
tests/test_db_timeouts.py, docs/known-issues.md (the KI-022 entry only).

## Evidence to produce
The exact command output showing (a) the new tests failing before the fix would be ideal but at minimum
the timeout test passing under the blackhole, (b) the parameter visible on the engine, (c) the gate
command above with 0 failed.

Repo: /home/hoffe/repos/my-repo (branch feat/personalization-learning-loop). Work only in it.

HARD RULES (a violation fails the item):
- Do NOT commit, push, stash, or run git commands that change history.
- Do NOT run gcloud/kubectl/terraform/docker/deploy: every deployed-URL claim is owner-gated.
- Do NOT edit ROADMAP.md, docs/PROGRESS.md, docs/known-issues.md, ops/agentic/ (the orchestrator
  owns the register and the campaign log, and writes one commit per item).
- Run every command as `env -u GIT_DIR uv run ...`. NEVER export GIT_DIR, GIT_WORK_TREE, GIT_INDEX_FILE,
  or a fake HOME: a previous agent did and broke git for the whole tree.
- A browser test MUST live under tests/e2e/ (that suite runs as its own process). A Playwright import
  in a file under tests/ poisons every test that runs after it in the same process (KI-028).
- Gate command while you work: `env -u GIT_DIR uv run pytest -q -p no:cacheprovider
  --ignore=tests/e2e --ignore=tests/test_enrichment_pipeline.py`. The full plain suite is ~1825 passed
  and 0 failed right now; it must still be 0 failed when you finish. tests/test_enrichment_pipeline.py
  hangs (KI-024) - that is item D's job, not yours, so exclude it.
- The design ratchet (tests/test_design_tokens.py) pins 272 colour / 925 spacing literals. Never raise
  it; new CSS uses var(--...) from src/spotify_ai/web/static/css/design-tokens.css.
- Report WHAT CHANGED (one line per file) / MEASURED (exact commands and their real counted output -
  never adjectives) / UNVERIFIED (plainly what you could not check). Invent nothing; if a claim is not
  measured, say so. A self-report is not evidence: the orchestrator re-runs your work.
