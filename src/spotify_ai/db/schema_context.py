"""Database schema context for LLM query generation.

Provides ``get_schema_context()`` which returns the full schema as a DDL-like
string, tailored for inclusion in LLM system prompts so the model can generate
accurate PostgreSQL queries against the Spotify analytics database.
"""


def get_schema_context() -> str:
    """Return a DDL description of the Spotify analytics database.

    This string is designed to be inserted into an LLM system prompt so the
    model understands the full schema, relationships, materialised views, and
    query-writing conventions.

    Returns:
        A multi-line string describing every table, column, data type,
        relationship, and materialised view, plus helpful hints.
    """
    return """
DATABASE: Spotify streaming analytics (PostgreSQL + pgvector)
DATA SPAN: 2009\u20132026

=== TABLES ===

listening_history (partitioned by ts year, ~281K rows)
  ts              TIMESTAMPTZ       NOT NULL -- event timestamp (partition key)
  track_id        INT               FK -> tracks.id
  ms_played       INT               NOT NULL -- milliseconds the track played
  skipped         BOOLEAN           -- whether the user skipped the track
  platform        VARCHAR           -- e.g. "spotify", "apple_music"
  reason_start    VARCHAR           -- why the track started
  reason_end      VARCHAR           -- why the track ended
  conn_country    CHAR(2)           -- connection country code
  shuffle         BOOLEAN           -- whether shuffle was on
  offline         BOOLEAN           -- whether playback was offline

tracks
  id              INT PRIMARY KEY
  name            VARCHAR(512)      NOT NULL
  spotify_uri     TEXT              -- Spotify URI (e.g. spotify:track:...)
  artist_id       INT               FK -> artists.id
  album_id        INT               FK -> albums.id
  lyrical_sentiment_score FLOAT     -- NLP-derived emotional tone (-1.0 to 1.0)
  cultural_relevance_tags JSONB    -- enrichment tags: ["pitchfork_bnm", ...]
  album_completion_rate   FLOAT     -- plays >30s / total album tracks
  historical_skip_ratio   FLOAT     -- fwdbtn / total plays
  last_external_sync      TIMESTAMPTZ -- last external sync timestamp

artists
  id              INT PRIMARY KEY
  name            VARCHAR(512)      NOT NULL
  spotify_uri     TEXT              -- Spotify artist URI

albums
  id              INT PRIMARY KEY
  name            VARCHAR(512)      NOT NULL
  spotify_uri     TEXT              -- Spotify album URI

track_features
  track_id        INT PRIMARY KEY   FK -> tracks.id
  danceability    FLOAT
  energy          FLOAT
  loudness        FLOAT
  speechiness     FLOAT
  acousticness    FLOAT
  instrumentalness FLOAT
  liveness        FLOAT
  valence         FLOAT
  tempo           FLOAT
  key             INT               -- pitch class 0-11
  mode            INT               -- 0 = minor, 1 = major
  time_signature  INT
  duration_ms     INT
  feature_vector  vector(12)        -- pgvector embedding of 12 audio features

semantic_vibe_vectors
  track_id              INT PRIMARY KEY  FK -> tracks.id
  semantic_vibe_vector  VECTOR(128)      -- LLM embedding of lyric + title + cultural context
  vibe_generated_at     TIMESTAMPTZ      -- when embedding was created

conversation_memory
  id              BIGSERIAL PRIMARY KEY
  session_id      VARCHAR(128)        -- session identifier
  memory_type     VARCHAR(32)         -- preference | observation | behavioral_pattern
  memory_text     TEXT                -- the memory content
  memory_vector   VECTOR(256)         -- embedding for semantic recall
  created_at      TIMESTAMPTZ         -- creation timestamp
  last_recalled_at TIMESTAMPTZ        -- last recall timestamp

cultural_references
  id              BIGSERIAL PRIMARY KEY
  artist_name     VARCHAR(512)        -- the artist referenced
  source_type     VARCHAR(32)         -- pitchfork | podcast | trap_radio | news_article
  source_url      TEXT                -- link to the source
  reference_text  TEXT                -- excerpt or summary
  extracted_at    TIMESTAMPTZ         -- when extracted
  active          BOOLEAN DEFAULT TRUE -- soft-delete flag

=== MATERIALIZED VIEWS ===

daily_listening
  day             DATE PRIMARY KEY
  plays           INT
  hours_listened  FLOAT
  unique_tracks   INT
  skip_rate       FLOAT

artist_affinity
  id              INT PRIMARY KEY
  name            TEXT
  plays           INT
  total_ms        BIGINT
  skip_rate       FLOAT
  days_listened   INT

hourly_patterns
  hour            INT PRIMARY KEY
  plays           INT
  avg_play_ms     FLOAT             -- average play duration in milliseconds
  skip_rate       FLOAT

platform_usage
  platform        VARCHAR PRIMARY KEY
  plays           INT
  hours           FLOAT
  active_days     INT

=== KEY RELATIONSHIPS ===

  listening_history.track_id  -> tracks.id
  tracks.artist_id            -> artists.id
  tracks.album_id             -> albums.id
  track_features.track_id     -> tracks.id
  semantic_vibe_vectors.track_id  -> tracks.id

=== QUERY HINTS ===

1. Use DATE(ts) in WHERE clauses for efficient date-based filtering (e.g. WHERE DATE(ts) >= '2025-01-01').
2. Prefer daily_listening for aggregate queries (plays, hours_listened, skip_rate) to avoid full table scans.
3. Always LIMIT results to 20 rows unless the user explicitly asks for more.
4. Use ILIKE for case-insensitive text search on artist and track names.
5. ms_played / 3600000.0 converts milliseconds to hours.
6. Use NOW() and INTERVAL for relative time queries (e.g. NOW() - INTERVAL '7 days').
7. The feature_vector column supports the <=> cosine similarity operator via pgvector.
8. Use table aliases (lh, t, a, al, tf) for readability in JOIN queries.
9. Return ONLY raw SQL. No markdown fences, no backticks, no explanation.
10. Use proper PostgreSQL syntax (no MySQL-isms).
11. Data is partitioned by ts year; full table scans on listening_history are expensive.
12. new table: semantic_vibe_vectors stores LLM-generated embeddings (VECTOR(128)) of song context for vibe-based recommendations.
13. new table: conversation_memory stores per-user semantic memories (VECTOR(256)) for personalization.
14. new table: cultural_references stores external cultural context (Pitchfork, podcasts, news) tagged to artists.
15. new columns on tracks: lyrical_sentiment_score (NLP sentiment -1 to 1), cultural_relevance_tags (JSONB for enrichment tags).
16. feature_vector on track_features is a 12-dim pgvector embedding; use <=> for cosine similarity search.
"""
