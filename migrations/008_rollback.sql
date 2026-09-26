-- 008_rollback.sql
-- Revert memory_vector to vector(256). Old LLM-prompted vectors were dropped
-- by the forward migration; this restores the empty 256-dim column shape.
-- Re-running the forward migration re-embeds with the new model.

DROP INDEX IF EXISTS idx_conversation_memory_vector;
ALTER TABLE conversation_memory DROP COLUMN IF EXISTS memory_vector;
ALTER TABLE conversation_memory ADD COLUMN memory_vector VECTOR(256);

CREATE INDEX IF NOT EXISTS idx_conversation_memory_vector
    ON conversation_memory
    USING hnsw (memory_vector vector_cosine_ops);
