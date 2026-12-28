# spotrecap.cloud Overhaul & Mobile PWA Transformation — Campaign Ledger

Repo `/home/hoffe/repos/my-repo`. Target `https://spotrecap.cloud/` (local `http://127.0.0.1:8767`).
Heartbeat daemon: `scripts/heartbeat_progress.sh --loop` (600s interval → OpenCode Telegram Bot).
Critic Gate: Headless browser mobile (390x844) & desktop (1440x900) + Adversarial Critic **>= 8.5/10**.

## Track 0: R7 — Bootstrap & Telegram Telemetry

- [x] [R7-Bootstrap] Initialize `TODO.md` and `PROGRESS.json` with 6-track overhaul plan (R1–R7) at 5% progress and launch 600s background heartbeat loop.

## Track 1: R1 — Infrastructure, Ingest & Model Routing (@infra-ingest-lead)

- [x] [R1-1] Fix `https://spotrecap.cloud/` CORS web origins, disable SSE proxy buffering (`proxy_buffering off`), and align Spotify OAuth callback redirect URI.
- [x] [R1-2] Repair background ingest worker crash (Liked Songs & Playlists sync) and add inline `POST /api/ingest/sync-now` endpoint returning HTTP 200.
- [x] [R1-3] Fix model router runtime selection and expose `/api/models` across LiteLLM, OpenCode Go, 9Router, Google Gemini, and DeepSeek.

## Track 2: R2 — 60fps Motion System, Mobile Shell & Mobile PWA (@ui-animation-pwa-lead)

- [x] [R2-1] Configure installable Mobile PWA (`public/manifest.webmanifest`, `public/sw.js` offline cache, maskable icons, shortcuts, `beforeinstallprompt` banner).
- [x] [R2-2] Enforce mobile viewport layout: `100dvh`, `env(safe-area-inset-bottom)`, `overflow-x: hidden`, `>=44px` touch targets, and `>=16px` mobile inputs.
- [x] [R2-3] Implement hardware-accelerated 60fps spring page transitions, animated pill segmented controls (`layoutId`), and staggered list entrances.
- [x] [R2-4] Build swipeable mobile bottom sheets, prevent Now Playing mini-player from clipping bottom navigation, and auto-hide green Ask FAB in Chat / sheets.

## Track 3: R3 — Dashboard Bento Grid, Top Artists Deduplication & Discover Sliders (@data-views-lead)

- [x] [R3-1] Convert 5 Dashboard KPI cards into a 2-column mobile Bento grid with count-up animations.
- [x] [R3-2] Deduplicate Top Artists SQL aggregation query (eliminate duplicate artist rows like Thrice) and replace right-clipped green bars with full-width progress bars.
- [x] [R3-3] Align Discover Novelty and Diversity range slider labels directly above sliders and connect `0%–100%` dragging to real-time recommendation re-ranking.

## Track 4: R4 — Memory <-> Hindsight Unification & You Tab (@memory-hindsight-lead)

- [x] [R4-1] Build automated backfill and real-time synthesis pipeline (`POST /api/hindsight/synthesize`) linking atomic Memories (`source_memory_ids`) into behavioral insights.
- [x] [R4-2] Refactor You tab into segmented mobile view (`Unified Timeline` | `Hindsight Insights` | `Raw Memory Vault`) with collapsed read-only cards and expandable bottom-sheet editor.
- [x] [R4-3] Fix sentiment score and timestamp badge spacing to eliminate text concatenation artifacts.

## Track 5: R5 — Chat AI, Model Picker, Live Spotify Player & Settings/Debug Console (@chat-player-settings-lead)

- [x] [R5-1] Remove raw bottom text inputs (`Provider`, `Model id`, `API key`) and add top Active Model Pill opening Searchable Model Picker Bottom Sheet.
- [x] [R5-2] Add track card chat action sending `{ trackId, artistId, trackName, artistName }` with quote normalization, fuzzy ILIKE search, and Memory + Hindsight context badge.
- [x] [R5-3] Connect live Spotify transport controls (Play, Pause, Skip, Queue) on mini-player and track cards, and render inline playable playlist cards in chat.
- [x] [R5-4] Implement `/settings` Debug / Verbose Mode toggle mounting persistent floating debug console drawer streaming live API, SQL, AI intent, and playback logs.

