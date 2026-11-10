# Shared brief — Spotify AI UI overhaul (read this first)

## The product
`/home/hoffe/repos/my-repo` — a Spotify analytics app rendered server-side:
FastAPI + Jinja2 templates, vanilla JS + HTMX, plain CSS with a design-token
layer. No npm, no build step. Python 3.14, `uv` for commands.

## Where things run
- **Verify on `http://localhost:8766`** — a `--reload` server is already
  running there and picks up template/CSS edits immediately.
- **Never start, stop or restart a server.** Never touch port 8765, never run
  `tests/e2e/*` (those spawn their own server and will collide).
- Unit tests: `cd /home/hoffe/repos/my-repo && bash scripts/qa.sh pytest <paths>`
  (that script pins `.env`; a bare `uv run pytest` fails with a fake DB error).
- Lint: `uv run ruff check <files>` and `uv run ruff format <files>`.

## Evidence tool (use it for every claim)
```
cd /home/hoffe/repos/my-repo && uv run python scripts/audit_shot.py \
  --url http://localhost:8766/<path> --out /tmp/audit/<lane>-<page>-mobile.png \
  --width 390 --height 844 --full \
  --box .app-header --box nav.tabbar --box .bento
```
Options: `--width 1440 --height 900` for desktop, `--text '<selector>'` for the
visible text, `--click '<selector>'` to open a control before the shot.
Then LOOK at the PNG with your vision tool. The screenshot is the acceptance
evidence; "the CSS says so" is not.

## The grading bar
Read `docs/UI_RUBRIC.md`. Eight categories, each must reach 8.0/10. Blocker
findings (a visible form on load, content under the nav, duplicate rows, a dead
control, a console error) cap the whole score at 7.0 — so fix those first.

## The design system (already built — extend it, do not reinvent it)
- Tokens: `src/spotify_ai/web/static/css/design-tokens.css`. Reference
  `var(--…)` for every colour and length. A new literal belongs in that file.
- Shared layer: `src/spotify_ai/web/static/css/studio.css` already styles:
  `.app-header .app-brand .app-icon-btn .page-shell .card .card-header
  .card-title .card-body .bento .bento-hero .bento-grid .stat-tile .segmented
  .segment .ui-btn .ui-badge .ranked-list .ranked-item .ranked-avatar
  .ranked-bar-track .ranked-bar .skeleton .empty-state .app-status-pill`
- Your page layer (`dashboard.css` / `memory.css` / `chat.css` /
  `settings.css`) is linked after `studio.css`. Put page rules there.
- Look: dark-first, glass surfaces (`--glass-bg`), 20px radii, brand green
  accent, tabular numerals, uppercase micro-labels, 44px tap targets,
  floating glass tab bar 62px tall + safe area.

## Hard rules
- Edit **only** the files listed as yours. Never `base.html`, `studio.css`,
  `design-tokens.css`, another lane's template/CSS, or `tests/e2e/*`.
- Keep every test hook: element ids, `data-testid`, class names in the
  `ui-*`/`ranked-*` vocabulary, `aria-*`, `hx-*`, form field names and route
  URLs. Read the relevant test file before you restructure markup.
- No new `<link>` in a page template. A page-scoped script may be added inside
  your own template (or as `<script src>` in your template's `scripts` block).
- No colour literals (`#rrggbb`, `rgb()`, `hsl()`) and no `px`/`rem` values in
  templates. CSS uses `var()`.
- Mobile-first: 390x844 is the primary viewport; nothing under the tab bar
  (62px + safe area); no horizontal scroll; every control >= 44x44.
- No invented data, no fake toggles. If an endpoint does not exist, say so in
  the UI (disabled + reason) and in your report.
- Never run `git commit`, `git checkout`, `git stash` or `git reset`.

## Report back (short, factual, no intentions)
1. Files changed (paths).
2. What the new screenshots show — name the PNG paths and the viewport.
3. Commands run and their outcomes (tests, ruff, curl).
4. Anything you could not do, and why.
