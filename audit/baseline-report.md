# SpotRecap Baseline Audit Report (Phase 1 & Phase 2)

- **Audit Date:** 2026-12-15
- **Target Runtime:** Local SpotRecap server (`http://127.0.0.1:8780`, live PostgreSQL DB + live Spotify API) running `/home/hoffe/repos/my-repo`
- **Viewports Audited:** Mobile PWA `380×844` (touch simulation enabled) & Desktop `1440×900`
- **Themes Audited:** Dark (default) & Light (`?theme=light`)
- **Methodology:** Automated Playwright sweep across all 19 routes × 2 viewports + interactive workflow checks (theme toggle, global chat drawer, live streaming chat, vibe quiz, developer mode toggle) + direct Vision inspection of viewport screenshots + console/network/latency telemetry.

---

## 1. Quantitative Scoring Matrix

Rubric weights: **Visual Polish & Hierarchy (20%)**, **Mobile 380px PWA Ergonomics (20%)**, **Functional & Interactive Reliability (20%)**, **Backend Sync & Live State (15%)**, **Information Architecture & Clarity (15%)**, **Enterprise & Production Readiness (10%)**.

| Route / Surface | Visual (20%) | Mobile 380px (20%) | Functional (20%) | Backend Sync (15%) | IA & Clarity (15%) | Enterprise (10%) | **Weighted Score** |
|---|---:|---:|---:|---:|---:|---:|---:|
| `/` & `/dashboard` | 8.2 | 7.8 | 8.5 | 5.0 | 8.0 | 8.5 | **7.72** |
| `/login` | 8.8 | 8.8 | 8.5 | 8.5 | 8.8 | 7.5 | **8.57** |
| `/chat` (full page) | 6.8 | 6.5 | 8.5 | 7.5 | 6.5 | 8.2 | **7.28** |
| Global Chat Sheet Drawer (`#chat-sheet`) | 5.2 | 4.8 | 7.5 | 7.5 | 5.5 | 7.8 | **6.23** |
| `/library` (Playlists) | 7.8 | 7.4 | 8.5 | 7.0 | 7.6 | 7.8 | **7.71** |
| `/insights` | 8.0 | 6.8 | 8.5 | 4.8 | 8.0 | 8.4 | **7.42** |
| `/explore` | 8.4 | 8.4 | 8.5 | 7.0 | 8.4 | 8.4 | **8.21** |
| `/visualizer` | 7.8 | 8.2 | 8.2 | 7.2 | 7.8 | 7.8 | **7.87** |
| `/history` | 6.8 | 6.8 | 8.5 | 6.0 | 7.2 | 8.0 | **7.20** |
| `/discover` | 8.3 | 8.0 | 8.6 | 7.0 | 8.2 | 8.4 | **8.10** |
| `/recommend` | 7.6 | 7.8 | 5.5 | 4.5 | 7.4 | 8.2 | **6.79** |
| `/cultural` | 8.2 | 8.0 | 8.4 | 7.2 | 8.2 | 8.4 | **8.07** |
| `/quiz` | 8.6 | 8.5 | 9.0 | 7.5 | 8.6 | 8.5 | **8.49** |
| `/memory` | 6.5 | 6.8 | 8.5 | 7.2 | 7.2 | 8.2 | **7.34** |
| `/compatibility` (Blend) | 8.2 | 8.2 | 8.6 | 7.2 | 8.2 | 8.4 | **8.15** |
| `/system-status` | 8.4 | 8.2 | 8.6 | 7.4 | 8.2 | 8.5 | **8.23** |
| `/digest` | 8.4 | 8.2 | 8.5 | 7.4 | 8.2 | 8.5 | **8.21** |
| `/jobs` | 8.2 | 7.8 | 8.5 | 7.2 | 8.0 | 8.4 | **8.02** |
| `/settings` | 8.2 | 7.8 | 8.6 | 7.4 | 8.0 | 8.6 | **8.09** |
| **Global Shell (Header / Nav / Banners / Player)** | 7.4 | 7.2 | 8.2 | 5.2 | 7.0 | 8.2 | **7.21** |

