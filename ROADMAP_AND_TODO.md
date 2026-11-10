# Live Spotify Controller & AI Music OS — Roadmap, Audit and TODO

Repo: `/home/hoffe/repos/my-repo` (FastAPI · Jinja2 · vanilla JS · token CSS).
Dev server: `http://127.0.0.1:8767` (`uv run uvicorn … --reload`), local Postgres `spotify`
via `CLOUD_PROVIDER=google` + `GCP_*` (the `DATABASE_URL` in `.env` points at a dead Heroku
instance and is *not* what the app uses — see KI-NEW-1).
Gate: `bash scripts/qa.sh ruff` · `bash scripts/qa.sh pytest tests/…` · Playwright e2e in
`tests/e2e/`. Independent critic gate: **>= 8.5/10** on `docs/UI_RUBRIC.md`.

---

## 0 · Phase-1 deep audit — what is actually broken or half-built

Everything below was measured against the running app and the live database
(`psql -h localhost -U spotify_ai -d spotify`), not inferred.

| # | Finding | Evidence | Fix owner |
|---|---------|----------|-----------|
| A1 | **No JSON playback API.** The only transport surface is an HTML fragment (`GET /dashboard/now-playing`) plus form-post controls. Nothing a card, a chat tool or the Web Playback SDK can call. | `web/player_routes.py` has 2 routes, both `HTMLResponse`; `grep -r "api/spotify/player"` → 0 hits | S2 |
| A2 | **No Web Playback SDK, no mini player, no per-card play button.** F-3 deliberately put the SDK out of scope; the consequence is that a phone with no Connect device can only *transfer*, never play. | `services/playback.py` docstring ("the Web Playback SDK, which this item puts out of scope"); `grep -ri "web-playback-sdk\|mini-player"` → 0 hits | S2 |
| A3 | **Transport is incomplete.** `CONTROLS` has play/pause/next/previous/seek/volume/transfer. There is **no shuffle, no repeat, no queue, no play-URI** control — three of those are in the request. | `services/playback.py:254-283` | S2 |
| A4 | **No chat tool-calling for Spotify.** The chat router classifies intent → dispatches a *read-only* handler. No handler writes to Spotify; no tool schema is sent to the model. | `ai/router.py:29-44`, `ai/handlers/*` | S3 |
| A5 | **No playlist creation anywhere.** `playlist_studio/` previews and transfers; nothing calls `POST /v1/users/{id}/playlists`. | `grep -rn "users/.*/playlists"` → 0 hits; `writeback/engine.py` writes play counts, not playlists | S3 |
| A6 | **Chat renders only 6 SSE event types** (`intent`, `tool_call`, `sql`, `memory`, `text`, `error`, `done`). There is no artefact channel, so a generated playlist has no way to appear as a card. | `static/chat.js:550-660`, `ai/routes.py:440-470` | S3 |
| A7 | **No debug/verbose mode of any kind.** No console overlay, no fetch interceptor, no persisted toggle. | `grep -ri "debug-console\|verbose" src/` → 0 hits | S1 |
| A8 | **Ingest has never succeeded for any category.** All 7 categories are `never synced`, so every data surface runs on a 14-track seed. Root cause is upstream of the worker: the Appwrite broker that owns the Spotify token answers **HTTP 402** (Appwrite project over quota), so `get_broker_token()` returns `None` and the worker has no credential. The failure is *not* surfaced to the user — the health surface only says "never synced". | `/ingest-health/banner` → 7 × "never synced"; `get_broker_token()` → `Appwrite token fetch returned HTTP 402`, `None` | S5 |
| A9 | **No live Spotify credential exists in this environment**, so no playback/playlist call can be *executed* here. The dev DB's `spotify_tokens` table is empty (`0 rows`) and `user_profiles` is empty. Every Spotify write path must therefore be built against a replaceable client and verified with a fake transport, and every UI gate must state the missing scope honestly rather than pretend. | `select count(*) from spotify_tokens` → 0; broker 402 | S2/S3 (tests), orchestrator (report) |
| A10 | **`track_features` is empty (0 rows)**, so any audio-feature radar must ship an honest empty state rather than a fabricated shape. | `select count(*) from track_features` → 0 | S2 |
| A11 | **Memory recall is invisible in the reply.** The injector prepends memories to the prompt but the SSE stream never says *which* memories were used, so "Hindsight shaped this answer" is an unverifiable claim. | `ai/routes.py:419-421` injects; no event carries the list | S4 (+S3 emits) |
| A12 | **No global client-side state store.** Every script keeps its own flags; a toggle in Settings cannot reach the shell, which is exactly why a persisted debug console has no home today. | `static/js/shell.js` 121 lines, no store; `localStorage` used ad-hoc in 3 templates | S1 |
| A13 | **`.env` `DATABASE_URL` is a dead Heroku DSN.** It is unused by the app (`cloud_provider=google`) but it is the first thing a new operator reads, and `psql "$DATABASE_URL"` times out. | `.env`; `config/settings.py:dsn_for` | S5 |
| A14 | **`GET /api/system/jobs` and `/api/system/status` are session-gated** (`401` from curl). Correct by design, but there is no documented way for an operator to read them headlessly — the QA lane needs a session cookie helper. | curl → `{"detail":"Unauthorized"}` | S6 |

