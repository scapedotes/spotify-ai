# Progress Report — Roadmap v5 Phase 0 (Mobile-First Chat & Live Bug Fixes)

- **Date**: 2026-12-28
- **Branch**: `feat/roadmap-v5-mobile-chat-fixes`
- **Base**: `master` (`56e425a`)
- **Verification**: `uv run ruff format --check && uv run ruff check` (0 errors) · **659 passed, 2 skipped, 0 failed** across 18 targeted regression & contract test suites (including 7 new tests in `tests/test_roadmap_v5_mobile_fixes.py`).

---

## Summary of Issues Fixed

### 1. Mobile Chat Shell & Navigation (`M-01`, `M-03`)
- **5-Tab Mobile Bottom Nav Restored on `/`** (`src/spotify_ai/web/static/css/chat.css`): Scoped `.tabbar { display: none !important; }` to desktop (`@media (min-width: 768px)`) and reserved `--tabbar-height` on mobile `.main-content` so mobile & PWA users are no longer stranded on `/`.
- **Broken `←` Back Link Fixed** (`src/spotify_ai/web/templates/chat.html`): Changed `.chat-home-link` `href` from `/` to `/dashboard`.
- **Command Palette Synced** (`src/spotify_ai/web/static/js/command-palette.js`): Updated `Chat` to `/` and `Dashboard` to `/dashboard` (including `Open Chat page` command).
- **Onboarding Revisit Support** (`src/spotify_ai/web/onboarding_routes.py`): Added `?welcome=1` / `?preview=1` bypass so revisiting the Welcome view does not unconditionally redirect away after dismissal.
- **Mobile Railbar, Composer & Model Sheet Polish** (`src/spotify_ai/web/static/css/chat.css`, `src/spotify_ai/web/static/chat.js`):
  - Deduplicated `"OpenCode Go"` in the provider `<select>` by canonicalizing `"opencode"` → `"opencode_go"` in `providersMap`.
  - Fixed `+ → Switch model` by allowing `.chat-config-bar .ui-chat-model[open]` to display when opened.
  - Wrapped `.chat-config-bar` cleanly on mobile (`<= 767px`) so `Reasoning effort` no longer overflows offscreen, hid Focus toggle at `<= 400px` to prevent `375px` right-edge clipping, and enforced `>= 44×44px` touch targets on `#chat-verbose-btn`, `.chat-followup-refresh`, and `.chat-followup-all`.

### 2. Chat Streaming, Overflow & Honest Memory Status (`M-02`, `M-08`)
- **Prevented 898px Table/SQL Overflow** (`src/spotify_ai/web/static/css/chat.css`): Added `min-width: 0; max-width: min(100%, 900px); overflow-wrap: anywhere;` on `.chat-msg` and `.chat-msg.assistant .chat-msg-content`, plus horizontal scroll containment on `.chat-table-wrap` and `.chat-sql-block`.
- **Eliminated Duplicate Streamed Answers** (`src/spotify_ai/ai/routes.py`): Prevented re-emitting the entire `answer` as a second SSE `text` event when incremental deltas were already streamed.
- **Hid Premature Message Actions** (`src/spotify_ai/web/static/css/chat.css`): Hid `.ui-chat-msg-actions` (`Copy / Retry / Pin`) while `.typing-cursor` is present during active streaming.
- **Fixed SQL Query Collapsible Contrast & Chevron** (`src/spotify_ai/web/static/style.css`): Switched to design-token surfaces/text and fixed chevron rotation (`0deg` right when collapsed, `90deg` down when expanded).
- **Fixed Insight Pill Clipping, Toast Occlusion & Streaming Pill Overlap** (`src/spotify_ai/web/static/css/chat.css`):
  - Left-aligned `.chat-followup-insights` / `.chat-suggestion-insights` with `width: 100%; grid-column: 1 / -1;` so Pill 1 never clips off the left edge.
  - Moved `.chat-toast` on `body[data-chat-page="true"]` to the top (non-occluding, `pointer-events: none`) so it never blocks the composer input.
  - Placed `.chat-progress` in normal flow above the composer so it never overlaps follow-up chips.
