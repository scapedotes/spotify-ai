# SpotRecap (Spotify AI Analytics) — Comprehensive UI/UX, Performance, Feature & Missing-Data Audit and Agentic LLM Roadmap

> **Audit Date:** 2026-12-18  
> **Audited Branch / Base:** `origin/master` (`9925b60`) + Live Local Production Instance (`http://127.0.0.1:8770`, PostgreSQL `127.0.0.1:5432`)  
> **Audience:** Human maintainers and autonomous coding LLMs / multi-agent workflows (DeepSeek, Gemini, Claude, Codex, OpenCode, GitHub Copilot, Hermes).  
> **Purpose:** Provide an empirically verified ground-truth critique of the current application, catalogue all missing data and performance bottlenecks, define strictly non-overlapping parallel coding tracks, and establish concrete guardrails for self-serving agentic workflows updating this PR and follow-up branches.

---

## Executive Summary & Ground-Truth Scorecard

Every finding in this document was verified directly against the live running application (`http://127.0.0.1:8770`), live Playwright Chromium renders at **Desktop (`1440x900`)** and **Mobile (`390x844`)** across 20 routes, live authenticated API probes, direct read-only SQL audits against the active PostgreSQL database (`192.27 MB` user tables), and static AST/code inspection of `src/spotify_ai/`.

| Dimension | Score (0–10) | Verdict | Top Evidence-Backed Bottlenecks |
|---|---:|---|---|
| **UI/UX & Accessibility** | **6.2** | Needs P0/P1 fixes | Zero horizontal overflow (`ovfX=0`), good mobile nav skeleton, **but** 150 unlabeled buttons on `/time-machine` (31 on `/insights`, 20 on `/explore`), 3 broken `<img>` tags (missing `src`) on every route, `502` console spam + uncaught EME crash on 19/19 routes, sub-16px inputs on 9 desktop/tablet pages, raw platform enums on `/explore`, `"1 plays"` grammar artifact on `/dashboard`. |
| **Speed & Runtime Performance** | **5.4** | Needs P0 fixes | **No `GZipMiddleware`**, no `/static/*` `Cache-Control`, 16 CSS + 20–25 JS files (`1,054 KB` cold transfer) loaded on every page, render-blocking external `unpkg.com` HTMX script, 10 sequential DB awaits on `/insights` (**5,004 ms cold**, `858 KB` on `?period=all`), `/chat` takes **8,541–8,608 ms** to `networkidle`, severely stale Postgres planner stats (`listening_history` `n_live_tup=134` vs `272,681` actual rows). |
| **Features & Functions** | **6.8** | Broad but uneven | Rich feature surface (122 OpenAPI paths, 20+ pages, Hindsight + pgvector RAG, multi-provider LLM router), **but** live `:8770` process is 3 days stale (`/library` returns `500`, `/` still serves Dashboard instead of Chat), Spotify `429` (`retry_after=61,091s`) breaks player polling across every page, `Enrichment Scheduler` is disabled, `/api/spotify/sync-status` reports `total_plays: 0`, `chat_messages.latency_ms` is 100% NULL, 10 overlapping discovery pages fragment UX. |
| **Data Completeness** | **4.6** | Critical gaps | `272,681` plays & `80,737` tracks exist, **but** 100% of tracks/albums/artists lack `image_url`, 85.17% of played tracks lack `track_features`, 98.37% lack `semantic_vibe_vectors`, 99.88% lack lyrics/sentiment, 89.61% of artists lack genres, 94.9% of playlists lack `playlist_tracks`, **117-day 2026 listening blackout** (`2026-07-15` → `2026-11-09`), 16 synthetic `fixture` rows in production `listening_history`. |
| **Code Architecture & Agentic CI** | **6.5** | Monolith & CI drift | Strong test coverage and clear conventions in `AGENTS.md`, **but** severe god-files (`queries.py` 5,406 LOC, `pages.py` 5,303 LOC, `service.py` 4,128 LOC, `routes.py` 3,244 LOC, `chat.js` 226 KB), 319 local imports + 17 `from __future__` violations, and most GitHub agentic workflows still pin `ubuntu-latest` (blocked by billing) instead of online self-hosted runners (`vps-runner` / `cloudy`). |

**Overall Weighted Health Score: `5.9 / 10` (Functional beta with strong bones, held back by unoptimized delivery, stale runtime/DB stats, accessibility regressions, and severe metadata sparsity).**

> **Note on Hindsight / Historical Doc Reconciliation:** Earlier docs and memory snapshots (e.g., `AGENTS.md` stating *"Data ends March 2026"* and older RDS records reporting `94.51%` audio feature coverage) **no longer match the active local PostgreSQL database**. Always verify claims against live SQL and current source before coding.

---

## Part 1 — Critical UI/UX & Layout Analysis

### 1.1 Live 20-Route Playwright Chromium Matrix (`1440x900` Desktop & `390x844` Mobile)

Measured live against `http://127.0.0.1:8770` on 2026-12-18 (full `networkidle`, uncached first route then warm browser context):

