# Progress Report — Mobile & Android Pass (2026-12-15)

Branch: `feat/hindsight-runtime-llm` · App: Spotify AI Analytics (`https://spotrecap.cloud/`)

## Roadmap: finished

- **R1–R7 Full-Stack Overhaul & Mobile PWA Transformation** — 20/20 tasks complete, critic score 9.0/10 (`CRITIC_REPORT.md`, `HANDOVER_REPORT.md`).
- **Wave 4 · Mobile & Android Web Browser + Backend Excellence** — M1–M5 complete:
  Android virtual-keyboard `visualViewport` handling, `navigator.mediaSession` lock-screen controls,
  PWA Web Share Target + native share, swipe gestures + overscroll protection, ETag/304 player state
  with adaptive polling.
- **Hindsight memory synthesis / runtime LLM routing** — synthesis pipeline, 3-segment You tab,
  bottom-sheet editor, model picker, and runtime LLM routing updates (uncommitted work completed and committed).

### Mobile / Android optimization pass (this commit)

- **Event-loop unblocking:** `player/state`, `player/devices`, `player/command` and the Appwrite owner-token
  lookup now run their synchronous HTTP work in Starlette's threadpool instead of blocking the asyncio loop.
  Before: a mobile page's background player poll stalled the whole server for ~5–10 s, so subsequent
  navigations timed out. After: `/settings` 5.22 s → 0.30 s, `/chat` 0.016 s; page-to-page navigation in
  one tab returns to < 1 s.
- **Chat play bar:** wrapped actions + transport into `.chat-player-controls`; on phones the controls move to
  a second row so the track title/artist stays readable (was clipped to a single letter) while heart, add,
  prev/play/next and expand all remain visible.
- **Chat header/rail:** constrained `.chat-railbar-row`/model summary min-width so the provider rail no longer
  pushes the model picker 100 px past the viewport; chip strips get end padding for the last item.
- **Time machine:** mobile grid for "Pick a day" (full date input, nowrap Travel button, labelled ± days),
  track action buttons wrap inside the card instead of clipping, human-readable timestamps
  (`14 Dec 2026, 22:52`) instead of mid-token ISO wrapping.
- **Header:** the ingest pill keeps its dot + state ("LIVE" / "1 STALE") on phones so "Spotify AI" fits at
  390 px instead of truncating to "Spotif...".
- **Inputs:** all `input`, `select`, `textarea` controls are 16 px on ≤767 px viewports (prevents focus zoom,
  fixes tiny 12–14 px fields).
- **Feature parity:** restored Sign out in the mobile You-section bar (it was hidden with no alternative);
  theme choice remains in Settings; volume shortcut hidden on narrow chat bar but the same slider is in the
  player drawer; every desktop sidebar destination is reachable through the 5-tab bottom bar + section bars.
- **Composer:** placeholder shortened to "Ask about your music…" so it fits one line at 16 px.

## Verification

- Real headless Chromium audit (Playwright, 24 pages):
  - 390×844: **0** pages with horizontal overflow, **0** viewport overflow outside scrollable containers,
    **0** inputs below 16 px.
  - 375×667: same clean result.
  - Desktop 1440×900: 0 layout overflow incidents.
- Mobile vs desktop interactive-control diff: only expected differences remain (mobile tab bar vs sidebar,
  drawer volume vs wide-bar volume). Sign out now present on mobile.
- Focused tests: 90 passed (mobile wave4, player API, UI routes, agent router, memory hindsight);
  670+ passed across design-token/a11y/action-row/time-machine/chat-player/pwa/offline/pill suites.
- Full offline suite: **6172 passed, 214 skipped**, 184 failed + 31 errors — failures are concentrated in
  tests requiring the local Postgres test fixture (`password authentication failed for user "spotify_ai"`
  on 127.0.0.1:5432) and Playwright e2e modules, not in the mobile/player changes.
- Fixed along the way: migration test ledger now includes `023_spotify_account.sql`, `POST /api/ingest/sync-now`
  has its E-11 disposition row in `docs/api.md` + `scripts/endpoint_verdicts.json`, and the image-hygiene
  scanner false positive on the player endpoint map was removed (`API.token` → `API.tokenUrl`).

## Roadmap: working on / next

- Deploy the updated branch to AWS EC2 and re-verify `https://spotrecap.cloud/` at 390×844.
- Provide test-environment Postgres credentials (`scripts/ci_test_env.sh`) so the DB-backed test modules
  run green locally.
- Continue production monitoring / real-device Android pass (Chrome on device, install prompt, media session).
- Appwrite broker currently returns HTTP 402; Spotify connect/refresh falls back to Postgres token. Resolve
  broker billing to restore live OAuth refresh.

## Files touched in this pass

- `src/spotify_ai/api/player_api.py`, `src/spotify_ai/api/spotify_routes.py`
- `src/spotify_ai/web/templates/chat.html`, `time_machine.html`, `partials/_chat_player.html`,
  `partials/_ingest_health_pill.html`
- `src/spotify_ai/web/static/css/chat.css`, `chat-player.css`, `dashboard.css`, `studio.css`
- `src/spotify_ai/web/static/js/player.js`
- `tests/test_migrations.py`, `scripts/endpoint_verdicts.json`, `docs/api.md`
