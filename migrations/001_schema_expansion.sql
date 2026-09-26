-- ============================================================================
-- Migration 001: Schema Expansion — Phase 1
-- Adds enrichment columns, new tables, and vector indexes.
-- ============================================================================
-- Apply: psql -h <host> -U spotify_admin -d spotify -f 001_schema_expansion.sql
-- ============================================================================

-- ── 0. pgvector extension (idempotent) ────────────────────────────────────────

CREATE EXTENSION IF NOT EXISTS vector;

BEGIN;

-- ── 1. Enrichment columns on tracks ─────────────────────────────────────────

ALTER TABLE tracks ADD COLUMN IF NOT EXISTS lyrical_sentiment_score FLOAT;
ALTER TABLE tracks ADD COLUMN IF NOT EXISTS cultural_relevance_tags JSONB;
ALTER TABLE tracks ADD COLUMN IF NOT EXISTS album_completion_rate FLOAT;
ALTER TABLE tracks ADD COLUMN IF NOT EXISTS historical_skip_ratio FLOAT;
ALTER TABLE tracks ADD COLUMN IF NOT EXISTS last_external_sync TIMESTAMPTZ;

COMMENT ON COLUMN tracks.lyrical_sentiment_score IS 'NLP-derived emotional tone (-1.0 to 1.0), separate from audio valence';
COMMENT ON COLUMN tracks.cultural_relevance_tags IS 'Dynamic enrichment array: ["pitchfork_bnm", "trap_radio_top40", ...]';
COMMENT ON COLUMN tracks.album_completion_rate IS 'Computed: tracks played >30s / total album tracks';
COMMENT ON COLUMN tracks.historical_skip_ratio IS 'Computed: COUNT(reason_end=''fwdbtn'') / COUNT(total_plays)';
COMMENT ON COLUMN tracks.last_external_sync IS 'Last check against external APIs/scrapers';

-- ── 2. feature_vector activation (was commented out in ORM) ─────────────────
-- The column already exists in the schema but was never populated.
-- Add an HNSW index for fast cosine similarity search.

CREATE INDEX IF NOT EXISTS idx_feature_vector
    ON track_features
    USING hnsw (feature_vector vector_cosine_ops);

-- ── 3. Semantic vibe vectors table ──────────────────────────────────────────

CREATE TABLE IF NOT EXISTS semantic_vibe_vectors (
    track_id         INT         NOT NULL PRIMARY KEY REFERENCES tracks(id) ON DELETE CASCADE,
    semantic_vibe_vector VECTOR(128),
    vibe_generated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_semantic_vibe_vector
    ON semantic_vibe_vectors
    USING hnsw (semantic_vibe_vector vector_cosine_ops);

COMMENT ON TABLE semantic_vibe_vectors IS 'LLM-generated embedding of lyric + title + cultural context';

-- ── 4. Conversation memory table ────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS conversation_memory (
    id               BIGSERIAL    PRIMARY KEY,
    session_id       VARCHAR(128) NOT NULL,
    memory_type      VARCHAR(32)  NOT NULL,
    memory_text      TEXT         NOT NULL,
    memory_vector    VECTOR(256),
    created_at       TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    last_recalled_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_conversation_memory_session
    ON conversation_memory (session_id, created_at);

CREATE INDEX IF NOT EXISTS idx_conversation_memory_vector
    ON conversation_memory
    USING hnsw (memory_vector vector_cosine_ops);

COMMENT ON TABLE conversation_memory IS 'Persistent memory store for user interaction learnings';

-- ── 5. Cultural references table ────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS cultural_references (
    id               BIGSERIAL    PRIMARY KEY,
    artist_name      VARCHAR(512) NOT NULL,
    source_type      VARCHAR(32)  NOT NULL,
    source_url       TEXT,
    reference_text   TEXT,
    extracted_at     TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    active           BOOLEAN      NOT NULL DEFAULT TRUE
);

CREATE INDEX IF NOT EXISTS idx_cultural_references_artist
    ON cultural_references (artist_name, source_type);

COMMENT ON TABLE cultural_references IS 'External cultural context references (Pitchfork, podcasts, news, etc.)';

COMMIT;