### Proactive, high-impact improvements (not in the brief, added here)

1. **Live audio-feature radar in the Now Playing drawer** — energy / valence / danceability /
   acousticness / tempo drawn from `track_features`, with a stated empty state when the row is
   missing (A10). Cheap, and it turns the drawer into the "music OS" screen the brief describes.
2. **One-click mood queues on Discover** — *Late night · Focus · Commute · Gym* chips that call the
   existing `queue_curate` engine and push the result straight to the device as one queue.
3. **Smart session continuity** — remember the last surface, the last chat thread and the last
   playback context (`localStorage` + `/api/spotify/player/state`) and offer *Resume where you left
   off* on a cold start, instead of an empty dashboard.
4. **Optimistic transport with read-back reconciliation** — flip the play/pause glyph instantly,
   then correct it from the device's own state. Kills the "I pressed it and nothing happened" feel
   without ever showing a state the device did not report.
5. **Keyboard shortcuts (`space` play/pause, `←/→` seek 10 s, `s` shuffle, `r` repeat) with a
   cheat-sheet in Settings** — the fastest path to "this feels like a real player".
6. **Playlist quality card after generation** — track count, total duration, genre spread and a
   `Save to Spotify / Open in app` pair, so a created playlist is *finished* rather than a toast.

---

## 1 · Contracts the whole wave codes against

### 1.1 JSON player API (owner: S2 — `src/spotify_ai/api/player_api.py`)

```
GET  /api/spotify/player/state    → {available, is_playing, progress_ms, duration_ms,
                                     shuffle, repeat, device:{id,name,type,volume_percent,is_restricted}|null,
                                     devices:[…], track:{name,artist,album,uri,cover_url,spotify_id,duration_ms}|null,
                                     progress_percent, controls:[…], read_at, reason?}
GET  /api/spotify/player/devices  → {devices:[…], active_id, reason?}
POST /api/spotify/player/command  → body {action, uri?, context_uri?, position_ms?, volume_percent?,
                                          device_id?, shuffle?, repeat?, start_playing?}
     actions: play|pause|next|previous|seek|volume|transfer|queue|play_uri|shuffle|repeat
     → {ok, action, detail, agrees, state:{…}}
GET  /api/spotify/player/token    → {token, expires_at, scopes:[…], granted:{…}}   (SDK bootstrap)
POST /api/spotify/playlists       → body {name, description, track_uris[], is_public}
     → {ok, detail, playlist:{id, uri, url, name, description, track_count, duration_ms,
                              cover_urls:[…], tracks:[{name,artist,uri,duration_ms,cover_url}]}}
```

Gates, always stated, never silent: `403` measurably-missing scope (+ `missing_scopes`), `409` no
active Connect device, `503` no token at all. Every modify is followed by a **read-back**; a response
that claims "played" without a device report is a lie the API must not tell.

