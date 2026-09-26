-- 008_memory_vector_768.sql
-- Replace the LLM-prompted vector(256) memory embeddings with a real
-- bge-base-en-v1.5 embedder (768-dim). Old vectors were produced by prompting
-- a chat LLM to print a numeric array — uncalibrated and non-reproducible, so
-- they are dropped and re-embedded by the new embedder (full re-embed, never
-- mixing old and new vectors in the queryable column).

DROP INDEX IF EXISTS idx_conversation_memory_vector;
ALTER TABLE conversation_memory DROP COLUMN IF EXISTS memory_vector;
ALTER TABLE conversation_memory ADD COLUMN memory_vector VECTOR(768);

CREATE INDEX IF NOT EXISTS idx_conversation_memory_vector
    ON conversation_memory
    USING hnsw (memory_vector vector_cosine_ops);

COMMENT ON COLUMN conversation_memory.memory_vector
    IS '768-dim embedding for semantic recall (fastembed BAAI/bge-base-en-v1.5)';
