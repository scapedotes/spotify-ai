# TASK-006 — Mobile Chat & Dashboard Hierarchy (2026-12-16)

Branch: `feat/next-tasks-execution` · Audited against local app `http://127.0.0.1:8780`
(`scripts/serve_local.sh`, current branch) at **380×844** and **390×844**, touch/mobile emulation.

## What changed

- **Chat (`chat.css`)**
  - Mobile suggestions are a calm **2×2 grid** with wrapping 2–3-line labels instead of a clipped horizontal rail.
  - Welcome title/copy hierarchy is clearer (larger title, tighter copy measure).
  - Primary touch targets (`+`, send, follow-up chips, refresh prompts) meet `--tap-min` (44px).
  - Rail actions (`Clear`, `Verbose`, focus) recede as quiet secondary controls on phones.
- **Dashboard (`_top_artists.html`, `_top_tracks.html`, `_genres.html`, `dashboard.html`, `dashboard.css`)**
  - Mobile shows the **top 5** artists, tracks and genres; a 44px `Show all N …` button expands the full list in place (same DOM rows, desktop unchanged, `aria-expanded`/`aria-controls` wired).
  - Collapsing cuts the mobile dashboard from **4906px → 3709px** at 380px (and ~3696px at 390px) while keeping all rows accessible.

## Verification

| Viewport | Surface | `scrollWidth / innerWidth` | Document overflow | Targets <44px | Result |
|---|---|---:|---|---:|---|
| 380×844 | `/chat` (fresh) | 380 / 380 | 0 | 0 | PASS — suggestions 2×2 grid (160px columns) |
| 390×844 | `/chat` (fresh) | 390 / 390 | 0 | 0 | PASS — suggestions 2×2 grid (165px columns) |
| 380×844 | `/` (Dashboard) | 380 / 380 | 0 | 0 | PASS — 5/5/5 visible; expanders 44px |
| 390×844 | `/` (Dashboard) | 390 / 390 | 0 | 0 | PASS — 5/5/5 visible; expanders 44px |

Expand/collapse verified at both widths: clicking `Show all 10 artists` reveals 10 rows and flips the
label to `Show top 5 artists` with `aria-expanded="true"`.

Notes:
- `verify.json` records raw metrics. The only failing same-origin request is the pre-existing
  `/api/spotify/player/state` **502** (upstream Spotify token/device lookup in this local test run),
  unrelated to layout/CSS/JS changes.
- `verify.json`'s raw `overflow` array lists off-screen buttons inside the intentionally
  horizontally scrollable track-action strip; document `scrollWidth == innerWidth` at both widths
  (no page horizontal overflow).

## Screenshots

- `mobile-380-chat.png`
- `mobile-390-chat.png`
- `mobile-380-dashboard.png` (full page)
- `mobile-390-dashboard.png` (full page)

## Tests

`uv run pytest -q tests/test_mobile_hierarchy.py tests/test_chat_ui.py tests/test_chat_ui_streaming.py tests/test_chat_suggestions.py tests/test_stats_home.py tests/test_web_pages.py tests/test_action_row.py tests/test_ui_routes.py tests/test_v02_overhaul.py`

Result: **295 passed, 1 skipped**.

Pre-existing baseline failures unrelated to this pass remain in `tests/test_design_tokens.py`
(ad-hoc CSS census ceilings) and `tests/test_tab_nav.py` (`style.css` 1600px literal).