### 1.2 SSE additions (owner: S3 — `ai/routes.py`, `ai/handlers/`)

| event | payload |
|-------|---------|
| `playlist` | the card payload in 1.1 (`playlist` object) — renders the in-chat web-app card |
| `memory_used` | `{count, memories:[{id, text, category, confidence}]}` — drives the Hindsight pill |
| `player` | `{action, ok, state:{…}}` — drives the mini player after a chat transport command |

### 1.3 Root shell wiring (owner: orchestrator — `base.html` is **frozen** for sub-agents)

`base.html` loads, in this order: `css/player.css`, `css/debug.css`; deferred
`js/player.js`, `js/debug-console.js`, `js/memory-pill.js`, `js/chat-playlist-card.js`; and includes
`partials/_mini_player.html` + `partials/_debug_console.html` immediately before `{% block scripts %}`.
The header carries `#debug-toggle`. **No sub-agent edits `base.html`.**

### 1.4 File ownership (strict, non-overlapping)

| lane | owns |
|------|------|
| S1 Shell/Settings/Debug | `templates/settings.html`, `static/js/settings.js`, `static/css/settings.css`, `static/js/debug-console.js`, `static/css/debug.css`, `templates/partials/_debug_console.html`, `static/js/store.js` |
| S2 Player | `api/player_api.py`, `api/main.py`, `services/playback.py`, `services/spotify_scopes.py`, `static/js/player.js`, `static/css/player.css`, `templates/partials/_mini_player.html`, `templates/partials/_now_playing.html`, `templates/partials/_play_button.html`, `templates/library.html`, `templates/discover.html`, `templates/partials/_top_tracks.html`, `templates/partials/_similar_rows.html`, `templates/partials/_release_rows.html`, `templates/partials/_history_rows.html` |
| S3 Chat | `ai/handlers/playback_handler.py`, `ai/handlers/playlist_handler.py`, `ai/handlers/__init__.py`, `ai/intent_classifier.py`, `ai/router.py`, `ai/routes.py`, `services/playlist_creation.py`, `static/chat.js`, `static/js/chat-playlist-card.js`, `templates/chat.html`, `templates/partials/_chat_model.html`, `templates/partials/_playlist_card.html`, `static/css/chat.css` |
| S4 Hindsight | `templates/memory.html`, `static/js/memory.js`, `static/css/memory.css`, `static/js/memory-pill.js`, `templates/partials/_memory_pill.html`, `ai/memory/injector.py`, `ai/memory/retrieval.py` |
| S5 Errors/Ingest | `services/ingest_service.py`, `services/appwrite_broker.py`, `web/ingest_health_routes.py`, `api/system_routes.py`, `templates/settings.html` **(ingest section only — coordinate with S1)**, `scripts/qa.sh`, `.env.example` |
| S6 QA | `tests/e2e/test_player_playwright.py`, `tests/e2e/test_debug_console_playwright.py`, `tests/e2e/test_playlist_card_playwright.py`, `tests/e2e/conftest.py` additions only |

Shared-but-frozen for everyone: `base.html`, `css/design-tokens.css`, `css/components.css`,
`css/studio.css`, `templates/_macros.html`.

---

## 2 · Tasks

### Wave 1 — build (five lanes in parallel)

- [x] **S1-A** Settings hub: debug/verbose toggle (persisted in `localStorage` **and** the global
      store), Spotify scope table with re-consent CTA, ingest triggers, Hindsight rules, keyboard
      shortcut cheat-sheet, and the provider/model picker refined to a provider-tab layout.
- [x] **S1-B** Root-mounted Live Debug Console: draggable, collapsible, minimisable, pause/clear,
      filter tabs `All · API/Network · AI Intent & SQL · Spotify SDK · Hindsight · Errors`,
      survives route changes (mounted above the outlet, intercepts `fetch`/`EventSource`/SDK events),
      `window.HermesDebug.log(category, message, detail)` public API.