| Route | HTTP | Desktop Load / DCL | Mobile Load / DCL | DOM Nodes | CSS/JS Files | Overflow X / Clip | `<40px` Targets (D / M) | `<16px` Inputs (D / M) | Broken `<img>` | Unlabeled `<button>` (D / M) | Console / Net Errors | Visible Artifacts |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `/` | 200 | 2,798 / 752 ms | 2,063 / 460 ms | 1,828 | 16 / 20 | 0 / 0 | 13 / 0 | 0 / 0 | 3 / 3 | 7 / 10 | 3 / 2 (`502`) | `1 plays` (M), serves Dashboard on stale `:8770` |
| `/dashboard` | 200 | 1,442 / 459 ms | 1,246 / 260 ms | 1,832 | 16 / 20 | 0 / 0 | 13 / 0 | 0 / 0 | 3 / 3 | 14 / 10 | 3 / 2 (`502`) | `1 plays` (M) |
| `/chat` | 200 | **8,541** / 335 ms | **8,608** / 377 ms | 2,171 | 17 / 25 | 0 / 0 | **39** / 3 | **4** / 0 | 3 / 3 | 12 / 12 | 3 / 2 (`502`) | `chat-input` 15.5px, selects 11.5px |
| `/library` | **500** | 790 / 280 ms | 698 / 189 ms | 7 | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 | 1 / 1 (`500`) | Live `:8770` crashes (current `master` returns `200`, 90 KB) |
| `/insights` | 200 | 1,599 / 585 ms | 1,634 / 422 ms | **3,670** | 16 / 22 | 0 / 0 | **71** / 5 | **4** / 0 | 3 / 3 | **31 / 31** | 3 / 2 (`502`) | Search/drift selects 14px; 5,004 ms cold TTFB |
| `/history` | 200 | 1,121 / 256 ms | 1,040 / 223 ms | 1,304 | 16 / 20 | 0 / 0 | 5 / 0 | 0 / 0 | 3 / 3 | **14 / 17** | 3 / 2 (`502`) | Non-virtualized play rows |
| `/discover` | 200 | 1,091 / 157 ms | 1,147 / 155 ms | 954 | 16 / 23 | 0 / 0 | 5 / 0 | 0 / 0 | 3 / 3 | 0 / 0 | 4 / 3 (`502`) | 5 sub-routes fragment discovery |
| `/recommend` | 200 | 938 / 169 ms | 1,069 / 213 ms | 977 | 16 / 20 | 0 / 0 | 7 / 0 | 1 / 0 | 3 / 3 | 0 / 0 | 3 / 2 (`502`) | `seed-search` 14px |
| `/memory` | 200 | 1,270 / 454 ms | 1,199 / 357 ms | 973 | 16 / 22 | 0 / 0 | 5 / 0 | 1 / 0 | 3 / 3 | 0 / 0 | 3 / 2 (`502`) | `memory-search` 14px |
| `/explore` | 200 | 1,977 / 991 ms | 1,263 / 418 ms | 1,692 | 17 / 22 | 0 / 0 | 14 / 0 | **4** / 0 | 3 / 3 | **7 / 20** | 3 / 2 (`502`) | **Raw platform enums** (`Windows 10 (10.0...)`), filters 11.9px |
| `/visualizer` | 200 | 1,146 / 293 ms | 943 / 153 ms | 756 | 16 / 20 | 0 / 0 | 11 / 0 | 1 / 0 | 3 / 3 | 0 / 0 | 3 / 2 (`502`) | `track-selector` 12.3px |
| `/cultural` | 200 | 970 / 191 ms | 913 / 149 ms | 1,381 | 16 / 20 | 0 / 0 | **65** / 0 | 0 / 0 | 3 / 3 | 0 / 0 | 3 / 2 (`502`) | Dense small tag/source controls |
| `/time-machine` | 200 | 1,810 / 854 ms | 1,928 / 788 ms | **3,398** | 16 / 20 | 0 / 0 | 7 / 0 | 2 / 0 | 3 / 3 | **146 / 150** | 3 / 2 (`502`) | `on`/`window_days` 13.3px; 469 KB HTML |
| `/year-in-review` | 200 | 953 / 194 ms | 1,015 / 191 ms | 985 | 16 / 20 | 0 / 0 | 15 / **10** | 0 / 0 | 3 / 3 | 0 / 0 | 3 / 2 (`502`) | 10 undersized mobile targets; skewed by 117-day 2026 gap |
| `/compatibility` | 200 | 891 / 149 ms | 1,082 / 212 ms | 755 | 16 / 20 | 0 / 0 | 5 / 0 | 2 / 0 | 3 / 3 | 0 / 0 | 3 / 2 (`502`) | User selects 12px |
| `/quiz` | 200 | 916 / 149 ms | 904 / 147 ms | 734 | 16 / 20 | 0 / 0 | 5 / 0 | 0 / 0 | 3 / 3 | 0 / 0 | 3 / 2 (`502`) | Clean layout |
| `/digest` | 200 | 1,203 / 252 ms | 892 / 135 ms | 745 | 16 / 20 | 0 / 0 | 5 / 0 | 0 / 0 | 3 / 3 | 0 / 0 | 3 / 2 (`502`) | Clean layout |
| `/jobs` | 200 | 1,199 / 320 ms | 939 / 184 ms | 910 | 16 / 20 | 0 / 0 | 5 / 0 | 0 / 0 | 3 / 3 | 0 / 0 | 3 / 2 (`502`) | Hidden behind `dev-only-control` |
| `/system-status` | 200 | 1,117 / 265 ms | 949 / 141 ms | 871 | 16 / 20 | 0 / 0 | 5 / 0 | 0 / 0 | 3 / 3 | 0 / 0 | 3 / 2 (`502`) | Hidden behind `dev-only-control` |
| `/settings` | 200 | 1,133 / 271 ms | 1,012 / 200 ms | 1,259 | 16 / 21 | 0 / 0 | 5 / 0 | 3 / 0 | 3 / 3 | 0 / 0 | 3 / 2 (`502`) | Provider/model/debug-filter selects 14px |

### 1.2 Detailed UI/UX Defects (Prioritized)

#### P0 — Broken Runtime Shell & Global Error Pollution
1. **Every route logs 2–3 HTTP `502` errors + 1 uncaught JS `PAGEERR` on load:**
   - `GET /api/spotify/player/state` returns `502 Bad Gateway` (`GET /me/player answered 429`) twice immediately on boot (`src/spotify_ai/web/static/js/player.js` + `chat-player.js`). The server should cache/honor Spotify `Retry-After` and return a structured `200` `{state: "rate_limited", retry_after_seconds: ...}` payload instead of turning upstream rate limits into `502` console errors on every navigation.
   - `PAGEERR: No supported keysystem was found.` fires unhandled on every page in headless/non-EME browsers when initializing the Spotify Web Playback SDK. Guard SDK bootstrap behind `navigator.requestMediaKeySystemAccess` capability checks and catch rejected promises cleanly.
