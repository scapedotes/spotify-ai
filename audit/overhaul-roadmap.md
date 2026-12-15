# SpotRecap Prioritized Overhaul Roadmap (Phase 3)

## First-Principles Systemic Diagnosis
Rather than patching individual pages ad-hoc, our baseline audit reveals **four systemic root causes** responsible for >80% of the score deficit:
1. **Uncached / Duplicate Spotify API Fan-Out:** `track-actions.js` re-hydrates the whole document on every HTMX swap (6× duplicate `/saved` calls), `player_api.py` caches `/state` by ephemeral `id(client)` (0% hit rate), and `appwrite_broker.py` retries HTTP 402 on every request. Fixing these 3 layers eliminates `>1000ms` latency across all 19 routes AND stops Spotify 429 rate-limit storms.
2. **Broken Feature-Vector Dependency in Recommendations:** `TasteEngine` returns `[]` when Spotify's deprecated audio-feature vectors are absent, leaving `/recommend` empty despite 37,241 real plays. Adding a SQL affinity/history fallback makes "For you right now" genuinely useful and instant.
3. **Mobile 380px Vertical Chrome Budget Exhaustion:** `#chat-sheet` (drawer), `/chat`, and the global shell stack redundant status bars, idle players, and triple model selectors on top of content. Collapsing idle/redundant chrome reclaims 150–300px of above-the-fold space on mobile.
4. **Component-Level Craft & Accessibility Gaps:** Vertically stacked gauges on `/memory`, duplicate `Spotify Spotify` + 3-line wrap on `/history`, sub-44px touch targets on 5 routes, and a missing `aria-label` on `/library`.

---

## Ordered Execution Plan

### Milestone 1 — P0 Backend Latency, Caching & Recommendations Engine
- **P0.1 — Deduplicate `track-actions.js` & Cache `/api/spotify/player/saved` + `/state` + Appwrite 402 Backoff**
  - **Target Files:** `src/spotify_ai/web/static/js/track-actions.js`, `src/spotify_ai/api/player_api.py`, `src/spotify_ai/services/appwrite_broker.py`
  - **Implementation Plan:**
    1. In `track-actions.js`, track hydrated/in-flight track IDs in a `Set` and debounce `htmx:afterSwap` (50ms) so only newly inserted, unhydrated `[data-track-save]` buttons are queried once.
    2. In `player_api.py`, key `_player_state_cache` by a stable token fingerprint (`hashlib.sha256(access.token.encode()).hexdigest()[:16]`) instead of `id(client)` with a 5s TTL; add a 30s TTL cache on `GET /api/spotify/player/saved` keyed by `(token_fp, tuple(sorted(clean_ids)))` invalidated on `PUT/DELETE /like` and `POST /like/bulk`.
    3. In `appwrite_broker.py`, add a lightweight 5-minute in-process cooldown timestamp when Appwrite returns `HTTP 402` so requests immediately fall back to local tokens without paying 500ms per call.
  - **Acceptance Criteria:** `0` duplicate `/saved` calls per page; `/api/spotify/player/state` `< 100ms` on cached hits; page load times drop below `1000ms` for standard routes.

- **P0.2 — Fix `/recommend` "For you right now" Empty State (`items: []`)**
  - **Target Files:** `src/spotify_ai/services/taste_engine.py`, `src/spotify_ai/services/recommend_service.py`
  - **Implementation Plan:**
    - When `rank_candidates()` or `familiar_candidates()` yields empty (e.g., `feature_vector_norm` missing), run a real SQL fallback over `tracks`, `artists`, and `listening_history` scoring tracks by artist affinity, genre overlap, and play recency (honoring `exclude_recent_days`, `per_artist_cap`, and `disliked_tracks`).
  - **Acceptance Criteria:** `GET /api/recommend/for-you?limit=8` returns 8 real, personalized tracks with explanations and working Novelty/Diversity sliders on both viewports.

