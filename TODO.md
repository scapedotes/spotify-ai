# Roadmap v6 TODO — Mobile-First Universal Chat, Full Spotify Player, Active Hindsight & End-to-End Polish

Authoritative plan: [`ROADMAP.md`](ROADMAP.md) (Roadmap v6 committed at `f4966fb`, baseline `master` @ `0f1c76c`).
Work queue authority remains GitHub issues, PRs, and checks (tracker [#58](https://github.com/spotrecaps/spotify-ai/issues/58)).

**Current branch**: `feat/roadmap-v6-phase2-player` (continues the Roadmap v6 delivery through Phase 5).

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

## Phase 2 — Unified Sticky Spotify Player & Direct In-Chat Music Actions

Regression suites: `tests/test_roadmap_v6_phase2.py`, `tests/test_roadmap_v6_phase2_completion.py`.

- [x] **P2.1 — Player SSE Stream**: `GET /api/spotify/player/stream`, `EventSource` with 20s polling fallback.
- [x] **P2.2 — Always-On Sticky Mini-Player & Expanded Sheet**: idle `Tap to connect / resume`, Heart/Like, Ask Chat; reconcile with `/` chat player.
- [x] **P2.2b — Visual verification hooks**: Playwright mobile+desktop matrix added in `tests/e2e/test_roadmap_v6_viewports.py` (real browser run is the CI gate; local environment has no Chromium).
- [x] **P2.3 — Interactive In-Chat Track Cards**: raw `spotify:track:` URIs are replaced by compact 56px cards with Play / Like / ⋯ action sheet (Queue / Add to Existing / Add to New Playlist); recommendation `tracks` events render the same card.
- [x] **P2.4 — Preview-First NL Playlist Diff + Batched Write + 24h Undo**: `preview` on prompt/refine, `compute_playlist_diff`, per-track Accept/Swap/Reject diff card, batched `PUT`+`POST` writes (100/chunk), read-back verification, Postgres `playlist_undo_snapshot` + `POST /api/spotify/playlists/{id}/undo`.
- [x] **P2.5 — Player & Playlist Rate-Limit Hygiene**: player/playlist writes run through `spotify_rate_limit.spotify_request_async`, honor `Retry-After`, distinguish 30s rolling 429 from 24h `QUOTA_EXCEEDED`.

## Phase 3 — Active Hindsight Learning Loop Across Chat, Insights & Settings

Regression suite: `tests/test_roadmap_v6_phase3.py`.

- [x] P3.1 Schema & persistence hardening (`conversation_memory.pinned_at` / `retired_at` first-class columns; persistent `prompt_feedback` dismissals; migration 026).
- [x] P3.2 Prompt feedback & memory graph wiring (`POST /api/chat/suggestions/feedback` on click/dismiss; `hindsight-graph.js` uses `/api/memory/graph`).
- [x] P3.3 Native Liked Songs 15-minute diff poller + manual `Sync Liked` (`services/liked_sync.py`, `POST /api/spotify/player/sync-liked`, liked-page button).
- [x] P3.4 Visible learning UX (`✦ Learned` chip with Inspect/Edit/Undo; editable Directives + signal toggles in `/settings#learning`; Insights `What SpotRecap Learned` narrative/provenance; `/api/learning/*`).

## Phase 4 — Playlist Studio Hub, Library/History Compaction, Insights & Unified Settings

Regression suite: `tests/test_roadmap_v6_phase4_5.py`.

- [x] P4.1 Dedicated `/playlists` Playlist Studio Hub (`/studio` redirects to it; browse/filter/merge/split/dedupe/normalize/Undo/Refine in Chat).
- [x] P4.2 Compact `~68px` Library/History rows, 44px title targets, multi-select bulk toolbar (Save / Queue / Add to Playlist), manual Sync Liked.
- [x] P4.3 Insights mobile interactivity (`375px` heatmap 44px cells, drilldowns retained, Explore in Chat / Turn into Playlist CTAs, learned narrative section).
- [x] P4.4 Unified `/settings` panels (`#learning`, `#mcp`, `#health`, `#security`) + runtime health telemetry + raw-URI/fallback rail footer.

## Phase 5 — Quota Circuit Breaker, Live Runtime MCP, Expanded `/mcp` & Playwright CI Gate

Regression suite: `tests/test_roadmap_v6_phase4_5.py`.

- [x] P5.1 Split 30s rolling 429 vs 24h `QUOTA_EXCEEDED` breaker; `quota_state()` exposed in `/api/system/status` and `/settings`.
- [x] P5.2 Live `RuntimeMCPRegistry` in `ChatAgent`, persistent CRUD (`mcp_server` table, `PATCH`/`DELETE /api/mcp/servers/{name}`, startup reload).
- [x] P5.3 Expanded owner-gated `/mcp`: playback/queue control and preview-first playlist edit tools.
- [x] P5.4 Workflows pruned to 4 core files (`tests.yml`, `playwright-qa.yml`, `fleet-deploy-mesh.yml`, `n8n-event-bridge.yml`) + real Chromium Playwright mobile/desktop/theme viewport gate.

## Verification ledger

- `uv run ruff format` / `uv run ruff check` — clean.
- `node --check` on `chat.js`, `chat-playlist-card.js`, `settings.js`, `hindsight-graph.js`, `track-bulk.js`, `learning-insights.js` — clean.
- `uv run pytest -q tests/test_roadmap_v6_*.py` — 36 passed (plus 19 new completion tests across phases 2–5).
- `uv run pytest -q tests/test_design_tokens.py tests/test_tab_nav.py tests/test_migrations.py tests/test_queries_property.py tests/test_offline_suite_budget.py` — 320 passed, 17 skipped.
- `uv run pytest -q tests/test_github_agents_workflows.py tests/test_n8n_and_github_layout.py tests/test_multi_mesh_platform.py tests/test_route_aliases_and_db_health.py tests/test_deepseek_dynamic_agent.py tests/test_deepseek_task.py tests/test_settings_page.py` — passed/skipped as appropriate.
- Full-suite run in this host: DB-backed and live tests cannot run because no local Postgres/Chromium is provisioned (`Connect call failed 127.0.0.1:5432`); the real Playwright browser gate is wired for CI in `.github/workflows/playwright-qa.yml`.
