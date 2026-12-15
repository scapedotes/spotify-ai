-- 025_chat_and_query_perf_indexes_rollback.sql
DROP INDEX IF EXISTS idx_chat_messages_session_created;
DROP INDEX IF EXISTS idx_user_playlists_name_lower;
DROP INDEX IF EXISTS idx_artists_name_lower;
DROP INDEX IF EXISTS idx_tracks_name_lower;
DROP INDEX IF EXISTS idx_tracks_artist_id;
DROP INDEX IF EXISTS idx_listening_history_track_ts;
DROP INDEX IF EXISTS idx_playlist_tracks_track_id;
