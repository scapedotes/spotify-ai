# Personalization & learning loop

How the platform learns a listener, explains itself, and improves from feedback.
Everything in this document is measured from the live Cloud SQL database
(`spotify-ai-db`, database `spotify`) rather than estimated; the numbers are the
state at the time of writing and the queries that produce them are listed at the
end.

## 1. The two rails

Two LLM rails exist so that bulk work never competes with the interface:

| Rail | Provider | Used by |
|------|----------|---------|
| **chat** | `google_genai` (modern `google-genai` SDK, Vertex `gemini-3.7-flash`, thinking-token floor) | `/api/chat/*`, intent handlers, taste narration |
| **background** | `openai_compatible` → LiteLLM `:8000` (`gemini-flash-proxy`, 33-key rotating pool) | enrichment, vibe vectors, lyric sentiment, compatibility, memory extraction |
| **fallback** | `openai_compatible` → OpenCode Go (needs the `x-opencode-session` header) | chat rail failover |

`LLMClient(rail=...)` plus `build_background_client()` is the whole mechanism;
`settings.get_llm_config(rail)` resolves endpoint, key and model per rail.
LiteLLM is deliberately *not* in the interactive path.

## 2. Continuous ingest

`services/ingest_service.py` keeps the database current without human action.
Each job is idempotent, records a cursor in `sync_state` and an audit row in
`learning_runs`:

| Job | Interval | What it syncs |
|-----|----------|---------------|
| `recently_played` | 15 min | new plays into `listening_history` |
| `liked_songs` | 30 min | saved tracks (also a positive taste signal) |
| `playlists` / `followed_artists` | 6 h | library structure |
| `top_items` | daily | Spotify top artists/tracks |
| `artist_genres` | 6 h | Spotify genres → `artists.genres` |

Imported history carries synthetic `local:artist:<hash>` URIs that no Spotify
endpoint accepts, so genre sync resolves each artist's real ID by name once and
caches it in `artists.spotify_id`. Genre sync is play-weighted with a
`min_plays` floor: an 80k-track library is mostly one-play long tail and each
lookup costs an API call.

`services/learning_scheduler.py` runs ingest → enrich → taste → snapshots on
their own timers (`LEARNING_SCHEDULER_ENABLED=true`), one `learning_runs` row
per execution.

## 3. The taste model

`services/taste_engine.py` aggregates four evidence streams into a versioned
`taste_profiles` row:

* **listening history** with an exponential recency decay (half-life 180 days);
* **audio features** (12-d vector) → per-feature mean, spread and normalised
  slot, plus the mood quadrant mix (happy/calm/intense/melancholy);
* **explicit feedback** from `app_feedback` (like/save/repeat positive;
  skip/dislike/remove negative), which also scales the play weight;
* **context** — hour-of-day and platform patterns, novelty rate, artist
  diversity.

Profile versions accumulate (`v6` at the time of writing, confidence ≈ 1.00 over
42,950 plays / 1,290 h across 5,130 artists) and each period also produces a
`taste_snapshots` row with a drift score, so "your taste moved" is a measured
number (18 periods, mean drift 0.0208).

## 4. Recommendations and the feedback loop

`services/recommend_service.py` exposes `GET /api/recommend/for-you`:

* the shortlist comes from the HNSW cosine index on
  `track_features.feature_vector_norm` (the normalised twin of the feature
  vector — in raw space every pair scored ~1.000 because loudness and tempo
  dominate the magnitude, which made the ranking meaningless);
* the final score blends spread-weighted acoustic distance (0.7), artist
  affinity (0.2), genre affinity (0.1) and explicit feedback (±0.2);
* two lanes share that score — **new ground** (mostly never played) and
  **familiar** (re-listens from top-affinity artists untouched for 30 days),
  deduped by (artist, title) and capped at two per artist;