- **Honest Local Memory vs Hindsight Pill** (`src/spotify_ai/web/static/js/memory-pill.js`, `src/spotify_ai/web/static/chat.js`): Added `HermesMemory.updateSource(bubble, memSource)` so `postgres_fallback` updates the bubble pill to `📂 Local Memory (...)` instead of claiming `🧠 Hindsight Active`.
- **Cleared Stale Thread Turn Counts** (`src/spotify_ai/web/static/chat.js`): Reset cached welcome insight DOM nodes inside `startNewThread()` so `"43 turns in this thread"` never lingers after clicking `Clear`.

### 3. In-Chat Memory Tab & Count Accuracy (`M-04`, `M-10`, `M-11`)
- **Opaque Sticky Header & Hidden Chat Footers** (`src/spotify_ai/web/static/css/chat.css`, `src/spotify_ai/web/static/css/components.css`): Replaced undefined `var(--color-bg)` with `var(--color-surface)` on `.chat-memory-header-bar`, and hid `.chat-followups`, `.chat-player`, `.prompt-playlist`, and `.chat-error` when `data-chat-view="memory"` is active.
- **True Total Memory Count** (`src/spotify_ai/web/static/js/chat-page.js`): Passed `payload.total` from `/api/memory` into `renderMemoryDashboard(items, totalCount)` so `Total Memories` displays true DB totals (`431`) rather than the 200-item page slice.
- **Cleaned Raw Internal Labels** (`src/spotify_ai/web/static/js/chat-page.js`, `src/spotify_ai/ai/routes.py`): Excluded `avg_tempo` / `avg_*` from AI Lab `topMoods()`, and humanized snake_case memory types (`behavioral_pattern` → `behavioral pattern`) in suggestion chip rationales.

### 4. Dashboard KPIs, Playback 429 & Sub-Page Polish (`M-05`, `M-07`, `M-09`, `M-11`)
- **Fixed `0` Plays / `0.0` Hours on Stale Materialized View** (`src/spotify_ai/db/queries.py`, `src/spotify_ai/analytics/service.py`): Added live `fallback_plays` and `fallback_hours` columns to `get_unique_counts_range()` and wired `AnalyticsService.listening_stats()` to fall back cleanly whenever `daily_listening` returns `0` plays for a range that has live plays in `listening_history`.
- **Fixed `0` Listening Streak PostgreSQL Type Errors** (`src/spotify_ai/db/queries.py`): Fixed `COALESCE(CAST(:data_anchor AS TIMESTAMPTZ), ...)` and `listen_date - CAST(ROW_NUMBER() OVER (ORDER BY listen_date) AS INTEGER)` in `get_listening_streak()`.
- **Friendly Spotify HTTP 429 Copy** (`src/spotify_ai/services/playback.py`): Replaced raw `GET /me/player answered 429` with `"Spotify rate limit active (429) — retrying shortly"`.
- **`/library/liked` Mobile Row & Accessibility** (`src/spotify_ai/web/templates/liked.html`, `src/spotify_ai/web/static/css/chat.css`): Passed `t.artist or ""` to `play_pause_button()` so Play `aria-label` includes artist names, and hid the date column on mobile (`.hide-on-mobile`) so track titles remain readable.
- **`/explore`, `/cultural`, and Listening Clock** (`src/spotify_ai/web/static/style.css`, `src/spotify_ai/web/templates/cultural.html`, `src/spotify_ai/web/static/js/clock.js`): Wrapped `.explore-filters .period-bar` and `.chart-type-toggle` to eliminate squished/overflowing pills; fixed `/cultural` heading contrast (`var(--color-text)`) and non-wrapping badges; fixed `clock.js` to display `(Local)` instead of `(UTC)` when local mode runs in a UTC browser.

---

