# AI Agent Handover & Continuous Progress Report (`spotify_ai` / `spotrecap.cloud`)

> **Last Updated:** 2026-11-10T23:16:00+01:00  
> **Repository:** `/home/hoffe/repos/my-repo`  
> **GitHub Remote (`origin`):** `https://github.com/devcloner/my-spotify-app.git`  
> **GitLab Remote (`gitlab`):** `git@gitlab.com:n01005459-group1/spotify-ai.git`  
> **Active Campaign:** `spotrecap.cloud` Overhaul & Mobile PWA Transformation (`R1`–`R7` Teamwork Run `dcb87d69-091b-4200-a600-0763c3ddc089`)

---

## 1. Environment & Live Services

| Surface | Address / Service | Status & Notes |
| :--- | :--- | :--- |
| **Local Dev Server** | `http://127.0.0.1:8767` | Running via `.venv/bin/uvicorn spotify_ai.api.main:create_app --factory --host 0.0.0.0 --port 8767 --reload` with `.env` sourced (see `scripts/qa.sh`). |
| **AWS EC2 App Stack** | `13.61.87.11` (`https://13-61-87-11.sslip.io`) | Deployed via `./deploy/aws/deploy.sh` (`ec2-user@13.61.87.11:/opt/spotify-ai`). Containers: `spotify-ai`, `spotify-hindsight`, `spotify-litellm`, `spotify-memory`. |
| **SpotRecap Origin Proxy** | `52.23.169.220` (`https://spotrecap.com` / `https://spotrecap.cloud`) | Reverse SSH tunnel `spotrecap-tunnel.service` forwards `127.0.0.1:8081` on EC2 to `127.0.0.1:8767` on WSL. |
| **Hindsight Daemon** | `http://127.0.0.1:8888` | Live Hindsight bank (`spotify_ai`), initiative page `kp-beb3c9bf6eff4bdc8b7b234b5568e42f`. |
| **Telegram Heartbeat** | `scripts/heartbeat_progress.sh --loop` | Running detached (600s interval → OpenCode Telegram Bot), reading `TODO.md` and `PROGRESS.json`. |
| **Spotify Account** | `willexmen` (`premium`, `SE`) | Connected with all `16/16` OAuth scopes in Postgres (`spotify_tokens`), `58` playlists & `50` followed artists synced. |

---

## 2. Completed Baselines (Waves 1–4 — Verified & Deployed)

1. **Wave 1–3 (`ROADMAP_AND_TODO.md` §1–3):**
   - Live Spotify Connect player API (`/api/spotify/player/{state,devices,token,command,features}`), mini-player & full-screen Now Playing drawer (`src/spotify_ai/web/static/js/player.js`, `src/spotify_ai/web/static/css/player.css`), and persistent chat play bar (`src/spotify_ai/web/static/js/chat-player.js`).
   - Chat box redesign (`src/spotify_ai/web/static/chat.js`, `src/spotify_ai/web/static/css/chat.css`), `+` ("More ways to ask") composer menu (`#chat-plus-btn` / `#chat-plus-menu`), searchable model picker, and in-chat playable playlist cards (`src/spotify_ai/web/static/js/chat-playlist-card.js`).
   - Hindsight 2.0 memory cards, inline Edit/Retire/Delete drawer, and `🧠 Hindsight Active (N memories used)` reply pills (`src/spotify_ai/web/static/js/memory-pill.js`).
   - Installable PWA (`manifest.webmanifest`, `/sw.js` `CACHE_VERSION='6'`, `pwa.js`, `_pwa_head.html`).
2. **Wave 4 (`tests/test_mobile_android_wave4.py` — 202 passed, 0 failed):**
   - **`[M1]`** Android virtual keyboard & `window.visualViewport` resilience on `/chat` (`syncPageKeyboard`, `--chat-keyboard-inset-num`, `data-chat-keyboard="open"`).
   - **`[M2]`** Android OS `navigator.mediaSession` lock-screen & notification shade transport controls (`MediaMetadata`, `playbackState`, `setPositionState`, `play`/`pause`/`previoustrack`/`nexttrack`/`seekto`).
   - **`[M3]`** Android PWA Web Share Target (`share_target` in `manifest.webmanifest` → `/chat`), `/chat` query pre-seeding (`seedFromShareParams`), and native mobile `Share` button (`navigator.share` + clipboard fallback) on in-chat playlist cards.
   - **`[M4]`** Mobile touch swipe gestures (`#mini-player` swipe-up opens drawer, `#player-drawer` swipe-down closes drawer) & `overscroll-behavior: contain` pull-to-refresh protection.
   - **`[M5]`** Backend weak `ETag` + `If-None-Match` → `304 Not Modified` on `GET /api/spotify/player/state` and `GET /api/spotify/player/devices` (`src/spotify_ai/api/player_api.py`) + client `If-None-Match`, in-flight poll deduplication, and `navigator.connection` Save-Data / `2g` adaptive polling.

