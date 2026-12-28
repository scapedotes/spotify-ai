# Roadmap v7 — Seamless Full-Screen Mobile Chat, Automated Spotify DJ & Living Memory Companion

> **Status**: Active (**2026-12-28**, baseline `master` @ `50f85c3`, audited live on `https://spotrecap.com` across Mobile `390×844` / `375×667` Dark & Light and Desktop `1440×900`). Supersedes Roadmap v6, v5, v4, and v3.1 (preserved as historical archive below).
> **Work Queue Authority**: GitHub issues, PRs, and checks remain authoritative (see tracker [#58](https://github.com/spotrecaps/spotify-ai/issues/58)).
> **North Star**: Transform `spotrecap.com` into a **full-screen, ultra-fast, memory-induced Spotify companion** on mobile and desktop—eliminating every post-v6 live defect first, then delivering hands-free natural-language Spotify DJ & playlist creation, `<5s` fast-path chat latency, offline-resilient active learning (`pgvector` + Hindsight auto-sync), continuously adapting dynamic suggestions, and seamless cross-page thread continuity.

---

## 1. Post-v6 Live Audit Baseline (`https://spotrecap.com`, 2026-12-28)

### Verified Live Scorecard (Mobile-First Focus + Desktop Parity)

| Surface | Mobile (`390×844` / `375×667`) | Desktop (`1440×900`) | Verified Post-v6 Live Findings |
|---|:---:|:---:|---|
| **Chat (`/`)** | **4.5 / 10** | **6.0 / 10** | `.chat-layout` capped at `612px` (`531px` @ 375px), crushing reading area to **`285.9px` (34% of screen)** and leaving a `162–243px` blank void above the bottom nav. Header `"Clear"` overflows `+42.5px` offscreen at `390px`. Top-bar `Model` button is dead on desktop; `"OpenCode Go"` duplicated; raw `spotify:track:` URIs leak as plain text; turns take `28–34s` (`6k–13.7k` input tokens). |
| **Spotify Player** | **5.5 / 10** | **6.0 / 10** | SSE `/api/spotify/player/stream` & Web Playback SDK (`Hermes Web Player`) work cleanly, **but** 5 transport buttons squeeze mobile track title/artist into **`52px` wide** (`"Tap to ..."`), desktop floating pill occludes controls on `/dashboard`, `/playlists`, `/library/liked`, `/settings`, and player is absent on `/`. |
| **Playlists (`/playlists`, Studio)** | **3.5 / 10** | **4.5 / 10** | Renders all **1,139 playlists unpaginated** (`254,845px` tall, ~8,000 DOM buttons → `>10s` timeouts), many `0 tracks`/duplicates; optimistic `"Undo last edit"` fires `404` on every card; desktop filter bar stacks vertically; `/playlist/*/studio` still displays `"write-back is D-9"` and raw schema IDs (`tracks.id`, `D-11`). |
| **Memory & Hindsight** | **5.0 / 10** | **4.0 / 10** | Hindsight unreachable in prod (`0` Learned chips, `0` Live Log entries); Mobile Vault (`432` / `125` Insights) contradicts Graph (`250` / `0` Insights) and Graph canvas (`y=23`) collides behind sticky tabs; Desktop Memory Vault/Graph/AI Lab on `/` hang on `Loading…`. |
| **Insights & Dashboard** | **5.5 / 10** | **6.0 / 10** | **30-day KPI mismatch**: `/dashboard` & `/insights` show **`16 plays` across `239 tracks`** (only 1 day) while `Top Artists` shows `Metric: 25 plays` and `/discover` & `Taste Drift` show **`331 plays`**. `Daily Listening Trend` missing on `/insights`; `375px` heatmap cells shrink to `41.5px`; `/chat?q=...` strips `?q=` on redirect. |
| **Library & History** | **6.0 / 10** | **6.5 / 10** | `/library/liked` (`77px` rows, bulk toolbar) improved, but checkboxes are `22×22px`. `/history` bloats to **`212px`/row** on mobile (`140px` desktop), leaks `"live_poller Smartphone"`, and duplicates recent plays across `live_poller` & `Spotify`. |
| **Settings, Discover & Status** | **6.0 / 10** | **5.0 / 10** | Desktop `/settings` async sections (`#learning`, `#mcp`, `Runtime health`) stay stuck on `Loading…` despite `200 OK` APIs; LiteLLM `:8000` URL vs `:4000` description mismatch; duplicated Spotify Scopes table; `/discover` leaks `"Mood: avg_tempo · happy · intense"`; Command Palette entity search (`Metric`) returns 0 results; `/system-status` flags `145–146` slow DB queries (`>200ms`, peak `2289ms`). |
| **Ask Chat Sheet & Continuity** | **5.0 / 10** | **5.5 / 10** | Mobile sheet reading log compressed to `192.5px`; `↗` full-screen handoff drops the active prompt; Desktop renders centered mobile sheet instead of right-side drawer; inline `"Ask Chat"` links navigate to `/chat?q=...` which loses `?q=`. |

---

## 2. Target Architecture (Full-Screen Mobile Chat + Automated DJ + Living Memory)

```mermaid
flowchart TD
    subgraph Client["Full-Screen Mobile-First Dark PWA (390×844 / 375×667) + Desktop (1440×900)"]
        ChatFull["Edge-to-Edge Full-Height Chat (/) ≥520px Reading Area + Slide-Over Thread Drawer"]
        SugRail["Auto-Collapsing 36px Dynamic Suggestion Pill Strip (Zero Overlap)"]
        Sheet["Unified Persistent 'Ask Chat' Sheet (Mobile) / Right Drawer (Desktop) + Lossless Handoff"]
        Mini["2-Button Mobile Mini-Player (Play/Pause + Heart) + '/' Header Now Playing Pill"]
        Studio["Paginated Playlist Studio (/playlists) + Real Write-Back + 24h Undo"]
    end

    subgraph FastAI["Fast-Path Chat & Automated Spotify DJ Engine"]
        Router["Fast-Path Intent Router (<2s First Token for Play / Queue / Stats)"]
        Agent["Trimmed-Context ChatAgent (<3.5k Tokens) + Parallel Tools + Runtime MCP"]
        DJ["Instant Mood / Radio DJ + Auto-Device Wakeup (Hermes Web Player / Last Active)"]
        Diff["Preview-First Playlist Diff Cards (Swap/Remove/Preview + Confirm + Optional Auto-Create)"]
        Hydrate["Universal In-Chat Track Card Hydrator (Zero Raw spotify:track: URIs)"]
    end

    subgraph LivingMemory["Offline-Resilient Living Memory & Data Truth"]
        PG["Postgres + pgvector (Single Truth Source + Indexed Fast Queries + Deduplicated Plays)"]
        Learn["Local + Hindsight Active Learner (✦ Learned Pills + 👍/👎 Feedback + Auto-Retry Queue)"]
        Pulse["Proactive 'Taste Pulse' Insights + Dynamic Prompt Ranker"]
    end

    ChatFull --> Router
    Sheet <-->|"Unified Thread Sync"| ChatFull
    Router -->|"Playback / Quick Stats"| DJ
    Router -->|"Deep Analysis / Curation"| Agent
    Agent --> Diff
    Agent --> Hydrate
    DJ --> Mini
    DJ --> Learn
    Diff --> Studio
    Learn --> PG
    PG --> Pulse
    Pulse --> SugRail
```

---

## 3. Locked Product & Architectural Decisions (Roadmap v7 Grill Session)

1. **Stabilization First (Phase 0)**: Eliminate all live P0/P1 defects before building new automation layers—with **full-screen mobile Chat height (zero dead space below the composer)** as Priority #1.
2. **Mobile Chat + Mini-Player Ergonomics**: Make `/` Chat fill the full viewport down to the bottom tab bar (`≥ 520px` reading space at `390×844`, `0px` blank void). Slim non-chat mobile mini-player to 2 primary buttons (`Play/Pause` + `Heart`, full-width legible track title/artist; tap/swipe up for Skip/Queue/Devices/Ask Chat) and surface a compact Now Playing pill inside the `/` Chat header so Chat loses zero bottom height. Reserve bottom padding on desktop so the player never occludes page controls.
3. **Autonomous NL Spotify Playback + Safe Playlist Curation**: Auto-execute reversible playback actions immediately from natural language (Play, Queue, Skip, Mood/Radio mix, Auto-Device Wakeup/Transfer) with a live inline Now Playing/Queue card; keep 1-tap Preview → Confirm + 24h Undo for playlist creates/edits (with an optional `"Auto-create playlists"` toggle in Chat); auto-hydrate every mentioned track or `spotify:track:` URI into a compact interactive track card everywhere in Chat.
4. **Full Latency Stack**: Fast-path intent router (`<2s` first token, `<5s` total for play/queue/quick stats), context trimming (`13.7k → <3.5k` tokens), parallel read-only tool execution, and DB indexes eliminating the 145+ slow queries.
5. **Living Companion Memory & Auto-Collapsing Suggestions**: Rich 2×2 prompt cards on empty chat collapsing to a single sleek `~36px` horizontally scrollable pill strip (refresh pill at the end, zero overlap, auto-hiding while typing) that updates after every play, skip, like, or turn. Compact 1-tap `✦ Learned` pill (max 1/turn → inspect/Pin/Edit/Undo) + inline 👍/👎 on recommendation cards. Full local `pgvector` parity for Insights & Live Log when external Hindsight is unreachable, plus an automatic retry/sync queue.
6. **Unified Continuity, Proactive Insights & Clean Data**: Unified persistent thread synced across `/` and Ask Chat sheet/drawer + slide-over Thread Switcher with auto-titled threads + lossless `/chat?q=` and `↗` handoff. Dismissible `"Taste Pulse"` card on `/` empty state & `/insights`, unified Daily Trend chart on `/insights`, 1-tap `"Explore in Chat"` & `"Build Playlist from this Insight"`, and live artist/track/playlist search in Command Palette (`Ctrl+K`).

---

## 4. Phased Delivery Plan (P0 → P4)

### Phase 0 — Full-Screen Mobile Chat & P0 Live Defect Stabilization (**Implemented — PR #33, `5260567`**)
**Goal**: Fix the mobile chat dead-space bug so Chat takes almost the entire screen, resolve the `/playlists` freeze, repair 30-day KPI & `/history` data contradictions, unstick Desktop `/settings` & Memory panels, and fix Ask Chat handoff + mini-player crowding.

- **Targets**: `src/spotify_ai/web/static/css/chat.css`, `src/spotify_ai/web/static/css/chat-v6.css`, `src/spotify_ai/web/static/css/player.css`, `src/spotify_ai/web/static/css/v6.css`, `src/spotify_ai/web/static/css/studio.css`, `src/spotify_ai/web/templates/chat.html`, `src/spotify_ai/web/templates/partials/_mini_player.html`, `src/spotify_ai/web/templates/partials/_chat_sheet.html`, `src/spotify_ai/web/templates/playlist_hub.html`, `src/spotify_ai/web/templates/studio.html`, `src/spotify_ai/web/templates/settings.html`, `src/spotify_ai/web/templates/discover.html`, `src/spotify_ai/web/templates/partials/_history_rows.html`, `src/spotify_ai/web/static/chat.js`, `src/spotify_ai/web/static/js/chat-page.js`, `src/spotify_ai/web/static/js/chat-sheet.js`, `src/spotify_ai/web/static/js/player.js`, `src/spotify_ai/web/static/js/settings.js`, `src/spotify_ai/web/static/js/hindsight-graph.js`, `src/spotify_ai/web/pages.py`, `src/spotify_ai/db/queries.py`, `src/spotify_ai/analytics/service.py`.
- **Deliverables**:
  - **P0.1 — Edge-to-Edge Full-Height Mobile Chat (`0px` Dead Void)**: Fix `.main-content:has(.chat-layout)` / `.page-shell` / `.chat-layout` flex height chain so `/` fills `100dvh` cleanly down to the bottom tab bar (`≥ 520px` reading height at `390×844`, `0px` blank void). Move `"Clear"` into header `⋯` menu on mobile (`0px` overflow at `390px` & `375px`), wire top-bar `Model` button on Desktop & Mobile, fix duplicate `"OpenCode Go"` provider label (`OpenCode Zen` vs `OpenCode Go`), shrink `"Jump to latest ↓"` to a compact floating pill, and fix Memory Graph sticky-header collision.
  - **P0.2 — Compact Mini-Player & Zero Occlusion**: Slim mobile mini-player to 2 primary buttons (`Play/Pause` + `Heart`) so track title/artist get full legible width (tap/swipe up for full drawer); add a compact Now Playing pill in `/` Chat header; reserve bottom padding on Desktop so the floating mini-player never covers interactive page elements.
  - **P0.3 — Paginated `/playlists` Hub & Clean Studio**: Paginate `/playlists` (default 24/page) with `"Hide empty (0-track)"` toggle (default on), single-row desktop filter toolbar, hide/disable `"Undo last edit"` unless an actual 24h snapshot exists (zero `404` clicks), and remove raw internal spec notes (`D-9`, `D-11`, `tracks.id`) from `/playlist/*/studio` while wiring real write-back + Undo.
  - **P0.4 — Data Truth & Copy Hygiene**: Fix 30-day Total Plays & Hours query so `/dashboard`, `/insights`, and `/discover` agree (`331` vs `16` bug); deduplicate `live_poller` + `Spotify` plays in `/history`, map `live_poller` to `"Live Player"`, and compact `/history` rows (`212px` → `~68px` mobile, `140px` → `~56px` desktop); replace raw `avg_tempo` in `/discover` (`taste_engine.py` / template); fix `/settings` LiteLLM `:4000` vs `:8000` copy and duplicate Scopes table; enlarge `< 44×44px` mobile touch targets.
  - **P0.5 — Unstick Async Panels & Lossless `/chat?q=` Handoff**: Fix Desktop `/settings` (`#learning`, `#mcp`, `Runtime health`) and `/` Memory Vault/Graph/AI Lab hanging on `Loading…`; preserve `?q=` on `/chat?q=...` and carry in-progress Ask Chat sheet turns seamlessly across `↗` full-screen handoff; render Desktop Ask Chat as a proper right-side drawer instead of a centered mobile sheet.
- **Acceptance Criteria**: `≥ 520px` Chat reading log height and `0px` blank void at `390×844`; `0px` horizontal overflow on all routes at `390×844` and `375×667`; `/playlists` loads `< 1s` with ≤ 24 cards/page and zero `404` Undo clicks; 30-day KPIs match across `/dashboard`, `/insights`, and `/discover`; Desktop `/settings` and `/` Memory tabs resolve cleanly with zero stuck `Loading…` text.

---

### Phase 1 — Automated Natural-Language Spotify DJ & Universal In-Chat Track/Playlist Actions (**Implemented — PR #34, `4d1969f`**)
**Goal**: Turn Chat into a seamless, zero-friction Spotify remote and curator where natural language plays music, wakes devices, and builds/edits playlists safely.

- **Targets**: `src/spotify_ai/ai/agent.py`, `src/spotify_ai/ai/router.py`, `src/spotify_ai/ai/handlers/`, `src/spotify_ai/api/player_api.py`, `src/spotify_ai/services/playback.py`, `src/spotify_ai/services/prompt_playlist.py`, `src/spotify_ai/services/playlist_creation.py`, `src/spotify_ai/web/static/chat.js`, `src/spotify_ai/web/static/js/chat-playlist-card.js`, `src/spotify_ai/web/static/js/player.js`.
- **Deliverables**:
  - **P1.1 — Universal In-Chat Track Card Hydrator**: Upgrade `chat.js` + `chat-playlist-card.js` to hydrate `spotify:track:` URIs and structured track mentions inside prose, lists, tables, and `<code>` blocks into sleek `~56px` interactive cards (`Art · Title/Artist · ▶ Play · ♥ Like · ⋯ Queue / Add to Existing / Add to New Playlist`). Zero raw `spotify:track:` URIs ever rendered as plain text.
  - **P1.2 — Instant Mood / Radio DJ & Auto-Device Wakeup**: Natural-language playback intents (*"play something chill like late-night Metric"*, *"queue 6 upbeat 2010s tracks"*) immediately resolve matching tracks from library + taste profile, auto-wake `Hermes Web Player` or transfer to the last active Connect device, start/queue playback, and render a live inline Now Playing + Queue control card inside Chat.
  - **P1.3 — Conversational Playlist Diff Cards + Optional Auto-Create**: Natural-language playlist create/edit returns an interactive diff card with per-track Accept/Swap/Remove/Preview, 1-tap Confirm to Spotify, read-back verification, 24h Undo button, and an optional `"Auto-create playlists"` toggle in Chat settings for hands-free creation + Undo.
- **Acceptance Criteria**: Asking Chat *"play 5 late-night Metric-style tracks"* starts playback within 1 turn (waking Web Player automatically if idle) and renders playable inline cards; zero raw `spotify:track:` strings in any assistant response; NL playlist creation previews, commits, verifies, and undoes cleanly on mobile and desktop.

---

### Phase 2 — Fast-Path Latency Engine & Slow DB Query Elimination (**Implemented — PR #35, `d9508eb`**)
**Goal**: Drop simple chat turns from `28–34s` (`6k–13.7k` input tokens) down to **`< 2s` first token / `< 5s` total** and eliminate the `145+` slow DB queries (`> 200ms`, peak `2.29s`).

- **Targets**: `src/spotify_ai/ai/intent_classifier.py`, `src/spotify_ai/ai/router.py`, `src/spotify_ai/ai/agent.py`, `src/spotify_ai/ai/client.py`, `src/spotify_ai/db/queries.py`, `migrations/027_roadmap_v7_perf_and_memory.sql`.
- **Deliverables**:
  - **P2.1 — Fast-Path Intent Router**: Short-circuit direct playback commands, Now Playing queries, and standard top-artist/track/recent stats into direct typed handlers without multi-step LLM agent loops.
  - **P2.2 — Prompt Context Trimming & Parallel Read Tools**: Bound system prompt + conversation history window (`< 3.5k` input tokens typical), compact tool schemas, and execute independent read-only DB/memory tool calls concurrently via `asyncio.gather`.
  - **P2.3 — Slow Query Indexing & SQL Tuning**: Profile and add targeted Postgres indexes (`migrations/027_roadmap_v7_perf_and_memory.sql`) for the top slow listening-history, trend, and memory queries so `/system-status` slow-query count approaches zero.
- **Acceptance Criteria**: Simple stat and playback turns stream first token in `< 2s` and complete in `< 5s` p50; typical turn input tokens `< 3.5k`; slow DB queries `> 200ms` drop by `≥ 80%`.

---

### Phase 3 — Living Companion Memory, Offline-Resilient Hindsight & Auto-Collapsing Dynamic Suggestions (**Implemented — PR #36, `fab2aa7`**)
**Goal**: Make SpotRecap noticeably learn from every play, skip, like, feedback tap, and chat turn—even when the external Hindsight VPS is temporarily unreachable.

- **Targets**: `src/spotify_ai/ai/memory/write_back.py`, `src/spotify_ai/ai/memory/lifecycle.py`, `src/spotify_ai/services/learning_service.py`, `src/spotify_ai/services/prompt_feedback.py`, `src/spotify_ai/ai/routes.py`, `src/spotify_ai/api/ui_routes.py`, `src/spotify_ai/web/static/chat.js`, `src/spotify_ai/web/static/js/hindsight-graph.js`, `src/spotify_ai/web/static/css/chat-v6.css`.
- **Deliverables**:
  - **P3.1 — Smart Auto-Collapsing Dynamic Suggestion Rail**: Render rich 2×2 prompt cards on empty chat; once active, collapse to a single `~36px` horizontally scrollable pill strip (refresh pill at the end, zero `↻`/`Show all` overlap, auto-hides while typing) that refreshes automatically after every track change, like, or chat turn.
  - **P3.2 — Local `pgvector` Parity & Hindsight Auto-Retry Queue**: Unify Memory Vault and Memory Graph totals from one DB truth query (fixing `432` vs `250`), synthesize local `pgvector` Insights and Live Log entries whenever external Hindsight is unreachable, and enqueue pending retentions for automatic background reconciliation once Hindsight recovers.
  - **P3.3 — Inline `✦ Learned` Pills & 👍/👎 Recommendation Feedback**: Render at most 1 compact `✦ Learned: <summary>` pill per turn (1-tap inspect, Pin, Edit, or Undo/Retire directly from Chat) and subtle 👍/👎 buttons on track/recommendation cards that immediately re-rank suggestions and persist to Postgres + Hindsight queue.
- **Acceptance Criteria**: Active chat keeps `≥ 520px` reading height with a clean non-overlapping 36px suggestion strip; Vault & Graph report identical memory & insight totals; `✦ Learned` pills and Live Log work 100% reliably in both Hindsight-online and local `pgvector`-fallback modes.

---

### Phase 4 — Unified Multi-Thread Continuity, Proactive Taste Pulse & Command Palette Search (**Implemented — Phase 4 PR**)
**Goal**: Unify Chat threads across every page, make Insights proactive and actionable, fix Command Palette entity search, and lock in real browser CI quality gates.

- **Targets**: `src/spotify_ai/api/ui_routes.py`, `src/spotify_ai/web/pages.py`, `src/spotify_ai/web/templates/chat.html`, `src/spotify_ai/web/templates/insights.html`, `src/spotify_ai/web/templates/system_status.html`, `src/spotify_ai/web/static/js/command-palette.js`, `src/spotify_ai/web/static/js/chat-sheet.js`, `src/spotify_ai/web/static/chat.js`, `tests/e2e/test_roadmap_v7_mobile_desktop.py`, `.github/workflows/playwright-qa.yml`.
- **Deliverables**:
  - **P4.1 — Unified Thread Continuity & Slide-Over Thread Switcher**: Sync one active thread across `/` and the Ask Chat sheet/drawer with auto-titled threads accessible via a mobile slide-over drawer and desktop collapsible left rail.
  - **P4.2 — Proactive `"Taste Pulse"` Insights & Action Loops**: Add a dismissible `"Taste Pulse"` card on `/` empty state and `/insights`, surface `Daily Listening Trend` on `/insights`, and wire every Insight card & Heatmap drilldown directly into the Ask Chat sheet + 1-tap `"Build Playlist from this Insight"`.
  - **P4.3 — Command Palette Entity Search, Status Observability & Playwright E2E Gate**: Wire live artist/track/playlist search into `Ctrl+K` Command Palette (fixing `"Metric"` → 0 results); add Playback Poller, Hindsight, MCP, and LLM Circuit Breaker cards + clean 4-column grid to `/system-status`; add live Mobile (`390×844` / `375×667`) + Desktop (`1440×900`) Playwright regression checks in `playwright-qa.yml`.
- **Acceptance Criteria**: Starting a turn in Ask Chat sheet and tapping `↗` continues seamlessly on `/`; Command Palette finds artists/tracks/playlists in `< 200ms`; Playwright CI gate verifies `≥ 520px` mobile chat reading height, `0px` horizontal overflow, `≥ 44×44px` touch targets, and zero `404`/`401` errors across all routes.

---

## 5. Historical Archive (Superseded by Roadmap v7)

> The sections below (**Roadmap v6**, **Roadmap v5**, **Roadmap v4**, and **Roadmap v3.1**) are retained for historical traceability.

---

# Roadmap v6 — Mobile-First Universal Chat, Full Spotify Player, Active Hindsight & End-to-End Polish (Archived)

> **Status**: Archived (**2026-12-28**, implemented in PRs #30, #31 and commits `0922ca3` / `50f85c3`). Superseded by Roadmap v7 above.
> **Work Queue Authority**: GitHub issues, PRs, and checks remain authoritative (see tracker [#58](https://github.com/spotrecaps/spotify-ai/issues/58)).
> **North Star**: Deliver an effortless, daily-driver **dark-first mobile PWA** where **Chat is woven into every surface**, the **Spotify player and direct in-chat music/playlist actions actually work end-to-end** without hitting quota storms, **Hindsight actively learns and visibly evolves** across Chat, Insights, and Settings, and **Desktop + Mobile achieve strict feature parity** with zero horizontal overflow and `≥ 44×44px` touch targets.

---

## 1. Live vs. Repo Reality Matrix (2026-12-28 Audit)

Audited live on `https://spotrecap.com` at **Mobile (`390×844` & `375×667`)** and **Desktop (`1440×900`)** against Roadmap v5 (`P0–P6`) claims on `master`.

| Surface | Roadmap v5 Claim | Live `spotrecap.com` & Repo Reality | Mobile Score | Desktop Score | Key Defects (Mobile-Breaking First) |
|---|---|---|:---:|:---:|---|
| **Chat (`/`)** | Slim mobile header, 1-row composer, ≥65% reading area, dynamic prompts, dark-first PWA | Production lags `master` (still light-first, Google Fonts); mobile header + composer stack consumes excessive height; model switcher & jump-latest pill crowd reading area; raw `spotify:track:` URIs can render as plain text; `fallback_reason`/`skipped_rails` hidden from turn footer | **5 / 10** | **7 / 10** | Composer/header height leaves <500px reading height; Google Fonts fail offline; no universal "Ask Chat" contextual sheet across non-chat pages; no compact in-chat track/diff cards |
| **Spotify Player** | Centralized poller, sticky mini-player, in-chat controls, 429 shield | Mini-player hides completely when no Connect device is active; lacks Heart/Like and "Ask Chat about this track"; `player.js` still polls `/api/spotify/player/state` via `setInterval` instead of SSE push; duplicate "Hermes Web Player" devices appear; 429 `QUOTA_EXCEEDED` causes noisy banners & breaks discovery/releases | **4 / 10** | **5 / 10** | Hidden when idle (no 1-tap connect/resume); no SSE `/api/spotify/player/stream`; no in-chat track action sheet (Queue / Add to Existing / Add to New Playlist); no preview-first NL playlist diff + 24h Undo |
| **Hindsight / Memory** | Event-driven write-back, live-grounded prompts, compact memory graph, honest provenance | Live `/api/memory` & Hindsight endpoints hit `401` on proxied origins (`X-Forwarded-Host` / session-claims gap); `hindsight-graph.js` still fetches `/api/memory?limit=200` instead of `/api/memory/graph`; prompt dismissals live in ephemeral in-memory dict (`_DISMISSED_SUGGESTIONS`); `pinned`/`retired` still live in `sync_state` JSONB; no "✦ Learned" chips or editable Directives UI; no `/me/tracks` diff poller for native Spotify likes | **4 / 10** | **5 / 10** | `401` on live memory/hindsight; graph bypasses `/api/memory/graph`; dismissals reset on restart; `POST /api/chat/suggestions/feedback` unused in frontend; no Insights "What SpotRecap Learned" view |
| **Insights (`/insights`, `/dashboard`)** | Accurate 30-day KPIs, interactive taste drift, mobile-friendly charts | Materialized view lag causes empty daily trend fallback; `375px` heatmap cells squeeze to `42px` and drilldown doesn't open cleanly on tap; no 1-tap "Explore in Chat" or "Turn into Playlist" handoff; no Hindsight learning narrative | **5 / 10** | **7 / 10** | Empty daily trend when matview lags; cramped `375px` heatmap cells; missing Chat & Playlist Studio handoff from charts/cards |
| **Library (`/library`, `/library/liked`, `/history`)** | Compact mobile rows, fast search, Liked Songs sync | `/library/liked` track title links are `14px` tall and overflow horizontally to `x=503px`; `/history` rows stack too many controls vertically; no multi-select bulk toolbar (save/queue/add-to-playlist); no manual "Sync Liked" trigger | **4 / 10** | **6 / 10** | Horizontal overflow (`x=503px`) and sub-44px (`14px`) title targets on `/library/liked`; bloated `/history` rows; missing bulk actions & external-like sync |
| **Playlists (`/playlists`, Studio)** | End-to-end Playlist Studio with preview-first write-back & Undo | `/playlists` redirects straight to `/library` and `/studio` returns `404`; no dedicated Playlist Studio hub (merge/split/dedupe/normalize + 24h Undo); no preview-first NL edit diff card | **3 / 10** | **4 / 10** | `/playlists` redirects away; `/studio` 404; no preview-first edit diff with per-track Accept/Swap/Reject + Confirm + Undo |
| **Settings (`/settings`, `/discover`, `/system-status`)** | Full LLM rail health, owner auth/lock, runtime MCP CRUD, clean copy | `/api/mcp/*` missing from `UI_API_PREFIXES` (blocked on UI calls); no Settings UI for `#mcp` CRUD+test, `#learning` directives, `#security` PIN/lock/sign-out, or LLM circuit-breaker / Spotify quota telemetry; `/discover` leaks raw `avg_tempo` label; Settings copy mismatches LiteLLM port (`:4000` vs `:8000`); `httpx2` typo in `api/ui_routes.py` | **4 / 10** | **6 / 10** | Missing MCP, Learning & Security panels in `/settings`; `httpx2` crash in `ui_routes.py`; raw `avg_tempo` copy; LiteLLM port mismatch |
| **MCP & CI / Workflows** | Runtime MCP wired into Chat Agent, owner-gated `/mcp`, lean CI + mobile Playwright gate | `RuntimeMCPRegistry` (`ai/mcp_client.py`) is **not wired** into `ChatAgent` (`ai/agent.py`, still 12 hardcoded `TOOL_SCHEMAS`); `/api/mcp/servers` lacks persistence + `PATCH`/`DELETE`; `.github/workflows/` still contains 30 files (many `aw-*` / overlapping bots); Playwright E2E CI gate is static/unit-only rather than live browser | **5 / 10** | **5 / 10** | Runtime MCP disconnected from agent; 30 workflow files creating noise; no real mobile+desktop Playwright browser CI job |

---

## 2. Target Architecture (Universal Contextual Chat + Live Player + Active Hindsight)

```mermaid
flowchart TD
    subgraph Client["Mobile-First Dark PWA (390×844 / 375×667) + Desktop (1440×900)"]
        Nav["5-Tab Bottom Nav (Chat · Insights · Library · Discover · You)"]
        Mini["Always-On 48px Sticky Mini-Player + Expandable Full Sheet"]
        Chat["Flagship Chat (/) + Universal 'Ask Chat' Sheet/Drawer"]
        Cards["Compact In-Chat Track Cards (56px) + NL Playlist Diff Cards"]
        Pages["Insights · Library · Playlist Studio (/playlists) · Settings"]
    end

    subgraph Realtime["Real-Time Playback & Quota Layer"]
        SSE["SSE /api/spotify/player/stream (20s poll fallback)"]
        Poller["AdaptivePlaybackPoller + 15m /me/tracks Liked Diff"]
        Breaker["Split 30s Rolling 429 vs 24h Dev-Mode QUOTA_EXCEEDED Breaker"]
        Undo["Playlist Snapshot Store (24h DB-Backed Undo)"]
    end

    subgraph Intelligence["Active Hindsight & Bidirectional MCP"]
        Agent["ChatAgent (12 Core Tools + Dynamic RuntimeMCPRegistry)"]
        PG["Postgres + pgvector (First-Class pinned/retired + Dismissals + Directives)"]
        HS["Hindsight Engine (retain / recall / reflect / directives)"]
        Prompts["Dynamic Prompt Engine (<300ms Fast + Async LLM + DB Feedback)"]
        MCPOut["Owner-Gated /mcp Server (Read + Playback + Preview-First Edits)"]
    end

    Pages -->|"Ask Chat (context chip)"| Chat
    Mini <--> SSE
    SSE --> Poller
    Poller --> Breaker
    Cards -->|"Play / Like / Queue / Preview → Confirm → Read-Back"| Undo
    Undo --> Breaker
    Poller -->|"Plays / Skips / Repeats / External Likes"| PG
    Chat --> Agent
    Agent <--> Prompts
    Agent --> PG
    PG <-->|"Honest Provenance Sync"| HS
    HS -->|"Learned Chips + Insights Narrative"| Pages
    MCPOut --> PG
    MCPOut --> Poller
```

---

## 3. Locked Product & Architectural Decisions

Decisions confirmed during the Roadmap v6 grill session:

1. **Navigation & Chat Ergonomics**: Keep 5-tab mobile bottom nav (`Chat`, `Insights`, `Library`, `Discover`, `You`) with `You` as the hub for Memory, Settings, System Status, and Sign Out. Slim `/` mobile header to one row (including a compact model pill opening the model bottom sheet) and single-row composer, guaranteeing **≥ 500px vertical reading height** at `390×844`.
2. **Universal Contextual Chat**: Every surface (`Insights`, `Library`, `Playlists`, `Discover`, `History`, `Settings`, Track/Artist, Mini-Player) exposes `"Ask Chat"` carrying structured context chips. Opens an overlay bottom sheet on mobile and a side drawer on desktop, with 1-tap full-screen handoff (`/?thread=...`) that preserves the thread.
3. **Always-On Sticky Player**: Show a slim `48px` sticky bar above the tabbar (with `safe-area-inset` spacing) whenever Spotify is connected—including an idle `"Tap to connect / resume"` state with 1-tap device picker & Web Player wakeup. Backed by SSE `/api/spotify/player/stream` with 20s polling fallback. Expandable full sheet adds Heart/Like and `"Ask Chat about this track"`.
4. **In-Chat Music & Safe NL Playlist Curation**: Raw `spotify:track:` URIs never appear as plain text; render compact `~56px` track cards (`Art · Title/Artist · ▶ · ♥ · ⋯` sheet for Queue / Add to Existing Playlist / Add to New Playlist). Every natural-language playlist create/edit uses a **preview-first diff card** with per-track Accept/Swap/Reject → 1-tap Confirm → batched Spotify write → read-back verification → **24h DB-backed Undo snapshot**.
5. **Active Hindsight Learning**: Promote `pinned`/`retired` to first-class columns on `conversation_memory`, persist prompt dismissals in Postgres, wire `POST /api/chat/suggestions/feedback` and `GET /api/memory/graph` end-to-end, add subtle `✦ Learned` chips (max 1 per turn, inspect/undo), editable natural-language **Directives** in `/settings#learning`, a 15-min top-50 `/me/tracks` diff poller + manual `"Sync Liked"` button, and an Insights `"What SpotRecap Learned"` section with honest `Hindsight` vs `Local Memory (pgvector)` provenance.
6. **Dedicated Playlist Studio & Compact Surfaces**: Ship `/playlists` as a real Playlist Studio Hub (browse/filter/merge/split/dedupe/normalize + Undo); compact `~68px` track rows on `/history` and `/library/liked` with multi-select bulk actions; unified `/settings` with `#mcp`, `#learning`, `#security`, LLM circuit-breaker telemetry, and Spotify quota/poller health.
7. **Quota Discipline, Live MCP & Lean CI**: Separate 30s rolling 429 cooldowns from 24h Development-Mode `QUOTA_EXCEEDED` circuit breaking (with quiet Releases backoff—no yellow banner spam across every page); wire `RuntimeMCPRegistry` live into `ChatAgent` with DB persistence and `PATCH`/`DELETE`; prune `.github/workflows/` down to 3–4 core workflows plus a real mobile+desktop Playwright E2E CI gate.

---

## 4. Phased Delivery Plan (P0 → P5)

### Phase 0 — Foundation, Auth/401 Fixes, Dark-First PWA & Initial Workflow Prune (**Implemented — PR #30, `feat/roadmap-v6-phase0-foundation`**)
**Goal**: Eliminate live `401` errors, runtime typos, stale KPI fallbacks, Google Fonts failures, and broken workflow spam so production and `master` start from a clean dark-first baseline.

- **Targets**: `src/spotify_ai/api/ui_routes.py`, `src/spotify_ai/api/security.py`, `src/spotify_ai/api/session.py`, `src/spotify_ai/api/main.py`, `src/spotify_ai/db/queries.py`, `src/spotify_ai/analytics/service.py`, `src/spotify_ai/services/playback.py`, `src/spotify_ai/api/player_api.py`, `src/spotify_ai/web/templates/base.html`, `src/spotify_ai/web/static/css/fonts.css`, `src/spotify_ai/web/static/js/chat-page.js`, `.github/workflows/`.
- **Deliverables**:
  - Fix `httpx2` typo in `api/ui_routes.py`.
  - Honor `X-Forwarded-Host` in same-origin checks, add `/api/mcp/` to `UI_API_PREFIXES`, attach `request.state.session_claims` in `session.py` for `security.py`, and exempt `/manifest.webmanifest`.
  - Add `get_daily_trend_live` fallback in `db/queries.py` & `analytics/service.py` when materialized views lag.
  - Deduplicate Connect devices by `(name, kind)` across `services/playback.py`, `api/player_api.py`, and `player.js`.
  - Default theme to `"dark"` (with `"auto"` and `"light"` options), ship self-hosted `static/css/fonts.css`, serve `/manifest.webmanifest` at root, and remove 10 noisy `aw-*` workflows + switch `gitlab-mirror.yml` to `workflow_dispatch`.
- **Acceptance Criteria**: Zero `401` on `/api/memory` and `/api/mcp/*` when signed in; dark-first PWA installs cleanly with zero external font requests; accurate daily trend even with empty matview; device list contains zero duplicates.

---

### Phase 1 — Mobile-First Chat Shell, Universal Contextual Chat & You Hub (**Implemented — PR #31, `feat/roadmap-v6-phase1-mobile-chat-shell`**)
**Goal**: Maximize mobile chat reading height and weave contextual `"Ask Chat"` seamlessly into every surface.

- **Targets**: `src/spotify_ai/web/templates/chat.html`, `src/spotify_ai/web/templates/partials/_chat_sheet.html`, `src/spotify_ai/web/templates/_macros.html`, `src/spotify_ai/web/static/chat.js`, `src/spotify_ai/web/static/js/chat-sheet.js`, `src/spotify_ai/web/static/css/chat.css`, `src/spotify_ai/web/static/css/studio.css`, library/playlist/discover/history/settings templates.
- **Deliverables**:
  - Slim mobile chat header with synced `header-model-pill` opening the model bottom sheet; hide `Jump to latest` when pinned at bottom; enforce token-only mobile CSS giving `≥ 500px` reading height at `390×844`.
  - Upgrade `ask_chat_link` macro (`context_kind`, `context_label`, `data-ask-question`) and `chat-sheet.js` to intercept `[data-ask-chat]` links, open the contextual bottom sheet (mobile) / side drawer (desktop) with pre-seeded context chip, and hand off 1-tap to full-screen `/?thread=...`.
  - Embed `"Ask Chat"` triggers across Library, Playlists, Discover, History, and Settings; polish the `You` hub tab spacing and `≥ 44×44px` touch targets.
- **Acceptance Criteria**: `≥ 500px` reading viewport on `/` at `390×844`; tapping `"Ask Chat"` from any page opens the sheet with context chip without losing scroll position; `0px` horizontal overflow on `390×844`, `375×667`, and `1440×900`.

---

### Phase 2 — Unified Sticky Spotify Player & Direct In-Chat Music Actions (**Implemented — `feat/roadmap-v6-phase2-player`**)
**Goal**: Make Spotify playback and direct in-chat track/playlist curation rock-solid, real-time, and quota-safe on phone and desktop.

- **Targets**: `src/spotify_ai/api/player_api.py`, `src/spotify_ai/services/playback_poller.py`, `src/spotify_ai/services/playlist_creation.py`, `src/spotify_ai/services/prompt_playlist.py`, `src/spotify_ai/services/spotify_rate_limit.py`, `src/spotify_ai/web/templates/partials/_mini_player.html`, `src/spotify_ai/web/static/js/player.js`, `src/spotify_ai/web/static/css/player.css`, `src/spotify_ai/web/static/chat.js`, `src/spotify_ai/web/static/js/chat-playlist-card.js`, new DB migration for 24h playlist undo snapshots.
- **Deliverables**:
  - **P2.1 — Player SSE Stream**: Add `GET /api/spotify/player/stream` (`text/event-stream`) backed by `AdaptivePlaybackPoller` with heartbeat and quota awareness; connect `player.js` via `EventSource` with automatic 20s polling fallback.
  - **P2.2 — Always-On 48px Sticky Mini-Player & Expanded Sheet**: Keep the `48px` bar visible whenever Spotify is connected (docked above the 5-tab nav with `safe-area-inset`); render idle `"Tap to connect / resume"` with 1-tap device picker + Hermes Web Player wakeup; add Heart/Like (`PUT/DELETE /like`) and `"Ask Chat about this track"` (`window.SpotifyChatSheet.open`) inside the expanded sheet; reconcile with `/` chat player.
  - **P2.3 — Interactive In-Chat Track Cards (`~56px`)**: Auto-render `spotify:track:` URIs and recommendation lists as compact cards (cover art via `/api/ui/oembed`, title/artist, `▶` Play, `♥` Like, `⋯` action sheet for Queue / Add to Existing Playlist picker / Add to New Playlist). Never leak raw `spotify:track:` URIs as plain text.
  - **P2.4 — Preview-First NL Playlist Diff + Batched Write + 24h Undo**: Add preview mode to playlist prompt/refine returning proposed adds/removes; render interactive diff card with per-track Accept/Swap/Reject and 1-tap Confirm; batch Spotify writes, perform read-back verification, and store pre-edit URI snapshots in Postgres with a 24h Undo endpoint.
  - **P2.5 — Player & Playlist Rate-Limit Hygiene**: Honor `Retry-After` cleanly and separate 30s rolling 429s from `QUOTA_EXCEEDED` in player/playlist write paths.
- **Acceptance Criteria**: Mini-player stays visible and interactive in both playing and idle states on `390×844` and `1440×900`; SSE updates state without poll storms; every in-chat recommendation supports 1-tap Play/Like/Queue/Playlist; NL playlist edit previews diffs, verifies write-back, and restores cleanly via Undo.

---

### Phase 3 — Active Hindsight Learning Loop Across Chat, Insights & Settings (**Implemented — `feat/roadmap-v6-phase2-player`**)
**Goal**: Upgrade Hindsight from passive background storage into a transparent, controllable, continuously adapting learning loop.

- **Targets**: `src/spotify_ai/ai/memory/lifecycle.py`, `src/spotify_ai/ai/memory/write_back.py`, `src/spotify_ai/ai/routes.py`, `src/spotify_ai/db/models.py`, `src/spotify_ai/services/playback_poller.py`, `src/spotify_ai/web/static/chat.js`, `src/spotify_ai/web/static/js/hindsight-graph.js`, `src/spotify_ai/web/templates/insights.html`, `src/spotify_ai/web/templates/settings.html`, new DB migration (`pinned`/`retired` columns, prompt dismissals, directives).
- **Deliverables**:
  - **P3.1 — Schema & Persistence Hardening**: Promote `pinned` / `retired` to first-class indexed columns on `conversation_memory` (migrating from `sync_state` JSONB); persist prompt dismissals in Postgres instead of the in-memory `_DISMISSED_SUGGESTIONS` dict.
  - **P3.2 — Prompt Feedback & Memory Graph Wiring**: Wire `POST /api/chat/suggestions/feedback` (tap/dismiss) in `chat.js` so suggested prompts visibly adapt and stop repeating; switch `hindsight-graph.js` from `/api/memory?limit=200` to the compact `GET /api/memory/graph` endpoint.
  - **P3.3 — Native Liked Songs Diff Poller**: Add a lightweight 15-minute top-50 `/me/tracks` diff poller plus a manual `"Sync Liked"` action so likes made inside the native Spotify app flow straight into Postgres + Hindsight.
  - **P3.4 — Visible Learning UX & Directives**: Render subtle non-blocking `✦ Learned` chips in Chat (max 1 per turn, 1-tap inspect/undo); add editable natural-language **Directives** and signal-source toggles in `/settings#learning`; add a `"What SpotRecap Learned"` narrative + taste-evolution section on `/insights` with honest `Hindsight` vs `Local Memory (pgvector)` provenance badges.
- **Acceptance Criteria**: Playing, skipping, liking (in-app or native Spotify), or dismissing a prompt persists across restarts and visibly updates suggested prompts on the next cycle; memory graph loads `<1s` on mobile from `/api/memory/graph`; Directives and `✦ Learned` inspect/undo work cleanly on `390×844`.

---

### Phase 4 — Playlist Studio Hub, Library/History Compaction, Insights & Unified Settings (**Implemented — `feat/roadmap-v6-phase2-player`**)
**Goal**: Close every desktop/mobile parity gap and polish every non-chat surface into a fast, thumb-friendly mobile experience.

- **Targets**: `src/spotify_ai/web/pages.py`, `src/spotify_ai/web/templates/studio.html`, `src/spotify_ai/web/templates/liked.html`, `src/spotify_ai/web/templates/partials/_history_rows.html`, `src/spotify_ai/web/templates/insights.html`, `src/spotify_ai/web/templates/partials/_hourly_heatmap.html`, `src/spotify_ai/web/templates/settings.html`, `src/spotify_ai/web/templates/discover.html`, `src/spotify_ai/web/static/chat.js`, `src/spotify_ai/web/static/css/studio.css`, `src/spotify_ai/web/static/css/settings.css`.
- **Deliverables**:
  - **P4.1 — Dedicated `/playlists` Studio Hub**: Replace the `/playlists` redirect (and `/studio` 404) with a full Playlist Studio Hub supporting browse, filter, merge, split, dedupe, normalize, preview-first write-back, Undo history, and `"Refine in Chat"`.
  - **P4.2 — Compact Mobile Track Rows & Bulk Actions**: Fix `/library/liked` title links (`14px` height, `x=503px` overflow) and compact `/history` + `/library/liked` to `~68px` rows (`Play · Title/Artist · Heart · ⋯ Sheet`), adding a thumb-zone multi-select bulk toolbar (Save / Queue / Add to Playlist).
  - **P4.3 — Insights Mobile Interactivity**: Fix `375px` heatmap cell sizing (`42px` clipping) and tap-to-open drilldowns; add 1-tap `"Explore in Chat"` and `"Turn into Playlist"` CTAs to insight cards.
  - **P4.4 — Unified `/settings` & Copy Fixes**: Wire `#mcp` (server list, add/edit/delete, live tool discovery test), `#learning` (directives, sync health, rebuild trigger), `#security` (owner PIN/lock/sign-out), LLM rail circuit-breaker telemetry, and Spotify quota/poller health. Surface `fallback_reason`/`skipped_rails` in the collapsible chat turn footer. Fix raw `avg_tempo` label on `/discover` and LiteLLM port copy (`:4000` vs `:8000`).
- **Acceptance Criteria**: `/playlists` renders the full Studio Hub with `0px` overflow at `390×844` and `375×667`; `/library/liked` and `/history` pass `≥ 44×44px` touch-target and `0px` overflow checks; all Settings panels operate live without manual API calls.

---

### Phase 5 — Quota Circuit Breaker, Live Runtime MCP, Expanded `/mcp` & Playwright CI Gate (**Implemented — `feat/roadmap-v6-phase2-player`**)
**Goal**: Complete the agent/MCP ecosystem, harden Spotify Development-Mode quota survival, and enforce mobile + desktop quality automatically in CI.

- **Targets**: `src/spotify_ai/services/spotify_rate_limit.py`, `src/spotify_ai/ai/agent.py`, `src/spotify_ai/ai/mcp_client.py`, `src/spotify_ai/api/mcp_routes.py`, `.github/workflows/`, `tests/e2e/` (Playwright mobile+desktop suite).
- **Deliverables**:
  - **P5.1 — Split 30s vs 24h Quota Circuit Breaker**: Distinguish transient 30s rolling 429s from 24h Dev-Mode `QUOTA_EXCEEDED` bans; back off background Releases ingest quietly without slapping global yellow banners across every page; expose breaker state in `/settings` and `/system-status`.
  - **P5.2 — Live `RuntimeMCPRegistry` in `ChatAgent` + Persistent CRUD**: Inject discovered runtime MCP tools dynamically alongside the 12 core `TOOL_SCHEMAS` in `ai/agent.py` (with per-server circuit breaker protection); persist custom MCP servers in Postgres and add `PATCH`/`DELETE /api/mcp/servers/{name}`.
  - **P5.3 — Expanded Owner-Gated `/mcp` Server**: Add playback/queue control and preview-first playlist curation tools to `POST /mcp` alongside analytics & memory recall, strictly gated by owner session auth.
  - **P5.4 — Workflow Consolidation & Real Playwright E2E CI Gate**: Prune `.github/workflows/` down to 3–4 core workflows (`tests.yml`, `playwright-qa.yml`, `fleet-deploy-mesh.yml`, `n8n-event-bridge.yml`) and run real headless Chromium Playwright tests across `390×844`, `375×667`, and `1440×900` (Dark + Light) asserting `0px` overflow, `≥ 44×44px` touch targets, `≥ 500px` mobile chat reading height, and zero console/401 errors.
- **Acceptance Criteria**: Chat Agent invokes live tools from registered MCP servers without stalling when one is offline; external MCP clients can call read, playback, and preview-first playlist tools on `/mcp`; `.github/workflows/` contains ≤ 4 active workflows with a green Playwright mobile+desktop gate.

---

## 5. Historical Archive (Superseded by Roadmap v6)

> The sections below (**Roadmap v5**, **Roadmap v4**, and **Roadmap v3.1**) are retained for historical traceability.

---

# Roadmap v5 — Mobile-First Chat, Real-Time Hindsight & Spotify OS (Archived)

> **Status**: Archived (**2026-12-28**, baseline `master` @ `56e425a`, audited live on `https://spotrecap.com`). Superseded by Roadmap v6 above.
> **Work Queue Authority**: GitHub issues, PRs, and checks remain authoritative (see tracker [#58](https://github.com/spotrecaps/spotify-ai/issues/58)). This roadmap defines the strategic architecture, verified defect register, and phased delivery plan.
> **North Star**: Make `spotrecap.com` an effortless, daily-driver **dark-first mobile PWA** where the **Chat interface (`/`)** is the primary command center—backed by resilient built-in Spotify playback & library sync, real-time Hindsight continuous learning, live-updating personalized prompts, bidirectional MCP integration, and clean CI/CD.

---

## Executive Audit Baseline (2026-12-28)

### Live `spotrecap.com` Audit (Desktop `1280×712` + Mobile `390×844` & `375×667`)

| ID | Severity | Surface | Verified Defect |
|---|---|---|---|
| `M-01` | **Critical** | `/` (PWA `start_url`) | 5-tab mobile bottom nav is hidden on `/`, and top-left `←` links back to `/` itself—trapping mobile & PWA users. Command Palette still maps `Dashboard → /` and `Chat → /chat`. |
| `M-02` | **Critical** | `/` Active Chat | Streamed responses with `<table>` or `SQL Query` stretch to `898px` wide inside a `338px` log, clipping prose offscreen and pushing `Copy SQL` to `x: 860px`. Full markdown answer also renders **twice** sequentially; `Copy / Retry / Pin` render mid-stream under an empty bubble. |
| `M-03` | **Critical** | `/` Mobile Composer | Top bar + insight pills + follow-ups + composer + model bar consume `~446px`, leaving only `220.9px` (33% of `375×667`) before the mobile keyboard opens. `Reasoning effort` overflows offscreen (`x: 385..503px`); `Focus (⛶)` clips at `375px`; `OpenCode Go` is listed twice; `Switch model` in `+` does nothing. |
| `M-04` | **Critical** | `/` `Memory` Tab | Transparent 2-row sticky sub-tab header collides over Vault/Graph content on scroll; chat insight banner + follow-up rail remain pinned at bottom (`~170px` wasted). |
| `M-05` | **Critical** | `/dashboard`, `/insights` | 30-day hero KPI cards show `0` Plays / `0.0` Hours / `0` Streak while `Top Artists` / `Top Tracks` immediately below show active Dec 2026 plays. |
| `M-06` | **Critical** | Global / Security | Live Spotify account (`willexmen`), 80,760 tracks, 431 memories, live playback controls, cache flush, and local gateway URLs are accessible without authentication. |
| `M-07` | **High** | Spotify API / Ingest | `HTTP 429 QUOTA_EXCEEDED` breaks `/me/player` (`Now Playing` unavailable, persistent mini-player hidden), disables `/discover` mood actions, and fails `Releases` ingest—while `/dashboard` still shows green `● INGEST LIVE`. |
| `M-08` | **High** | `/` Welcome & Toasts | Centered flex insight pills clip Pill 1 off the left edge (`x: -137`) and force horizontal scrollbars; status toasts render dead-center **over the chat input box**; fallback toast says `Hindsight unreachable` while message footer claims `🧠 Hindsight Active`. |
| `M-09` | **High** | `/dashboard`, `/history`, `/library/liked` | `/dashboard` & `/history` stack 6 inline action buttons per track (`~260px`/row; 25 tracks = `5,938px` tall); `/library/liked` squeezes 5 columns into one row so titles truncate to `5–8` chars (`Eh, Kad...`). |
| `M-10` | **High** | `/` Memory Vault & Graph | Summary cards aggregate only the `limit=200` page (`Total Memories: 200`, `Insights: 0`), contradicting `431 memories` shown right below. |
| `M-11` | **Medium** | `/explore`, `/cultural`, Sub-navs | `/explore` period pills squish into unreadable overlapping text; `/cultural` Billboard pills clip borders; sub-nav & filter bars clip labels on `/library`, `/history`, `/memory`, `/settings`; multiple touch targets `< 44×44px` (`Log`, `↻`, `Show all`, `Pin`, memory chips). |
| `M-12` | **Medium** | PWA / Typography | Missing `<meta name="theme-color">` on `/`; `manifest.webmanifest` dark colors (`#121212`) clash with default Light theme; external Google Fonts fail in restricted networks, falling back to monospace. |

### GitHub Workflows & MCP/Plugin Audit

- **Workflows (30 files in `.github/workflows/`)**:
  - `gitlab-mirror.yml` is failing on `master` pushes.
  - **8 open `[aw] AW: DeepSeek v4.1 PR Review` issues** (#11–#22) caused by OAuth misconfiguration, daily AI credit exhaustion, and stale lock files.
  - Heavy overlap across `aw-*`, `deepseek-*`, `gemini-*`, `opencode*`, `antigravity-mesh-autopilot`, and `codebase-orchestrator`.
- **MCP & Plugins**:
  - Dev-time `.mcp.json.example` defines `hindsight`, `n8n-mcp`, `github`, `codegraph`, `appwrite-api`, etc.
  - Runtime app has only `src/spotify_ai/orchestration/mcp_bridge.py` (Copilot Studio stdio bridge). `src/spotify_ai/ai/agent.py` uses 12 hardcoded Python tools with **no runtime MCP client** and **no SpotRecap MCP server**.

---

## Target Architecture (Mobile-First Chat + Real-Time Learning Loop)

```mermaid
flowchart TD
    UI["Mobile PWA Chat (/) + 5-Tab Bottom Nav + Mini-Player"]
    Auth["Owner Auth Gate (Spotify Allowlist + Fallback PIN)"]
    ChatAPI["Chat SSE & Dynamic Prompt Engine (/api/chat/*)"]
    Poller["Centralized Adaptive Spotify Poller (Single Shared Worker)"]
    Hooks["Instant In-App Hooks (Play / Skip / Like / Playlist / Feedback)"]
    PG["Postgres + pgvector (System of Record)"]
    HS["Hindsight Engine (REST + MCP, Continuous Reflect & Recall)"]
    MCPClient["Runtime MCP Client (Hindsight, n8n, Custom Servers)"]
    MCPServer["SpotRecap MCP Server (/mcp)"]

    UI --> Auth
    Auth --> ChatAPI
    Auth --> Hooks
    Poller -->|"Track change / Skip / Repeat / /me/tracks diff"| PG
    Hooks -->|"Immediate write-back"| PG
    PG -->|"Async mirror + delivery tracking"| HS
    HS -->|"Recall + Learned Signals"| ChatAPI
    PG -->|"Fast <300ms Facts"| ChatAPI
    ChatAPI -->|"Instant + Async LLM Prompts & Rich Cards"| UI
    ChatAPI <--> MCPClient
    MCPServer --> PG
    MCPServer --> HS
```

---

## Phased Delivery Plan (P0 → P6)

### Phase 0 — Mobile Chat Overhaul & Critical Live Bug Fixes (**Implemented — `feat/roadmap-v5-mobile-chat-fixes`, 2026-12-28**)
**Goal**: Make `/` feel like a fast, native dark-first mobile chat app with zero horizontal overflow, 70%+ vertical reading space, and accurate data across all views.
**Progress Report**: See [`PROGRESS_REPORT_V5.md`](PROGRESS_REPORT_V5.md) — `M-01`, `M-02`, `M-03`, `M-04`, `M-05`, `M-08`, `M-09`, `M-10`, `M-11`, and HTTP `429` playback messaging (`M-07`) resolved and verified with 659 passing unit/regression tests (`ruff` clean). Remaining P0 follow-up: full dark-first default theme migration (`M-12`) and production deploy verification.

- **P0.1 — Mobile Navigation & PWA Shell Fix** (`M-01`, `M-12`)
  - Keep the 5-tab mobile bottom nav (`Home`, `Library`, `Discover`, `Chat`, `You`) accessible on `/` (auto-hiding cleanly when the soft keyboard opens).
  - Replace the cramped `/` top rail with a slim mobile bar: `[Threads]  [Chat | Memory]  [Model pill]  [⋯ Menu]` (moving `Clear`, `Verbose`, `Settings`, `Focus` into `⋯`).
  - Fix Command Palette routes (`Chat → /`, `Dashboard → /dashboard`) and `/onboarding` redirect loop.
  - Default to **Dark-first Spotify-native theme** (with Light toggle), add dynamic `<meta name="theme-color">`, sync `manifest.webmanifest`, and self-host fonts so restricted/offline mobile never degrades to monospace.
- **P0.2 — Streaming & Message Layout Fixes** (`M-02`, `M-08`)
  - Wrap markdown tables and `SQL Query` blocks in horizontally scrollable containers (`max-width: 100%; overflow-x: auto`) so assistant bubbles never exceed viewport width.
  - Fix duplicate final markdown rendering in `chat.js` and suppress `Copy / Retry / Pin` until stream completion.
  - Fix `SQL Query` collapsible contrast and chevron direction; move status toasts to top non-occluding banner (never over composer input); keep streaming status pill docked cleanly above composer without overlapping follow-up chips.
  - Fix thread clear state so stale turn counts (`"43 turns in this thread"`) reset immediately.
- **P0.3 — Ergonomic 1-Row Mobile Composer & Model Sheet** (`M-03`)
  - Slim mobile bottom stack to: **1 scrollable row of dynamic prompt chips** (left-aligned, zero edge clipping) + **1-row composer** (`+`, input, `Send`).
  - Move `Provider`, `Primary Model`, `Reasoning Effort`, and `Fallback` into a tappable **Model pill** opening a mobile bottom sheet; deduplicate `OpenCode Go`; wire `+ → Switch model` to open the sheet.
- **P0.4 — In-Chat `Memory` Tab & Count Accuracy** (`M-04`, `M-10`)
  - Make the `Memory` tab sub-nav opaque/non-colliding on scroll and hide the Chat insight/follow-up footer while in `Memory` view.
  - Fix Memory Vault & Hindsight Graph summary endpoints to return true DB totals (`431`) and insight counts instead of aggregating the `limit=200` page.
- **P0.5 — Dashboard KPI, Track Cards & Cross-Page Mobile Polish** (`M-05`, `M-09`, `M-11`)
  - Fix the 30-day `0` Plays / `0.0` Hours / `0` Streak query bug on `/dashboard` and `/insights`.
  - Replace stacked 6-button track rows on `/dashboard` & `/history` and cramped 5-column rows on `/library/liked` with a unified compact mobile track row (`Art · Title/Artist · ♡ · ⋯ Sheet`).
  - Fix `/explore` overlapping period pills, `/cultural` clipped pills, and enforce `≥ 44×44px` touch targets across all primary mobile controls.

**Acceptance Gate**: Zero horizontal overflow on all routes at `390×844` and `375×667`; `≥ 65–70%` vertical reading height on `/` before keyboard; single-render streaming with scrollable tables/SQL; accurate 30-day KPIs & memory totals.

---

### Phase 1 — Lightweight Owner Auth Gate & Security Hardening (**Implemented — `feat/roadmap-v5-phase1-2`, 2026-12-28**)
**Goal**: Protect personal Spotify history, live playback controls, LLM settings, and future `/mcp` endpoints without adding friction to daily mobile PWA use.
**Progress Report**: See [`PROGRESS_REPORT_V5.md`](PROGRESS_REPORT_V5.md) — `OWNER_SPOTIFY_USER_ID` allowlist, `OWNER_ACCESS_PIN` fallback, `/mcp` `401` JSON refusal, and unauthenticated loopback gateway URL redaction shipped and verified (`tests/test_roadmap_v5_phase1_auth.py` + `tests/test_session_auth.py`).

- **P1.1 — Single-Owner Session Middleware** (`M-06`)
  - Allowlist owner Spotify user ID (`willexmen`, configurable via env `OWNER_SPOTIFY_USER_ID`) during OAuth login to issue a signed, HTTP-only, `SameSite=Lax` session cookie valid for **30+ days** on mobile PWA.
  - Add an env-backed fallback **Owner PIN / Passkey screen** (`OWNER_ACCESS_PIN`) so you can unlock immediately even if Spotify OAuth or `/me` is experiencing `429`/outages.
- **P1.2 — Route & Surface Protection**
  - Require owner session on all `/api/*` (except `/api/health` and auth login/callback), all UI pages, `/system-status`, `/settings`, and `/mcp`.
  - Strip internal `127.0.0.1` gateway details from unauthenticated responses and add clean Sign Out / Lock controls in `You → Settings`.

**Acceptance Gate**: Unauthenticated requests to `/` or `/api/*` redirect to the lock screen or return `401`; signed-in mobile PWA stays unlocked across restarts for 30 days.

---

### Phase 2 — Spotify 429 Resilience, Adaptive Scrobbler & Built-In Mobile Player (**Implemented — `feat/roadmap-v5-phase1-2`, 2026-12-28**)
**Goal**: Eliminate `HTTP 429 QUOTA_EXCEEDED` outages, capture every play/skip/like reliably, and make Spotify playback a first-class native experience inside mobile Chat.
**Progress Report**: See [`PROGRESS_REPORT_V5.md`](PROGRESS_REPORT_V5.md) — centralized `AdaptivePlaybackPoller`, `PlaybackTransitionTracker` (live play/skip/repeat scrobbling into `listening_history` + `app_feedback`), quota/429 backoff shield, and shared poller snapshots wired into `/api/spotify/player/state` and `/dashboard/now-playing` (`tests/test_roadmap_v5_phase2_poller.py`).

- **P2.1 — Centralized Adaptive Server Poller & Quota Shield** (`M-07`)
  - Eliminate per-tab browser polling of `/me/player`; run **one centralized server-side playback state cache** pushed to clients via SSE/lightweight cached reads.
  - Adaptive cadence: `20–30s` while a track is actively playing, backing off to `3–5m` when paused/idle, with strict `Retry-After` honoring and per-endpoint circuit breakers so `Releases` or `Now Playing` never starve user-initiated playback commands.
  - Unify the top header `INGEST` status badge across all pages so degraded/rate-limited state is honest and consistent everywhere.
- **P2.2 — Real-Time Play, Skip, Repeat & Liked-Song Capture**
  - Detect track transitions from the centralized poller: record **completed plays** (`> 50%` or `> 30s`), **skips** (`< 30s` before next track), and **immediate repeats** directly into `listening_history` + behavioral event log (no longer blind beyond 50 `/recently-played` items).
  - Hook every in-app `Like`, `Unlike`, `Queue`, `Play`, and `Playlist edit` immediately; run a lightweight incremental `/me/tracks` diff to catch likes made inside the native Spotify app.
- **P2.3 — Mobile Sticky Mini-Player & In-Chat Interactive Spotify Cards**
  - Add a slim sticky **Now Playing mini-player** docked cleanly above the 5-tab bottom nav (auto-hiding when the mobile keyboard is open) with tap-to-expand sheet (Play/Pause, Skip, Heart/Like, Queue, Device picker, Volume, "Ask Chat about this track").
  - Upgrade Chat tool outputs to render **interactive mobile Spotify cards** (Track cards with tap-to-play, one-tap `♡`, and `⋯` sheet; Playlist preview cards with track list, "Save to Spotify", and Undo; multi-select bulk save with Undo).

**Acceptance Gate**: Zero client-induced `429` storms; plays, skips, repeats, and external/in-app likes appear in DB within 1 poll cycle; sticky mini-player + in-chat track/playlist cards work end-to-end on `390×844`.

---

### Phase 3 — Continuous Hindsight Learning & Dynamic Personalized Prompts (**Implemented — `feat/roadmap-v5-phase3-hindsight-prompts`, 2026-12-28**)
**Goal**: Make SpotRecap visibly smarter after every song played, every track liked, and every question asked—driving a continuously evolving prompt rail.
**Progress Report**: See [`PROGRESS_REPORT_V5.md`](PROGRESS_REPORT_V5.md) — event-driven live playback (`repeat`/`skip`) & prompt feedback write-back rules (`write_back.py` + `playback_poller.py`), live-poller-grounded `/api/chat/suggestions` + `POST /api/chat/suggestions/feedback` with dismissal tracking (`routes.py`), and compact `GET /api/memory/graph` mobile payload (`ui_routes.py`) verified with 66 passing tests (`ruff` clean).

- **P3.1 — Event-Driven Hindsight Write-Back Pipeline**
  - Extend `src/spotify_ai/ai/memory/write_back.py` to ingest all 4 real-time streams into Postgres + Hindsight (`spotify-ai` bank) with idempotent delivery tracking:
    1. **Playback events** (completed plays, skips, repeat binges, time-of-day/context patterns).
    2. **Library & Liked Songs deltas** (every save/unsave, playlist add/remove/reorder).
    3. **Chat turns & explicit feedback** (pins, thumbs up/down, prompt taps, playlist refinements, rejections).
    4. **DB & Enrichment deltas** (audio feature shifts, lyrics/vibe changes, listening streaks, artist discoveries).
  - Promote pin/retire lifecycle metadata from `sync_state` JSONB to first-class columns on `conversation_memory`.
- **P3.2 — Hybrid Dynamic Suggested Prompts Engine (`<300ms` + Async LLM)**
  - Upgrade `GET /api/chat/suggestions` to re-rank and refresh **after every chat turn, track change, or liked-song event**:
    - **Fast path (`<300ms` p95)**: deterministic ranking combining current track, recent likes/skips, last chat turn, and Hindsight recall with server-side rotation/dedup.
    - **Async LLM path**: background-personalized follow-up prompts streamed/swapped smoothly into the single horizontal mobile prompt rail (zero layout jump, zero truncation mid-word).
  - Track prompt tap-through and dismissal signals back into Hindsight so prompts adapt to what you actually click.
- **P3.3 — Subtle, Honest Learning Feedback & Visual Intelligence**
  - Surface non-blocking tappable learning chips (e.g., `✦ Learned: liked 2 Metric tracks` with tap-to-inspect/undo) in the message footer or header—never occluding the input.
  - Fix memory provenance badge so it accurately displays `Hindsight` vs `Local Memory (pgvector)` when fallback occurs.
  - Ship compact `/api/memory/graph` endpoint + mobile-tuned Memory Timeline, recurring theme clusters, and `<1s` render for 500+ memories at `390×844`.

**Acceptance Gate**: Playing/liking a track or completing a chat turn updates the prompt rail automatically within `<300ms` (fast path) and reflects new taste signals in the next turn; badge never misreports fallback state.

---

### Phase 4 — LLM Latency, Reliability & Rail Hygiene (**Implemented — `feat/roadmap-v5-phase4-llm-reliability`, 2026-12-28**)
**Goal**: Make mobile chat feel snappy and reliable with automatic failover and clear per-turn telemetry.
**Progress Report**: See [`PROGRESS_REPORT_V5.md`](PROGRESS_REPORT_V5.md) — `RailCircuitBreaker` (`rail_circuit.py`), dead-rail auto-skip + `last_turn_telemetry()` in `LLMClient` (`client.py`), and `circuit_open` / `cooldown_remaining_s` / `skip_reason` telemetry in `/api/system/llm/health` (`llm_routes.py`) verified with 60 passing tests (`ruff` clean).

- **P4.1 — Fast-Path Latency & Dead-Rail Auto-Skip**
  - Target **p50 `<6s` / p95 `<15s`** for simple chat turns via tighter tool timeouts, bounded Hindsight recall (`<= 1.2s`), and parallel read-only tool execution where safe.
  - Add background per-rail health probing; automatically skip unauthenticated/403/failing rails (e.g., Google/Vertex when unconfigured) instead of paying timeout penalties on every turn.
- **P4.2 — Transparent Turn Telemetry**
  - Surface compact model/provider, fallback reason (if any), and turn latency in the collapsible turn footer and `/system-status`.

**Acceptance Gate**: Simple mobile queries stream first token in `<2s` and complete in `<6s` p50; dead rails are bypassed automatically with zero user-facing stalls.

---

### Phase 5 — Bidirectional Runtime MCP & Plugin System (**Implemented — `feat/roadmap-v5-phase5-mcp`, 2026-12-28**)
**Goal**: Turn SpotRecap's Chat Agent into an extensible MCP host and expose SpotRecap's music intelligence to external agents.
**Progress Report**: See [`PROGRESS_REPORT_V5.md`](PROGRESS_REPORT_V5.md) — `RuntimeMCPRegistry` (`mcp_client.py`) with Hindsight/n8n env pre-wiring + per-server circuit breaker, and owner-authenticated SpotRecap JSON-RPC 2.0 MCP server at `POST /mcp` + `/api/mcp/servers` management API (`mcp_routes.py`, mounted in `main.py`) verified with 25 passing tests (`ruff` clean).

- **P5.1 — Runtime MCP Client in Chat Agent**
  - Add an async MCP client registry alongside `src/spotify_ai/ai/agent.py` that dynamically discovers and registers tools from configured HTTP/stdio MCP servers with per-server timeouts and circuit breakers.
  - Pre-wire **Hindsight MCP** (native recall/reflect/entity tools) and **n8n MCP** (triggering listening automations/digests), plus a mobile-friendly **Settings → Plugins / MCP** UI to enable/disable/test custom MCP servers.
- **P5.2 — SpotRecap MCP Server (`/mcp`)**
  - Expose an owner-authenticated MCP endpoint (`/mcp`) providing read/action tools for external agents (Claude, Antigravity, Codex, Hermes): listening history analytics, Now Playing & playback control, playlist creation, and Hindsight taste-profile recall.

**Acceptance Gate**: Chat agent discovers and invokes tools from at least Hindsight MCP and n8n MCP live; external MCP client can query SpotRecap `/mcp` with owner auth.

---

### Phase 6 — GitHub Workflows Cleanup & Automated Mobile QA Gate (**Implemented — `feat/roadmap-v5-phase6-workflows-qa`, 2026-12-28**)
**Goal**: Stop noisy CI failures and AI credit burn, and lock in mobile quality with automated visual & touch-target regression tests.
**Progress Report**: See [`PROGRESS_REPORT_V5.md`](PROGRESS_REPORT_V5.md) — guarded `gitlab-mirror.yml` against missing `GITLAB_MIRROR_TOKEN`, closed all 9 stale `[aw]` alert issues (#11–#24), and added automated Mobile QA & Workflow Hygiene Gate (`tests/test_roadmap_v5_phase6_mobile_qa_gate.py`) verified with **141 passed, 0 failed** (`ruff` clean). **All 7 phases of Roadmap v5 (P0–P6) are now implemented.**

- **P6.1 — Consolidate & Repair `.github/workflows/`**
  - Fix `gitlab-mirror.yml` push failure.
  - Disable/archive credit-burning and OAuth-broken `aw-review` loops (closing stale issues #11–#22) and consolidate overlapping agent workflows down to a lean, reliable set (`tests.yml`, `n8n-event-bridge.yml`, `fleet-deploy-mesh.yml`, plus 1 primary autopilot).
  - Triage and merge/close the 6 open Dependabot PRs and stale draft PR #18.
- **P6.2 — Automated Mobile Playwright Gate**
  - Add CI Playwright checks across core routes at `390×844` and `375×667` (Dark + Light themes) asserting: `0px` horizontal overflow, `≥ 44×44px` primary touch targets, visible bottom nav on `/`, single-render streaming, and non-occluded composer.

**Acceptance Gate**: Green `master` CI with zero failing mirror/review workflows; mobile Playwright suite passes on every PR.

---

## Historical Archive (Superseded by Roadmap v5)

> The sections below (**Roadmap v4** and **Roadmap v3.1**) are retained for historical traceability.

---

# Roadmap v3.1 — a phone-first personal listening companion (Archived)

> **Live execution block (2026-12-21):** GitHub issues, PRs and checks are the authoritative work queue — see tracker [#58](https://github.com/spotrecaps/spotify-ai/issues/58) and PR [#52](https://github.com/spotrecaps/spotify-ai/pull/52). PR #52 is tracked on GitHub (merged as `19696ff`; verify checks/tests before treating every roadmap item as shipped). Record owner, UTC timestamp, base/head SHA, owned paths, blocker, next action, checks and merge evidence in the work issue at claim, scope change, blockage, review and merge. This roadmap remains the strategic context; GitHub state wins when they disagree.

Status: **2026-09-26**. Revision **v3.1** incorporates the independent adversarial review of v3
(score **6.2/10** — five high-severity defects found; all fixed here) plus both owner decisions of
2026-09-26. Supersedes v2, preserved verbatim in `docs/roadmap-history.md`.
Every "today" claim below carries an **as-of stamp** and a **drift tolerance**, because v3 was caught
carrying four stale counters (KI-012, KI-019). The evidence lives in `docs/known-issues.md` (defects, with
repro commands), `docs/deployment-status.md` (live Google Cloud state), `docs/memory-strategy.md`
(the memory decision) and `docs/image-inspiration-inventory.md` (what the 18 reference screenshots
contain, image by image — this document cites it as `IMG-n`).

> **Campaign Update (2026-11-10)**: The 6-track Full-Stack Overhaul & Mobile PWA Transformation campaign (Tracks R1–R7) is **100% complete** (20/20 tasks). Independent adversarial critic evaluation achieved **9.0/10** with zero blockers (see `CRITIC_REPORT.md`), and the release is live-deployed on AWS EC2 (`13.61.87.11`) serving `https://spotrecap.cloud/`. Full handover in `HANDOVER_REPORT.md`.
>
> **Focused Overhaul & Chatbox / Hindsight / Full Spotify Control (2026-12-15, branch `feat/chatbox-hindsight-spotify-control`):** **DONE & LIVE on `https://spotrecap.com`** — delivered Migration `024_hindsight_memory_sync.sql` (+ rollback + 274/274 768-dim vector & sentiment backfill + runtime `lifecycle.hindsight_sync_state` tracking), inline **Provider + Primary Model + 2nd Fallback Model + Reasoning** controls on Desktop & Mobile (`380×844` + `1440×900`, `0px` overflow), full 13-action Spotify Connect playback + playlist add/remove/reorder + Liked Songs inline confirmation/recovery cards, live `now_playing` pinned dynamic suggestions, 3-mode Hindsight Inspector (`Vault CRUD + Merge`, `Live Log`, 60fps `Visual Graph`), interactive Insights (`Taste Drift Explorer`, `Heatmap`, `Radar`), Smart Vibe Presets, and per-app TTL caching + Appwrite 402 cooldown. **Next:** Deploy `feat/chatbox-hindsight-spotify-control` + Migration `024` to the AWS EC2 VPS (`13.61.87.11` / `spotrecap.cloud`). Full comparison & upgrade roadmap in [`audit/local-vs-vps-comparison.md`](audit/local-vs-vps-comparison.md).
>
> **Mobile & Android Pass (2026-12-15):** **finished** — mobile/Android optimization on `feat/hindsight-runtime-llm`: chat play-bar two-row mobile layout, Time-machine responsive controls/track actions/timestamps, ingest pill compaction so the brand fits at 390 px, 16 px mobile inputs, restored mobile Sign out, and threadpool offloading of Spotify player/token I/O (no more event-loop stalls; `/settings` 5.2 s → 0.3 s). Verified 24 pages at 390×844 and 375×667 with zero horizontal overflow and zero sub-16 px inputs. Full report in `PROGRESS_REPORT.md`.

---

# Roadmap v4 — Mobile Parity & Conversational Intelligence (Archived)

Status: **2026-12-15**. Revision **v4** starts from the shipped v0.2.0 (`master` @ `475e670`,
deployed on spotrecap.com and spotrecap.cloud) and from a fresh 26-route audit. The v3.1 roadmap
below is retained as history; this section supersedes its UI/chat phases.

## P0 — Audit baseline (done 2026-12-15)

Headless Chromium at **1440×900** and **390×844**, both themes, all 26 user-facing routes:

| Check | Result |
|---|---|
| HTTP/console errors | 0 on every route |
| Horizontal overflow | **0** (`scrollWidth == innerWidth` on all 26) |
| Inputs below 16 px | **0** |
| Route coverage | Dashboard, Chat, Playlists, Insights, Year in review, Explore, Visualizer, History, Time machine, Discover (+5 sub-surfaces), Recommend, Cultural, Quiz, Memory, Blend, Status, Digest, Jobs, Settings, Track, Artist |
| Control parity | Desktop exposes 40–570 visible controls per route; mobile 23–553. Most deltas are the sidebar/nav, closed popovers and desktop-only side panels — but the specific gaps below are real |

The audit is reproducible with `scripts/audit_mobile_parity.py` (screenshots + `parity.json`). It is the
regression gate for P1 and P6.

## Issue register (from the audit)

| ID | Issue | Evidence | Impact |
|---|---|---|---|
| **I-01** | Suggested prompts disappear after the first turn | suggestions render only inside `.chat-welcome`; `clearWelcome()` removes them | no guidance during a session |
| **I-02** | Suggestions ignore memory, Hindsight and active surface context | `load_suggestion_facts()` reads plays, top artists/tracks, last intent, token only | generic repeats; no “you said you liked…” continuity |
| **I-03** | Mobile chat controls below the 44 px touch target | `Tune` 65×32, `Refresh prompts` 127×36 | hard to tap; WCAG/native-feel failure |
| **I-04** | Desktop rail detail hidden on mobile | `.chat-railbar-meta` and several rail chips are hidden at <768 px | mobile can’t see active model/provider detail or switch every rail |
| **I-05** | Model search/picker detail is desktop-shaped | model search, provider tabs and health tooltip only fully usable on desktop | mobile model switching is shallow |
| **I-06** | Playlist creation only through chat / `+` menu | no “build playlist from this card/period/selection” action in Library/Track/Artist/Insights | several requested playlist routes missing |
| **I-07** | Like/save only through the player heart | `player_api` has `/saved` and `/like`; rows/cards expose no save action | can’t save several tracks from a list |
| **I-08** | No bulk save/like | no multi-select state on Top Tracks, Library, History or Chat track cards | one-at-a-time is impractical |
| **I-09** | Hindsight is text/cards only | `/memory` shows timeline, insights and raw vault; no graph/timeline/cluster canvas | misses the “Hindsight visual” requirement |
| **I-10** | LLM tail latency is high | production chat turns measured ~20–30 s (tool → SQL → answer chain) | chat feels slow even when correct |
| **I-11** | Google/Vertex rail is unauthenticated/unbilled | `/api/system/llm/health` → `unreachable`; LiteLLM returns Vertex billing 403 | one advertised rail cannot answer |
| **I-12** | Mobile loses desktop navigation shortcuts | command palette button + sidebar collapsed into tabs/“More” only | power actions take more taps |
| **I-13** | Model/rail health not surfaced during a turn | health chips exist, but a failed/fallback rail is not named in the transcript footer | latency/failure cause unclear |
| **I-14** | Mobile chat suggestions refresh is only on the welcome screen | same element is removed with the welcome | no way to regenerate prompts mid-thread |

## P1 — Mobile parity (do first)

Goal: every desktop capability has a phone path at 390×844 (and 375×667), with ≥44 px targets.

- **P1-1 Action parity:** Library, Top Tracks/Artists, History, Track, Artist, Time machine and Chat
  cards expose Play/Queue/Like/Save/Add-to-playlist through a mobile `⋯` sheet. Desktop keeps
  icon buttons; mobile never truncates a title to fit inline text actions.
- **P1-2 Touch targets:** Tune, Refresh prompts, tab chips, memory pills, row actions and player
  controls are ≥44×44; `aria-label`s are present on icon-only buttons.
- **P1-3 Chat mobile menu:** one `⋯`/sheet exposes model picker, rail detail, temperature/effort/
  persona, streaming, slash commands and follow-up refresh. No desktop-only rail information.
- **P1-4 Navigation parity:** command palette reachable on mobile (icon or “More”), section bars keep
  every route within two taps; preserve skip-link and keyboard behavior.
- **P1-5 Player parity:** like, queue, volume/device and playlist-add available on mobile without
  the desktop drawer.
- **Acceptance:** 26/26 routes at 390×844 and 375×667 → no overflow, no clipped controls, no
  sub-44 px primary action, all desktop actions discoverable in ≤2 taps.

## P2 — Contextual suggestions, always on

- **P2-1 Signal expansion:** suggestions read recent plays + top artists/tracks **plus** saved/liked
  tracks, chat threads, active surface context, memory categories and Hindsight insights.
- **P2-2 Always-on rail:** 2–3 contextual chips above the composer after every turn (and on empty
  chat), plus 4–6 starter cards. The rail never disappears for the whole session.
- **P2-3 Refresh:** a persistent Refresh control regenerates only the suggestion rail (no page
  reload, no lost transcript); rotation is server-side and deduplicated.
- **P2-4 Memory/context phrasing:** chips name the evidence (“you saved X”, “your Hindsight says Y”,
  “this Insights chart shows Z”) and deep-link to `/memory` or the relevant chart.
- **P2-5 Performance:** suggestion response < 300 ms p95 with the 300 s cache and no listening-data
  scan on every keystroke; degrade gracefully to generic chips.
- **Acceptance:** suggestions persist after 3+ turns, refresh produces a different valid set,
  memory/Hindsight-derived chip appears when that data exists, tests cover empty/degraded states.

## P3 — Playlist & saved-track studio

- **P3-1 Playlist sources:** build from a period, top artists, top tracks, an Insights chart, a
  Library selection or a chat request. Show the preview (name, count, explicit tracks) before write.
- **P3-2 Several creation ways:** chat intent, `+` menu, card action, Insights “Make playlist”, and
  multi-select in Library/History.
- **P3-3 Save/like tracks:** one-tap save on every track row/card/chat card; batch “Save selected”
  and “Save all shown”; optimistic UI with Undo; sync to Spotify Liked Songs and PostgreSQL.
- **P3-4 Safety:** confirm before creating a playlist or saving >25 tracks; report partial failures
  per track; never claim a Spotify write succeeded without the API response.
- **Acceptance:** all P3 routes work on desktop+mobile; like/save idempotent; tests cover
  success/partial/offline paths.

## P4 — Hindsight visual intelligence

- **P4-1 Graph model:** nodes = memories/insights, edges = `source_memory_ids`, shared sessions,
  categories and time adjacency; expose a compact `/api/memory/graph` payload with counts.
- **P4-2 Graph view:** interactive SVG/canvas in `/memory` (pan/zoom, category colors, pin/retire
  actions, click → memory sheet); mobile uses a full-width canvas with a list fallback.
- **P4-3 Timeline & clusters:** timeline by month, cluster cards for recurring themes, confidence/
  sentiment encodings, provenance links back to source turns.
- **P4-4 Filters:** category, confidence, retired/pinned and date range; graph updates without a
  full reload.
- **Acceptance:** 500+ memories render under 1 s client-side; graph usable at 390×844; keyboard
  toggles exist; empty/degraded states are explicit.

## P5 — LLM latency & reliability

- **P5-1 Budgets:** simple analytics p50 < 8 s / p95 < 20 s; complex multi-tool p95 < 30 s; surface
  the measured value in the turn footer.
- **P5-2 Routing:** OpenCode Go first (session header + validated key), Hermes/AGY local rails when
  reachable, LiteLLM fallback; skip rails whose health probe failed and record why.
- **P5-3 First-token streaming:** stream partial text/tool progress early; never block the transcript
  on memory extraction (already async) or a dead rail.
- **P5-4 Instrumentation:** per-rail p50/p95, fallback frequency and error class in `/system-status`;
  alert when a rail is unreachable for >5 min.
- **Acceptance:** health check covers all 7 rails; failed rail never adds its full timeout to the
  answer; production p50/p95 recorded in the release notes.

## P6 — QA & deploy

- 26 routes × 2 viewports × 2 themes screenshot gate; zero overflow/console errors; mobile parity
  assertions from P1.
- Chat acceptance: model switch, suggestion refresh, memory save/edit/undo, playlist create, save
  several tracks, graph open.
- Deploy both domains; record image tag, observed p50/p95 and any unavailable rail in
  `CHANGELOG.md` / `docs/deployment-status.md`.

## Sequencing & ownership

| Phase | Priority | Depends on | Primary files |
|---|---|---|---|
| P1 | P0 | — | `web/templates/*`, `css/*`, `chat.js`, `player.js` |
| P2 | P1 | P1-3 | `ai/routes.py`, `chat.js`, `chat.html`, suggestion tests |
| P3 | P1 | P1-1/P1-5 | `player_api.py`, `spotify_service.py`, handlers, cards |
| P4 | P2 | — | `memory.html`, `memory.css`, `ui_routes.py`, graph JS |
| P5 | P1 | — | `ai/client.py`, `openai_compat.py`, `llm_routes.py` |
| P6 | all | all | deploy + QA scripts |

**Definition of done:** each item ships with a failing-first test (or an audited screenshot
assertion where the defect is visual), stays green on desktop + mobile, and is exercised on the
deployed URL. Effort vocabulary is unchanged from v3: 1 h / 2 h / 1 session / 1–2 sessions.

## Historical roadmap (v3.1)

The rest of this document is the v3.1 roadmap, preserved for its measured baseline and phase
history. Where it conflicts with v4, v4 wins for UI, chat, mobile and memory visualization.

## 0. What changed from v2, and why

v2 was organised as *"fix the cloud, then add features"*. That ordering was right and is kept. Three
things changed:

1. **The product is a phone app.** The owner's own statement is that the app will be used **mostly
   from a phone**, and the reference screenshots are all portrait phone UIs with a bottom tab bar.
   v2's Phase 4 ("UI/UX") treated mobile as a later polish pass. In v3 the mobile shell is
   **Phase B, immediately after the app is proven to run** — because every phase after it is judged
   on a phone screen, and because a PWA is the cheapest possible client (no store, no native code).
2. **The reference images give a concrete feature target.** v3 replaces v2's loosely-specified
   feature wish-list with a **specified** insight suite (Phase C), playlist studio (Phase D) and
   discovery engine (Phase E), each item traceable to a screenshot in
   `docs/image-inspiration-inventory.md`. Two things the images show are explicitly rejected
   (social presence, AI-generated cover art) — see the anti-scope section.
3. **Cost moved from a ceiling to a ladder.** v2 said "≤ $45/month". The owner's answer is that
   ~$50/month is too much, and specifically that Cloud SQL is the problem. v3 keeps the app on
   Cloud SQL by default but makes **proving a cheaper equivalent a first-class phase (H)** with a
   measured query budget as the acceptance test, so the escape hatch is *known to work* before it
   is needed rather than discovered in a panic.

Everything v2 measured is still true and still the baseline. Nothing in v2's register is dropped:
KI-001…KI-021 each still name a fixing item, and the mapping is re-checked at the bottom.

### The north star (revised)

> The owner taps an icon on their phone, signs in once, and gets a fast, installable personal
> listening companion: their whole 17-year history rendered as readable insight, playlist tools that
> work on playlists they already own, discovery that explains itself, and a chat that lives inside
> every screen and *remembers* — with the whole thing deployed, observable, and cheap enough to
> leave running.

### Principles

1. **Deployed-or-it-didn't-happen.** A feature is done on the deployed URL, on a phone viewport,
   not on localhost. The smoke test from `A-10` is the evidence.
2. **Phone-first, not phone-also.** 380 px is the design width. If a feature is not usable there,
   it is not done.
3. **No silent failure.** Every phase carries at least one criterion that fails loudly.
4. **One store, one truth.** Postgres remains the source of truth. The semantic-memory service
   (Phase F) is an *index over* that truth and must be reconstructible from it (`F-7`).
5. **Small, verifiable increments.** One commit per item, with a test that would have failed before.
   Effort vocabulary: **1 h** / **2 h** is one sitting; **1 session** is 2–3 h including tests;
   **1–2 sessions** marks genuinely uncertain shape.
6. **Cost stays boring.** Target **≤ $20/month** (down from v2's $45), reached through the ladder in
   Phase H rather than through degradation. Any item that adds a paid dependency must name its
   monthly line.

### Baseline, measured 2026-09-26 — data counters re-measured 2026-09-29 (I-4)

| Dimension | Today |
|---|---|
| Data | 271,744 plays, 2009-02-17 → 2026-09-30, 54,122 distinct tracks, 84,968 tracks, 20,223 artists, 79,560 `track_features`, 1,829 playlists / 644,387 `playlist_tracks`, 309 MB |
| Tests | **1246 passed, 13 skipped** (coverage 71 %) + **46 browser e2e** that now run — re-measured 2026-09-26. CI has still never executed: 7/7 runs refused over the account's Actions billing (KI-013) |
| Local dev | Working — `uvicorn` on `:8765`, `/health` → **200**, `cloud-sql-proxy` on `:5432`, 13/13 pages clean in Chromium |
| Deployed | Cloud Run `spotify-ai` (europe-north2) **Ready**, `/health` → **200 with an identity token**. Anonymous → **403** (IAM policy is empty). No human access path (KI-003). Four Cloud Run Jobs + four Cloud Scheduler triggers live, one schedule verified firing (P0-4) |
| Memory | ~106 memory rows; 497/84,968 vibe vectors; 383 cultural references; taste model v21 (confidence 0.9961) |
| Client | Desktop-first, 13 pages, top nav, `style.css` + `chat.js`. **No manifest, no service worker, no offline shell, no install** |
| Cost | ≈ $35–45/month, **dominated by Cloud SQL `db-g1-small` ZONAL 20 GB** (instance ≈ $25–30, storage ≈ $3, backups ≈ $2–4) |

---

## Phase A — It runs, everywhere, and that is proven (do this first)

**Why first:** the owner's first instruction is that the app must run locally *and* remotely. It
already does, in the narrow sense — but a human still cannot open it (403), nothing alerts when it
breaks, and there is no repeatable proof that either environment is healthy. Phase A closes that.
Exit criteria for the phase: **the owner opens a URL on their phone, signs in, sees real numbers,
asks the chat a question and gets a real answer, and a deliberately broken job produces a
notification — with all of it reproduced by one command.**

| # | Item | Why | Acceptance criteria | Effort | Risk |
|---|---|---|---|---|---|
| **A-1** | **Human access path — a long-lived session login. DECIDED 2026-09-26 by the owner: session login, not IAP.** A single-owner login page that sets a signed, `HttpOnly` session cookie with a **long session — 90 days, extended on every visit** — because the owner's requirement is verbatim "a session that's long, without logging out". `SESSION_SECRET` from Secret Manager; rate-limited and logged; `/health` and static assets exempt so `A-9`'s uptime check still works without a login | KI-003: anonymous → 403, identity token → 200, no browser path at all. Blocks every other phase's verification and blocks the phone entirely | From a phone: the URL shows a login form, the right credential lands on a dashboard with real numbers, and **the session survives a browser restart, a phone reboot and a Cloud Run deploy**; a wrong credential is rate-limited and logged; unauthenticated requests to any data page redirect to `/login`; unauthenticated `/api/*` returns 401 and never data | 1 session | Low — entirely in our control; IAP's OAuth-client and `run.services` surface is off the path, and the IAP API is not even enabled in the project |
| **A-2** | **Session durability, and what must not end it.** The cookie's TTL, its rolling extension, and the things that must **not** invalidate it — a deploy, an instance restart, scale-to-zero, a DB failover — are all asserted; "sign out everywhere" is the one explicit way to end a session | "Long without logging out" is a *property*, not a default value. The realistic failure is a session that dies silently on the next deploy, which is precisely the complaint being answered | A test drives: login → simulated deploy (fresh instance) → still authenticated; login → day 89 → still authenticated **and** extended; login → explicit sign-out → redirected to `/login` and the old cookie rejected by a token version; the `SESSION_SECRET` rotation path (the only mass-invalidation lever) is documented with its consequence | 2 h | Low |
| **A-3** | **Local/remote parity check** as one command: `scripts/env_check.py --local` / `--cloud` prints, side by side, **12 named facts**: the four matview refresh times, `LLM_PROVIDER`, `DATA_ANCHOR_DATE`, the taste-profile version, the base-table count, the matview count, the schema hash, and the counts of `listening_history`, `tracks`, `track_features` and `playlist_tracks` | "Runs locally and remotely" is a claim a human currently makes by hand; this turns it into a comparison | Both invocations print the 12 named facts; **schema facts (table count, matview count, schema hash, taste-profile version) must match exactly, while row counters are compared against a declared tolerance** (Δ ≤ one day of plays) printed beside the number; a mismatch outside tolerance exits non-zero and names the fact | 2 h | Low |
| **A-4** | **Local dev that a stranger can start**: `scripts/dev_up.sh` brings up Postgres 17 + pgvector in Docker, applies `migrations/`, and serves the app; documented in the README. **`docker-compose.yml` today holds only `redis` and `app` — this item creates the Postgres service**, plus a small committed fixture so a clean checkout has data | Today "local" means *this* machine, this `.env`, and a `cloud-sql-proxy` process the README does not create. Its fixture is also what `H-3` benchmarks against | From a clean checkout: `scripts/dev_up.sh` → app on `:8765` answering `/health` **200** and a data endpoint serving the fixture; the fixture is small, committed and documented; the script is exercised by `A-3 --local` | 1 session | Medium — schema bootstrap is 25 base tables + 4 matviews and has bitten before |
| **A-5** | **Redeploy from the branch, image tagged by commit SHA, verified after deploy**, with `--vpc-egress=private-ranges-only` | KI-002 and KI-021: the deployed image tag has not been a commit here, and an `all-traffic` egress onto a subnet with no Private Google Access silently killed every Google API call | `gcloud run services describe … image` ends with `HEAD`'s short SHA; `/favicon.ico` → 307; the deployed `chat.js` contains its fix marker; the assertion runs automatically as part of `scripts/deploy.sh` | 1 h | Low |
| **A-6** | **The chat answers, in the cloud**, on the deployed revision, with `show_sql=true` | KI-001 was the single most-visible defect. **Status: verified fixed on the deployed URL 2026-09-26** (`docs/deployment-status.md`) and reproduced by the smoke test on every deploy — so this item owns the *regression*, not the repair | On the deployed URL a question returns an answer containing a real number plus the SQL that produced it; no `boto3`/`NotImplementedError` text appears in any stream; the adapter tests assert role normalisation, system-prompt-as-instruction and distinct tool-call ids; `A-10` fails loudly if it regresses | 1 session | Low — the KI-015 IAM prerequisite is fixed per the register |
| **A-7** | **`DATA_ANCHOR_DATE` set (or derived from `max(ts)`)** on every environment | KI-006: unset in the cloud, so relative windows can return empty — the first thing anyone does on a new app is tap "this month" | A test pins the derivation; the deployed "recent" views are non-empty; `A-3` reports the value for both environments | 1 h | Low |
| **A-8** | **Config validation at startup**: refuse to boot in production with a missing rail, an unreachable endpoint, an unset anchor, or an unsupported storage provider | Would have caught KI-001, KI-005 and KI-021 at deploy time instead of in the UI | A deliberately broken environment fails fast with a readable message naming the variable; production refuses to start; a test drives each broken case | 2 h | Low |
| **A-9** | **Alerting a human will notice**: log-based alerts on `learning_runs.status='error'` and on HTTP 5xx, an uptime check on `/health` that does **not** require a session, and a notification channel the owner reads | KI-014: errored jobs sat in a table nobody read — the measured count is now **5**, not 4. Note the interaction with `H-5`: if the instance is stopped on a schedule, the policy must not fire on the expected failures | Killing a job on purpose produces a notification within minutes; stopping the service flips the uptime check red; both are recorded in `docs/deployment-status.md` as configured-and-observed; the policy's behaviour during a `H-5` stopped window is documented | 2 h | Low |
| **A-10** | **One-command smoke test, extended**: `scripts/deploy.sh` builds, deploys, waits for readiness, then runs `smoke/test_deployed.py` asserting health, a page with real numbers, a chat round-trip **with its number**, the image tag, and — new — a response rendered at 380 px with no horizontal scroll | v2's `P0-10`, plus the mobile criterion Phase B needs an automated gate for | `bash scripts/deploy.sh` on a stale revision fails loudly with the reason (the evidence is the run, pasted into `docs/PROGRESS.md`); it is the promotion evidence for every later item's `done (verified on the deployed URL)` | 1 session | Low |
| **A-11** | **The Spotify account actually works from the cloud, carrying the scopes later phases need.** DECIDED 2026-09-26: the account is Premium, so transport control and write-back are in scope. The broker token is read, refreshed and used for a live `/v1/me` call, and its granted scopes are compared against the required set: `user-read-private` + `user-read-email`, `user-read-playback-state` + `user-read-currently-playing` (**F-3**), **`user-modify-playback-state`** (**F-3** transport), `user-library-modify` + `user-follow-modify` (**D-7**), **`playlist-modify-public` + `playlist-modify-private`** (**D-9**), `playlist-read-private` + `playlist-read-collaborative` (**D-1**) | The "instead of opening Spotify" premise depends on a working token in the *deployed* environment, and the broker's contract has never been verified from Cloud Run. Unknown scopes silently block Phases D and E, and `G-2` | `/api/spotify/me` returns the owner's display name; a test asserts a token-refresh path; **a granted/missing table for all eleven scopes is recorded in `docs/deployment-status.md`, refreshed by a machine check (`/api/spotify/broker-status` plus a scope probe), not by hand**; missing scopes **hide** the affected affordance with a stated reason; **the one re-consent is executed, and if refused or skipped the plan degrades explicitly — `D-9` hides its write affordances and `G-2` is marked blocked** | 2 h | Medium — the broker is a separate Appwrite function; the re-consent is a manual owner action |
| **A-12** | **The full journey, recorded**: a Playwright run on a **390×844 device profile** against the deployed URL that signs in, visits all pages, asks the chat a question, and fails on any console error, failed subresource or horizontal overflow | The phase's exit criterion, automated. It is also the harness every later phase reuses | The run passes against the deployed service; the artifact names each page it visited; a deliberately broken page makes it fail | 1 session | Medium — depends on `A-1` choosing a path a headless browser can complete |
| **A-13** | **Cold start measured, and a decision recorded** (KI-020). Time a real cold start from a scale-to-zero state, then decide min-instances vs. cost, and set a now-playing poll interval that does not wake an instance on every phone unlock | The owner's primary device is a phone and the PWA will be opened dozens of times a day; with `minScale=0` each open can be a cold start — the difference between "an app" and "a website that thinks". Nothing in v3 named it | A real cold-start number is recorded in `docs/deployment-status.md` with the method used; the min-instances decision and its monthly cost line go into `docs/cost-ladder.md`; the now-playing surface has a stated poll interval that does not trigger a cold start per unlock | 2 h | Medium — the honest answer may be "pay for one warm instance", which changes `H-6`'s numbers |

**Phase A definition of done:** items `A-1`…`A-13` verified on the deployed URL, with `A-10`'s smoke
run and `A-12`'s device-profile journey as the evidence. **Estimated 24–29 h — about 11 focused sessions at 2.5 h median** (13 item rows; computed from the Effort column, not typed; unpriced rows: none).

---

## Phase B — The phone shell (PWA), because that is where this will be used

**Why here:** every screenshot in `IMG-1`…`IMG-18` is a portrait phone UI with a bottom tab bar;
the current app is a desktop-first site with a top nav. Phase B is the client the owner will
actually hold. Nothing after this phase can be judged honestly until it exists.

**Exit criteria:** the app installs to a phone home screen, launches without browser chrome,
survives a dropped connection with a readable state, and every screen is reachable from a five-tab
bottom bar at 380 px with no horizontal scroll.

| # | Item | Why | Acceptance criteria | Effort | Risk |
|---|---|---|---|---|---|
| **B-1** | **Design tokens + one component set.** A single CSS custom-property file (colour, type scale, spacing, radius, elevation, motion) and a components layer; per-page ad-hoc CSS is deleted as pages migrate | v2's `U-1`. Without it, "make it mobile" means restyling 13 pages twice. It is also what makes the app *look* like one product instead of thirteen | A check fails when a page template or stylesheet declares a colour or spacing literal outside the token file; a component gallery page renders each component in both themes; all pages consume the same tokens | 1 session | Low |
| **B-2** | **Bottom tab navigation with five destinations**, replacing the top nav: **Home · Library · Discover · Chat · You** — with the current location marked, and a URL for each so deep links and back both work | `IMG-1`/`IMG-3`/`IMG-8` all use a five-tab bar. v2's `U-8` said "group 13 pages into 4–5 destinations"; the images settle the names and count | Every one of the existing 13 pages is reachable in ≤ 2 taps from its tab; the tab bar is thumb-reachable at 380 px and does not obscure content; a browser test walks all 13 | 1 session | Medium — information architecture touches every template |
| **B-3** | **Installable PWA**: `manifest.webmanifest` (name, icons, `display: standalone`, theme colours, `start_url`), a service worker with an explicit cache policy for the app shell and static assets, and an install prompt | An installable app is the difference between "a website I forget" and "an app I tap". It is also the cheapest possible client — no store review, no native build | Chrome on Android offers *Install*; the installed app opens standalone at the dashboard; Lighthouse's installability audit passes; the service worker's cache list is asserted by a test | 2 h | Low — but the cache policy must be conservative or stale HTML causes phantom bugs Landed 2026-09-27; it also owns **KI-025** — the worker is served from `/static/`, so its navigation and offline paths stay dormant until a route owner serves it from the root. |
| **B-4** | **Offline and degraded states** as first-class UI: cache-first app shell, a visible connection state, and per-surface empty/error/loading states so no page can render an unexplained blank | v2's `U-4`. A phone app loses connectivity constantly; the current app shows either nothing or a raw error | With the network disabled the shell still renders and names what is unavailable; every data surface has all four states; a test asserts each partial renders its empty state | 1 session | Low |
| **B-5** | **Mobile layout pass per page**: single column, sticky headers, ≥ 44 px tap targets, no horizontal scroll, charts that reflow rather than clip, and a safe-area inset for the home indicator | v2's `U-2`, now a hard criterion because the whole app is judged on a phone | `A-12`'s device-profile journey passes on all 13 pages; a test asserts `scrollWidth <= clientWidth` at 380 px on each; tap targets are asserted ≥ 44 px | 1 session | Medium Landed 2026-09-27 (all 12 pages 0 px overflow at 390 and 380, KNOWN_MOBILE_DEFECTS now empty); it also owns **KI-028** — its browser test file sat in the plain suite and poisoned every test after it. |
| **B-6** | **The dual-action row**, used everywhere a track appears: *primary* = add to queue / play, *secondary* = open in Spotify, third = *open context* (our own history/feature view) | `IMG-11` (`ADD TO QUEUE` + `OPEN ON SPOTIFY`) and `IMG-13` (`OPEN CONTEXT`). This one pattern is what makes the app feel native rather than adjacent to Spotify | One shared macro renders the row; it appears on every list surface; each action is keyboard-reachable and has a test; **the primary action is scope-gated on `A-11` — until the `user-modify-playback-state` re-consent lands it renders as `OPEN ON SPOTIFY`, and the gating is asserted by a test** | 2 h | Low Landed 2026-09-27 (row on /insights, /explore and the top-tracks partial; the queue action is flag-gated until A-11); it also owns **KI-027** — with no track id in the response the Spotify link is a search URL, not the track. |
| **B-7** | **Dark-first theme made intentional**, with a light option, persisted server-side on the owner's profile | v2's `U-9`. The app is already dark by accident; the images are uniformly dark by design | A toggle persists across devices (stored on the profile, not only in `localStorage`); both themes pass contrast checks; `prefers-color-scheme` is honoured on first run | 2 h | Low |
| **B-8** | **Accessibility pass**: focus states, landmarks, keyboard-only flows, `prefers-reduced-motion` honoured, axe-core clean | v2's `U-3`, kept verbatim because the bar is right | axe-core reports zero critical/serious violations on all pages, run in CI-harness form; chat and library are operable keyboard-only, demonstrated by a recorded walkthrough | 1 session | Low |
| **B-9** | **Onboarding / first-run**: a single dismissible screen saying what the app knows about the owner (history span, play count, top genres, memory size) and linking to the memory browser | v2's `U-10`. Also the natural place to *show* the number that makes the app interesting: 271,744 plays since 2009 | First run shows real counts; it is dismissible and never returns; the counts come from live queries, not constants | 2 h | Low Landed 2026-09-27; it also owns **KI-026** — when its flag read fails on a poisoned session it answers "first run", which shows a dismissed screen again and reddens 8 dashboard e2e tests. |
| **B-10** | **Vibe-vector backfill as a scheduled job** — moved here from Phase F, because `D-3` and `E-2` are *blocked* by it while they are scheduled **earlier** than Phase F. Batch-embed the played catalogue (54,122 distinct played tracks) as a Cloud Run Job on a schedule, with cost logged | KI-009: coverage is **497 of 84,968 (0.58 %)** — measured 2026-09-29. Two later phases depend on this number, so it must be running before they start rather than repaired after they fail | `semantic_vibe_vectors` covers **≥ 95 % of played tracks**; the five fixture vibe queries return only tracks that have vectors; the job's token count and cost are logged in `learning_runs` and shown on `G-6`'s page; a re-run adds nothing for already-embedded tracks (idempotent, asserted) | 1 session | Medium — embedding cost at ~54 k tracks is estimated at **≈ $1–3 once** (~1.5 M tokens) and must be confirmed by the job's own log, not by this sentence Landed 2026-09-27; it also owns **KI-024** — a test in this area reaches a real LLM producer and can hang the whole suite. |

**Phase B definition of done:** an installed PWA on a real phone, five tabs, all pages clean at
380 px, `B-10` measured above 95 %, `A-12` green. **Estimated 20–26 h — about 9 focused sessions at 2.5 h median** (10 item rows; computed from the Effort column, not typed; unpriced rows: none).

---

## Phase C — Insight suite: make 17 years of history readable

Every chart below is a **presentation** job over data this repository already holds — the mapping
from each image to its columns is argued in `docs/image-inspiration-inventory.md` §1. The repo
already computes most of these numbers; what is missing is a period selector, a mobile presentation
and chart honesty.

**Exit criteria:** for every period in {last hours, 4 weeks, 6 months, 12 months, all time}, each
chart below renders from a live query, its series is asserted equal to that query in a test, and an
empty period explains itself instead of drawing an empty axis.

| # | Item | Why | Acceptance criteria | Effort | Risk |
|---|---|---|---|---|---|
| **C-1** | **One period selector, five values**, that every insight surface honours, with the choice reflected in the URL | `IMG-1` leads with exactly this control and it is the interaction that makes stats feel alive. Today periods are per-endpoint defaults | Changing the period changes every chart on the screen and survives a reload and a back-navigation; a test asserts each surface reads the period from one place | 2 h | Medium — the trailing-window queries and their fallback (v2's `P0-6`) must agree |
| **C-2** | **Stats home**: collapsible *Top artists · Top songs · Top genres* with proportional bars and play counts (`IMG-1`, `IMG-15`) | The single most-used screen in the reference app, and the cheapest to build. **Caveat, verified:** `artist_affinity` is a *global rolling* matview with no period dimension, so "cheapest to build" holds for the default period only — other periods need new SQL, which `C-1` must supply | Real numbers with a bar whose width is `plays / max(plays)`; collapsed state persists; a test asserts the rendered bar count equals the query row count; each period's numbers come from a query that names its window | 1 session | Medium — the matview's missing period dimension is the real work |
| **C-3** | **Mood map**: every track in the period plotted `energy` × `valence`, with quadrant counts named *Angry / Happy / Sad / Chill* (`IMG-14`, `IMG-17`) | Turns 79,560 feature rows into one glance. The quadrant labels are what make it legible | Quadrant counts are computed in SQL, not JS; **the denominator is explicit — quadrants sum to the count of *feature-bearing* tracks in the period, and the feature-less count (currently 414, owned by `C-15`) is displayed as an excluded figure rather than silently dropped**; tapping a quadrant filters the list below it | 1 session | Low |
| **C-4** | **Genre bars** with the period applied | v2 noted genre views *ignored* the requested period (fixed for one page only); `IMG-14`'s *Top genres* is the target | On the deployed app, changing the period changes the genre ranking; a test asserts two periods return different orders when the data says they should | 2 h | Low |
| **C-5** | **Playback history**: newest-first, relative times (*"a day ago"*), genre tag per row, the dual-action row from `B-6`, and **Open context** (`IMG-13`) | `IMG-13` is the closest thing in the set to a *browsable* history, and *Open context* is where our app beats theirs: it opens our own features/history view for that track | Paging is stable under new plays (cursor, not offset); relative times are rendered server-side from `observed_at`; *Open context* opens a track page showing features, play history and related memories | 1 session | Low |
| **C-6** | **Top artists with play counts and bars**, honouring the period (`IMG-15`) | Already computed (`top_artists(30d)` returns rows); this is the surfacing | Rendered from the live query; the count on the bar equals the count in the label (asserted); an artist row links to its own page | 2 h | Low |
| **C-7** | **Listening clock**: hour-of-day histogram with the peak bar highlighted, plus the *"you press play most at HH:00"* sentence (`IMG-15`, `IMG-16`) | `hourly_patterns` matview exists and is populated; nothing renders it | The peak is computed, not hardcoded; the sentence's hour equals the tallest bar (asserted); timezone is explicit and configurable | 2 h | Low |
| **C-8** | **Tempo breakdown**: BPM buckets (*Slow < 90*, 90–120, 120–150, Fast > 150) with counts (`IMG-16`) | `tempo` is a column; the bucketing is one query | Bucket edges are constants in one place; bucket counts sum to the period's **feature-bearing** tracks, using the same explicit denominator rule as `C-3` | 1 h | Low |
| **C-9** | **Recent-sound radar**: mean `danceability, energy, speechiness, instrumentalness, valence, acousticness` over the period, with the previous period ghosted behind it (`IMG-17`) | The radar alone is a snapshot; the *ghost* of the previous period is the improvement that makes it say something | Both series come from one query; the previous-period series is absent (not zeroed) when there is no prior data, and the chart says so | 2 h | Low |
| **C-10** | **Session analytics, surfaced**: what a listening session is (gap-based), longest sessions, what gets repeated inside one | v2 shipped session analytics but left it unexposed; it is the "how I listen" half of the story the images tell about "what I listen to" | Sessions are defined by a documented gap threshold; the threshold is configurable and tested at its boundary; a session detail page lists its tracks in order | 1 session | Medium — the definition is a judgement call; pin it with a test |
| **C-11** | **Time machine / anniversary surfaces**: *"this week in 2013"*, play anniversaries, a rediscovery queue of tracks not played in ≥ N years | The reason this dataset is unusual; cheap to build because the data is already there | A dated view shows what was played on/around that date with a rediscovery list; a test drives a fixture date and asserts the window | 1 session | Low |
| **C-12** | **Year in review for any year 2009–2026**, on demand, exportable as an image or PDF | Highest delight per hour in the whole roadmap; reuses `C-2`…`C-9` | Any year renders with real top items and no placeholder; the export is a real file whose bytes are asserted non-empty; years with no data show an honest empty state | 1 session | Low |
| **C-13** | **Chart honesty pass**: every chart states its source query, its period, its row count and its coverage (e.g. *"99.69 % of plays have features"*), and no chart ever interpolates or fabricates a series | The register's worst class of bug is a confident wrong number; `IMG-15`'s bars are proportional to a number that must be the real one | Each chart exposes its query and coverage; a test asserts the series equals the query for a fixture period; charts with partial coverage render the gap rather than smoothing it | 1 session | Low |
| **C-14** | **Streak calendar**: current and longest daily-listening streaks as a year heatmap | v2's F-2 was the one Phase 3 feature v2 never shipped and v3 initially dropped silently. It is ~2 queries over `daily_listening`, a matview already verified populated and refreshed — the cheapest delight in this document | A year heatmap renders from `daily_listening`; streak maths has unit tests including the year boundary and a local-timezone day edge; the current streak is stated in words on the stats home | 1 session | Low |
| **C-15** | **Close the audio-feature gap** (KI-018): **362** played tracks have no features — measured today, up from the register's 358 | It is the denominator behind `C-3`, `C-8`, `C-9` and `C-13`: every coverage claim depends on this number being small and known. v2's P2-1 owned it and v3 initially dropped it | The count is driven to zero for played tracks, or each remainder is explained (delisted, unavailable, refused); the filler reports how many it fixed; `C-13`'s displayed coverage matches the measured count; the register's figure is corrected with an as-of stamp | 2 h | Low — the register's own count had drifted, which is exactly why the item must exist |

**Phase C definition of done:** every item renders on the deployed app, on a 380 px viewport, from
live queries with tests. **Estimated 29–37 h — about 13 focused sessions at 2.5 h median** (15 item rows; computed from the Effort column, not typed; unpriced rows: none).

---

## Phase D — Playlist Studio: make the app *do* things to real playlists

1,829 playlists and 644,387 `playlist_tracks` rows are already imported and barely used (v2's `P2-4`).
Images 7, 9 and 10 are a specification of what a user expects to be able to do with them.

**Safety rule for the whole phase:** every mutation is **preview-first** — the app computes the new
track list, shows the diff (*added / removed / reordered* counts plus a sample), and writes only
after an explicit confirm. Nothing in Phase D may mutate a Spotify playlist without a preview
screen having been rendered for that exact operation.

**Exit criteria:** a playlist can be created, filtered, merged, split, ordered, deduplicated,
copied, exported and liked/unliked in bulk — each with a preview, an audit row, and an undo path
where Spotify's API allows one.

| # | Item | Why | Acceptance criteria | Effort | Risk |
|---|---|---|---|---|---|
| **D-1** | **Library**: 3-column cover grid with search and the sort/filter sheet from `IMG-2`/`IMG-8` (sort by custom order / name / recency; filter by owned vs followed) | The images' front door to playlists; `IMG-8`'s grid is also the most phone-appropriate layout in the set | Grid renders all 796 with images; sort and filter are server-side and URL-encoded so state is shareable and back-navigable; a test asserts each filter's count | 1 session | Low |
| **D-2** | **Playlist detail** with an ordered track list, the dual-action row, and playlist metadata (owner, track count, total duration, first/last added) | The base surface every other item in the phase operates on | Renders from `playlist_tracks` with real durations; paging is stable; the header states whether the playlist is owned (writable) or followed | 2 h | Low |
| **D-3** | **Create similar**: from a playlist (or one track), generate a new playlist from the taste model + vibe vectors, with an explanation per track | `IMG-9`'s first creation tool. **Blocked by `B-10`** — which is why `B-10` was moved into Phase B | The generated list is reproducible from its inputs (same inputs → same list, asserted); each track carries a one-line reason naming the evidence; a preview precedes creation | 1–2 sessions | Medium — depends on vibe coverage (`F-8`) for quality |
| **D-4** | **Filters**: by BPM range, genre, mood, popularity, release decade, release year — composable, applied to a playlist or to the library | `IMG-9`. Every one of these is a column we already hold (`tempo`, genre rows, energy/valence for mood, popularity, `release_date`) | Each filter is a URL parameter and composable with the others; the result count updates as filters change; a test asserts two filters intersect rather than union | 1 session | Low |
| **D-5** | **Merge / split / order / shuffle / deduplicate** | `IMG-9` and `IMG-10`'s editing block. Dedupe matters here specifically because the import reconciled 88,383 near-duplicate rows (`docs/data-import-status.md`) | Merge concatenates with a preview of removed duplicates; split by N, by mood, or by decade; order by a stated rule; shuffle is seeded and reproducible; dedupe reports exactly what it removed and on what key | 1 session | Medium |
| **D-6** | **Playlist insights** (`IMG-7`'s *View insights*, BETA there, real here): average features, tempo/mood distribution, artist concentration, first/last play per track, neglected items | This is where our version beats theirs: they show playlist-internal stats, we can cross them with 17 years of play history and say *which tracks you never actually played* | **Computed from `playlist_tracks` ⋈ `listening_history` on `track_id`** (verified: `listening_history` carries no playlist column, so the join is by track); every number traceable to a query; a test asserts the "never played" list excludes played tracks | 1 session | Low |
| **D-7** | **Bulk like / follow sync** (`IMG-7`): like or unlike all songs in a playlist, remove liked-but-unliked, follow or unfollow all artists — each with a preview and an explicit count | A real power-user feature, and the one with the highest blast radius, which is exactly why it gets the preview rule | The preview states the exact number of items affected before anything happens; the operation is chunked to Spotify's rate limits with backoff; every batch writes an audit row; a dry-run mode performs no writes and is what tests use | 1 session | **High** — destructive at scale; the preview + dry-run + audit triad is mandatory |
| **D-8** | **Duplicate / transfer / export**: make a copy (in-app or to Spotify), export to CSV/M3U/JSON | `IMG-7`'s *Make a copy* and *Export to file*; complements the durable exports already built | A copy in-app is a new row set with a provenance link to its source; export produces a real file validated by parsing it back; exports land in the bucket from v2's `P0-5`, not `/tmp` | 1 session | Low |
| **D-9** | **Write-back to Spotify** behind the scope check from `A-11`: create/rename/reorder/delete a playlist and add/remove tracks, all preview-first | The whole phase is hollow if the studio cannot change the real thing | With the scope present, a created playlist is visible in the owner's Spotify account (verified by re-reading it through the API); with it absent, every write affordance is hidden with a stated reason and the export path is offered instead; nothing claims success without a read-back | 1–2 sessions | **High** — external mutation; read-back verification is mandatory, and only ever against a dedicated scratch playlist first |
| **D-10** | **Playlist cover handling**: pick from existing album art, or upload; *AI-generated covers (`IMG-9`) are explicitly deferred* | Cosmetics last, and the AI variant adds a paid image model for the least functional gain — see anti-scope | A cover can be chosen from candidate artwork already in the DB; the deferral is recorded in the anti-scope section with its reason | 2 h | Low Landed 2026-09-28 (the picker route and template, the covers store, migration 015, 1254 lines of tests — 342 passed, 0 failed on integration); it also owns **KI-030** — its cover routes answer wrongly for a playlist that does not exist, and one check constraint is looser than its comment. |

| **D-11** | **Normalize tracks** (`IMG-10`'s *NORMALIZE TRACKS*, the one image feature the inventory names and the roadmap never carried): level a playlist's sequence by measured loudness — step through the values from the playlist's own median outwards so consecutive tracks differ as little as the data allows, preview-first, with the largest jump before and after stated rather than claimed | The reference set's editing block lists it beside order/shuffle/dedupe, and a playlist whose tracks jump 20 dB between neighbours is the audible version of the same complaint. `track_features.loudness` already holds 79,560 measurements, so no new data is needed | A `normalize` operation in the studio reachable by a plain `<a href>`; a preview that states the target, the measured/unmeasured counts, the largest jump before and after, and a per-row level + gain sample; rows without a usable measurement are kept, not dropped; a playlist that measures nothing says so instead of returning itself; tests that fail before the change | 3 h | Low Landed 2026-09-30 (planner + view + studio link + template block; `docs/roadmap-v4-image-parity.md` J-3). The inventory's dangling `D-11` reference now resolves to this row. |

**Phase D definition of done:** all of the above verified on the deployed app, with `D-9`'s read-back
proof recorded. **Estimated 20–34 h — about 11 focused sessions at 2.5 h median** (10 item rows; computed from the Effort column, not typed; unpriced rows: none).

---

## Phase E — Discovery: finding what to play next

Images 3, 4, 11 and 12. The mood pre-filter in `IMG-12` (`ANY`, `INSTRUMENTALITY`, `ENERGETIC`,
`POSITIVENESS`, `DANCEABLE`) maps **onto columns this database already has**, which is what makes
this phase cheap here and expensive elsewhere.

**Exit criteria:** from a seed (a track, an artist, a mood, or nothing at all), the owner gets an
explainable, non-repeating set of suggestions they can queue, open in Spotify, or turn into a
playlist — and every suggestion states why it is there.

| # | Item | Why | Acceptance criteria | Effort | Risk |
|---|---|---|---|---|---|
| **E-1** | **Discovery hub** (`IMG-3`/`IMG-4`): one screen with *Similar songs · Artist discography · Explore genres · Discover unknown · Releases*, each a card with a one-line explanation of what it does | The images' IA, and it settles v2's vague "features worth using" into named surfaces | All five entry points are reachable in one tap; each states what it does in one sentence; the hub renders without any prior selection | 2 h | Low |
| **E-2** | **Similar songs** (`IMG-11`, `IMG-12`): seeded by a track, with the mood pre-filter, per-row dual actions and *Create playlist* | The reference app's flagship; here it is a pgvector query over `semantic_vibe_vectors` **plus** a feature-distance term, which is strictly more informative than their audio-property-only version. **Blocked by `B-10`** | Results are ranked and stable for a fixed seed; changing the mood changes the set (asserted); each row says *why*; the *Create playlist* button hands off to `D-3`'s preview | 1 session | Medium — quality depends on `F-8`'s vector coverage |
| **E-3** | **Artist discography**: build a playlist of an artist's full discography, ordered by release date, with already-owned tracks marked | `IMG-3`/`IMG-4`; and the "already in your library" marking is our improvement — Spotify's own API does not tell you that cheaply | The list comes from our own `tracks`/`albums` tables, not from N API calls; owned/played/liked state is marked per row; ordering is by `release_date` with a documented tie-break; coverage gaps (missing catalog) are stated, not hidden | 1 session | Medium — catalogue completeness (84,968 tracks) must be stated honestly |
| **E-4** | **Explore genres**: pick a genre, get a playlist, seeded by the owner's own affinity (`IMG-3`) | Reuses `artist_affinity` + genres, and is the surface that makes v2's genre work (`P1-8`, 1,620 genreless played artists) visible value | Each genre shows the owner's play count in it; a generated playlist weights toward the owner's top artists in that genre; artists with no genre are excluded *and the exclusion count is shown* | 1 session | Medium — depends on the second genre source |
| **E-5** | **Discover unknown**: for a given artist, surface tracks that are *in their catalogue but never played here*, ranked by feature similarity to what the owner already likes | `IMG-3`/`IMG-4`; our version is better because we can rank "unknown" by *your* taste rather than by popularity | For a fixture artist, the list contains no already-played track (asserted) and is non-empty when the catalogue has unplayed material; the empty case names why | 1 session | Low |
| **E-6** | **Releases**: new albums and singles from followed artists, matched against the taste profile (`IMG-4`) | The only discovery surface that requires *fresh* data, so it exercises the ingest rail; also the natural source for a weekly digest item | New releases for followed artists appear with a match score against the taste profile; the list is deduplicated against `tracks`; a stale-ingest banner shows when the last successful ingest is older than its interval | 1 session | Medium — Spotify's new-releases/artist-albums endpoints and rate limits |
| **E-7** | **Mood DJ / vibe radio**: pick a mood, get a seeded, explainable stream with skip feedback | v2's `F-9`, kept because it is where recommendations, vectors and taste meet; `IMG-12`'s mood vocabulary is the picker | Each pick shows why; a skip feeds back into the loop and a later pick in the same session reflects it (asserted with a fixture); the session length is configurable | 1 session | Medium |
| **E-8** | **Recommendations v2**: diversity and novelty controls, "don't show me again", explanation quality | v2's `F-10`; novelty preference already exists in the profile and is unused | A test asserts the set changes when the novelty/diversity control moves; "don't show me again" removes the track from that session **and** later ones; explanations name the evidence, not a vibe | 1 session | Low |
| **E-9** | **Search**: one field across tracks, artists, albums and playlists, ranked, keyboard-navigable, with the dead `/api/search` either wired or deleted | v2's `F-4` — "a music app without search feels broken", and `IMG-8` puts search in the library header | Results in < 200 ms on the deployed app for a common artist name; a test asserts ranking puts exact title matches above partials; the endpoint stops being dead code | 1 session | Low |
| **E-10** | **Deep-link round trip**: every external action uses Spotify's URI scheme with a documented fallback to the web URL | `IMG-11`'s `OPEN ON SPOTIFY` and `IMG-13`'s pair; on a phone the URI scheme opens the app, which is the entire point of a companion | The track page offers both the URI and the web link; a test asserts both are well-formed and that the fallback is used when the URI handler is absent | 2 h | Low |
| **E-11** | **Endpoint disposition sweep** (KI-017): **15 API paths are reachable only with the API key and used by no page.** Each gets a written verdict — *documented admin API*, *wired into the UI*, or *deleted* | v2's P2-8 owned this and v3 initially dropped it. A dead `/api/search` is already cited by `E-9`, so the sweep is what stops the next dead endpoint appearing | No endpoint is left undecided: all 15 paths (17 method-paths — 15 GET, one POST, one DELETE) carry a verdict recorded next to KI-017; the page-call guard test still passes after any deletions; the verdicts are asserted by `scripts/check_doc_refs.py` | 2 h | Low |

**Phase E definition of done:** the hub and all five entry points on the deployed app, with `E-2`'s
explanation for every row, `E-6`'s freshness banner and `E-11`'s verdicts. **Estimated 22–30 h — about 10 focused sessions at 2.5 h median** (11 item rows; computed from the Effort column, not typed; unpriced rows: none).

---

## Phase F — Chat everywhere, and a memory that actually learns

v2's Phase 1 covered memory *storage*. This phase covers memory *in use*: the chat is not a page, it
is a layer available on every screen and aware of what is on that screen; and the memory is a
service the app both writes to and reads from, over the app's own data.

The owner's ask is explicit: *semantic memory (Hindsight-like) on a small server*, and *chat
integrated fluidly into the other elements*.

**Exit criteria:** from any screen, one tap opens a chat that already knows what the owner is
looking at; a question about yesterday's listening is answered from the database; a fact stated in
conversation is recalled a week later; and the memory store is rebuildable from the database alone.

| # | Item | Why | Acceptance criteria | Effort | Risk |
|---|---|---|---|---|---|
| **F-1** | **Chat as a layer, not a page**: a persistent bottom sheet / command palette reachable from every screen, streamed, plus v2's U-6 polish (streaming cursor, retry, stop, copy, per-message SQL toggle, session list). **Two additions from the review:** (a) a **"notes in the margins" swipe affordance** on any track row that opens the chat pre-seeded with *"tell me about this track"* — the cheapest realisation of "chat integrated into other elements", needing no new backend intent; (b) **a thread survives a deploy and a re-login**, keyed to the owner rather than to the process | Today the chat is one tab of thirteen; the ask is "more fluid into other elements". `chat_sessions`/`chat_messages` exist but nothing guarantees a thread outlives a revision change | From every page one gesture opens it; it streams; closing it restores the previous scroll position; a browser test opens it from three different pages; swiping a track row opens it pre-seeded with that track's context; **a thread started before a deploy is still present, with its messages, after the deploy** (asserted) | 1 session | Medium |
| **F-2** | **Context awareness**: the sheet knows the current surface (this playlist / this artist / this track / this period) and says so, with a visible chip the owner can clear | The difference between a chatbot and a companion. Also what makes *"make this playlist tighter"* work at all | The context chip names the entity; clearing it changes the answer for a fixture question (asserted); context is never inferred from a page the owner has left | 1 session | Medium |
| **F-3** | **Now-playing panel with real playback control.** DECIDED 2026-09-26: the account is Premium and playback control is in scope. A mini-player strip showing what is playing plus *Similar songs* and *My playback history* cards, and transport controls — play/pause, next/previous, seek, volume, transfer-to-device — over the **Connect API** | `IMG-18`: the screen that makes a companion app worth having while music plays — the owner's stated use case. Premium is confirmed, so the control row is no longer conditional | The strip reflects the current track (polled on `A-13`'s stated interval); every transport control issues a real `user-modify-playback-state` call **and then reads the device state back**, so the UI reconciles with reality instead of trusting an optimistic update; **`user-modify-playback-state` targets a *Connect device*, which a browser tab cannot itself become — so when no device is active, *transfer playback* is the only control offered, and that path is exercised in the test**; the two cards deep-link into `E-2` and `C-5`. **Web Playback SDK is explicitly out of scope** — it plays only inside an open page and dies when a phone backgrounds the app | 1 session | Medium — device state is eventually consistent and Connect targeting is not guaranteed; the read-back rule and the transfer-only fallback keep the UI honest |
 plus *Similar songs* and *My playback history* cards, and instant playback control if the account allows | `IMG-18`: the screen that makes a companion app worth having while music plays — the owner's stated use case ("seamless experience while listening to music") | The strip reflects the current track (polled through the ingest rail, not a new API surface); its two cards deep-link into `E-2` and `C-5`; playback control is present only when the token carries the scope, otherwise the row is absent with a stated reason | 1 session | Medium — depends on `A-11`'s scope report and on Premium for control |
| **F-4** | **Lyrics pane** with synced/plain modes and translate, sourced from a free, key-less provider (**LRCLIB**), cached in our own table. **This replaces the existing Genius-based scraper** (`src/spotify_ai/enrichment/lyrics_service.py` + `enrichment/scrapers/`) rather than adding beside it — a code-level fact, not a register entry | `IMG-18`'s most-used feature. LRCLIB was checked: it genuinely needs **no API key**, but its terms require a **`User-Agent` header identifying the client** and honouring **`Retry-After` on 429** — without the header a single-owner app can be throttled into uselessness | Lyrics render for a fixture track in the cache; a missing lyric shows a stated empty state, not an error; sync mode degrades to plain when no timed lyrics exist; the cache records `provider` and `fetched_at`; **requests carry the required `User-Agent`, and a 429 with `Retry-After` is honoured — both asserted by a test**; the Genius path is removed or explicitly retired in the same commit | 1 session | Medium — provider availability is external; the cache and the UA header make it a non-blocker |
| **F-5** | **Hybrid retrieval**: Postgres `tsvector` + pgvector with reciprocal-rank fusion, then rerank | v2's `P1-1`, unchanged and still the right design | A fixture set of (question → memory that must be recalled) scores ≥ 90 % hit@3, and the test prints the score; a regression below the bar fails the suite | 1 session | Medium |
| **F-6** | **Semantic-memory service** — the owner's "small server" — run as **a Cloud Run service sharing the existing Cloud SQL instance** (its own database), calling Vertex for extraction, with `F-5`'s Postgres-native path as the always-available fallback. **Decision rule:** start on Cloud Run (scale-to-zero, ≈ $0–3/month at single-user volume); move to a small VM (≈ $13–16/month, `e2-small`) **only** if a measured cold-start or extraction-throughput failure says so | The owner asked for Hindsight-like semantic memory on a small server. Cloud Run gives the same service without a VM bill and keeps one bill and one network path. **It also interacts with `A-13`:** a scale-to-zero memory service adds its own cold start to every recall, so its latency budget is set by the same measurement | The service answers a memory read and a memory write from the deployed app; its database is created by a migration; app→service failure degrades to `F-5` (asserted by killing it); cold-start and per-call latency are measured and recorded; the monthly line is written down | 1–2 sessions | **High** — a new deployable and a new failure mode; the fallback path is what makes it safe |
| **F-7** | **Memory is reconstructible**: a job that rebuilds the semantic index from `listening_history` + `chat_messages` + `feedback` alone | Principle 4. A memory store you cannot rebuild is a memory store you cannot trust or migrate — and it is also what makes the Phase H move survivable | Deleting the index database and re-running the job restores ≥ 95 % of a recorded retrieval fixture's hits; the job is idempotent; it reports rows in/out | 1 session | Medium |
| **F-9** | **Write-back from real activity**: chat turns, ingest results, enrichment outcomes, feedback — each with an explicit "worth remembering" rule and provenance (`source`, `observed_at`, `confidence`) | v2's `P1-2`; KI-016 (18 rows, 12 of one kind) is the current state | After a week of daily use a query shows ≥ 100 rows, every one carrying provenance; a row without provenance fails the test; extraction failures never break a chat turn (asserted) | 1 session | Low |
| **F-10** | **Lifecycle**: importance, decay, consolidation of near-duplicates, supersede rules | v2's `P1-3`; v2's `P1-6` browser work is folded in here rather than duplicated | A duplicate-injection test merges instead of duplicating; a decay test retires stale low-value rows; the browser lets the owner filter by type/date/confidence, edit and retire, and a retired memory stops being recalled (asserted via the `F-5` fixture) | 1 session | Low |
| **F-11** | **Memory browser *and* learning journal — one page, two filters.** v2's P1-6 browser *merged with* the separately-planned learning journal: a per-day filter narrates what changed (plays, new artists, taste-profile version, memories added, one narrated paragraph), a per-type filter browses memories with their provenance, and both are editable and retirable on a phone | Two surfaces narrating the same memories would have been one nav destination too many; merging them is the review's suggestion and it serves the owner's "learning + knowledge while using the app" ask in one place | Every memory field is editable on a phone; a retired memory stops being recalled; the journal shows a dated entry per night with real numbers whose paragraph cites its evidence; the page states the total and the last write time; `G-6`'s job history is linked, not duplicated | 1 session | Low |
| **F-12** | **Cultural memory that fills or goes**: fix or retire the scraper, and record passes in a real table | v2's `P1-7`; KI-010 recorded a single row — re-measured 2026-09-29 the table holds 383 with per-row provenance, so the *fill* half of this item is the one that landed | Either `cultural_references` > 100 rows with provenance, **or** the page and table are removed in a migration — the item is closed either way, and the choice is written down | 1 session | Low |
| **F-13** | **Second genre source** (MusicBrainz/Last.fm/Discogs) behind a cache, with a provenance column | v2's `P1-8`; KI-011: 1,620 played artists with no genres. Blocks `E-4` quality and `C-4`'s usefulness | Played-but-genreless artists drop below 300; every genre row says where it came from; the cache is rate-limit aware and resumable | 1 session | Medium — external API terms and rate limits |

**Phase F definition of done:** chat openable from every screen with visible context and surviving a
deploy; a memory written in one session recalled in the next; the semantic service answering on the
deployed app with its fallback proven. **Estimated 24–39 h — about 13 focused sessions at 2.5 h median** (12 item rows; computed from the Effort column, not typed; unpriced rows: none).

---

## Phase G — Automation: the parts that work while the phone is in a pocket

Images 5 and 6 are entirely automation, and this repository already runs four Cloud Run Jobs on
four Cloud Scheduler triggers — verified firing in `P0-4`. This phase reuses that machinery instead
of inventing a second scheduler. *(The separately-planned "learning journal" is folded into
`F-11`, so the app does not ship two surfaces narrating the same memories.)*

| # | Item | Why | Acceptance criteria | Effort | Risk |
|---|---|---|---|---|---|
| **G-1** | **Discover Daily**: a scheduled job produces a daily playlist from recent listening, explainably | `IMG-6`'s headline feature, and the natural companion to `E-7` | A job run produces today's list; the list is reproducible from its inputs; every track states why; a failed run notifies (`A-9`) rather than silently producing yesterday's copy | 1 session | Medium |
| **G-2** | **Archive automations**: *Save Discover Weekly*, *Save Release Radar*, *Daylist* — catch each weekly/rolling playlist before Spotify rotates it and append it to an owned archive | `IMG-5`/`IMG-6`; the value is that the archive survives the rotation, which is exactly what a scheduled job is for | A weekly job detects a new rotation, appends the new items to the archive playlist, and is idempotent (re-running adds nothing); the archive reports how many rotations it has captured | 1 session | Medium — depends on reading the owner's own playlists, which the token must permit |
| **G-3** | **Setlist Creator**: from a recent concert's setlist, build a playlist (if a setlist source is unavailable, accept a pasted track list and say so) | `IMG-5`; a genuinely delightful one-off | A pasted setlist produces a playlist whose row count equals the parsed track count (asserted); unmatched entries are listed rather than dropped; if a setlist API is added, its source is recorded per row | 1 session | Medium — external setlist sources are unstable; the paste path is the fallback that keeps the item closable |
| **G-4** | **Weekly digest**: top artists, hours, one discovery, one memory callback, one cost line — delivered in-app **and** through a channel the owner reads (decision 3) | v2's `F-1` plus the cost line from v2's `S-3`; the proactive layer the app lacks | A scheduled job produces a digest with real numbers; the owner can read it in the app; delivery through the chosen channel is verified, not configured | 1 session | Low |
| **G-5** | **Insight notifications**: "your listening changed this week", with thresholds and a mute | v2's `F-12` | Notifications fire on real drift past a threshold and can be muted; the threshold is a constant in one place and tested | 1 session | Low |
| **G-6** | **Enrichment/all-jobs observability**: every pass records rows in/out, cost and duration, and a page shows the last ten runs with deltas | v2's `P2-6` + `P2-7` (the empty `enrichment_jobs` table either becomes the ledger or is dropped) | The page shows the last ten runs from a real table; an errored run is visible without reading logs; `enrichment_jobs` has a verdict recorded in the register | 1 session | Low |
| **G-7** | **Ingest health**: last successful sync per category, staleness banners on the surfaces that depend on fresh data, and a manual "sync now" that is safe to press twice | The ingest rail exists (`SpotifyIngestService`, cursors, `sync_state`) but nothing tells the owner when it stalled — the classic quiet failure | Each category shows its last success and its interval; a stale category is visibly marked wherever it is used; double-pressing *sync now* starts one run (asserted) | 1 session | Low |

**Phase G definition of done:** every job has a schedule, a run history and an alert path; the digest
is readable on the phone. **Estimated 14–21 h — about 7 focused sessions at 2.5 h median** (7 item rows; computed from the Effort column, not typed; unpriced rows: none).

---

## Phase H — The cost ladder: make the cheaper option *proven*, not hoped for

The owner's position: *~$50/month is a lot, and Cloud SQL is the line item; if the time comes, it
must be possible to migrate to something cheaper without a substantial loss of performance.*

This phase does not mandate switching. It mandates **knowing the answer**: a named performance
budget, the same benchmark run against at least two cheaper targets, and a one-command rollback.

**Exit criteria:** the app runs against at least two non-Cloud-SQL Postgres targets with measured
p95 latency inside the declared budget; the migration is a documented, rehearsed procedure with a
measured duration; and the current cost is a stated number per month.

| # | Item | Why | Acceptance criteria | Effort | Risk |
|---|---|---|---|---|---|
| **H-1** | **Name the budget**: the top 10 queries/pages with a p95 latency target and a concurrency assumption (single user, ≤ 3 tabs) | "No substantial decrease in performance" is unfalsifiable until it is a number; the whole ladder depends on it | Each of the 10 has a target and a reproducible measurement; the benchmark prints actual vs target and exits non-zero on a breach | 2 h | Low |
| **H-2** | **The benchmark itself**: `scripts/bench_db.py` runs the top 10 against a given `DATABASE_URL`, seeded from `A-4`'s committed fixture, and reports p50/p95. **The script does not exist today — this item creates it** | The single artefact the phase rests on; also a regression gate | Same fixture, same queries, one command per target; output is a table that can be pasted into `docs/deployment-status.md` | 1 session | Low |
| **H-3** | **Target A — the containerised Postgres 17 + pgvector from `A-4`**, benchmarked | Proves the app has no Cloud-SQL-specific dependency at all **and** is the honest floor: it is what "cheaper" ultimately means. It depends on `A-4`'s compose service, **which does not exist yet** | The suite's DB-touching tests pass against it; `H-2` reports for it; any query that only works on Cloud SQL is named | 1 session | Low |
| **H-4** | **Target B — a serverless managed Postgres with pgvector** (Neon free/Launch tier as the candidate). Restore the dump, benchmark, record cold-start and the storage/egress terms | The realistic cheap replacement: scales to zero, official pgvector support, a defined price. The dump already exists in `gs://…-db-backups` | The dump restores without manual edits; `H-2` runs; cold-start is measured and recorded (this is the number that decides acceptability for a phone user); the monthly price at our size is written down, not estimated from a marketing page | 1 session | Medium — a third-party account and terms; treat as an evaluated option, and keep the dump off-provider |
| **H-5** | **Target C — Cloud SQL made cheaper in place**: `db-f1-micro` (≈ $9–10/month vs `db-g1-small`'s ≈ $25–30) **and** an activation-policy schedule that stops the instance overnight. Benchmark both, and measure whether 0.6 GB of RAM survives the pgvector indexes | The cheapest change with zero migration risk and no data movement — try it *before* leaving the platform. **Reconciled with the rest of the plan:** four Cloud Scheduler triggers already run at 30-minute cadence and `A-9` alerts on `learning_runs.status='error'`, so an overnight stop would otherwise wake the owner with failures every night | `H-2` runs against `db-f1-micro` with the same fixture and the numbers are compared against `H-1`'s budget; **the two 30-minute ingest schedules are gated on the instance's activation policy, proven by a scheduled stop that produces neither an errored run nor an alert**; the wake path (a "start before the digest" job) is tested; the monthly saving is computed from actual tier prices | 1 session | Medium — 0.6 GB may be too small for the HNSW index; that is what the measurement is for |
| **H-6** | **Cost ladder decision record** (`docs/cost-ladder.md`): each rung — in-place tier + auto-stop → serverless managed → self-hosted small VM — with measured numbers, variance, ops burden and exit path. **It also carries `A-13`'s min-instances decision and its monthly line**, so the client-side cold-start answer and the database-side answer live in one place | A decision without numbers is a mood; this is the document that answers the owner's question the day it is asked | Each rung has measured p95 (same fixture), monthly price at our size with the date it was read, ops burden, lock-in surface, and the one command that moves to the next rung; the default is stated with its trigger ("switch when the bill exceeds $X" or "when p95 breaches Y"); the total monthly figure is a single number | 2 h | Low |
| **H-7** | **Backup and restore drill** into the cheaper target, timed, with the evidence in `docs/deployment-status.md` | v2's `S-2`. A migration path you have never executed is not a path. Also the thing that makes the ladder real rather than theoretical | A restore into a scratch target is performed and **timed**; the row counts match the source exactly; the procedure is one script; the result is pasted into the progress log | 1 session | Low — PITR and backups are already on |
| **H-8** | **Cost guardrails**: budget alerts at 50/80/100 %, a monthly cost line in the digest, and a "what left the free tier" log | v2's `S-3`; a $300 trial credit expiring unnoticed is exactly how a $50 surprise happens | Alerts exist and one is fired on purpose; the digest carries the month's cost; the deployment doc states which resources are free-tier and when that ends | 2 h | Low |
| **H-9** | **Data-lifecycle discipline**: retention for memory, logs and exports; a working erasure path | v2's `S-6`; also cheap insurance for whichever target the ladder lands on | An erasure request removes the data and the audit row proves it; retention windows are constants in one place | 1 session | Low |

**Phase H definition of done:** `docs/cost-ladder.md` exists with measured numbers for at least two
targets, and `H-2` is a command anyone can re-run. **Estimated 18–24 h — about 8 focused sessions at 2.5 h median** (9 item rows; computed from the Effort column, not typed; unpriced rows: none).

---

## Phase I — Trust, release and the engineering contract

The review found six vetted items from v2's later phases that v3 had dropped with no replacement.
They are restored here rather than lost, because each guards something a later phase depends on.


| # | Item | Why | Acceptance criteria | Effort |
|---|---|---|---|---|
| **I-1** | **CI that runs**: resolve the account's Actions billing, or move the same gates to another runner; publish coverage | KI-013: all 7 runs ever created were refused before their first step. Every later item's "green" is currently inferred locally | A push to a branch shows a green run with four named jobs, or the gates run somewhere with a shareable URL; the fallback is documented either way | 2 h (+ owner action) |
| **I-2** | **Merge to `master`** once a green run exists, and make `master` the deployed truth | v2's `R-1` | `master` is deployed and the branch deleted; the image tag maps to a `master` commit | 2 h |
| **I-3** | **Test depth**: coverage target, property tests for query builders, a browser test per interactive page; keep the offline suite under 5 minutes | v2's E-9. **"Interactive page" is defined by `B-2`'s five tabs**, which v3 supplies — v2's definition left with U-6 | Coverage published; each page has a browser test; the offline suite stays under 5 minutes in the harness | 1–2 sessions |
| **I-4** | **Doc freshness as a test**: every documented count checked against the DB using `A-3`'s tolerance rule, every roadmap cross-reference resolved, every KI cited by at least one item, and the brief-coverage table's row integrity asserted. `scripts/check_doc_refs.py` (currently in a scratch directory) becomes a repo artefact run by this test | v2's R-3; KI-012 + KI-019. The *reason* it exists is that v3 was caught with four wrong counters and nine uncited defects — a review found ten stale pointers in v2 for the same cause | The test fails on a drifted count, a dangling item reference, an uncited KI, or a brief-map row that does not parse into cells; **`scripts/check_doc_refs.py` reports PASS from a clean checkout**; historical ids inside `docs/roadmap-history.md` are excluded with a stated reason (an archive's references are not live) | 1 session Landed 2026-09-27 (65 claims over 6 documents, 52 stale numbers fixed); it also owns **KI-029** — 23 of its checks gate counters the running app increments, so it fails for activity rather than for a stale document. |
| **I-5** | **Fail-fast config + error taxonomy** in one place: typed errors, correlation ids, and never surface a raw SDK error as an answer | v2's `E-7`/`E-8` (mirrored by `A-8`); the chat must never again say *"boto3 is not installed"* as an answer | The chat cannot display a raw SDK error; every error carries a correlation id that appears in the logs | 1 session |
| **I-6** | **Security and image hygiene**: pinned base images, a vulnerability scan in the harness, connection-pool sizing derived from `maxScale`, secret rotation for anything exposed in git history | v2's `E-5`/`S-5` plus the standing "rotate three credentials exposed in git history" task | The scan runs; the pool settings are derived from `maxScale` and DB limits and stated; the three credentials are rotated and the rotation recorded | 1 session |
| **I-7** | **README and architecture docs** a stranger can follow, including the new phases and the two-environment story | v2's `R-4` | Someone can run the app locally in 10 minutes and deploy it in 30 from the docs alone | 2 h |
| **I-8** | **The evidence trail**: a short "how this was built" write-up linking audits, incidents and fixes | v2's `R-6` | The write-up links each claim to a commit or a measured artefact | 2 h |
| **I-9** | **Typed API contracts**: generate a client (or types) from OpenAPI and use it in the frontend | v2's E-1, restored; its original justification ("blocks E-3 and E-9") is now `H-2` and `I-3` | No frontend call path builds a URL by string concatenation where a generated type exists; a test asserts the generated client is current with the app | 1 session |
| **I-10** | **Caching strategy and live refresh**: name every cache, its TTL and its invalidation path; invalidate on write; and make the dashboard's refresh honest (server-sent updates, or a shorter poll with real invalidation) | v2's E-2 + U-7, restored. It interacts with `A-13`: an aggressive poll is a cold-start generator | Every cache has a stated TTL and invalidation path in one document; a write invalidates what it must (asserted); the dashboard shows its own last-refresh time | 1 session |
| **I-11** | **Database discipline**: a migration runner that is idempotent and ordered, a schema-drift test, and `A-3`'s schema hash as the guard | v2's E-4, restored. `A-4` and `H-4` both move a schema between databases, so this is now on the cost ladder's critical path | Migrations are ordered and re-runnable; a drift test compares the live schema against the expected hash; `A-3` fails loudly on drift. Landed 2026-09-27: the runner is in place and now refuses an unledgered, populated database (its first live invocation must be `--baseline`), and measuring it exposed **KI-023** — the live schema and a from-scratch rebuild are not the same schema | 1 session |
| **I-12** | **Streaming lifecycle**: heartbeats, client-abort handling, connection accounting, and the 3600 s Cloud Run timeout | v2's E-6, restored. It matters more now — `F-1` puts a streamed chat on every screen and `F-3` adds long-lived polling | A client abort frees the server side (asserted); a stalled stream heartbeats or closes; connection accounting is visible on `G-6`'s page | 1 session |
| **I-13** | **Observability**: structured logs with correlation ids, a `/metrics` endpoint, and the chat path traced end to end | v2's E-10, restored. `A-9` covers alerting; this covers being able to diagnose what an alert reports | A single request is traceable by correlation id across web → query → LLM; `/metrics` exposes request counts and latencies | 1 session |
| **I-14** | **Failure drills**: stop the DB, break the rail, kill a job, revoke a scope — confirm the app degrades honestly instead of lying | v2's S-4, restored, and the honest counterpart to `A-9`: an alert you have never drilled is an alert you do not know works | Each of the four drills is executed and its observed behaviour recorded; any surface that lies (shows stale data as fresh, or a generic error for a specific cause) becomes a defect in the register. Drilled 2026-09-27: a refusing database and a dead rail degrade honestly, a revoked scope reaches the caller with its cause, and a **hanging** database does not — registered as **KI-022**, whose bounded-connect-timeout fix this item owns | 1 session |
| **I-15** | **Changelog and versioning that matches the image tags** | v2's R-2, restored — it is what makes `A-5`'s image-tag assertion meaningful to a human reader | `CHANGELOG.md` lists what shipped per tag; a test asserts the newest entry matches the deployed tag | 2 h |

**Phase I definition of done:** a green CI run with `master` deployed behind it, the six restored
engineering-contract items landed, and the doc-freshness test passing from a clean checkout.
**Estimated 30–43 h — about 15 focused sessions at 2.5 h median** (15 item rows; computed from the Effort column, not typed; unpriced rows: none).

---

## Phase J — image-parity gap closure (2026-09-30)

Opened by the recheck of all 18 reference images and a live sweep of every surface they imply: 48 of
52 surfaces answered 200, and the four exceptions resolved to one real defect (J-1) plus three wrong
URLs in the sweep itself. The findings and their evidence live in
[`docs/roadmap-v4-image-parity.md`](docs/roadmap-v4-image-parity.md). Every other image feature —
Phase C's charts, the library sheet, the discovery hub and its five entry points, the studio's
editing block, the lyrics pane, the automation family and the five-destination tab bar — was verified
present and rendering.

| id | what | why | acceptance | effort | risk / state |
|---|---|---|---|---|---|
| **J-1** | **Apply the three migrations the live database never received** (`015` covers, `016` studio, `017` lyrics) | `/track/<id>/lyrics` answered **500** — `relation "lyrics.track_lyrics" does not exist`. F-4, D-8 and D-10 had code and no tables, so three "done" items were broken in the only environment that matters | The schemas and tables exist; the ledger records each file with its checksum; the lyrics pane answers 200; row counts unchanged | 1 h | **Landed 2026-09-30** — additive DDL only, verified: 271,773 plays · 79,560 features · 1,829 playlists all unchanged |
| **J-2** | **Reconcile the migration ledger with the live schema** — 001–013 and 021/022 are applied but unledgered | `--status` claims thirteen migrations are pending that are in the database; `--check-drift` cannot pass and CI cannot gate the schema. This is what let J-1 happen | Every file is either ledgered *because its objects were checked against live*, or listed with a named exception; `--dry-run` reports 0 pending | 3 h | **Landed 2026-09-30** — every object of every file checked against live before recording (15 files verified, then 20 recorded); `--dry-run` now reports 1 pending, `023`, which belongs to the other database and is named rather than skipped. It also found the reason the drift guard missed J-1: `schema_portrait` is `public`-only, so three missing schemas left the hash unchanged. New `--check-objects` mode + 4 tests; proven by hiding `lyrics.track_lyrics` and requiring the guard to name it |
| **J-3** | **Normalize tracks** (`IMG-10`), the one image feature with no roadmap row and no code | The inventory cited a `D-11` that `ROADMAP.md` never declared, so the reference dangled and the feature was never planned. `track_features.loudness` (79,560 rows) was already there to do it | A `normalize` operation in the studio as a plain link; preview states the target, the counts, the largest jump before and after, and a per-row level + gain; unmeasured rows kept and stated; tests that fail before | 3 h | **Landed 2026-09-30** as **D-11** — live on playlist 879: worst jump 13.837 dB → 6.933 dB, 14 tests, RED→GREEN proved by stashing the implementation |
| **J-4** | **Stop the startup path being able to hang the app** | Two measured causes: the database probe had **no timeout** (KI-022's wedged pool — uvicorn binds only after the lifespan yields, so the app never served; a second instance sat in startup nine minutes), and the learning loop ran **every** job on its first tick because `last_run` is per-process state and is `None` at boot, so ingest started fetching the whole library the moment the process came up | The app answers `/health` within a stated bound whatever the database does; the first tick does not stampede; two instances can run | 4 h | **Landed 2026-09-30** — probe bounded by `STARTUP_DB_PROBE_TIMEOUT` (10 s, degrades honestly instead of hanging); `STARTUP_GRACE_SECONDS` (20 s) delays the first tick, with `grace=0` for tests. Measured after: **0.12 s** to `/health`, still serving while the enrich job runs. 5 tests, including a wedged-pool stub that would have hung before |
| **J-6** | **The vibe-vector enrichment rejects its own model's output** — `Failed to parse vibe vector: Expected 128-dim vector, got 129 dims` | Found in the log while verifying J-4: the job logs an ERROR per track and skips it, so enrichment silently loses rows. The app runs fine, which is why nothing surfaced it | Either the response is coerced/validated to the expected width with the failure counted, or the error is reported once per run with the track count — not one ERROR line per track | 1 h | **Open** — observed once, not yet quantified |
| **J-5** | **Fill the blank worklog entries** — the campaign's record of what was done and how it was proved | The features work (verified live) but the entries are empty, which is how J-1's class of gap stays invisible | Each entry names its commit and its evidence, or the item is re-opened | 1 h | **Landed 2026-09-30** — thirteen entries were blank, not the four first noticed (D-4, D-6, C-9, E-2 plus B-2, B-5, B-6, C-10, C-11, C-12, C-13, E-3, F-5). All thirteen now name their implementing commits and the live check where one was run; three (B-2, B-5, B-6) name no id in any commit message, so their commits were found by the code they introduced. Zero blanks remain |

**Phase J definition of done:** the migration ledger is truthful, no image feature is unimplemented,
and the app serves while it syncs.
**Estimated 12 h — about 5 focused sessions at 2.5 h median** (5 item rows; computed from the Effort column, not typed; unpriced rows: none).

---

## Register coverage — every defect has an owner

`scripts/check_doc_refs.py` asserts that every register entry is cited by this roadmap. This table
is the mapping, and it is checked rather than merely written.

| Defect | State | Owning item(s) |
|---|---|---|
| KI-001 · deployed chat cannot answer | fixed, regression-owned | **A-6**, **A-10** |
| KI-002 · deployed revision predates the fixes | fixed, regression-owned | **A-5**, **A-10** |
| KI-003 · no human access path | **open** | **A-1**, **A-2**, **A-12** |
| KI-004 · background work stops at scale-to-zero | fixed (Cloud Run Jobs) | **A-9**, **G-6** |
| KI-005 · exports had nowhere to go | fixed (GCS bucket) | **D-8**, **H-9** |
| KI-006 · `DATA_ANCHOR_DATE` unset | fixed (derived) | **A-7** |
| KI-007 · rate limiter keyed by IP alone | fixed | **A-9**, **I-6** |
| KI-008 · limiter cannot see the real client | fixed | **A-9**, **I-6** |
| KI-009 · vibe vectors cover 0.48 % | **open** | **B-10**, **D-3**, **E-2**, **E-5** |
| KI-010 · the cultural layer is filled with provenance | **fixed** | **F-12**, **G-6** |
| KI-011 · 1,620 played artists with no genres | **open** | **F-13**, **E-4**, **C-4** |
| KI-012 · docs drifted from the database | **open** | **I-4**, **A-3** |
| KI-013 · CI has never run | **open** | **I-1**, **I-2** |
| KI-014 · a failing job notifies nobody | **open** | **A-9**, **I-14** |
| KI-015 · Cloud Run ran as the default compute SA | fixed | **A-6**, **I-6** |
| KI-016 · product memory is nearly empty (19 rows) | **open** | **F-9**, **F-10**, **F-11** |
| KI-017 · 15 key-only API paths used by no page | **open** | **E-11** |
| KI-018 · 414 played tracks have no audio features | **open** | **C-15**, **C-13** |
| KI-019 · docs claim a stale dataset end date | **open** | **I-4** |
| KI-020 · cold starts are unbounded at zero | **open** | **A-13**, **H-6**, **F-6** |
| KI-021 · the container had no route to a Google API | fixed | **A-5**, **A-8** |

---

## Sequencing and milestones

| Milestone | Contains | Exit criteria |
|---|---|---|
| **M1 — It runs everywhere** | **Phase A** | The owner opens the URL **on a phone**, signs in, sees real numbers, asks the chat and gets a real answer; a broken job notifies; `A-10` + `A-12` green |
| **M2 — It feels like an app** | **Phase B** + `C-1`…`C-5` | Installed PWA, five tabs, insight screens with a working period selector, all clean at 380 px |
| **M3 — It does things** | **Phase C** (rest) + **Phase D** + **Phase E** | Insight suite complete; a playlist created, filtered and written back with a read-back proof; discovery explainable end to end |
| **M4 — It remembers and anticipates** | **Phase F** + **Phase G** | Chat from every screen with context; a fact recalled a week later; digest, daily mix and archive jobs running on schedule |
| **M5 — It is cheap and trustworthy** | **Phase H** + **Phase I** | Measured cost ladder with two proven targets; green CI; docs verified by a test; ≤ $20/month default |

### What blocks what

| Item | Blocked by | Notes |
|---|---|---|
| Everything | **A-1** | No phone access path means nothing can be verified on the deployed URL |
| **A-12** | **A-1** | A headless journey needs an auth path it can complete |
| **B-1** | — | Tokens before templates; do not restyle 13 pages twice |
| **B-2** | **B-1** | Navigation is a component decision |
| **B-6**'s primary action | **A-11** | Until `user-modify-playback-state` is granted it renders as *OPEN ON SPOTIFY*, asserted by a test |
| **B-10** | — | Deliberately early: it unblocks `D-3` and `E-2`, which are scheduled *before* Phase F |
| **D-3**, **E-2** | **B-10** | Moved to Phase B precisely to remove this inversion |
| **D-6** | — | The join is by `track_id`, verified against `information_schema` |
| **D-9** | **A-11** | Write-back needs the granted scopes and the re-consent |
| **F-3** | **A-11**, **A-13** | Transport needs the scope; the poll interval comes from `A-13` |
| **F-6** | **F-5** | The service is a second implementation of one interface; the fallback must exist first |
| **G-2** | **D-9**, **A-11** | Archive automations write to Spotify; blocked if the re-consent is refused |
| **G-1**, **G-4** | **A-9** | A scheduled job that cannot alert is a silent failure |
| **H-2** | **A-4** | The benchmark seeds from `A-4`'s committed fixture |
| **H-3** | **A-4** | The compose Postgres service is created by `A-4` |
| **H-4** | **H-2**, **H-7** | Benchmark before migration; a restore drill before a cutover |
| **H-5** | **A-9** | An auto-stop schedule must not fire the error alert — that gate is in `H-5`'s criteria |
| **I-2** | **I-1** | Merge behind a green run |
| **I-11** | **A-3**, **A-4** | The schema guard exists for `A-4` and `H-4` |
| **C-3**, **C-8**, **C-9**, **C-13** | **C-15** | Their denominators are only honest once the feature gap is closed or explained |
| **C-4**, **E-4** | **F-13** | Genre analysis is only as good as the second genre source |

Cycle-cutting: **A-1 ↔ A-12** (verify by hand, then automate), **F-5 ↔ F-6** (interface and fallback
first, service behind it), **B-10 → D-3/E-2** (backfill before the features that read it). All three
inversions v3 had are resolved by moving the dependency, not by reordering phases.

---

## Progress reporting (the working agreement)

- **Every session** that changes the tree appends an entry to `docs/PROGRESS.md`, newest first, with
  three mandatory lists: what changed, what was **measured** afterwards, and what is still
  **unverified**. An entry without the third list is incomplete.
- **Every item** moves through one vocabulary: `open` → `in progress` → `landed (undeployed)` →
  `done (verified on the deployed URL)`. Only verification on the deployed URL promotes an item past
  `landed`; `A-10`'s smoke run plus `A-12`'s device journey are the evidence.
- **Every phase** gets a dated review entry when its exit criteria are claimed, naming which items
  were checked and how, and this roadmap is amended in the same commit when a phase completes.
- **One phase is coded at a time.** The owner reviews each phase's report before the next begins.

---

## Does this roadmap cover the brief?

| Brief | Items |
|---|---|
| Run locally **and** remotely on Google Cloud, first | **Phase A** — `A-1` (the missing human path), `A-3` (parity as one command), `A-4` (local a stranger can start), `A-5`/`A-6` (deploy + chat regression), `A-10`/`A-12` (proof), `A-13` (cold start) |
| Phone-first UI and a PWA, since the phone is the main device | **Phase B** (`B-1`…`B-9`) — and it is second, not last |
| Take inspiration from the 18 images, improved on | `docs/image-inspiration-inventory.md` maps every image to items; **Phases C, D, E** are the transcription; the improvements are stated per item |
| Semantic memory, Hindsight-like, on a small server | **Phase F** — `F-5`, `F-6`, `F-7`, `F-9`, `F-10`, **`F-11`**, plus **`B-10`** (the coverage it depends on) |
| Chat integrated fluidly into other elements | **`F-1`** (a layer, margins, surviving deploys), **`F-2`**, **`F-3`**, **`C-5`**'s *Open context*, **`E-2`**'s explanations |
| Improved insight and analytical viewing | **Phase C**, with `C-13`'s honesty rule and `C-15`'s denominators |
| Seamless while listening to music | **`F-3`**, **`F-4`**, **`B-3`**, **`B-4`**, **`E-10`**, **`G-1`**, **`G-2`**, **`A-13`** |
| Usable as a replacement for opening Spotify | **`B-6`**, **`D-9`**, **`E-6`**, **`E-9`**, **`F-3`**, **`G-2`**, **`A-11`** |
| Learning + knowledge while using or listening | **`F-9`**, **`F-10`**, **`F-11`** (browser + journal in one page), **`G-1`**, **`G-4`**, **`F-12`**, **`F-13`** |
| ~$50/month is too much; cheaper without losing performance | **Phase H**, gated on `H-1`'s budget and `H-2`'s benchmark, plus `A-13`'s min-instances line |
| Progress reports; roadmap updated as work completes | The working agreement above |
| A critic pass before coding | Recorded in `docs/PROGRESS.md`: **6.2/10**, five high-severity defects, all fixed in v3.1 |

---

## Anti-scope (deliberate non-goals)

- **BigQuery** — recorded decision: Postgres + pgvector + matviews are sufficient at 310 MB.
- **Kubernetes, microservices, a message queue** — one service, one database, Cloud Run Jobs.
- **A native mobile app** — the PWA *is* the client (`B-3`); revisit only if a real capability is
  missing on the web (background audio is the usual candidate, and it is not needed to control
  playback on another device).
- **The Web Playback SDK** — its device dies when a phone backgrounds the page (`F-3`); the Connect
  API steers whatever is already playing instead.
- **Social features**: presence strips, friend comparison, shared blends (`IMG-1`'s online-user
  grid; v2's `F-11` two-user blend is dropped, keeping only owner-vs-past-self).
- **AI-generated playlist covers** (`IMG-9`) — a paid image model for a cosmetic result. `D-10`
  covers playlist cover *selection* from artwork we already have.
- **Comments and video tabs** (`IMG-18`) — YouTube-Music-shaped, no data source here.
- **Rewriting the UI framework** — htmx + server-rendered fragments stays; Phase B improves it in
  place. A JS framework would be a rewrite with no user-visible gain.
- **Hindsight in the request path** — v2's `M-3` is now narrowed rather than kept: the memory
  *service* (`F-6`) is read on the request path for recall, but it is a bounded, cached call behind
  an interface with a working fallback, and extraction is always asynchronous.

## Open decisions for the owner

1. ~~**Access path**~~ — **ANSWERED 2026-09-26:** *session login with a long session, no repeated
   logouts*. `A-1`/`A-2` are written that way; IAP is off the path (and its API is not enabled in the project).
2. **Budget** — is **≤ $20/month** the right target, and should the ladder be *walked* now (`H-5`'s
   in-place tier drop is a ~15-minute change) or only *proven* for later?
3. **Notifications channel** — Email, Telegram, or in-app only? `G-4`/`G-5` name no channel until
   this is answered. (Telegram is the cheapest to wire here; the bot infrastructure already exists.)
4. ~~**Playback control**~~ — **ANSWERED 2026-09-26:** the account is **Premium**, and playback
   control is in scope. `F-3` implements transport controls over the Connect API (not the Web
   Playback SDK, whose page-bound device cannot serve a backgrounded phone), and `A-11` adds
   `user-modify-playback-state` to the required scopes — which needs one re-consent.
5. **Public sharing** — any part of this shareable outside the app (a wrapped, a taste page)? That
   changes `B-7`, `B-8` and the access model.
6. **Min-instances** — `A-13` will produce a cold-start number and a price for keeping one instance
   warm. Pay for a responsive phone app, or keep scale-to-zero and accept the wait?