# Mobile Audit — 2026-11-09

Branch: `feat/mobile-ui` (worktree `/home/hoffe/repos/wt-mobile`).
Scope: phone-first layout for all 12 web pages without changing the desktop layout,
the SSE chat stream, the theme mechanism, or the Python API.

The local analytics DB is unavailable (`password authentication failed for user "hoffe"`),
so data panels render their empty/degraded states. Layout was judged on the real rendered
shell, cards, controls and navigation; dense data components could not be exercised.

## How it was verified

`/home/hoffe/.hermes/cache/scratch/mobile_check.py` (Playwright sync, Chromium 1248)
loads every page at 390×844 and 375×667, waits 800 ms, and records:

- `document.scrollingElement.scrollWidth` vs `innerWidth`
- every `body *` element whose right edge exceeds `innerWidth + 1`
- a full-viewport screenshot at 390 px
- bottom-nav tab clicks (URL must change), chat composer/bubble geometry, keyboard simulation,
  input font sizes, tap-target sizes, manifest status and safe-area CSS usage

Run (must serve the worktree, not the venv's editable install of `my-repo`):

```bash
cd /home/hoffe/repos/wt-mobile
PYTHONPATH=/home/hoffe/repos/wt-mobile/src \
  /home/hoffe/repos/my-repo/.venv/bin/python -m uvicorn \
  spotify_ai.api.main:create_app --factory --port 8766 --host 127.0.0.1
/home/hoffe/repos/my-repo/.venv/bin/python \
  /home/hoffe/.hermes/cache/scratch/mobile_check.py after
```

Baseline: `git archive HEAD` exported to `/tmp/wt-before`, served on port 8767 and measured
with `APP_BASE_URL=http://127.0.0.1:8767 SHOT_DIR=.../mobile/before`.

## Before / after per page

| Page | Before (390 / 375) | Offenders before (390 px) | After (390 / 375) |
|---|---|---|---|
| `/` | PASS / PASS | — | PASS / PASS |
| `/dashboard` | PASS / PASS | — | PASS / PASS |
| `/explore` | PASS / PASS | — | PASS / PASS |
| `/chat` | PASS / PASS | — | PASS / PASS |
| `/memory` | PASS / PASS | — | PASS / PASS |
| `/insights` | PASS / PASS | — | PASS / PASS |
| `/recommend` | PASS / PASS | — | PASS / PASS |
| `/visualizer` | **FAIL** / **FAIL** | 2: `.segmented-control` right=424, `.btn` right=420 | PASS / PASS |
| `/cultural` | **FAIL** / **FAIL** | 5: `.segmented-control` right=535, 3 buttons right=531/418 | PASS / PASS |
| `/compatibility` | PASS / PASS | — | PASS / PASS |
| `/quiz` | PASS / PASS | — | PASS / PASS |
| `/system-status` | PASS / PASS | — | PASS / PASS |

Before: **4 failing page/viewport combinations, 7 overflowing elements**.
After: **0 failing combinations, 0 overflowing elements**.

`scrollWidth == innerWidth` on every page in both runs — the pre-existing shell already
clipped the document, but the visualizer/cultural controls were physically drawn off-screen
(buttons unclickable at 390 px). Those are the real pre-change failures.

Extra sweep (not required by the brief) at 320, 360, 414, 768 and 1440 px: all 12 pages clean
after the fix. At 320 px, `/compatibility`, `/system-status` and `/cultural` originally
overflowed because of inline `minmax(320px|340px|300px, 1fr)` grids; now `minmax(min(Npx, 100%), 1fr)`.

## Final PASS/FAIL output (real run)

```
== MOBILE OVERFLOW (after) ==
page              390x844         375x667         offenders(390)
/                 PASS            PASS
/dashboard        PASS            PASS
/explore          PASS            PASS
/chat             PASS            PASS
/memory           PASS            PASS
/insights         PASS            PASS
/recommend        PASS            PASS
/visualizer       PASS            PASS
/cultural         PASS            PASS
/compatibility    PASS            PASS
/quiz             PASS            PASS
/system-status    PASS            PASS
== DESKTOP 1280x800 (after) ==
desktop overflow: PASS (none)
desktop bottom-nav hidden: PASS
== ASSERTIONS (after) ==
viewport_meta: width=device-width, initial-scale=1.0, viewport-fit=cover
manifest_href: /static/manifest.webmanifest
manifest_status: 200
theme_color: #121212
apple_capable: True
body_pad_bottom: 66px
nav: present=True height=59 tabs=[('Dashboard', 76, 58), ('Explore', 76, 58), ('Chat', 76, 58), ('Memory', 76, 58), ('Insights', 76, 58)]
sidebar_visible: False
nav click /explore -> /explore
nav click /chat -> /chat
nav click /memory -> /memory
nav click /insights -> /insights
chat: {'bar': True, 'position': 'sticky', 'bottom': 786, 'viewport': 844, 'inputFont': '16px', 'bubbleMax': '308px (max-width 85%)', 'docOverflow': False}
keyboard: {'composerBottom': 420, 'composerAboveKeyboard': True, 'navHidden': True, 'messagesScrollable': True}
controls: {'count': 9, 'fontSizes': ['11.9px', '12.32px', '16px', '19.6px'], 'smallCount': 0, 'small': []}
safe_area_css: {'env_uses': 17, 'topbar_has_inset': True, 'nav_has_inset': True}
memory_input_font: no-input(offline)
mobile FAILs: 0
```

Desktop is unchanged: sidebar stays at 220 px with labels, the mobile top bar and tab bar
are `display:none`, and no page overflows at 1280×800 (before and after).

## What changed

- `templates/base.html`
  - `viewport-fit=cover`; `theme-color`; `apple-mobile-web-app-*` metas; manifest + apple-touch-icon links.
  - New fixed `.mobile-topbar` (brand + theme toggle) and `.mobile-nav` with 5 tabs
    (Dashboard, Explore, Chat, Memory, Insights), active state + `aria-current`, and section
    mapping so `/recommend`, `/visualizer`, `/cultural`, `/compatibility`, `/quiz` highlight
    Explore and `/system-status` highlights Insights.
  - Theme toggle wired to `data-theme`, persisted in `localStorage`; light-theme variable set added.
- `static/style.css` — new mobile layer (all inside `@media (max-width: 768px)` unless noted):
  - `env(safe-area-inset-*)` on the fixed top bar and bottom nav; body bottom padding
    `calc(var(--mobile-nav-h) + 8px)` so the tab bar never covers content.
  - 58 px tab height, 76 px wide tabs (>44 px targets), safe-area padding on the nav.
  - Fluid grids (`auto-fit` + `minmax(min(Npx, 100%), 1fr)`), single-column dashboard/insights
    grids, wrapped page headers, horizontally scrollable tables, `max-width:100%` media,
    `overflow-wrap:anywhere` for long strings.
  - 16 px font on inputs/textarea/select (no iOS zoom), 44 px min height for buttons/controls,
    `-webkit-tap-highlight-color` + `touch-action: manipulation`.
  - Chat shell fixed between top bar and tab bar; `.chat-msg` max-width 85 %; composer
    `position: sticky`, safe-area bottom padding.
  - Light theme values under `[data-theme="light"]` (accent darkened to #0a7d3a for AA text contrast).
- `static/chat.js` — `visualViewport` resize/scroll sync sets `--app-vh`, `--app-vv-top`,
  `--app-chat-bottom` and `body.kb-open`; tab bar hides while the keyboard is open; message list
  scrolls to the newest line; autofocus skipped on phones. SSE/streaming code untouched.
- `templates/memory.html` — guard `loadMemories()` when the list is not rendered (DB offline
  previously threw `Cannot set properties of null` on every visit).
- `templates/visualizer.html`, `cultural.html` — inline flex styles replaced by the shared
  `.segmented-control` class (wrapping, max-width 100 %).
- `templates/compatibility.html`, `system_status.html`, `cultural.html` — inline grids use
  `minmax(min(Npx, 100%), 1fr)` so 320 px screens do not overflow.
- New `static/manifest.webmanifest` + `static/icons/icon-{180,192,512}.png`
  (served by the existing `/static` mount; status 200, `application/manifest+json`).

No JS framework, no build step, no new pip dependencies.

## Screenshots

After (390×844): `/home/hoffe/.hermes/cache/scratch/mobile/<page>-390.png`
(`root`, `dashboard`, `explore`, `chat`, `memory`, `insights`, `recommend`, `visualizer`,
`cultural`, `compatibility`, `quiz`, `system-status`).
Also `light-390.png` (light theme) and `desktop-1280.png` (desktop regression check).

Before: `/home/hoffe/.hermes/cache/scratch/mobile/before/<page>-390.png`.

Raw results: `results-after.json`, `before/results-before.json` in the same directory.

## Known limitations

- Soft keyboard behaviour is simulated by shrinking `--app-vh` to 420 px in the check
  (headless Chromium has no on-screen keyboard); the geometry assertion proves the composer
  follows the visual viewport, but a real iOS/Android device pass is still advisable.
- Analytics DB offline: charts/tables rendered their degraded/empty state, so wide *data*
  content (heatmaps, long tables) was not exercised with live rows. The generic table
  scroll/fluid-grid rules cover it, but a seeded-data pass is recommended before release.
