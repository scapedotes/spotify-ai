# Roadmap v6 TODO — Mobile-First Universal Chat, Full Spotify Player, Active Hindsight & End-to-End Polish

Authoritative plan: [`ROADMAP.md`](ROADMAP.md) (Roadmap v6 committed at `f4966fb`, baseline `master` @ `0f1c76c`).
Work queue authority remains GitHub issues, PRs, and checks (tracker [#58](https://github.com/spotrecaps/spotify-ai/issues/58)).

**Current branch**: `feat/roadmap-v6-phase2-player`, based on
`origin/feat/roadmap-v6-phase0-foundation` (PR #30 / #31 code) with `origin/master` docs merged in.

## Phase 0 — Foundation, Auth/401 Fixes, Dark-First PWA & Initial Workflow Prune

Implemented on `feat/roadmap-v6-phase0-foundation` (PR #30, open). Regression suite:
`tests/test_roadmap_v6_phase0.py`.

- [x] Fix `httpx2` typo in `api/ui_routes.py`.
- [x] Honor `X-Forwarded-Host`, allow `/api/mcp/`, attach session claims, exempt manifest.
- [x] Add `get_daily_trend_live` fallback when materialized views lag.
- [x] Deduplicate Connect devices by `(name, kind)`.
- [x] Dark-first theme default, self-hosted fonts, root manifest, prune noisy workflows.

## Phase 1 — Mobile-First Chat Shell, Universal Contextual Chat & You Hub

Implemented on `feat/roadmap-v6-phase1-mobile-chat-shell` (PR #31, merged into phase 0 branch).
Regression suite: `tests/test_roadmap_v6_phase1.py`.

- [x] Slim mobile chat header, model pill, hide Jump to latest at bottom, ≥500px reading height.
- [x] Contextual Ask Chat sheet/drawer + full-screen handoff.
- [x] Ask Chat triggers across Library, Playlists, Discover, History, Settings; You hub spacing.

## Phase 2 — Unified Sticky Spotify Player & Direct In-Chat Music Actions (in progress)

Regression suite: `tests/test_roadmap_v6_phase2.py`.

- [x] **P2.1 — Player SSE Stream**: `GET /api/spotify/player/stream` (`text/event-stream`)
  backed by `AdaptivePlaybackPoller` snapshot changes, bearer/quota refusal gates,
  heartbeat, `Cache-Control: no-cache, no-transform`, `X-Accel-Buffering: no`; `player.js`
  consumes `EventSource` and keeps a 20s polling fallback.
- [x] **P2.2 — Always-On Sticky Mini-Player & Expanded Sheet (code)**: mini bar stays visible
  when Spotify is connected even idle (`Tap to connect / resume`), drawer has
  `Tap to connect / resume playback` wake button, Heart/Like, and `Ask Chat about this track`.
- [ ] **P2.2b — Visual verification**: verify idle + playing player at `390×844` and
  `1440×900`, safe-area clearance, and reconcile with `/` chat player in a real browser.
- [ ] **P2.3 — Interactive In-Chat Track Cards**: verify/complete compact `~56px` cards for
  every `spotify:track:` URI and recommendation list; never leak raw URIs; Queue /
  Add to Existing / Add to New Playlist action sheet.
- [ ] **P2.4 — Preview-First NL Playlist Diff + Batched Write + 24h Undo**: proposed
  adds/removes, per-track Accept/Swap/Reject, Confirm, read-back verification, Postgres
  snapshot migration + 24h Undo endpoint.
- [ ] **P2.5 — Player & Playlist Rate-Limit Hygiene**: honor `Retry-After`, separate 30s
  rolling 429s from 24h `QUOTA_EXCEEDED` across player/playlist write paths.

## Phase 3 — Active Hindsight Learning Loop Across Chat, Insights & Settings

- [ ] P3.1 Schema & persistence hardening (`pinned` / `retired` columns, persistent prompt dismissals).
- [ ] P3.2 Prompt feedback & memory graph wiring (`POST /api/chat/suggestions/feedback`, `/api/memory/graph`).
- [ ] P3.3 Native Liked Songs 15-minute diff poller + manual "Sync Liked".
- [ ] P3.4 Visible learning UX (`✦ Learned` chips, Directives in `/settings#learning`, Insights narrative/provenance).

## Phase 4 — Playlist Studio Hub, Library/History Compaction, Insights & Unified Settings

- [ ] P4.1 Dedicated `/playlists` Studio Hub (browse/filter/merge/split/dedupe/normalize/Undo/Refine).
- [ ] P4.2 Compact `~68px` Library/History rows + multi-select bulk toolbar.
- [ ] P4.3 Insights mobile interactivity (`375px` heatmap, drilldowns, Chat/Playlist CTAs).
- [ ] P4.4 Unified `/settings` panels + copy fixes (`avg_tempo`, LiteLLM port), chat turn footer rails.

## Phase 5 — Quota Circuit Breaker, Live Runtime MCP, Expanded `/mcp` & Playwright CI Gate

- [ ] P5.1 Split 30s rolling 429 vs 24h `QUOTA_EXCEEDED` breaker; quiet background backoff.
- [ ] P5.2 Live `RuntimeMCPRegistry` in `ChatAgent`, persistent CRUD + `PATCH`/`DELETE`.
- [ ] P5.3 Expanded owner-gated `/mcp` playback/queue + preview-first playlist tools.
- [ ] P5.4 Prune workflows to ≤4 core files + real Playwright mobile/desktop CI gate.

## Verification ledger

- `uv run ruff format --check` — clean (668 files).
- `uv run ruff check` — clean.
- `node --check src/spotify_ai/web/static/js/player.js` — clean.
- `uv run pytest -q tests/test_roadmap_v6_phase0.py tests/test_roadmap_v6_phase1.py tests/test_roadmap_v6_phase2.py tests/test_player_api.py tests/test_player_routes.py tests/test_chat_player_bar.py tests/test_mobile_android_wave4.py tests/test_settings_debug.py tests/test_ui_accessibility_fixes.py tests/test_http_perf_and_rate_limit.py` — 194 passed.
- Full-suite/DB-backed tests, browser matrix captures, and `graphify update .` still pending
  (environment lacks test Postgres / graphify CLI; verify in CI or a provisioned environment).