- [x] **S1-C** `static/js/store.js`: tiny observable store (`get/set/subscribe`) for
      `debugEnabled`, `player`, `model`, `surface`; `session continuity` (last surface + thread).
- [x] **S2-A** JSON player API + scopes upgrade + honest gates (+ unit tests, fake transport).
- [x] **S2-B** `_mini_player.html` + `js/player.js`: glass mini-player pinned above the tab bar,
      full-screen Now Playing drawer, seek/volume/shuffle/repeat/transfer, Web Playback SDK
      bootstrap with a stated reason when `streaming` is not granted, optimistic + read-back.
- [x] **S2-C** `_play_button.html` macro with ▶/⏸ + ➕ queue, wired into every card/row surface.
- [x] **S2-D** Audio-feature radar inside the drawer (honest empty state).
- [x] **S3-A** `control_playback` + `create_spotify_playlist` + `find_tracks` tools; intents
      `playback_control` / `create_playlist`; handlers that execute for real.
- [x] **S3-B** In-chat playlist web-app card + full-screen viewer modal + `spotify:` deep link.
- [x] **S3-C** Searchable model picker (search bar + provider tabs + 1-click switch), spring
      animations, tool-progress pills (`🎵 Creating Spotify playlist…`, `🧠 Recalling N memories…`).
- [x] **S4-A** Hindsight 2.0 cards: collapsed glass cards, fixed timestamp badges,
      sentiment/confidence **rings**, category pills, inline drawer for Edit/Retire/Delete.
- [x] **S4-B** `🧠 Hindsight Active (N memories used)` pill on replies + popover listing the exact
      memories, fed by the `memory_used` SSE event.
- [x] **S4-C** Playback-session extraction: derive behavioural insights from what was played.
- [x] **S5-A** Ingest truth: surface the broker's 402 as `last_error`, make *Sync now* report the
      real reason, and stop calling an unauthenticated rail "stale data" without saying why.
- [x] **S5-B** Runtime model-test repair (`/api/system/llm/test`) + `.env`/`DATABASE_URL` hygiene.
- [x] **S5-C** Mood queue chips on Discover + playlist quality summary.

### Wave 2 — verify

- [x] **S6** Playwright at 390×844 and 1440×900: toggle the console in Settings, walk every tab and
      assert it is still open and still streaming; drive play/pause; create a playlist in chat and
      open the card + viewer.
- [x] **Orch** `ruff` + env-pinned pytest target suites + zero-new-regression diff vs `HEAD`.
- [x] **C** Independent critic gate **>= 8.5/10**, evidence per rubric category.

### Wave 4 — Mobile & Android Web Browser + Backend Excellence

- [x] **M1** Android virtual keyboard & `visualViewport` resilience on `/chat` (`chat.js` + `chat.css`).
- [x] **M2** Android OS `navigator.mediaSession` lock-screen & notification shade transport controls (`player.js`).
- [x] **M3** Android PWA Web Share Target (`manifest.webmanifest`) + `/chat` query pre-seeding + native mobile Share action on in-chat playlist cards (`_playlist_card.html`, `chat-playlist-card.js`).
- [x] **M4** Mobile touch swipe gestures (`#mini-player` swipe-up → open drawer, `#player-drawer` swipe-down → close drawer) & Android pull-to-refresh `overscroll-behavior` protection (`player.js`, `player.css`, `chat.css`).
- [x] **M5** Backend `ETag` / `304 Not Modified` conditional responses on `GET /api/spotify/player/state` & `GET /api/spotify/player/devices` (`player_api.py`) + client `If-None-Match`, in-flight poll deduplication, and `navigator.connection` Save-Data / slow-radio adaptive polling (`player.js`).
- [x] **M6** Wave 4 unit + Playwright 390×844 mobile browser E2E verification + AWS `13.61.87.11` deployment.

### Wave 5 — Full-Stack Overhaul & Mobile PWA Transformation (Tracks R1–R7)