## Phase 1 — Lightweight Owner Auth Gate & Security Hardening (`feat/roadmap-v5-phase1-2`)
- **Date**: 2026-12-28 · **Commit**: `be09b70`
- **Verification**: `uv run ruff format --check && uv run ruff check` (0 errors) · **95 passed** across `test_roadmap_v5_phase1_auth.py`, `test_session_auth.py`, and `test_spotify_oauth.py`.
- **Delivered**:
  - `OWNER_SPOTIFY_USER_ID` allowlist in `src/spotify_ai/config/settings.py` + `src/spotify_ai/api/session.py` (`is_spotify_user_allowed`) enforced in `src/spotify_ai/api/spotify_routes.py` before persisting tokens or issuing a session cookie (returns `403` for non-owner accounts).
  - `OWNER_ACCESS_PIN` fallback credential accepted alongside `SESSION_PASSWORD` on `/signin` (`/api/session/login`), activating the gate when paired with `SESSION_SECRET`.
  - `/mcp` and `/mcp/*` now receive `401` JSON `{"detail":"Unauthorized"}` in `SessionAuthMiddleware._refusal()` instead of HTML redirects.
  - Loopback gateway URLs (`127.0.0.1` / `localhost`) are masked to `[local-gateway]` in `/api/system/llm/health` (`src/spotify_ai/api/llm_routes.py`) when the session gate is enabled and the caller is unauthenticated.

---

## Phase 2 — Spotify 429 Resilience, Adaptive Scrobbler & Built-In Mobile Player (`feat/roadmap-v5-phase1-2`)
- **Date**: 2026-12-28
- **Verification**: `uv run ruff format --check && uv run ruff check` (0 errors) · **235 passed, 0 failed** across 10 Phase 1–2 suites (`test_roadmap_v5_phase1_auth.py`, `test_roadmap_v5_phase2_poller.py`, `test_roadmap_v5_mobile_fixes.py`, `test_session_auth.py`, `test_spotify_oauth.py`, `test_player_api.py`, `test_player_routes.py`, `test_playback_service.py`, `test_chat_player_bar.py`, `test_app_lifespan.py`).
- **Delivered**:
  - **Centralized Adaptive Poller & Quota Shield** (`src/spotify_ai/services/playback_poller.py`): Single process-wide `AdaptivePlaybackPoller` polling at `20s` while playing, backing off to `180s` when paused/idle, and skipping Spotify reads cleanly during active `spotify_rate_limit.is_quota_blocked("read")` / HTTP 429 windows.
  - **Real-Time Play / Skip / Repeat Scrobbler** (`PlaybackTransitionTracker` + `persist_scrobble_event`): Detects completed plays (`>= 30s` or `>= 50%`), skips (`2s..30s`), and immediate repeats across consecutive playback snapshots; writes deduplicated `ListeningHistory` rows (`data_source="live_poller"`) matched on `Track.spotify_uri` and records live signals via `FeedbackService().record(db, ...)`.
  - **Shared Snapshot & Non-Blocking Reads** (`src/spotify_ai/api/player_api.py`, `src/spotify_ai/web/player_routes.py`, `src/spotify_ai/api/main.py`): Both `/api/spotify/player/state` and `/dashboard/now-playing` serve fresh poller snapshots first, offload live reads to `run_in_threadpool`, feed live reads back into the transition tracker, and manage poller lifecycle in FastAPI lifespan (`ENABLE_LIVE_PLAYBACK_POLLER`).

---

