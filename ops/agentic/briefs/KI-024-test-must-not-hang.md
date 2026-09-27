# KI-024 - one test can hang the whole suite (and sometimes does not)

Measured defect (docs/known-issues.md, KI-024): `tests/test_enrichment_pipeline.py::TestEnrichmentPipeline::test_run_all_with_tracks`
never finishes. Reproduced twice today; a gate run earlier the same day that included the file finished
normally (1713 passed), so it is intermittent - it depends on what the live LLM endpoint does.

Cause, already diagnosed: the test builds `EnrichmentPipeline(lyrics_service=..., cultural_service=...)`
and calls `run_all(mode="all")`. `mode="all"` also enables the vibe, scraper and audio passes, and the
pipeline constructs a REAL producer when one is not injected (`pipeline.py`: `self.vibe_vector_service =
vibe_vector_service or VibeVectorService(...)`). The mocked session answers every query, so the vibe pass
finds candidates and calls the live rail - a network call that can hang.

## Do
1. Make every pass deterministic and offline in that test: inject fake/no-op producers for the vibe,
   scraper and audio passes (or make a pass skip when its service was not supplied - if you change the
   pipeline, it must stay backwards compatible and its own tests must pass).
2. `mode="all"` must still be exercised: do not "fix" this by narrowing the test to `mode="lyrics"`.
   The point is that the dispatch of all passes is covered without touching the network.
3. Prove non-vacuity: a test that fails if a real service would have been constructed (e.g. patch the
   producer class to raise, and assert the suite-level test does not construct it), and a test that the
   vibe pass still runs when a service IS supplied.
4. Update the KI-024 entry's Fix line yourself (that entry is yours) to say what the test now injects.
   Do not touch any other part of that file.

## Ownership (only these paths)
tests/test_enrichment_pipeline.py, src/spotify_ai/enrichment/pipeline.py (only if needed for
injectability, keeping its existing tests green), docs/known-issues.md (the KI-024 entry only).

## Evidence to produce
`env -u GIT_DIR uv run pytest -q -p no:cacheprovider tests/test_enrichment_pipeline.py` must print a
result line with a real count within a bounded time (run it with your shell's own timeout so a hang is
recorded as a hang, not as a wait). Then the gate command WITH that file included: it must print a
count and 0 failed. Report the exact lines.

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