- [x] **R0** Campaign bootstrap, ledger initialization, and 10-minute Telegram heartbeat daemon (`scripts/heartbeat_progress.sh`).
- [x] **R1** Infrastructure & Ingest: CORS web origin normalization, Nginx `proxy_buffering off` for SSE, Spotify OAuth callback alignment, ingest resilience with `POST /api/ingest/sync-now`, and multi-provider model routing across 5 providers (14 models).
- [x] **R2** Mobile PWA & 60fps Motion: Installable PWA manifest & Service Worker v7 offline caching, viewport layout ergonomics (100dvh, safe area, no horizontal overflow), hardware-accelerated spring animations, sliding pill indicator, and bottom sheet drawers.
- [x] **R3** Dashboard Bento & Data Views: 2-column mobile Bento KPI grid with count-ups, Top Artists SQL CTE deduplication (eliminating duplicate artist rows), full-width background progress bars, and Discover novelty/diversity real-time re-ranking.
- [x] **R4** Memory & Hindsight: Automated memory synthesis pipeline (`POST /api/hindsight/synthesize`), 3-segment You tab (Timeline, Hindsight Insights, Raw Memory Vault), collapsed read-only cards with bottom-sheet editor modal (#memory-editor-sheet), and fixed timestamp/sentiment spacing.
- [x] **R5** Chat AI & Live Player: Searchable Model Picker bottom sheet with Active Model Pill, track card chat context injection with quote normalization and fuzzy search, live Spotify transport controls, playable playlist mini-app cards, and persistent floating debug console drawer.
- [x] **R6** Quality & Critic Verification: Playwright multi-viewport verification suite across mobile (390×844) and desktop (1440×900), adversarial critic evaluation achieving **9.0/10** with ZERO blockers (`CRITIC_REPORT.md`).
- [x] **R7** Deployment & Closeout: AWS EC2 (`13.61.87.11`) production deployment, live HTTPS endpoint verification on `https://spotrecap.cloud/`, and 100% handover documentation (`HANDOVER_REPORT.md`).


---

## 3 · What "100%" means for this campaign (the finish line, stated up front)

A task is only checked when the evidence exists, not when the code exists:

1. **Every command path answers for real.** A chat turn for *pause*, *play <track> by <artist>*,
   *queue <track>*, and *make <vibe> playlist* each emit their SSE events and either act on Spotify or
   refuse with a named reason (`no_token`, `missing_scope`, `no_device`, `track_not_found`). Verified by
   live `POST /api/chat/query` transcripts, not by reading code.
2. **The play system is persistent and honest.** The bar above the chat composer renders on `/chat` and
   in the sheet, paints only what `/api/spotify/player/state` reported, and shows the connection gate
   when there is no token. Verified by DOM bounding boxes + the state it renders.
3. **PWA installability measured.** Manifest parses, every icon/screenshot 200, `/sw.js` served from
   the root with `Service-Worker-Allowed: /`, install prompt wired to `beforeinstallprompt`, zero
   horizontal overflow at 390×844 across every tab.
4. **Spotify sign-in is a real flow.** `/api/spotify/login` returns a 302 to `accounts.spotify.com`
   carrying client id, PKCE S256 challenge, state, the full scope set and a sanitized `next`; the
   callback validates state, stores account + scopes, issues the app session, and `/api/spotify/connection`
   reports `connected/account/scopes/expires/needs_reauth` — or the exact blocker.
5. **No new regressions.** The repo's failure identity (file::test) is compared against the pristine
   `HEAD` baseline; the campaign adds zero new failures and documents every remaining one as
   environment-caused with the reason.
6. **The critic gate passes on the tip.** An independent sub-agent scores the rendered app against
   `docs/UI_RUBRIC.md` at 390×844 and 1440×900 and returns **>= 8.5/10**, with each claim traceable to
   a measurement it took itself.

Known, honest blockers that 100% does **not** pretend to solve: there is no live Spotify credential in
this environment (broker HTTP 402, empty `spotify_tokens`), and `SPOTIFY_REDIRECT_URI` still names the
broker's callback — so a human must register this app's callback in the Spotify dashboard before a real
consent completes. Both are stated in the UI and in the final report rather than papered over.