## Phase 3 — Continuous Hindsight Learning & Dynamic Personalized Prompts (`feat/roadmap-v5-phase3-hindsight-prompts`)
- **Date**: 2026-12-28
- **Verification**: `uv run ruff format --check && uv run ruff check` (0 errors) · **66 passed, 0 failed** across `test_roadmap_v5_phase3_hindsight.py`, `test_chat_suggestions.py`, `test_ui_routes.py`, `test_roadmap_v5_phase2_poller.py`, `test_roadmap_v5_phase1_auth.py`, and `test_roadmap_v5_mobile_fixes.py`.
- **Delivered**:
  - **Event-Driven Live Playback & Prompt Feedback Write-Back** (`src/spotify_ai/ai/memory/write_back.py`, `src/spotify_ai/services/playback_poller.py`): Added pure rules `live_playback_candidate` (`repeat` / early `skip`) and `prompt_feedback_candidate` (`click` / `dismiss`), `MemoryWriteBack.from_live_playback()` / `from_prompt_feedback()`, and wired `persist_scrobble_event()` to emit bounded behavioral pattern memories on repeats and early skips without flooding memory on ordinary plays.
  - **Live-Grounded Dynamic Suggestions & Engagement Feedback** (`src/spotify_ai/ai/routes.py`): `GET /api/chat/suggestions` now automatically grounds prompts in `app.state.playback_poller.get_snapshot()` when `active_track` is omitted and excludes dismissed queries per session; added `POST /api/chat/suggestions/feedback` to record tap-through/dismissal signals, bust the suggestion cache, and feed Hindsight write-back.
  - **Compact Mobile Memory Graph API** (`src/spotify_ai/api/ui_routes.py`): Added `GET /api/memory/graph` returning true DB `total`, compact `nodes`, bounded theme-cluster `edges`, `clusters`, and `YYYY-MM` `timeline` for `<1s` mobile rendering of 500+ memories.

---

## Phase 4 — LLM Latency, Reliability & Rail Hygiene (`feat/roadmap-v5-phase4-llm-reliability`)
- **Date**: 2026-12-28
- **Verification**: `uv run ruff format --check && uv run ruff check` (0 errors) · **60 passed, 0 failed** across `test_roadmap_v5_phase4_llm.py`, `test_client.py`, `test_runtime_llm.py`, `test_roadmap_v5_phase3_hindsight.py`, `test_roadmap_v5_phase2_poller.py`, `test_roadmap_v5_phase1_auth.py`, and `test_roadmap_v5_mobile_fixes.py`.
- **Delivered**:
  - **Per-Rail Dead-Rail Circuit Breaker** (`src/spotify_ai/ai/rail_circuit.py`): Created `RailCircuitBreaker` (`global_rail_circuit`) with immediate `300s` cooldown on auth/permission errors (`401`/`403`/`UNAUTHENTICATED`/missing Vertex creds), `60s` cooldown after 2 consecutive transient timeouts, and instant recovery on success.
  - **Zero-Penalty Auto-Skip & Turn Telemetry** (`src/spotify_ai/ai/client.py`): Wired `LLMClient.invoke()` to auto-skip open dead primary rails directly to the failover rail (0ms wasted), record failures/successes into `global_rail_circuit`, and expose `last_turn_telemetry()` (`provider`, `model`, `fallback_reason`, `skipped_rails`).
  - **Health Endpoint Circuit Telemetry** (`src/spotify_ai/api/llm_routes.py`): Updated `_compute_health_payload()` to feed probe results into `global_rail_circuit` and decorate each rail in `/api/system/llm/health` with `circuit_open`, `cooldown_remaining_s`, and `skip_reason`.

---

## Phase 5 — Bidirectional Runtime MCP & Plugin System (`feat/roadmap-v5-phase5-mcp`)
- **Date**: 2026-12-28
- **Verification**: `uv run ruff format --check && uv run ruff check` (0 errors) · **25 passed, 0 failed** across all Roadmap v5 suites (`test_roadmap_v5_phase5_mcp.py`, `test_roadmap_v5_phase4_llm.py`, `test_roadmap_v5_phase3_hindsight.py`, `test_roadmap_v5_phase2_poller.py`, `test_roadmap_v5_phase1_auth.py`, `test_roadmap_v5_mobile_fixes.py`) plus `test_app_lifespan.py`.
- **Delivered**:
  - **Runtime MCP Client Registry (`P5.1`)** (`src/spotify_ai/ai/mcp_client.py`): Created `RuntimeMCPRegistry` (`MCPServerConfig`, `MCPToolSpec`) with env pre-wiring for Hindsight MCP (`HINDSIGHT_MCP_URL`) and n8n MCP (`N8N_MCP_URL`), JSON-RPC 2.0 `tools/list` discovery + OpenAI function schema conversion (`mcp__<server>__<tool>`), token masking in public listings, and a per-server circuit breaker (`60s` cooldown after 2 consecutive failures).
  - **Owner-Authenticated SpotRecap MCP Server (`P5.2`)** (`src/spotify_ai/api/mcp_routes.py`, mounted in `src/spotify_ai/api/main.py`): Added `POST /mcp` implementing JSON-RPC 2.0 `initialize`, `ping`, `tools/list`, and `tools/call` (`spotrecap_now_playing`, `spotrecap_top_analytics`, `spotrecap_recall_memory`, `spotrecap_mcp_plugins`), gated by Phase 1's `SessionAuthMiddleware` (`401` JSON), plus `/api/mcp/servers` list/upsert/test endpoints for the Settings UI.

