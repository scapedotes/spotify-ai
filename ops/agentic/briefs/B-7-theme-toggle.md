# B-7 - a persisted light/dark theme toggle

Roadmap B-7, and B-1 deliberately left the door open: `src/spotify_ai/web/static/css/design-tokens.css`
already declares both `:root`/`[data-theme="dark"]` and a full `[data-theme="light"]` override, and
`base.html` already sets `data-theme` from a Jinja block.

## Do
1. A visible, honest control in `base.html` that toggles the theme, works without JS if at all possible
   (a form/query parameter that the server honours by rendering `data-theme`), with JS as an
   enhancement only.
2. The choice must PERSIST server-side, in the app's existing generic server-side key/value store
   (`sync_state`, the way B-9 stored its onboarding dismissal) or an equivalent that needs no migration,
   and it must also apply on the very first paint (no white flash for a dark-mode user).
3. Respect `prefers-color-scheme` when the owner has never chosen.
4. Tests `tests/test_theme_toggle.py` (new): both themes resolve in rendered HTML; the toggle changes
   the persisted value and the next render reflects it; an unknown/garbage stored value falls back
   safely; `prefers-color-scheme` is honoured when nothing is stored. Browser/CSS behaviour that only a
   real engine can show (no flash, contrast) goes in a test under `tests/e2e/` or is reported as
   unverified - do not fake it.
5. Contrast: assert the light palette's key text/background pairs are WCAG AA for body text, or say
   plainly in your report which pairs you did not measure.

## Ownership (only these paths)
src/spotify_ai/web/templates/base.html, src/spotify_ai/web/static/css/design-tokens.css,
src/spotify_ai/web/static/js/ (a new file if you need one), tests/test_theme_toggle.py,
tests/e2e/ (a new browser test if you write one). Do NOT touch src/spotify_ai/web/pages.py or
src/spotify_ai/web/static/css/components.css (other items own them this wave).

## Evidence to produce
Rendered HTML for both themes, the persisted value before and after, the gate command with 0 failed, and
a plainly labelled list of anything a real browser still has to confirm.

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
