-- ============================================================================
-- Rollback for migration 010: personalization, learning and chat persistence
-- ============================================================================

DROP TABLE IF EXISTS chat_messages;
DROP TABLE IF EXISTS chat_sessions;
DROP TABLE IF EXISTS taste_profiles;
DROP TABLE IF EXISTS taste_snapshots;
DROP TABLE IF EXISTS learning_runs;
DROP TABLE IF EXISTS sync_state;
DROP TABLE IF EXISTS app_feedback;

DROP INDEX IF EXISTS idx_artists_genres;
DROP INDEX IF EXISTS idx_artists_genre_synced;
ALTER TABLE artists DROP COLUMN IF EXISTS genres;
ALTER TABLE artists DROP COLUMN IF EXISTS genre_synced_at;
ALTER TABLE artists DROP COLUMN IF EXISTS popularity;
