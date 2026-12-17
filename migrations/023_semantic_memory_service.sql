-- F-6: isolated semantic-memory database on the existing Cloud SQL instance.
-- Apply ONLY to spotify_memory, never to the main spotify database.
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS conversation_memory (
    id BIGSERIAL PRIMARY KEY,
    session_id VARCHAR(128) NOT NULL,
    memory_type VARCHAR(32) NOT NULL,
    memory_text TEXT NOT NULL,
    memory_vector VECTOR(768),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_recalled_at TIMESTAMPTZ,
    sentiment_score FLOAT,
    mood_tag VARCHAR(32)
);

CREATE INDEX IF NOT EXISTS idx_conversation_memory_session
    ON conversation_memory (session_id, created_at);
CREATE INDEX IF NOT EXISTS idx_conversation_memory_vector
    ON conversation_memory USING hnsw (memory_vector vector_cosine_ops);
CREATE INDEX IF NOT EXISTS idx_conversation_memory_text
    ON conversation_memory USING gin (to_tsvector('english', memory_text));

CREATE TABLE IF NOT EXISTS app_feedback (
    id BIGSERIAL PRIMARY KEY,
    user_id VARCHAR(128) NOT NULL DEFAULT 'default',
    signal VARCHAR(32) NOT NULL,
    track_id INTEGER,
    artist_id INTEGER,
    playlist_id INTEGER,
    weight FLOAT NOT NULL DEFAULT 1,
    source VARCHAR(128),
    context TEXT,
    note TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE SCHEMA IF NOT EXISTS lifecycle;
CREATE TABLE IF NOT EXISTS lifecycle.memory_entry (
    memory_id BIGINT PRIMARY KEY REFERENCES conversation_memory(id) ON DELETE CASCADE,
    dedupe_key TEXT NOT NULL,
    importance DOUBLE PRECISION NOT NULL DEFAULT 0.5,
    merge_count INTEGER NOT NULL DEFAULT 0,
    superseded_by BIGINT REFERENCES conversation_memory(id),
    last_evidence_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ck_memory_entry_importance CHECK (importance >= 0 AND importance <= 1)
);
CREATE UNIQUE INDEX IF NOT EXISTS ix_memory_entry_dedupe_key
    ON lifecycle.memory_entry (dedupe_key) WHERE superseded_by IS NULL;
CREATE INDEX IF NOT EXISTS ix_memory_entry_importance
    ON lifecycle.memory_entry (importance);