---

## Phase 6 — GitHub Workflows Cleanup & Automated Mobile QA Gate (`feat/roadmap-v5-phase6-workflows-qa`)
- **Date**: 2026-12-28
- **Verification**: `uv run ruff format --check && uv run ruff check` (0 errors) · **141 passed, 0 failed** across all 7 Roadmap v5 test suites (`phase6_mobile_qa_gate`, `phase5_mcp`, `phase4_llm`, `phase3_hindsight`, `phase2_poller`, `phase1_auth`, `mobile_fixes`) plus `test_github_agents_workflows.py` and `test_n8n_and_github_layout.py`.
- **Delivered**:
  - **GitLab Mirror Guard (`P6.1`)** (`.github/workflows/gitlab-mirror.yml`): Added a `Check GitLab mirror token` step so pushes to `master` and 15-minute scheduled runs skip cleanly with a `::notice::` when `GITLAB_MIRROR_TOKEN` is unset instead of failing red.
  - **Issue Queue Hygiene (`P6.1`)**: Closed all 9 stale `[aw]` agentic-workflow quota/OAuth/stale-lock alert issues (`#11`, `#12`, `#13`, `#15`, `#16`, `#19`, `#21`, `#22`, `#24`).
  - **Automated Mobile QA & Workflow Hygiene Gate (`P6.2`)** (`tests/test_roadmap_v5_phase6_mobile_qa_gate.py`): Added CI regression tests validating YAML syntax across all `.github/workflows/*.yml`, enforcing mobile `390×844` / `375×667` Chat invariants (bottom nav on `/`, `0px` table/SQL overflow, `≥ 44×44px` touch targets, non-occluded composer, opaque Memory header), and smoke-testing all P1–P5 subsystems.

---

## Roadmap v5 Complete Delivery Ledger (P0–P6)
| Phase | Scope | PR / Commit | Status |
|---|---|---|---|
| **P0** | Mobile Chat Overhaul, Streaming, Memory Tab & Dashboard KPI Fixes | PR #23 (`f37f7d3`) | Merged |
| **P1** | Lightweight Owner Auth Gate (`OWNER_SPOTIFY_USER_ID`, `OWNER_ACCESS_PIN`, `/mcp` 401, loopback redaction) | PR #25 (`4edbdff`) | Merged |
| **P2** | Centralized Adaptive Spotify Poller, 429 Shield & Real-Time Play/Skip/Repeat Scrobbler | PR #25 (`4edbdff`) | Merged |
| **P3** | Event-Driven Hindsight Write-Back, Live-Grounded Prompts & Compact `/api/memory/graph` | PR #26 (`7e0f1f4`) | Merged |
| **P4** | LLM Dead-Rail Auto-Skip Circuit Breaker (`RailCircuitBreaker`) & Turn Telemetry | PR #27 (`f201e40`) | Merged |
| **P5** | Bidirectional Runtime MCP Client Registry (`RuntimeMCPRegistry`) & Owner-Gated `/mcp` Server | PR #28 (`f5cb7b2`) | Merged |
| **P6** | GitHub Workflows Cleanup (`gitlab-mirror.yml`, closed `#11–#24`) & Automated Mobile QA Gate | `feat/roadmap-v5-phase6-workflows-qa` | Ready for Merge |
