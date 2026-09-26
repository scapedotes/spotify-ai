-- ============================================================================
-- Rollback 001: Schema Expansion — Phase 1
-- Drops all objects created in 001_schema_expansion.sql, in reverse order.
-- ============================================================================
-- Apply: psql -h <host> -U spotify_admin -d spotify -f 001_rollback.sql
-- ============================================================================

BEGIN;

DROP TABLE IF EXISTS cultural_references;
DROP TABLE IF EXISTS conversation_memory;
DROP TABLE IF EXISTS semantic_vibe_vectors;

DROP INDEX IF EXISTS idx_feature_vector;

ALTER TABLE tracks DROP COLUMN IF EXISTS last_external_sync;
ALTER TABLE tracks DROP COLUMN IF EXISTS historical_skip_ratio;
ALTER TABLE tracks DROP COLUMN IF EXISTS album_completion_rate;
ALTER TABLE tracks DROP COLUMN IF EXISTS cultural_relevance_tags;
ALTER TABLE tracks DROP COLUMN IF EXISTS lyrical_sentiment_score;

COMMIT;