* every pick carries an explanation composed from the measured signals
  ("It lands on darkwave and cold wave — genres that already carry the most
  weight in your listening; you have never played it").

**The loop closes immediately.** A 👎 recorded at `POST /api/recommend/feedback`
excludes that track from the next ranking and adds a negative term for its
artist, and the response reports what changed ("that track stays out of your
picks; the artist still nets +0.5 across 2 signals"). No waiting for the nightly
recompute.

## 5. Insights

`services/insight_service.py` + `/api/insights/*`:

* **mood journey** — per-month valence/energy shares with the dominant quadrant
  (June 2026: 45% intense; July flips to 44% happy);
* **sessions** — gaps-and-islands with a 30-minute threshold: count, average
  length, total hours, busiest starting hour, longest session, and the tracks
  that usually open one (28 sessions / 90 days, avg 41.8 min, 15.6 tracks);
* **drift** — the stored drift series oldest-first with its peak period;
* **vibe search** — free text embedded into the same 128-d space the tracks
  live in, ordered by cosine distance, so "sunrise optimism" finds
  *Biking — Frank Ocean* (0.54) without sharing a word with the query.

## 6. Enrichment that actually writes

`enrichment/pipeline.py` (mode `all|lyrics|cultural|vibe|scraper|stats|audio`):

* **vibe vectors** — 128-d semantic embeddings in `semantic_vibe_vectors`;
* **lyric sentiment** — Genius when a key is configured, otherwise the keyless
  lyrics.ovh path, scored by the LLM with a VADER → TextBlob → neutral chain;
* **cultural tags** — NewsAPI/Discogs signals into `tracks.cultural_relevance_tags`;
* **scrapers** — Pitchfork/Billboard feeds matched against the listener's own
  artists into `cultural_references`.

Two rules the code now enforces: an enrichment pass that cannot reach its source
reports an error and stores **nothing** (the older code wrote sample chart
entries on outage, which is indistinguishable from scraped data afterwards), and
the work list is ordered by play count with a `min_plays` floor, because each
track costs an LLM call.

## 7. Decisions recorded

1. **Chat rail is Vertex-native `google-genai`; LiteLLM serves the background
   rail.** The deprecated `vertexai.generative_models` path warns of removal
   after 2026-06-24 and the modern SDK is the supported one for Gemini 3.x
   thinking models.
2. **No BigQuery.** Cloud SQL Postgres 17 + pgvector + four materialized views
   answer every analytics question this project has at ~220 MB and 271k plays.
   BigQuery would add a sync pipeline, a second copy of the data and per-query
   cost for no capability that is currently missing. Decision: **skip**.
   Revisit only if row counts move into the hundreds of millions or if
   cross-source joins appear that Postgres cannot serve.
3. **Feature-vector normalisation is mandatory** for candidate search
   (migration `011`); raw-space cosine is degenerate.
4. **Artist IDs are resolved once** (migration `012`) instead of per play.
5. **Enrichment is play-weighted**, not library-wide.
6. **Explicit feedback outranks inference**: it is applied in the ranker
   directly, not only in the nightly profile.

## 8. Measured state

```
plays 271,613        tracks 79,996        features 79,560
artists with genres 2,213 (and rising)     base tables 25
vibe vectors 24      lyric sentiment 6     cultural tags 4     references 1
taste profiles 6     snapshots 18          learning runs 51
app_feedback 121     chat sessions 2       chat messages 4
conversation_memory 5 (category + sentiment populated)
```

## 9. Queries used

```sql
SELECT count(*) FROM listening_history;
SELECT count(*) FROM artists WHERE genres <> '[]'::jsonb;
SELECT count(*) FROM semantic_vibe_vectors;
SELECT version, confidence, sample_plays FROM taste_profiles ORDER BY version DESC LIMIT 1;
SELECT period_start, drift_score FROM taste_snapshots ORDER BY period_start DESC LIMIT 5;
```

```bash
curl -s -H 'Sec-Fetch-Site: same-origin' 'http://127.0.0.1:8765/api/recommend/for-you?limit=8'
curl -s -H 'Sec-Fetch-Site: same-origin' 'http://127.0.0.1:8765/api/insights/sessions?days=90'
curl -s -H 'Sec-Fetch-Site: same-origin' 'http://127.0.0.1:8765/api/taste/profile'
```
