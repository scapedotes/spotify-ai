-- 027_roadmap_v7_perf_and_memory_rollback.sql
-- Rollback for Roadmap v7 P2.3 performance indexes.

DROP INDEX IF EXISTS idx_conversation_memory_lifecycle_created;
DROP INDEX IF EXISTS idx_saved_tracks_added_at_desc;
DROP INDEX IF EXISTS idx_track_features_energy_valence;
DROP INDEX IF EXISTS idx_tracks_spotify_uri;
DROP INDEX IF EXISTS idx_listening_history_ts_track;
DROP INDEX IF EXISTS idx_listening_history_ts_id_desc;
