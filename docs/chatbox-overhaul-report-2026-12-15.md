# Chatbox Overhaul & Spotify Quota Hardening — 2026-12-15

## 1. Spotify quota investigation (CloakBrowser + code)

**Why zero playlists created still hit Spotify 429 / QUOTA_EXCEEDED**

Spotify's Personal (Development Mode) Web API quota is *request-based and app-wide* —
it is not a playlist-creation allowance. Inspecting the live developer dashboard for
app `spotifyaitrack` (client id `dcc2df...`) in the CloakBrowser profile showed:

- **70,211 Web API requests in the last 7 days** (~10k/day).
- Breakdown from the Metrics tab (Dec 7–13, 2026):
  - `/v1/playlists/<playlist-id>/tracks` — **~5,000 requests/day**
  - `/v1/me/tracks` — **~4,200 requests/day**
  - `/v1/artists/<artist-id>/albums` — **~340 requests/day**
  - All other endpoints — **~300 requests/day**

The quota was consumed by background ingest **reads**, not playlist writes:
playlist track fetches, liked-songs pagination, and release polling.

**Code root causes found and fixed**

- `SpotifyIngestService._get` bypassed the shared rate limiter (`spotify_rate_limit.py`):
  no shared pacing, no `QUOTA_EXCEEDED` body detection, retried 429 up to 4 times with
  sleeps up to 300 s even for a daily quota ban, and never tripped the global quota
  breaker.
- `due_sources` retried any failed source every 300 s, so a quota-exhausted run kept
  hammering Spotify.
- `sync_playlists` read `PlaylistTrack.position` from the DB for every playlist *before*
  the `snapshot_id` delta skip; unchanged playlists now skip both the DB read and the
  `/playlists/{id}/tracks` request.
- Liked-songs pagination now early-stops on the first page with zero new saves
  (incremental early-stop; already present on this branch and preserved).
- `audio_feature_service` and `spotify_sync` now use the shared pacing/quota guard and
  never swallow `QUOTA_EXCEEDED` into empty results or retry it.
- Added in-process Spotify call accounting (`spotify_call_stats()`) for diagnostics.
- New safety: while the `QUOTA_EXCEEDED` breaker is active, ingest makes **zero** HTTP
  calls and `due_sources` returns `[]`.

**Quota extension application**

The CloakBrowser dashboard page `Business & Scope Applications` states:

> "The quota extension application has been replaced by the Business application."

History shows a draft Quota Extension (Jul 2024) and an earlier rejected request
(Nov 2023). Business access now requires a **registered business**, business
verification, and an app review (`https://developer.spotify.com/business/apply`).
No new developer accounts were created to rotate around the quota: creating multiple
accounts to evade Spotify's quota would violate the Spotify Developer Terms. The
existing app already has the correct redirect URIs configured, including
`https://auth.lunaclone.me/callback` and `https://spotrecap.cloud/api/spotify/callback`.

**Action still needed**: deploy this branch to production and re-check Metrics — the
observed 70k/week burn was before these fixes reached production.

## 2. Chatbox overhaul

- **Default landing page**: `GET /` now renders the chat surface (onboarding gate still
  applies first run); the analytics dashboard lives at `/dashboard`. Sidebar, tab bar,
  PWA shell destinations, and page tests updated.
- **Dynamic per-turn suggestions & insights**:
  - `GET /api/chat/suggestions` accepts `exclude` (JSON array / newline / pipe /
    comma queries) and never repeats recently shown chips.
  - Returns grounded `insights` (`{text, kind, query?}`) derived from real listening
    facts, conversation state, and memories.
  - After every completed reply the UI requests `llm=1` follow-ups with the `exclude`
    list; overlapping refreshes are queued with sequence counters so the LLM pass is
    never dropped and stale responses cannot overwrite newer ones.
  - Welcome starters render deterministically then upgrade asynchronously with `llm=1`.
  - Insight strips are rendered on page and sheet; clickable insights send the query.
  - Hindsight recall is used (bounded 1.5 s, best-effort) to ground insights/chips.
  - Listening facts are short-TTL cached in-process; the rediscovery count uses an
    `EXISTS` anti-join instead of `NOT IN`.
- **Stays alive while talking**:
  - UI retries automatically up to twice when a network failure happens before any SSE
    byte arrives; a dropped stream after partial text keeps the partial answer and
    offers Retry instead of deleting the bubble.
  - Composer drafts persist per thread in `localStorage` and restore on reload/thread
    switch.
  - Server SSE heartbeat (existing 15 s) + client stall watchdog remain active.
- **Prompt & learning**:
  - System prompt profiles tightened (token-efficient rules, explicit delegation by tool
    type, automatic post-turn learning guidance instead of routine save calls).
  - Existing post-turn `MemoryExtractor` runs in background after every turn and writes
    through `HindsightMemoryStore` (mirrored to Hindsight).
- **Performance**: fewer suggestion DB queries via cached global listening facts, shorter
  bounded LLM suggestion timeout (5 s), non-blocking suggestion refresh after replies.

## 3. Verification

- `ruff format` / `ruff check` on all changed files: clean.
- Targeted suite covering changed areas: **964 passed, 12 skipped** (chat suggestions/UI,
  Spotify rate limit/ingest/sync/audio features, web pages, onboarding, PWA, navigation,
  accessibility, design tokens).
- Full offline suite was also run; failures seen are pre-existing environment/DB-dependent
  tests (Postgres authentication unavailable in this environment, optional cloud deps,
  and unrelated pre-existing branch tests), not caused by these changes.
