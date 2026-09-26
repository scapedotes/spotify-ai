# Personalization plan — 2026-09-26

Goal: a fully personalized Spotify app that (a) keeps ingesting what I listen to and
like, (b) gives deep insight into 17 years of history, (c) runs a deeply embedded LLM
chat over that data, and (d) proactively and continuously learns my taste in several
independent ways.

## Verified baseline (measured live, 2026-09-26)

Data layer — Cloud SQL `spotify-ai-db` (Postgres 17.11 + pgvector 0.8.5), 18 tables:

| thing | value |
|---|---|
| listening_history | 271,563 plays, 2009-02-17 → 2026-07-14 (8,394.7 h) |
| tracks / artists / albums | 79,909 / 17,698 / 41,755 |
| track_features | 79,560 (99.56% of catalog, 99.70% of plays) |
| saved_tracks (Liked Songs) | 7,807 |
| saved_albums / followed_artists / followed_users | 3,740 / 93 / 9 |
| user_playlists / playlist_tracks | 791 / 271,436 |
| matviews | daily_listening, artist_affinity, hourly_patterns, platform_usage |
| EMPTY | conversation_memory, semantic_vibe_vectors, cultural_references, enrichment_jobs, user_profiles, spotify_tokens, pkce_states |
| vector dims | memory 768 (bge-base-en-v1.5), vibe 128, feature 12 |

App — `/home/hoffe/repos/my-repo` @ `269036b` (clean, in sync with origin):
125 source files / 12 modules / 13 intents / 51 API paths / 12 pages + 9 HTMX partials /
76 test files / 25 scripts.

Live rails: cloud-sql-proxy :5432 up. uvicorn :8765 is serving the **archive** repo
(`/home/hoffe/repos/spotify-ai`) — must be switched to my-repo. LiteLLM :8000 up (33
models incl. `gemini-*-proxy` 33-key pool and `vertex-gemini-*`); project default
`proxy_endpoint` points at dead :4000, which is why chat streams nothing.

Spotify: Appwrite broker `auth.lunaclone.me` holds a valid, refreshing token for
account `willexmen` with scopes user-library-read/modify, user-read-recently-played,
user-top-read, playlist-*, user-follow-read. `/v1/me`, `/v1/me/player/recently-played`,
`/v1/me/tracks` all answer 200. `/v1/audio-features` is still 403 (Spotify policy).

## Decisions

1. **Chat LLM rail = Vertex AI native** (`google_vertexai`, model `gemini-3.7-flash`),
   with **opencode-go** (`https://opencode.ai/zen/go/v1`, OpenAI-compatible) as the
   failover provider. LiteLLM is *not* in the chat path.
2. **Background/learning rail = LiteLLM :8000** rotating Gemini key pool
   (`gemini-flash-proxy` / `gemini-proxy-lite`) for enrichment, vibe vectors, memory
   extraction, taste narratives and digests — cheap, high-volume, non-interactive.
3. **No BigQuery.** Cloud SQL Postgres + pgvector + materialized views answers every
   question at this scale (271k rows / 220 MB) with transactional writes and HNSW
   index support. BigQuery would add a sync pipeline and cost for zero gain; revisit
   only if a second data source or >100M rows appears.
4. **Continuous ingest is a first-class subsystem** (not a manual script): in-app
   scheduler + Cloud Run Jobs later, idempotent upserts, matview refresh after each run.
5. **Learning is multi-signal and versioned**: explicit feedback, implicit signals
   (skips, repeats, reason_start/reason_end), time context, semantic vibe, chat memory
   and taste snapshots over time — recomputed nightly, never destructively.

## Phases

### P0 — unblock (this session)
- E1 LLM rails: settings for chat (vertex) + background (litellm), opencode-go
  OpenAI-compatible provider, .env wiring, connectivity verification both rails.
- E2 Serve my-repo on :8765, verify pages + SSE chat answer end-to-end.
- E3 Spotify token bridge (broker → DB mirror + broker-aware sync); real
  recently-played sync writes rows; matviews refreshed.
- E4 Migrations + models: app_feedback, chat_sessions, chat_messages, taste_profiles,
  taste_snapshots, learning_runs, artists.genres.
- E5 Chat core: turn persistence, tool transparency, session list, memory extraction
  actually writing conversation_memory.

### P1 — the learning loop
- F1 Continuous ingest jobs (recently-played 15 m, liked songs 30 m, library 6 h,
  top artists/tracks daily).
- F2 Taste engine: feature-preference vector, artist/genre affinity, skip penalty,
  recency decay, time-of-day context; nightly recompute + snapshots + drift.
- F3 Recommendations re-ranked by the learned profile, with rationale + feedback loop.
- F4 Enrichment: vibe vectors, lyrics sentiment, cultural scrapers, artist genres.

### P2 — insight + proactive
- G1 Streak calendar, taste drift analyzer, mood journey, session analytics, semantic
  vibe search.
- G2 UI: memory browser wiring, real genre charts, chat polish, live dashboard.
- G3 Weekly digest, insight notifications (Telegram), taste-story narrative refresh.

### P3 — production
- H1 Cloud Run + Jobs + Scheduler + Secret Manager, SSE 3600 s, IAP.
- H2 Tests, CI green, docs/ROADMAP rewrite.
