# Caching strategy (roadmap I-10)

Restores v2's E-2 (*name every cache, its TTL and its invalidation path;
invalidate on write*) and U-7 (*the dashboard's live refresh must be honest*).
One page states every cache this app keeps, how long it lives, and what throws
it away — so "the dashboard is showing a stale number" is a lookup, not a
debugging session.

The **process-cache table below is generated from
[`src/spotify_ai/caching.py`](../src/spotify_ai/caching.py)**, which is the
machine-readable registry; `tests/test_caching_strategy.py` fails if the two
disagree. Edit the registry and this table together.

Terms used below:

- **Derived** — the cached value is computed from database rows, so a write can
  make it wrong. Those caches are cleared by `invalidate_on_write()`.
- **Content-addressed / structural** — the cached value is a pure function of
  something that is not the database (an input string, a class table, a
  stylesheet). A database write cannot make it wrong; its lifetime is the thing
  that owns it.

---

## Process caches

| Cache | Holds | TTL | Invalidated by |
| --- | --- | --- | --- |
| `analytics.query` | `AnalyticsService` aggregates — totals, top artists/tracks, genres, daily trend, stats home, mood map, heatmap. Keyed by method + bound params + data anchor. | 300 s (5 min) | global_query_cache.clear() — invalidate_on_write() from every writer, POST /api/system/cache/flush, POST /dashboard/refresh |
| `ai.tolerance` | Per-session recommendation tolerance (reads `listening_history` skip rate and variety). | 300 s (5 min) | _invalidate_cache() — invalidate_on_write() from every writer |
| `config.data_anchor` | `MAX(ts)` of `listening_history`, memoised per DSN — it is what "last 30 days" is relative to. | process lifetime (no expiry; one indexed MAX(ts) probe per DSN) | _derived_anchor_cached.cache_clear() — invalidate_on_write() from every writer |
| `ai.embedding` | Embedding vectors, keyed by the SHA-256 of the input text. | instance lifetime (no expiry; keyed by the SHA-256 of the input text) | EmbeddingService.clear_cache(); otherwise it dies with the instance |
| `ai.router.handlers` | One intent handler per classified intent, lazily constructed. | instance lifetime (no expiry) | dies with its Router instance; handlers hold only a stateless LLM client, so there is nothing to clear |
| `web.covers.tokens` | The `--token: value` declarations of the token stylesheet, read once per process. | process lifetime (no expiry; lru_cache maxsize=1) | _tokens.cache_clear() via invalidate_all(); changes only when the deployed stylesheet changes |

### What a write must invalidate

`invalidate_on_write(reason)` drops the three **derived** caches —
`analytics.query`, `ai.tolerance` and `config.data_anchor` — and bumps the data
generation. It is called from:

| Writer | Where | Guard |
| --- | --- | --- |
| `SpotifyIngestService.sync_recently_played` | new plays land in `listening_history` | only when `inserted > 0` |
| `SpotifyIngestService.sync_liked_songs` | `saved_tracks` + `app_feedback` save signals | only when `inserted > 0` |
| `SpotifyIngestService.sync_playlists` | `user_playlists`, `playlist_tracks` | only when a playlist or membership was added |
| `SpotifyIngestService.sync_followed_artists` | `followed_artists` | only when `added > 0` |
| `SpotifyIngestService.sync_artist_genres` | `artists.genres` — this is what `genre_distribution` reads | only when `updated > 0` |
| `EnrichmentPipeline.run_all` | lyrics, cultural tags, vibe vectors, audio features, track stats | only when the run changed at least one field |
| `TrackStatsService.backfill` | `tracks.album_completion_rate`, `tracks.historical_skip_ratio` | only when `total_updated > 0` |
| `AudioFeatureGapJob.run` | `track_features` | only when a batch committed |

`sync_top_items` deliberately does **not** invalidate: it writes only its own
`sync_state` and `learning_runs` records, and no cached reader selects from
either. Invalidating there would clear a warm cache for nothing.

The **guard is the point.** Called unconditionally, invalidation fires on every
scheduled poll and turns each refresh into a full recompute — the cold-start
generator A-13 names. A poll that changed nothing must not clear anything.

## Client-side caches

These are not cleared by the server; they are listed so the picture is complete.

| Cache | Holds | TTL | Invalidated by |
| --- | --- | --- | --- |
| Browser cover SVG | `/library/covers/{id}` (deterministic SVG). Response carries `Cache-Control: private, max-age=86400` and an `ETag` seeded from the playlist id + name, so a renamed playlist revalidates. | 86400 s (24 h) | the ETag changes when the name changes; a hard reload bypasses it |
| Browser HTML | Pages and HTMX fragments. `/` is served `Cache-Control: no-cache` (revalidate), specifically so a service-worker bump ships. | revalidate every request | `no-cache` — the browser revalidates |
| Service worker | `sw.js` itself. Served `no-cache` so a version bump is picked up on the next visit. | revalidate every request | `no-cache` on `/sw.js` |

## The dashboard's refresh

The dashboard's problem before I-10: the stats bar polls `/dashboard/stats-bar`
every 30 s, but the endpoint serves a **300 s** analytics cache — so the UI
implied a liveness it did not have, and could redraw a five-minute-old number
as if it were new. The button made it worse: `window.location.reload()`
re-read the same warm cache.

The fix has three parts, and none of them is "poll harder":

1. **Real invalidation.** [The table above](#what-a-write-must-invalidate) — a
   write that changed a row clears what that row fed. The next poll, at most one
   30 s cycle later, recomputes. That is what U-7 asks for: *a number that
   changes in the DB updates on the dashboard within one refresh cycle.*
2. **A poll shorter than the cache it reads, and no shorter.** The poll stays at
   30 s, well inside the 300 s TTL, and an unchanged poll is a cache hit, so it
   costs no database work. It does not invalidate on read — that would reinstate
   the cold-start generator.
3. **The dashboard states its own refresh time and the data generation.** The
   stats-bar fragment carries `Last refreshed <HH:MM:SS> UTC · revision <n>`,
   where `<n>` is `data_generation()`. A revision that has not moved since a
   write is visible as such instead of being smuggled in as "live".

The header's refresh button is no longer a page reload: it `POST`s to
`/dashboard/refresh`, which invalidates the derived caches and then redirects
back to a freshly computed dashboard (`HX-Redirect: /`). A refresh that cannot
change the number is not a refresh.