### Milestone 2 — P0/P1 Visual & Mobile 380px Overhaul (Chat Drawer, Chat Page, Memory, History)
- **P0.3 — Overhaul `#chat-sheet` Mobile Drawer & `/chat` Mobile Composer**
  - **Target Files:** `src/spotify_ai/web/static/css/chat.css`, `src/spotify_ai/web/templates/base.html`
  - **Implementation Plan:**
    1. In `#chat-sheet` (mobile `<= 640px`), hide redundant secondary chrome (idle chat player bar, redundant model badge/pills when model select is present, quick-action pill row when drawer is compact) and fix the header thread select (`min-width: 0; max-width: 110px` or clean icon/label) so the message thread gets `>= 55%` of drawer height.
    2. On `/chat` mobile (`<= 640px`), add proper bottom padding/gap between `.ui-chat-welcome` / suggestion cards and the composer so zero overlap occurs, align the `+` button cleanly with the input box, and hide the duplicate top provider bar when the bottom `PROVIDER` select is visible (or keep one canonical control).
    3. Fix the stray peeking rounded element above the desktop chat player bar.
  - **Acceptance Criteria:** `mobile_chat_drawer_vp.png` shows unobstructed messages + clean header; `mobile_chat_vp.png` has zero composer/card overlap in both Dark and Light mode.

- **P0.4 — Fix `/memory` Broken Stacked SVG Rings & Clipped Mobile Trust Filter**
  - **Target Files:** `src/spotify_ai/web/static/css/memory.css`, `src/spotify_ai/web/templates/memory.html`
  - **Implementation Plan:**
    1. Lay out `.mem-ring` and `.mem-sentiment` cleanly side-by-side (`display: flex; flex-direction: row; align-items: center; gap: 10px`) with crisp proportions (`38×38px` ring + `40×22px` arc) instead of stacked vertically.
    2. Stack `WHEN` and `TRUST` filter rows cleanly on `<= 640px` (`flex-wrap: wrap`) so `Any | 0.5+ | 0.7+ | 0.9+` never clips off the right viewport edge.
  - **Acceptance Criteria:** No "stick figure" ring stacking on mobile or desktop; zero clipped filter pills on 380px mobile.

### Milestone 3 — P1 Shell Declutter, History Row Polish, Touch Targets & Accessibility
- **P1.1 — Fix `/history` Duplicate `Spotify Spotify` & Compact Mobile Action Row**
  - **Target Files:** `src/spotify_ai/web/templates/partials/_history_rows.html`, `src/spotify_ai/web/static/css/studio.css`
  - **Implementation Plan:**
    1. Suppress `.history-platform` when `platform_label` matches `source_label` (case-insensitive) so `Spotify` appears once.
    2. Flex-wrap `.history-row` actions cleanly into a compact horizontal action bar (`gap: 8px`) instead of 3 awkward vertical lines.
  - **Acceptance Criteria:** Single `Spotify` label per row; compact 1–2 row action bar on 380px mobile.

- **P1.2 — Global Touch Target `>= 44×44px`, Missing `aria-label`, Shell Banner Declutter & `/login` Console Error**
  - **Target Files:** `src/spotify_ai/web/static/css/studio.css`, `src/spotify_ai/web/templates/insights.html`, `src/spotify_ai/web/templates/library.html`, `src/spotify_ai/web/templates/base.html`, `src/spotify_ai/web/templates/login.html`
  - **Implementation Plan:**
    1. Enforce `min-height: 44px` on `.ui-track-save-all`, `.ij-session-link`, and inline action links on `/jobs` and `/settings` (`min-width: 44px; min-height: 44px; display: inline-flex; align-items: center; justify-content: center` on touch viewports).
    2. Add `aria-label` to any icon-only `.ui-btn.ui-btn-secondary` on `/library` (and audit `base.html` header/sheet buttons).
    3. Hide the redundant full-width `• Connected to Spotify` strip when status is healthy/connected (keep it visible ONLY when disconnected/error/action-needed), reclaiming 48px of vertical space on every mobile page.
    4. Diagnose and eliminate the `/login` `requestStorageAccess` console error.
  - **Acceptance Criteria:** `smallTgt=0`, `noAria=0`, `ovfX=0`, `consoleErr=0`, `failNet=0` across all 19 routes on both `380×844` and `1440×900`.

### Milestone 4 — P2 Polish & Copy Hygiene
- **P2.1 — Humanize `/recommend` Profile Copy & `/visualizer` Fallback Artist**
  - **Target Files:** `src/spotify_ai/web/templates/recommend.html`, `src/spotify_ai/web/templates/visualizer.html`
  - **Implementation Plan:** Replace `Profile v229` jargon with `Taste profile · 65% confidence` and ensure `/visualizer` never displays raw `tenant_province` fallback text.
  - **Acceptance Criteria:** Clean, human-friendly copy verified in vision screenshots; full regression test suite passes (`pytest`).