### **Global App Baseline Score: `7.74 / 10.0`** (Exit Gate requires `>= 9.0 / 10.0`, no route `< 8.5 / 10.0`, `0` P0/P1 defects)

---

## 2. Prioritized Defect Ledger

### P0 — Blockers, Broken Flows & Severe Backend Bugs

1. **`[P0] | [Mobile + Desktop] | [/, /dashboard, /insights, /history] | [telemetry: slow=6..7]`**
   - **Code Location:** `src/spotify_ai/web/static/js/track-actions.js:47-74,252` & `src/spotify_ai/api/player_api.py:842-886`
   - **Root Cause:** `document.addEventListener("htmx:afterSwap", hydrate)` re-runs `hydrate()` across the entire document on every HTMX lazy-section swap (6 swaps on `/` and `/dashboard`), firing **6 identical parallel `GET /api/spotify/player/saved?ids=...` calls** (taking up to `6,311ms` on `/insights`) and triggering Spotify `HTTP 429 QUOTA_EXCEEDED` rate limits.
2. **`[P0] | [Mobile + Desktop] | [Every Route] | [telemetry: slow=1..7]`**
   - **Code Location:** `src/spotify_ai/api/player_api.py:243-286` & `src/spotify_ai/services/appwrite_broker.py:200-235`
   - **Root Cause:**
     - `_player_state_cache` is keyed by `id(client)`, but `Depends(get_playback_client)` creates a fresh `ConnectPlaybackClient` on every request — yielding a **0% cache hit rate** and `1,200ms–1,800ms` latency on every single page load.
     - `appwrite_broker.py` hits `fra.cloud.appwrite.io` and receives `HTTP 402 Payment Required` on every request with no circuit-breaker backoff, adding ~500ms of dead latency to every player/saved call before falling back to local tokens.
3. **`[P0] | [Mobile + Desktop] | [/recommend — "For you right now"] | [desktop_recommend_vp.png]`**
   - **Code Location:** `src/spotify_ai/services/recommend_service.py:642-730` & `src/spotify_ai/services/taste_engine.py:1055-1257`
   - **Root Cause:** Even with 37,241 plays across 4,940 artists (Profile v229), `/api/recommend/for-you` returns `items: []` (`"No picks yet."`) because `rank_candidates()` and `familiar_candidates()` bail out when `feature_vector_norm` / `preferred_vector` is absent instead of falling back to artist/genre affinity + listening-history ranking.
4. **`[P0] | [Mobile 380×844] | [Global Chat Sheet Drawer (#chat-sheet)] | [mobile_chat_drawer_vp.png]`**
   - **Code Location:** `src/spotify_ai/web/static/css/chat.css` & `src/spotify_ai/web/templates/base.html`
   - **Root Cause:** On 380×844 mobile, the stacked chrome inside `#chat-sheet` (header with truncated `Wl ▾` thread select + `deepseek-v4.1-flash` pill + suggestion chips + idle `"Nothing playing"` player bar + `Play/Pause/Queue/Create playlist` + `Prompt Playlist` + `deployment default` + `MODEL` dropdown) consumes ~85% of the drawer height, crushing the actual chat message viewport to ~2 lines.
5. **`[P0] | [Mobile + Desktop] | [/memory — Confidence & Sentiment Rings] | [mobile_memory_vp.png, desktop_memory_vp.png]`**
   - **Code Location:** `src/spotify_ai/web/static/js/memory.js:116-163` & `src/spotify_ai/web/static/css/memory.css`
   - **Root Cause:** `.mem-ring` (full circle `92%`) and `.mem-sentiment` (half arc) are stacked vertically in the card header, creating a broken "stick figure" visual artifact on every memory card.

### P1 — High-Impact UX/UI, Mobile 380px & Accessibility Overhauls

