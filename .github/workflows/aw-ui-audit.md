---
name: "AW: Spotify UI Panel Audit & Fix"
description: "Renders every Spotify AI web panel in Chromium with DeepSeek v4.1 Flash (OpenCode Go), fixes verified UI defects, and opens a draft PR."
intent: "Keep every major web panel of spotify-ai rendering and usable by fixing real UI defects found in a rendered-browser pass."
on:
  workflow_dispatch:
    inputs:
      panels:
        description: "Comma-separated panel paths to audit (blank = all panels)"
        required: false
        default: ""
        type: string
  schedule: weekly on wednesday
concurrency:
  job-discriminator: "${{ github.run_id }}"
env:
  AWF_HOST_HOME: /tmp/gh-aw/home
  HOME: /tmp/gh-aw/home
permissions:
  contents: read
  issues: read
  pull-requests: read
runs-on: [self-hosted, docker]
runs-on-slim: [self-hosted, docker]
engine:
  id: opencode
  env:
    OPENAI_BASE_URL: "https://opencode.ai/zen/go/v1"
model: openai/deepseek-v4.1-flash
imports:
  - github/gh-aw/.github/workflows/shared/opencode.md
timeout-minutes: 30
network:
  allowed:
    - defaults
    - python
    - playwright
    - opencode.ai
    - unpkg.com
    - cdnjs.cloudflare.com
    - node-cdns
tools:
  github:
    mode: gh-proxy
    toolsets: [default]
  edit:
  playwright:
  bash: ["*"]
steps:
  - uses: astral-sh/setup-uv@v10.4.1
  - name: Install Python dependencies
    run: uv sync --dev
safe-outputs:
  threat-detection: false
  create-pull-request:
    title-prefix: "[AW UI Audit] "
    labels: [automation]
    draft: true
    max: 1
    allowed-files:
      - "src/spotify_ai/web/templates/**"
      - "src/spotify_ai/web/static/**"
      - "src/spotify_ai/web/pages.py"
      - "src/spotify_ai/web/routes.py"
      - "tests/**"
---

# Spotify AI UI Panel Audit & Fix

You audit the rendered web UI of `spotify-ai` (FastAPI + Jinja2/HTMX) in this
repository, then fix the concrete defects you find. Evidence in a real browser,
not style preferences.

## Scope — every major panel

- Dashboard `/` — Chat `/chat` — Insights `/insights` — Recommend `/recommend`
- Memory `/memory` — Explore `/explore` — Visualizer `/visualizer`
- Cultural `/cultural` — System status `/system-status`
- Compatibility `/compatibility` — Quiz `/quiz`

If `${{ inputs.panels }}` is non-empty, audit only those comma-separated paths.

The code under audit: `src/spotify_ai/web/templates/*.html`,
`src/spotify_ai/web/static/style.css`, `src/spotify_ai/web/static/chat.js`,
`src/spotify_ai/web/pages.py`, `src/spotify_ai/web/routes.py`. Read `AGENTS.md`
first for repository conventions.

## Procedure

1. Start the dev server in this sandbox and keep its PID:
   `uv run uvicorn spotify_ai.api.main:create_app --factory --host 127.0.0.1 --port 8765`
   Wait for readiness with one bounded check that explicitly accepts HTTP 200 or 503
   (never `curl --fail`, because `/health` returns 503 in DB-offline mode):
   ```bash
   for _ in $(seq 1 15); do
     code="$(curl --silent --output /dev/null --write-out '%{http_code}' --connect-timeout 2 --max-time 5 http://127.0.0.1:8765/health || echo 000)"
     if [ "$code" = "200" ] || [ "$code" = "503" ]; then break; fi
     sleep 2
   done
   test "$code" = "200" || test "$code" = "503"
   ```
   A 503 is acceptable: no database exists here, so every page must render its
   degraded banner instead of an error.
2. Before any edit, record the baseline of the checks in step 6.
3. For each panel path, at 1440x900 in Chromium:
   - `playwright-cli open --browser=chromium "http://127.0.0.1:8765<path>"`
   - `playwright-cli resize 1440 900`
   - `playwright-cli snapshot --depth=6` — check title, heading, sidebar, content
   - exercise the panel's primary visible control (tab, filter, form, button)
   - `playwright-cli close`
4. A defect counts only with concrete evidence: HTTP 500/4xx, JS runtime error,
   missing or broken element, dead link or HTMX target, clipped/overlapping text
   at 1440x900, or a broken form. Cosmetic taste is not a defect.
5. Fix verified defects with the smallest diff, following existing
   Jinja/HTMX/CSS patterns. Data-dependent panels must still render in the
   DB-offline degraded state.
6. Re-run the affected panels to confirm the fix. Then run:
   `uv run ruff check src/spotify_ai/web`
   `uv run pytest -q tests/test_web_pages.py tests/test_web_routes.py tests/test_system_status_routes.py`
   Fix only failures your change introduced. Stop the server you started.
7. With at least one verified, fixed defect, call `create_pull_request` once
   through the configured safe output: list every panel checked, each defect
   with its evidence, each fix, and verification results. End the body with
   "Powered by OpenCode Go deepseek-v4.1-flash via gh-aw opencode engine".
8. If every panel renders correctly and nothing real needs fixing, call `noop`
   with a one-line reason. Do not open a PR for style preferences alone.
