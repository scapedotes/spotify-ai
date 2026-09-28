-- ============================================================================
-- Migration 014: second genre source — provenance rows and its cache (F-13)
--
-- Spotify's artist endpoint is the first genre source, and its ceiling is
-- KI-011: 1,620 played artists whose ``artists.genres`` came back empty.  A
-- second source (MusicBrainz / Last.fm / Discogs) fills that gap behind a
-- rate-limit-aware cache, and every genre string — the ones Spotify already
-- returned and the ones the second source adds — gets a provenance row saying
-- where it came from.
--
-- Both tables live in their own ``genre`` schema rather than in ``public``, for
-- the same reason the migration ledger lives in ``migrations``: env_check's
-- schema hash and the drift guard cover ``public`` only, so enrichment
-- bookkeeping kept outside it can never itself look like schema drift between
-- live and a from-scratch rebuild.  The ORM creates the schema too (a
-- ``before_create`` hook), so a database built from the models and a database
-- built by this file agree.
--
-- Apply: uv run python scripts/apply_migrations.py
-- ============================================================================

CREATE SCHEMA IF NOT EXISTS genre;

-- One row per (artist, genre): the provenance column.  ``artists.genres`` keeps
-- the strings so every existing query is untouched; this table says where each
-- one came from, per genre rather than per artist, because one artist's genres
-- can come from two sources.
CREATE TABLE IF NOT EXISTS genre.artist_genre_source (
    artist_id   INTEGER     NOT NULL REFERENCES artists (id) ON DELETE CASCADE,
    genre       TEXT        NOT NULL,
    source      VARCHAR(32) NOT NULL,
    confidence  REAL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (artist_id, genre)
);

COMMENT ON TABLE genre.artist_genre_source IS
    'Where each genre of an artist came from (roadmap F-13): spotify, musicbrainz, lastfm, discogs';
COMMENT ON COLUMN genre.artist_genre_source.source IS
    'The source that produced this genre string';

CREATE INDEX IF NOT EXISTS idx_artist_genre_source_source
    ON genre.artist_genre_source (source);

-- Every genre already stored came from the Spotify sync.  Idempotent: a rerun,
-- or a database that already carries these rows, changes nothing.
INSERT INTO genre.artist_genre_source (artist_id, genre, source, updated_at)
SELECT DISTINCT a.id, g.genre, 'spotify', now()
FROM artists a
CROSS JOIN LATERAL jsonb_array_elements_text(a.genres) AS g(genre)
WHERE jsonb_typeof(a.genres) = 'array'
ON CONFLICT (artist_id, genre) DO NOTHING;

-- One external genre lookup, cached.  A row exists exactly when the source was
-- asked about that artist; ``expires_at`` decides how long the answer is
-- trusted.  That is what makes a run rate-limit aware (one request per uncached
-- artist) and resumable (an interrupted run continues, because the artists it
-- already asked are no longer pending).
CREATE TABLE IF NOT EXISTS genre.genre_source_cache (
    source      VARCHAR(32) NOT NULL,
    artist_key  VARCHAR(512) NOT NULL,
    status      VARCHAR(16) NOT NULL,
    genres      JSONB       NOT NULL DEFAULT '[]'::jsonb,
    attempts    INTEGER     NOT NULL DEFAULT 0,
    last_error  TEXT,
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at  TIMESTAMPTZ,
    PRIMARY KEY (source, artist_key)
);

COMMENT ON TABLE genre.genre_source_cache IS
    'Cached second-source genre lookups (roadmap F-13): the rate-limit-aware resume cursor';
COMMENT ON COLUMN genre.genre_source_cache.status IS
    'found | empty | error — empty is a real cached answer, not a failure';
COMMENT ON COLUMN genre.genre_source_cache.artist_key IS
    'The artist name, case-folded with whitespace collapsed';

CREATE INDEX IF NOT EXISTS idx_genre_source_cache_expires
    ON genre.genre_source_cache (source, expires_at);