6. **`[P1] | [Mobile 380×844] | [/chat — Composer Overlapping Suggestions] | [mobile_chat_vp.png, mobile_chat_light_vp.png]`**
   - **Code Location:** `src/spotify_ai/web/static/css/chat.css`
   - **Root Cause:** The composer overlaps the 3rd suggestion card above it with a misaligned `+` button; on desktop (`desktop_chat_vp.png`), a stray rounded border peeks above the idle chat player bar and provider/model selection is duplicated in 3 separate places.
7. **`[P1] | [Mobile + Desktop] | [/history — Duplicate "Spotify Spotify" & 3-Line Button Wrap] | [mobile_history_vp.png]`**
   - **Code Location:** `src/spotify_ai/web/templates/partials/_history_rows.html:35-42` & `src/spotify_ai/web/static/css/studio.css`
   - **Root Cause:** Both `play.source | source_label` and `play.platform | platform_label` output `Spotify` side-by-side (`Spotify Spotify`); action buttons (`♡`, `Open on Spotify`, `Open context`, `💬`, `▶ Play`) wrap awkwardly onto 3 vertical lines on 380px mobile.
8. **`[P1] | [Mobile 380×844] | [/, /dashboard, /insights, /jobs, /settings — Touch Targets < 44px] | [telemetry: smallTgt=1..7]`**
   - **Code Location:** `src/spotify_ai/web/static/css/studio.css`, `src/spotify_ai/web/templates/insights.html`
   - **Root Cause:** `.ui-track-save-all` buttons render at `40px` height (below 44px minimum), `.ij-session-link` rows on `/insights` render at `30–31px` height (5 links), and inline nav links in `/jobs` (`Status`, `37px` wide) and `/settings` (`/jobs`, `31px` wide) fall below `44×44px` on mobile.
9. **`[P1] | [Mobile + Desktop] | [/library — Missing aria-label on Icon Button] | [telemetry: noAria=1]`**
   - **Code Location:** `src/spotify_ai/web/templates/library.html` / `base.html`
   - **Root Cause:** One visible `.ui-btn.ui-btn-secondary` element lacks accessible text / `aria-label`.
10. **`[P1] | [Mobile 380×844] | [/memory — Clipped Trust Filter Pills] | [mobile_memory_vp.png]`**
    - **Code Location:** `src/spotify_ai/web/static/css/memory.css`
    - **Root Cause:** The `TRUST` pill group (`Any | 0.5+ | 0.7+ | 0.9+`) sits inline beside `WHEN` (`All time | Today | 7 days | 30 days | A year`) without wrapping cleanly on 380px, clipping `0.5+` at the right viewport edge.
11. **`[P1] | [Mobile + Desktop] | [Global Shell — Redundant "Connected to Spotify" Banner] | [mobile_library_vp.png, mobile_memory_vp.png, desktop_root_vp.png]`**
    - **Code Location:** `src/spotify_ai/web/static/css/studio.css` / `base.html`
    - **Root Cause:** When already connected, a full-width `• Connected to Spotify` bar renders on every single page below the header (which already displays the `• LIVE` / `• 1 STALE` status pill), wasting 44–56px of above-the-fold mobile vertical space.
12. **`[P1] | [Mobile + Desktop] | [/login — Console Error] | [telemetry: consoleErr=1]`**
    - **Code Location:** `/login` (browser `requestStorageAccess: Permission denied.` or third-party/cookie probe)
    - **Root Cause:** Unhandled console error during `/login` load; needs investigation and clean suppression/handling.

### P2 — Polish & Copy Hygiene

13. **`[P2] | [Mobile + Desktop] | [/visualizer — Raw Demo Artist "tenant_province"] | [mobile_visualizer_vp.png]`**
    - **Code Location:** `src/spotify_ai/web/templates/visualizer.html` / backend context
    - **Root Cause:** Fallback track pill displays `Nightshift • tenant_province` (internal test/fixture string).
14. **`[P2] | [Mobile + Desktop] | [/recommend — Internal Jargon "Profile v229"] | [mobile_recommend_vp.png]`**
    - **Code Location:** `src/spotify_ai/web/templates/recommend.html`
    - **Root Cause:** Displays `Profile v229 · confidence 65.0%` instead of user-friendly copy (`Taste profile · 65% confidence`).