## Track 6: R6 — Browser Subagent & Adversarial Critic Loop (@qa-critic-lead)

- [x] [R6-1] Execute automated headless browser verification across mobile (`390x844`) and desktop (`1440x900`) viewports with zero errors.
- [x] [R6-2] Run adversarial critic loop and update `CRITIC_REPORT.md` until independent score reaches >= 8.5/10.


## Track 7: M6 — Mobile & Android Optimization Pass (2026-12-15)

- [x] [M6-1] Wave 4 mobile/Android capabilities: keyboard `visualViewport`, `mediaSession`, PWA share target, swipe gestures, ETag/304 adaptive polling.
- [x] [M6-2] Offload player state/devices/command and owner-token broker reads to the threadpool so mobile polling cannot stall page navigation.
- [x] [M6-3] Fix mobile chat play bar (title + controls layout), Time machine controls/actions/timestamps, header ingest pill/brand fit, 16 px inputs, chat rail overflow, mobile Sign out.
- [x] [M6-4] Verify 24 pages at 390×844 and 375×667 in headless Chromium: zero horizontal overflow, zero sub-16 px inputs.
- [x] [M6-5] Fix test-sync gaps (migration 023 ledger, `/api/ingest/sync-now` disposition, image-hygiene scanner false positive) and add `PROGRESS_REPORT.md`.

**Working on / next:** deploy branch to AWS and re-verify live; add local test-DB credentials; real-device Android pass; resolve Appwrite 402.

## Track 8: R8 — New Replica VPS, n8n, VS Code Local Models & Mobile Copilot (2026-12-18)

- [x] [R8-1] Sync new-vps (`cloudy`, `164.37.124.45`) to parity: OpenCode 2.5.1 + dynamic workflows/subagent-router/swarm/etc plugins, Hermes, Copilot CLI + host + model bridge, T3 Code, LiteLLM, 9Router, VS Code Web, Hindsight, Docker/n8n, secrets/configs, repos, `.claude`/`.agents`/`.gcp`, 4 GB swapfile.
- [x] [R8-2] Recover new-vps after memory pressure: rebooted via one.com dashboard, killed stale OpenCode processes, added 4 GB swap, verified all user services active.
- [x] [R8-3] n8n on new-vps: 28 real credentials and 10 active workflows; default local LLM routes `hermes-auto` / `deepseek-v4.1-flash`; added/dev-tested `/webhook/ai-chat`, `/webhook/phone-notify`, `/webhook/github-repo-lookup`, `/webhook/ai-stack-health`.
- [x] [R8-4] Add n8n MCP server to OpenCode and Copilot configs (69 tools connected); verified all OpenCode MCP servers connected on new-vps.
- [x] [R8-5] Build and deploy Copilot Mobile PWA (`scripts/copilot_mobile/`) on `127.0.0.1:8099`, exposed via Tailscale Serve as `https://cloudy.tailb9956.ts.net:8452/`; verified DeepSeek/Hermes Auto chat end-to-end.
- [x] [R8-6] Verify VS Code local BYOK model providers (`chatLanguageModels.json`: Hermes Smart Router, OpenCode Go, LiteLLM, 9Router, Azure, Hermes Agent, Antigravity, Ollama), ACP agents, local n8n MCP and VS Code Web tailnet access `:8458`.
- [x] [R8-7] Confirm Spotify domain-related config parity (84-key `.env`, `SPOTIFY_REDIRECT_URI=https://spotrecap.com/api/spotify/callback`, Appwrite settings); public DNS remains on `164.37.124.101`.
- [x] [R8-8] Update repository README/TODO with new replica topology, endpoints and Android usage.
- [ ] [R8-9] Approve T3 Connect device-code login for the new `cloudy` identity so it appears in T3 Code Mobile (code + Telegram link delivered).
- [ ] [R8-10] Refresh invalid Discord bot token (one.com had HTTP 403) and Anthropic API key (HTTP 401) in n8n; all other tested credentials pass.
- [ ] [R8-11] Optional cutover: move `spotrecap.com` / `spotrecap.cloud` / `vscode.domenode.cloud` DNS and public Traefik from `164.37.124.101` to new-vps `164.37.124.45` once ready.
