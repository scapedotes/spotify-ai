# KI-027 - "Open on Spotify" opens a search, not the track

Measured defect (docs/known-issues.md, KI-027): on a live `/insights` render, all 15 action rows link to
`https://open.spotify.com/search/<artist> <track>` instead of `open.spotify.com/track/<id>`. The macro
`src/spotify_ai/web/templates/_macros.html` has a deep-link branch that builds the official URL from a
track id, and it is asserted at macro level - but no real page can use it, because the track response
model carries no id.

## Do
1. Carry the track's id (and its URI if it is cheap) through the response model the server-rendered
   track lists already use (`TopTrackResponse` and whatever the dashboard's top-tracks partial uses).
   Keep the field optional with a sensible default so nothing else breaks.
2. Make the real pages pass it to the macro so the rendered rows use the official deep link. Keep the
   search fallback for rows that genuinely have no id, and keep it used when the id is absent.
3. Update the existing macro-level test so it is joined by a page-level assertion: a test that fetches
   the rendered page (TestClient or the running app) and asserts the exact `href` for a known track is
   `https://open.spotify.com/track/<id>` - not a search URL.
4. Update the KI-027 entry's Fix line yourself (that entry is yours). Do not touch any other part.

## Ownership (only these paths)
src/spotify_ai/analytics/service.py (the query/return shape for the track lists only),
the response schema module that defines those models, src/spotify_ai/web/templates/insights.html,
src/spotify_ai/web/templates/explore.html, src/spotify_ai/web/templates/partials/_top_tracks.html,
src/spotify_ai/web/templates/_macros.html, tests/test_action_row.py, docs/known-issues.md (KI-027 only).

## Do NOT touch
src/spotify_ai/web/pages.py and src/spotify_ai/api/analytics_routes.py (the orchestrator is editing them
this wave for the C-1 period selector). If you need a change there, report it instead of making it.

## Evidence to produce
The exact `href` rendered for one known track, from a real render (not from the macro in isolation), plus
the gate command with 0 failed.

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