2. **Production Process Drift (`/` vs `/chat`, `/library` 500):**
   - The running uvicorn daemon on `:8770` (started `2026-12-15 22:05`) is out of sync with `master`: `GET /` still renders `Dashboard` even though `src/spotify_ai/web/templates/base.html` routes the **Chat** tab & sidebar link to `/`, and `GET /library` crashes with `500` (fixed in `src/spotify_ai/web/pages.py` via server-side pagination, where `TestClient` returns `200` / 90 KB). Add a build-SHA mismatch warning or health check comparing `HEAD` vs running process SHA.

#### P1 — Accessibility, Touch Ergonomics & Broken Markup
3. **Massive Unlabeled Icon-Button Regression (up to 150 per page):**
   - `.ui-track-action-queue` and sibling track-row icon buttons render `<button>` elements with SVG icons and **neither visible text nor `aria-label` / `title`**, producing **150 unlabeled buttons on `/time-machine`**, **31 on `/insights`**, **20 on `/explore`**, **17 on `/history`**, **12 on `/chat`**, and **10–14 on `/dashboard`**. Fix centrally in `src/spotify_ai/web/templates/partials/_macros.html` (and any template rendering `.ui-track-action-*`).
4. **3 Broken `<img>` Elements Rendered on Every Page (19/19 routes):**
   - `src/spotify_ai/web/templates/partials/_mini_player.html` lines 29 (`#mp-art`) & 83 (`#pd-art`) and `src/spotify_ai/web/templates/partials/_chat_player.html` line 31 (`[data-chat-player-role="art"]`) emit `<img ... hidden>` with **no `src` attribute**. Browsers report `complete=true, naturalWidth=0` (broken image state). Use a minimal inline `data:image/svg+xml` transparent placeholder or create/attach the `<img>` dynamically only when `artUrl` is non-empty.
5. **Undersized Touch Targets on Mobile & Dense Desktop Views:**
   - Mobile (`390x844`): `/year-in-review` has **10** controls `<40px`, `/insights` has **5**, `/chat` has **3**.
   - Desktop (`1440x900`): `#sidebar-collapse` is `32x32px`; sidebar `<summary>` groups are `17px` tall; `/insights` has `71`, `/cultural` has `65`, `/chat` has `39` controls `<40px`. Enforce `min-height: 44px; min-width: 44px` on all interactive controls at touch breakpoints (`pointer: coarse` and `<= 768px`).
6. **Sub-16px Form Inputs Across 9 Routes (Tablet / Narrow Desktop iOS Zoom):**
   - `/chat`: `#chat-input` is `15.5px` and model/persona `<select>` elements are `11.5px`.
   - `/explore` (`11.9px`), `/compatibility` (`12px`), `/visualizer` (`12.3px`), `/time-machine` (`13.3px`), `/insights`, `/recommend`, `/memory`, `/settings` (`14px`). Standardize all text inputs and selects to `>= 16px` (`1rem`) or `max(16px, ...)` across touch-capable viewports.
7. **Visible Copy & Normalization Leaks:**
   - `/explore` surfaces raw unnormalized Spotify platform strings (`Windows 10 (10.0.17134; x64)`, `Android OS 6.0.1 API 23...`). Apply the same platform-family normalizer used on `/dashboard` (`service.platform_families()`).
   - `/` & `/dashboard` render `"1 plays"` instead of `"1 play"`. Add a Jinja pluralize filter/macro (`{{ n }} {{ 'play' if n == 1 else 'plays' }}`).
   - `/ingest-health/banner` displays a warning banner with `data-root-cause="unknown"` on every page; map Spotify `429 QUOTA_EXCEEDED` in `sync_state.new_releases` to an explicit, calm `"Spotify API rate-limited (backing off)"` root cause rather than `"unknown"`.

#### P2 — Information Architecture & Chrome Clarity
8. **Discovery / Analytics Fragmentation (10 Overlapping Routes):**
   - Users must navigate between `/discover`, `/discover/similar`, `/discover/discography`, `/discover/genres`, `/discover/unknown`, `/discover/releases`, `/recommend`, `/explore`, `/cultural`, and `/quiz`. Consolidate discovery entry points behind `/discover` tabs or clear cards and add permanent `301`/`307` redirects for intuitive aliases currently returning `404`: `/playlists` → `/library`, `/year-review` → `/year-in-review`, `/blend` → `/compatibility`.
9. **Persistent Global Chrome Overhead:**
   - Every non-chat page renders the entire `_chat_sheet.html`, `_mini_player.html` (plus full `#player-drawer` dialog), `_debug_console.html`, and `#command-palette` markup in the initial HTML (~70 KB baseline HTML even for `/digest` and `/cultural`). Lazy-load `#debug-console` and `#chat-sheet` body via HTMX on first open.

---

## Part 2 — Speed & Performance Deep-Dive

### 2.1 Measured Page & API Latency Profile

| Endpoint | Cold | Warm | Uncompressed Size | `Content-Encoding` | `Cache-Control` | Primary Bottleneck |
|---|---:|---:|---:|---|---|---|
| `GET /insights` | **5,004.0 ms** | 44.5 ms | **371.3 KB** | None | None | 10 sequential DB `await`s + stale Postgres stats + uncompressed HTML |
| `GET /insights?period=all` | **3,359.5 ms** | 66.6 ms | **858.2 KB** | None | None | 858 KB uncompressed HTML + 3,670+ DOM nodes |
| `GET /` (cold first visit) | **3,163.9 ms** | 85.6 ms | 179.9 KB | None | None | Cold analytics + `1,054 KB` static assets across 36 requests |
| `GET /discover/genres` | **774.6 ms** | — | 86.7 KB | None | None | Unanalyzed `artists`/`listening_history` join |
| `GET /year-in-review` | **605.7 ms** | — | 93.4 KB | None | None | Full-year aggregation without `ANALYZE` stats |
| `GET /dashboard` | **485.2 ms** | **511.6 ms** | 180.3 KB | None | None | 7 sequential DB `await`s, **no warm caching** |
| `GET /time-machine` | **388.7 ms** | **334.2 ms** | **469.1 KB** | None | None | 3,398 DOM nodes, uncompressed, uncached |
| `GET /discover/unknown` | **346.9 ms** | — | 86.4 KB | None | None | Anti-join over unanalyzed tables |
| `GET /explore` | **331.7 ms** | 7.2 ms | 190.8 KB | None | None | Heavy cold chart dataset |
| `GET /memory` | 239.6 ms | 158.7 ms | 120.7 KB | None | None | Uncached memory + Hindsight status round-trip |
| `GET /api/chat/suggestions` | **1,239.9 ms** | — | 1.8 KB | None | None | Blocks `/chat` perceived readiness; uncached per load |
| `GET /api/recommend/for-you` | **999.5 ms** | — | 21.6 KB | None | None | Heavy scoring pass per request |
| `GET /api/system/llm/health` | **754.5 ms** | — | 8.2 KB | None | None | Active upstream probe on cold TTL (15s) |
| `GET /api/hindsight/status` | **367.1 ms** | — | 0.4 KB | None | None | Synchronous HTTP call to `127.0.0.1:8888` |
| `GET /api/system/llm` | 285.6 ms | — | 5.1 KB | None | None | Provider/config inspection on every load |
| `GET /api/models` | 176.8 ms | — | 5.2 KB | None | None | Live model discovery |
| `GET /chat` (browser `networkidle`) | **8,541 ms** (D) | **8,608 ms** (M) | 118 KB xfer | None | None | Cascading JS API waterfall (`25` JS files + 6 API fetches + failing player retries) |