---

## 3. Active `/teamwork` Overhaul Tracks (`TODO.md` & `PROGRESS.json`)

The 6-track `/teamwork` squad (`dcb87d69-091b-4200-a600-0763c3ddc089`) is executing across strict file-lock boundaries:

- **Track 0 (`R7-Bootstrap` — DONE):** Initialized `TODO.md` (20 items) and `PROGRESS.json` and launched the 600s Telegram heartbeat loop.
- **Track 1 (`R1` — `@infra-ingest-lead`):** `https://spotrecap.cloud/` CORS origins, `proxy_buffering off` for SSE, OAuth callback alignment, `POST /api/ingest/sync-now`, and `/api/models` across LiteLLM, OpenCode Go, 9Router, Google Gemini, and DeepSeek.
- **Track 2 (`R2` — `@ui-animation-pwa-lead`):** Mobile PWA (`manifest.webmanifest`, `sw.js`), `100dvh` / `env(safe-area-inset-bottom)` / `>=44px` tap targets / `>=16px` mobile inputs, 60fps spring transitions, animated pill segmented controls, staggered list entrances, and bottom-sheet / mini-player / FAB stacking.
- **Track 3 (`R3` — `@data-views-lead`):** 2-column mobile Dashboard Bento grid with count-up animations, Top Artists SQL deduplication + full-width progress bars, and Discover Novelty/Diversity slider alignment + real-time re-ranking.
- **Track 4 (`R4` — `@memory-hindsight-lead`):** `POST /api/hindsight/synthesize` linking `source_memory_ids`, segmented `You` tab (`Unified Timeline` | `Hindsight Insights` | `Raw Memory Vault`), expandable bottom-sheet editor, and sentiment/timestamp badge spacing.
- **Track 5 (`R5` — `@chat-player-settings-lead`):** Top-header Active Model Pill + Searchable Model Picker Bottom Sheet, track-card chat context handoff (`{ trackId, artistId, trackName, artistName }`) with curly-quote normalization & fuzzy `ILIKE` retry, live Spotify player + inline playlist mini-app card, and `/settings` Debug Mode toggle + persistent floating Debug Console drawer.
- **Track 6 (`R6` — `@qa-critic-lead`):** Headless Playwright verification (`390x844` & `1440x900`) and adversarial critic scoring into `CRITIC_REPORT.md` until `>= 8.5/10`.

---

## 4. Guardrails for Any Handover Agent

1. **Always run QA gates via `scripts/qa.sh`:**
   - Format & lint: `bash scripts/qa.sh ruff`
   - Doc & endpoint disposition cross-references: `uv run python scripts/check_doc_refs.py`
   - Env-pinned pytest (sources `.env` so shell-exported `DATABASE_URL` does not cause false `InvalidPasswordError` failures):
     ```bash
     bash scripts/qa.sh pytest tests/test_design_tokens.py tests/test_api_security.py \
       tests/test_endpoint_dispositions.py tests/test_pwa.py tests/test_pwa_install.py \
       tests/test_player_api.py tests/test_mobile_android_wave4.py -q
     ```
2. **B-1 Ad-Hoc CSS Token Ratchet (`tests/test_design_tokens.py`):**
   - `TOKEN_FILES` only exempts `design-tokens.css`, `components.css`, `studio.css`, `dashboard.css`, `memory.css`, `chat.css`, and `settings.css`.
   - Never add raw `#hex`/`rgb(` colour literals or `\d+(px|rem|em)` spacing literals to any other `.css`, `.js`, or `.html` file (`ceiling = 273` colour literals, `925` spacing literals).
   - `base.html` is frozen at `12` stylesheets in exact order.
3. **API Security & Endpoint Dispositions (`tests/test_api_security.py`, `tests/test_endpoint_dispositions.py`):**
   - Any `/api/...` path called from browser JS/HTML must be registered in `is_page_surface` (`src/spotify_ai/api/security.py`) and recorded in `scripts/endpoint_verdicts.json` / `docs/api.md` / `docs/known-issues.md` if it is a new admin or UI endpoint.
4. **Continuous Git Sync (GitHub + GitLab):**
   - After each milestone, update `TODO.md`, `ROADMAP_AND_TODO.md`, `PROGRESS.json`, and `HANDOVER_REPORT.md`, commit cleanly, and push to both remotes:
     ```bash
     git push origin HEAD
     git push gitlab HEAD
     ```
