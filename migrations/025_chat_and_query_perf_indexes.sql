-- 025_chat_and_query_perf_indexes.sql
-- High-impact B-tree and expression indexes targeting the hottest sequential-scan
-- tables identified via pg_stat_user_tables (playlist_tracks 157k rows,
-- listening_history 272k rows, artists 30k rows, user_playlists 1.1k rows,
-- tracks, chat_messages).

-- playlist_tracks: eliminates full 157k-row seq scans on track_id lookups,
-- liked-song exclusion joins, and track-to-playlist membership queries.
CREATE INDEX IF NOT EXISTS idx_playlist_tracks_track_id
    ON playlist_tracks (track_id);

-- listening_history: composite index for per-track play counts and recency
-- queries without re-sorting 272k rows.
CREATE INDEX IF NOT EXISTS idx_listening_history_track_ts
    ON listening_history (track_id, ts DESC);

-- tracks: artist_id foreign-key lookup + case-insensitive title search.
CREATE INDEX IF NOT EXISTS idx_tracks_artist_id
    ON tracks (artist_id);

CREATE INDEX IF NOT EXISTS idx_tracks_name_lower
    ON tracks (LOWER(name));

-- artists: case-insensitive artist name lookup (30k rows).
CREATE INDEX IF NOT EXISTS idx_artists_name_lower
    ON artists (LOWER(name));

-- user_playlists: case-insensitive playlist lookup (23k+ seq scans).
CREATE INDEX IF NOT EXISTS idx_user_playlists_name_lower
    ON user_playlists (LOWER(name));

-- chat_messages: fast reverse-chronological session history loading.
CREATE INDEX IF NOT EXISTS idx_chat_messages_session_created
    ON chat_messages (session_id, created_at DESC);
