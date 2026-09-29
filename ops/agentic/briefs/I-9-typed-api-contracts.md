# I-9 - typed API contracts: generate a client from OpenAPI and use it

Roadmap I-9. Acceptance: no frontend call path builds a URL by string concatenation where a generated
type exists, and a test asserts the generated client is current with the app.

## Do
1. A generator (`scripts/generate_api_client.py`) that reads the app's own OpenAPI document (from
   `create_app()` at runtime, not a hand-written file) and writes a checked-in client module with types
   for every documented path - a plain, dependency-free Python module (dataclasses/TypedDict + httpx
   calls) is ideal; do not add a new third-party dependency without saying so loudly in your report.
2. The client must be GENERATED, not written by hand: a test regenerates it and fails if the checked-in
   file differs, so it cannot drift from the app.
3. Adopt it in at least one real call path that today concatenates a URL by hand: find one of the
   app's own JS `fetch('/api/...')` calls or Python callers (grep for f-string URLs), and route it
   through the generated types where a type exists. Report exactly which call paths you converted and
   which you did not, with the reason.
4. Tests: `tests/test_api_client.py` (new) - the client covers every path in the OpenAPI document
   (assert the sets are equal, so a new endpoint fails the test until the client is regenerated), the
   checked-in file matches a fresh generation, and the converted call path is exercised.

## Ownership (only these paths)
scripts/generate_api_client.py, the generated client module (pick a clear home, e.g.
src/spotify_ai/client/), tests/test_api_client.py, and ONE converted call path's files (name them in
your report). Do NOT touch src/spotify_ai/web/pages.py, src/spotify_ai/api/analytics_routes.py or
src/spotify_ai/web/templates/ (other items own them this wave).

## Evidence to produce
The generated path count vs the OpenAPI path count (both numbers), the diff-check command and its real
output, the converted call path's test, and the gate command with 0 failed.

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