### 2.2 Top 6 Speed Wins (Ordered by ROI)

1. **Add `GZipMiddleware` + Static `Cache-Control` in `src/spotify_ai/api/main.py` (Immediate 70–85% bandwidth drop):**
   - `main.py` currently registers CORS, API-key, session, HEAD, correlation, and security-header middleware, **but zero HTTP compression**. Adding `GZipMiddleware(minimum_size=500)` immediately shrinks `/insights?period=all` from ~858 KB to ~120 KB and cold static transfer from `1,054 KB` to ~220 KB.
   - **Important SSE caveat:** Ensure `GZipMiddleware` skips `text/event-stream` (or configure Starlette's `GZipMiddleware` safely — Starlette skips streaming compression when `Content-Encoding` is set or wrap a small middleware that bypasses `/api/chat/stream` and `/api/chat/query` SSE responses so chunks flush without buffering!).
   - Serve `/static/*` with `Cache-Control: public, max-age=3600` (or `immutable` with an app-boot `?v=<git_sha>` query string helper in Jinja templates) so repeat navigations stop revalidating 36 files.
2. **Run `ANALYZE` on PostgreSQL & Schedule Periodic `ANALYZE` (Immediate 2x–5x SQL speedup):**
   - Live `pg_stat_user_tables` proves PostgreSQL has **never analyzed** the bulk-loaded tables:
     - `listening_history`: `272,681` live rows (`77.57 MB`) → planner sees **`134` rows** (`last_analyze = NULL`)!
     - `playlist_tracks`: `157,554` live rows (`21.01 MB`) → planner sees **`23` rows**!
     - `albums`: `74,372` live rows (`13.04 MB`) → planner sees **`17` rows**!
     - `artists`: `30,228` live rows (`8.33 MB`) → planner sees **`2` rows**!
     - `track_features`: `8,200` live rows (`6.84 MB`) → planner sees **`200` rows**!
   - Stale statistics force disastrous nested-loop plans instead of hash/merge joins. Add an `ANALYZE` maintenance task after bulk imports and inside `scripts/db_health_and_analyze.py`.
3. **Eliminate Global Asset Bloat & Render-Blocking External CDN in `src/spotify_ai/web/templates/base.html`:**
   - Static CSS + JS total **`1,240 KB`** (`chat.js` 226 KB, `chat.css` 147 KB, `studio.css` 99 KB, `style.css` 81 KB, `player.js` 56 KB, `chat-page.js` 43 KB, `memory.css` 41 KB, `components.css` 38 KB, `debug-console.js` 37 KB, `hindsight-graph.js` 37 KB).
   - Remove the 2 empty stub stylesheets loaded on every page: `page-library.css` (106 B) and `page-you.css` (104 B).
   - Scope page-specific CSS (`dashboard.css`, `memory.css`, `settings.css`, `page-discover.css`) to their respective template `{% block head %}` instead of loading all 16 sheets on every route.
   - Replace render-blocking `<script src="https://unpkg.com/htmx.org@2.0.4"></script>` in `<head>` with a vendored local copy (`/static/js/vendor/htmx.min.js` with `defer`) so PWA offline mode works and third-party CDN latency/outages never block first paint.
   - Load `debug-console.js` (37 KB) and `debug.css` (9.5 KB) lazily only when Developer Mode is enabled.
4. **Break Up Sequential DB Waterfalls in `page_dashboard` (7 awaits) and `page_insights` (10 awaits):**
   - In `src/spotify_ai/web/pages.py`, `page_dashboard` (L864–L906) and `page_insights` (L1032–L1085) execute 7 and 10 sequential `await` calls on one request-scoped `AsyncSession`.
   - Add short-TTL (30–60s) in-memory caching keyed by `(period, latest_play_ts)` for `dashboard_summary`, `period_totals`, `platform_families`, and `insights_summary`, and/or load below-the-fold panels (`mood_map`, `tempo_breakdown`, `sound_radar`, `streak_calendar`) via parallel pooled sessions or lazy `hx-trigger="revealed"` fragments.
5. **Fix `/chat` 8.5-Second `networkidle` Waterfall:**
   - Cache `/api/chat/suggestions` (`1,240 ms`) for 5 minutes per session/surface and serve stale-while-revalidate.
   - Do not block initial chat interactivity on `/api/system/llm/health` (`754 ms`) or `/api/hindsight/status` (`367 ms`); fetch lazily on model-picker open or with short client timeouts, and stop double-polling `/api/spotify/player/state`.
6. **Trim Heavy DOM Trees (`/insights` 3,670 nodes, `/time-machine` 3,398 nodes):**
   - Paginate or window `/time-machine` track lists (currently dumps `469 KB` / 3,398 nodes in one response) and defer secondary `/insights` tabs until selected.

---

## Part 3 — Features & Functions Completeness Audit

| Domain | Feature / Endpoint | Live Status | Concrete Gaps & Issues Found |
|---|---|---|---|
| **Core Navigation** | `/` (Chat) & `/dashboard` | **Degraded on live `:8770`** | Codebase `master` sets `/` to Chat (`pages.py:930`), but stale `:8770` process still serves Dashboard on `/`. Sidebar/tabbar links point Chat → `/`. |
| **Chat & AI** | `/chat`, `/api/chat/stream`, `/api/models`, `/api/system/llm` | **Working (slow init)** | Active rail `opencode_go / deepseek-v4.1-flash` healthy (`1,039` LLM calls logged). However `/chat` takes `8.5s` to settle, `chat_messages.latency_ms` is **100% NULL** (`0/722`), synthetic session `a6-e2e` pollutes session list, and `WebSearchHandler` is simulated (no real HTTP search). |
| **Memory & Hindsight** | `/memory`, `/api/memory`, `/api/hindsight/status`, `/api/hindsight/synthesize` | **Working (partial drift)** | Hindsight live at `127.0.0.1:8888` (`1,517` bank memories, `520` docs, `752` observations). Local Postgres has `595` rows (`499` synced, `80` missing `memory_vector`, `27` missing sentiment/mood). `POST /api/hindsight/synthesize` needs clear non-blocking status feedback. |
| **Spotify OAuth & Player** | `/api/spotify/connection`, `/api/spotify/player/state`, `_mini_player.html` | **Degraded (429 storm)** | Account `willexmen` (`premium`) is connected in Postgres (`1` token, full 22 scopes), **but** Spotify API returns `429` (`retry_after=61,091s`), causing `/api/spotify/player/state` to emit `502` twice per page load; Web Playback SDK throws uncaught EME error in unsupported browsers. |
| **Library & Playlists** | `/library`, `/library/liked`, `/playlist/{id}`, `/api/spotify/playlists/*` | **Fixed on `master`, `500` on `:8770`** | `master` paginates `1,137` playlists at 60/page (`200 OK`), but live `:8770` returns `500`. Only `58/1,137` playlists have `playlist_tracks` rows; 100% have `total_duration_ms = 0`; `covers.playlist_covers` has `0` rows. |
| **Analytics & Insights** | `/insights`, `/history`, `/explore`, `/time-machine`, `/year-in-review` | **Working (slow / sparse)** | All render `200`, but `/insights` is `5.0s` cold (`858 KB` on `?period=all`), `/explore` leaks raw platform strings, `/time-machine` has 150 unlabeled buttons, and mood/audio panels suffer from 85% missing `track_features`. |
| **Discovery & Recs** | `/discover/*`, `/recommend`, `/cultural`, `/quiz`, `/visualizer` | **Working (fragmented)** | `/api/recommend/for-you` works (`profile_version=278`, confidence `0.855`, `999.5 ms`), `/cultural` has `177` active refs, **but** `ingest.releases` has failed `77` times in a row (Spotify `429`), `discover.daily` has failed `44` times since `2026-12-15`, and 10 separate pages split the UX. |
| **Sync & Schedulers** | `/api/system/learning`, `/api/system/scheduler`, `/api/spotify/sync-status` | **Partial / Buggy** | `LearningScheduler` is running (`875` ticks), **but** `EnrichmentScheduler` is disabled (`enabled: false, run_count: 0`), `/api/spotify/sync-status` erroneously reports `"total_plays": 0` (actual: `272,681`), and `ingest.releases` ignores `Retry-After`. |
| **Agentic GitHub CI** | `.github/workflows/*.yml` | **Partially Blocked** | Two self-hosted runners (`cloudy-vps`, `onecom-vps`) are online (`vars.RUNNER_LABEL=vps-runner`, `vars.TESTS_RUNNER_LABEL=cloudy`), **but** only `tests.yml` and `deepseek-dynamic-workflow.yml` use them. All other agentic workflows (`opencode-variants.yml`, `deepseek-cr.yml`, `deepseek-task.yml`, `gemini-*.yml`, `aw-*.lock.yml`) hardcode `ubuntu-latest` and fail immediately on GitHub's billing limit. |

---

## Part 4 — Missing Data & Database Coverage Audit (Live Postgres Ground Truth)

Direct read-only audit of `127.0.0.1:5432` on 2026-12-18 (`192.27 MB` across 39 user tables, 4 materialized views):

### 4.1 Critical Missing-Data Matrix

| Table / Column | Live Total | Missing / Empty | Missing % | User-Facing Impact & Recommended Fix |
|---|---:|---:|---:|---|
| `tracks.image_url` | 80,737 | **80,737** | **100.00%** | No track thumbnails anywhere in DB; forces runtime Spotify API fetches or blank fallbacks. Backfill via batched `/v1/tracks` (50 IDs/call) after 429 cooldown. |
| `albums.image_url` | 74,372 | **74,372** | **100.00%** | No album covers cached in DB; `/album/cover/{id}` always cold-misses. Backfill from album metadata. |
| `artists.image_url` | 30,228 | **30,228** | **100.00%** | No artist photos cached in DB. Backfill top 2,000 played artists first. |
| `tracks.cultural_relevance_tags` | 80,737 | **80,737** | **100.00%** | `177` `cultural_references` exist, but 0 tracks are tagged. Wire artist→track tag propagation job. |
| `user_playlists.total_duration_ms` | 1,137 | **1,137** | **100.00%** | Every playlist displays `0m` duration. Recompute from `SUM(tracks.duration_ms)` join on `playlist_tracks`. |
| `chat_messages.latency_ms` | 722 | **722** | **100.00%** | Zero stored chat response latency telemetry. Persist `elapsed_ms` when saving assistant turns in `src/spotify_ai/ai/routes.py`. |
| `tracks.lyrical_sentiment_score` | 80,737 | **80,641** | **99.88%** | Only 96 tracks scored; sentiment filters return near-empty. Enable throttled background sentiment backfill on top played tracks. |
| `lyrics.track_lyrics` | 80,737 | **80,637** | **99.88%** | Only 100 rows (`96` found, `89` synced). Prioritize top 1,000 most-played tracks via LRCLIB/Genius with caching. |
| `semantic_vibe_vectors` | 80,737 | **79,423** | **98.37%** | Only `1,314` (`1.63%`) tracks have 128d vibe vectors. Enable `EnrichmentScheduler` (`mode=vibe`) prioritized by play count DESC. |
| `playlist_tracks` (playlist coverage) | 1,137 playlists | **1,079 playlists** | **94.90%** | Only `58` playlists (`157,554` rows) have track membership synced; `70` playlists have `track_count=0`, `551` lack descriptions. |
| `track_features` (catalog / played) | 80,737 / 54,487 | **72,537 / 46,407** | **89.84% / 85.17%** | **Biggest analytics gap:** Mood Map, Audio Radar, Tempo Breakdown, and Novelty/Diversity sliders only see `14.83%` of played tracks. Re-import historical Skiley/ReccoBeats audio features backup or run ReccoBeats/SoundNet backfill (note: Spotify deprecated `/v1/audio-features` for new apps). |
| `artists.genres` | 30,228 | **27,086** | **89.61%** | Genre Explorer & charts miss ~90% of artists (`genre.artist_genre_source` has `7,395` rows not fully merged back to `artists.genres`). |
| `artists.popularity` / `spotify_id` | 30,228 | **25,503 / 25,498** | **84.37% / 84.35%** | Deep-links and popularity filters fail on 84% of artists. |
| `tracks.historical_skip_ratio` | 80,737 | **26,289** | **32.56%** | Recompute from `listening_history` in one SQL batch update. |
| `conversation_memory.memory_vector` | 595 | **80** | **13.45%** | 80 memories invisible to pgvector cosine search; `27` also lack `sentiment_score`/`mood_tag`; `96` not synced to `lifecycle.hindsight_sync_state`. |
| `tracks.duration_ms` | 80,737 | **840** | **1.04%** | Missing/zero track durations skew total-hours math slightly. |

### 4.2 Temporal Coverage Gap, Data Pollution & Empty Tables

1. **117-Day 2026 Listening History Blackout (`2026-07-15` → `2026-11-09`):**
   - `spotify_extended_streaming`: `272,413` plays (`2009-02-17` to `2026-07-15`).
   - `spotify_api_sync`: `252` plays (`2026-11-09` to `2026-12-18`).
   - **August, September, and October 2026 have literally ZERO plays (`0` rows)**, distorting `/year-in-review`, listening streaks, and 365-day trends. **Action:** Request a fresh Spotify Extended Streaming History export for H2 2026 (owner action) AND render a transparent data-gap annotation on charts when a >14-day zero-play window occurs.
2. **Production Fixture Pollution:**
   - `listening_history` contains **16 synthetic `data_source = 'fixture'` rows** (`2026-01`: 2, `2026-02`: 2, `2026-03`: 12) and `chat_sessions` contains synthetic session `a6-e2e`. Filter `data_source != 'fixture'` or purge fixture rows via a one-time hygiene script.
3. **Six Completely Empty Feature Tables (`0` rows):**
   - `saved_albums`, `followed_users`, `user_profiles`, `covers.playlist_covers`, `lyrics.track_lyrics_translations`, `studio.playlist_copies`.
4. **Unnormalized Historical Platform Strings:**
   - `listening_history.platform` mixes normalized tokens (`ios`: 40,015; `android`: 29,497; `cast`: 8,504; `windows`: 7,978) with legacy verbose strings (`Windows 10 (10.0.17134; x64)`: 16,489; `Android OS 6.0.1 API 23 (samsung, SM-G930F)`: 7,905; etc.).
5. **Materialized Views vs Planner Stats:**
   - Materialized views (`daily_listening`: 3,691 rows, `artist_affinity`: 12,849, `hourly_patterns`: 24, `platform_usage`: 310) ARE populated and current through `2026-12-18`, **but** base tables have `last_analyze = NULL` (`n_live_tup` off by `2,000x`–`15,000x`).

---

## Part 5 — Prioritized Parallel Execution Roadmap (Disjoint Agentic Tracks)

To enable **multiple self-serving LLMs to code and update this PR simultaneously without merge conflicts**, work is partitioned into **6 strictly disjoint file-ownership tracks**. **Rule: each agent touches ONLY files listed under its assigned track (plus its own new/targeted test file).**

### Track A — Backend HTTP Speed, Compression, Spotify 429 Circuit-Breaker & Sync Status (`P0`)
- **Exclusive File Scope:**
  - `src/spotify_ai/api/main.py`
  - `src/spotify_ai/api/player_api.py`
  - `src/spotify_ai/api/spotify_routes.py`
  - `tests/test_http_perf_and_rate_limit.py` (new)
- **Atomic Deliverables:**
  1. Add SSE-safe HTTP gzip compression middleware in `main.py` (compress HTML/JSON/CSS/JS `>= 500` bytes; **never** buffer `text/event-stream` or `/api/chat/stream` / `/api/chat/query`).
  2. Add `Cache-Control: public, max-age=3600` middleware header for `/static/*` responses (keeping `/sw.js` at `no-cache`).
  3. Add an in-process Spotify `429 Retry-After` circuit-breaker in `player_api.py` so `/api/spotify/player/state` returns HTTP `200` with `{"connected": true, "playing": false, "reason": "rate_limited", "retry_after_seconds": <n>}` instead of spamming HTTP `502` twice on every page load.
  4. Fix `/api/spotify/sync-status` in `spotify_routes.py` so `total_plays` queries `COUNT(*)` from `listening_history` (instead of returning `0`).
- **Verification:** `uv run ruff format --check && uv run ruff check && uv run pytest -v --tb=short tests/test_http_perf_and_rate_limit.py tests/test_spotify_oauth.py`

### Track B — UI/UX Accessibility, Broken `<img>` Markup, EME Guard & Copy Polish (`P0/P1`)
- **Exclusive File Scope:**
  - `src/spotify_ai/web/templates/partials/_macros.html`
  - `src/spotify_ai/web/templates/partials/_mini_player.html`
  - `src/spotify_ai/web/templates/partials/_chat_player.html`
  - `src/spotify_ai/web/static/js/player.js`
  - `src/spotify_ai/web/static/css/components.css`
  - `tests/test_ui_accessibility_fixes.py` (new)
- **Atomic Deliverables:**
  1. Add explicit `aria-label` (e.g. `aria-label="Queue {{ track_name }}"` / `"Queue track"`) and `title` to `.ui-track-action-queue` and all icon-only track action buttons in `_macros.html` (eliminating 150 unlabeled buttons on `/time-machine`, 31 on `/insights`, 20 on `/explore`, 17 on `/history`, 12 on `/chat`).
  2. Fix pluralization in `_macros.html` / track/artist row macros so `1` renders `"1 play"` instead of `"1 plays"`.
  3. Fix broken empty `<img ... hidden>` without `src` in `_mini_player.html` (`#mp-art`, `#pd-art`) and `_chat_player.html` (`[data-chat-player-role="art"]`) by setting a valid transparent SVG `src="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='1' height='1'/%3E"` (or clearing cleanly without triggering broken-image checks) while respecting the B-1 zero-hex-literal ratchet in templates.
  4. Guard Spotify Web Playback SDK initialization in `player.js` against `No supported keysystem was found` EME errors and add exponential backoff on `rate_limited` / `429` responses (also deduplicate concurrent `/api/spotify/player/state` boot fetches).
  5. Enforce `font-size: max(16px, 1rem)` on text/search inputs and selects at touch/narrow viewports and `min-height: 44px; min-width: 44px` for mobile icon buttons in `components.css`.
- **Verification:** `uv run ruff format --check && uv run ruff check && uv run pytest -v --tb=short tests/test_ui_accessibility_fixes.py tests/test_v02_overhaul.py`

### Track C — Frontend Asset Waterfall, Route Aliases, Platform Normalization & DB Analyze Script (`P1`)
- **Exclusive File Scope:**
  - `src/spotify_ai/web/templates/base.html`
  - `src/spotify_ai/web/pages.py`
  - `scripts/db_health_and_analyze.py` (new)
  - `tests/test_route_aliases_and_db_health.py` (new)
- **Atomic Deliverables:**
  1. Remove the two empty ~105-byte stub CSS links (`page-library.css`, `page-you.css`) from `base.html` and add `defer` to the HTMX `<script>` tag (making sure HTMX tests and `test_tab_nav.py` still pass!).
  2. Add clean `307` redirect routes in `pages.py` for `/playlists` → `/library`, `/year-review` → `/year-in-review`, and `/blend` → `/compatibility` (eliminating `404`s on natural URLs).
  3. Fix the PRISM local-import violation in `pages.py:1397` (`async_session_factory` inside `_count_liked` → top-level import) and normalize raw platform strings in `/explore` context.
  4. Add `scripts/db_health_and_analyze.py` (CLI tool with `--dry-run`, `--analyze`, `--json`) that checks `pg_stat_user_tables` staleness, runs `ANALYZE` on core tables when `--analyze` is passed, and prints the missing-data coverage scorecard.
- **Verification:** `uv run ruff format --check && uv run ruff check && uv run pytest -v --tb=short tests/test_route_aliases_and_db_health.py tests/test_tab_nav.py tests/test_web_pages.py`

### Track D — Chat Latency Telemetry, `/chat` Boot Speed & Suggestions Caching (`P1`)
- **Exclusive File Scope:**
  - `src/spotify_ai/ai/routes.py`
  - `src/spotify_ai/web/static/chat.js`
  - `tests/test_chat_telemetry_and_cache.py` (new)
- **Atomic Deliverables:**
  1. Persist actual `latency_ms` on every assistant `chat_messages` row in `src/spotify_ai/ai/routes.py` (currently 100% NULL across 722 rows).
  2. Add a 5-minute TTL cache for `GET /api/chat/suggestions` (cutting `1,240 ms` cold latency to `<5 ms` warm).
  3. Defer non-essential `/api/system/llm/health` and `/api/hindsight/status` calls in `chat.js` until after first paint / model-picker open to cut `/chat` `networkidle` from `8.5s` to `<1.5s`.

### Track E — Data Backfill Pipelines & Hygiene (`P1/P2`)
- **Exclusive File Scope:**
  - `src/spotify_ai/services/ingest_service.py`
  - `src/spotify_ai/enrichment/`
  - `scripts/backfill_missing_data.py` (new)
- **Atomic Deliverables:**
  1. Respect Spotify `Retry-After` headers in `ingest.releases` (store `retry_after_until` in `sync_state.details` and skip runs while cooling down instead of logging 77 consecutive errors).
  2. Build an idempotent, play-count-prioritized backfill CLI (`scripts/backfill_missing_data.py`) to:
     - Recompute `user_playlists.total_duration_ms` and `tracks.historical_skip_ratio` in SQL (zero external API cost).
     - Merge existing `genre.artist_genre_source` (`7,395` rows) into `artists.genres`.
     - Backfill missing `conversation_memory.memory_vector` (`80` rows) and sync unsynced `lifecycle.hindsight_sync_state` (`96` rows).
     - Purge or quarantine synthetic `data_source = 'fixture'` rows (`16` rows).
     - Incrementally backfill `semantic_vibe_vectors` (`1.63%` → target `>= 25%` of top-played tracks) and `tracks`/`albums`/`artists` `image_url`.

### Track F — Agentic GitHub Workflow Self-Hosted Runner Routing & Monolith Decomposition (`P2`)
- **Exclusive File Scope:**
  - `.github/workflows/opencode-variants.yml`
  - `.github/workflows/deepseek-cr.yml`
  - `.github/workflows/deepseek-task.yml`
  - `.github/workflows/gemini-dispatch.yml`
  - `.github/workflows/gemini-review.yml`
  - `.github/workflows/gemini-invoke.yml`
  - `.github/workflows/gemini-plan-execute.yml`
- **Atomic Deliverables:**
  1. Route `runs-on:` to `${{ vars.RUNNER_LABEL || 'ubuntu-latest' }}` (matching `deepseek-dynamic-workflow.yml`) so all agentic PR workflows execute cleanly on the online `vps-runner` self-hosted runners instead of failing on GitHub `ubuntu-latest` billing limits.
  2. Follow-up refactor (separate PR): split `pages.py` (5,303 LOC) into `web/routes/{dashboard,insights,library,discover,memory,system}.py` and `queries.py` (5,406 LOC) by domain.

---

## Part 6 — Playbook, Tips & Guardrails for LLMs and Agentic Workflows

Follow these concrete operational rules whenever an autonomous LLM or multi-agent swarm contributes to this repository:

### 6.1 Non-Negotiable Repository Rules (PRISM-Enforced)
1. **Always use `uv run`:** Never invoke bare `python` or `pytest`. Always run `uv run python`, `uv run pytest`, `uv run ruff format`, `uv run ruff check`.
2. **No `from __future__ import annotations`:** Python 3.14 native lazy annotations are standard. Do not add new occurrences (17 legacy ones remain as tech debt).
3. **No `# type: ignore`:** Currently `0` across `src/spotify_ai/` — keep it at `0`. Fix the real type annotation.
4. **Top-level imports only (no local imports, no `TYPE_CHECKING`):** Move shared types to a neutral module if circular imports arise. (319 legacy local imports exist; never introduce new ones.)
5. **All DB access via `src/spotify_ai/db/session.py`:** Never open raw `psycopg2`/`asyncpg` connections.
6. **Commit trailer:** Include `Co-Authored-By: Claude <noreply@anthropic.com>` (or your agent trailer per `AGENTS.md`) on AI-assisted commits.
7. **Always run full pre-push gates:**
   ```bash
   uv run ruff format && uv run ruff check --fix
   uv run ruff format --check && uv run ruff check
   uv run pytest -v --tb=short <targeted tests>
   uv run python scripts/check_doc_refs.py
   ```

### 6.2 Hidden Traps & Ratchets That Trip Up LLMs
- **Template Hex-Color Ratchet (B-1):** Several templates (`base.html`, `_mini_player.html`, `_chat_player.html`) are monitored by a test ratchet that counts inline hex color literals (`#xxxxxx`) and fails CI if the count increases! Always use CSS custom properties (`var(--color-*)`) from `design-tokens.css` instead of raw hex colors.
- **Documentation Cross-Reference Checker (`scripts/check_doc_refs.py`):** Every bold `**Xxx-n**` token in live markdown docs is validated against `ROADMAP.md` IDs, and every relative markdown link must resolve to an existing file. Run `uv run python scripts/check_doc_refs.py` after any doc edit!
- **Navigation Sync Test (`tests/test_tab_nav.py`):** Changing routes or tab links in `base.html` must stay consistent with `pages.py` routes and `tab_sections`. Always run `uv run pytest tests/test_tab_nav.py tests/test_web_pages.py` after touching `base.html` or `pages.py`.
- **SSE Buffering Hazard:** Any middleware added to `api/main.py` (especially `GZipMiddleware`) MUST bypass `text/event-stream` responses, or `/api/chat/stream` will buffer until stream completion and break real-time token streaming.
- **Test Async Convention:** Standard unit tests use `asyncio.run(...)` inside sync `def test_*` methods (NOT `@pytest.mark.asyncio`). Scraper tests use `@pytest.mark.anyio`; smoke tests use `@pytest.mark.asyncio`.
- **Stale Live Daemon Awareness:** Local port `8770` runs under a long-lived process and does NOT auto-reload on file edits. Never confuse a stale `:8770` response with current branch code — verify against `TestClient(create_app())` or a temporary local uvicorn on an ephemeral port when testing changes.

### 6.3 Code Intelligence & Memory Order of Operations
Before reading large files (`pages.py` is 5,303 lines; `queries.py` is 5,406 lines; `chat.js` is 226 KB):
1. **Structural lookup first:** `codegraph explore "<symbols or question>"` or `codegraph callers|callees|impact <symbol>`.
2. **Knowledge graph query:** `graphify query "<question>"` (and run `graphify update .` after code changes).
3. **Project memory check:** Search Hindsight knowledge pages for historical decisions — **then verify every claim against live code/DB** before trusting it.

### 6.4 Multi-Agent Shared-PR Coordination Protocol
When multiple autonomous LLMs update the same pull request branch concurrently:
1. **Claim one disjoint track (Track A–F)** and strictly stay inside its file allowlist.
2. **Work in an isolated git worktree** branched from the PR head SHA.
3. **Verify locally before pushing** (`ruff format --check`, `ruff check`, targeted `pytest`).
4. **Use rebase-retry push** so parallel agents never overwrite each other's commits:
   ```bash
   for attempt in 1 2 3; do
     git fetch origin <pr-branch>
     git rebase origin/<pr-branch>
     if git push origin HEAD:<pr-branch>; then break; fi
     sleep 2
   done
   ```
5. **Post a structured completion summary** on the PR listing files changed, tests passed, and exact commit SHA.

### 6.5 Self-Serving GitHub PR Commands Available on This Repository
| Command (PR Comment) | Workflow Triggered | What It Does | Runner |
|---|---|---|---|
| *(PR opened / non-draft)* | `deepseek-dynamic-workflow.yml` | 5-phase multi-agent review + sticky comment + Replica VPS hub | `vps-runner` (self-hosted) |
| `/autoagent <task>` or `/autosolve <task>` | `deepseek-dynamic-workflow.yml` (`autonomous-code`) | Checks out PR head, plans via Replica VPS, codes + tests + self-reviews via OpenCode DeepSeek v4.1, opens draft PR targeting PR branch | `vps-runner` (self-hosted) |
| `/oc code <task>` or `/oc fix <task>` | `opencode-variants.yml` (`coding`) | Scoped autonomous coding + draft PR via `opencode-go/deepseek-v4.1-flash` | Requires Track F (`vps-runner`) |
| `@gemini-cli /approve <task>` | `gemini-dispatch.yml` → `gemini-plan-execute.yml` | Autonomous Gemini CLI code execution with repo write permissions | Requires Track F (`vps-runner`) |
| `/deepseek-task ui-chat-review` | `deepseek-task.yml` | Runs configured audit profile from `.github/deepseek-tasks.yml` | Requires Track F (`vps-runner`) |
