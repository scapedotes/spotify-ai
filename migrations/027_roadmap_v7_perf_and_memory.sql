-- 027_roadmap_v7_perf_and_memory.sql
-- Roadmap v7 P2.3: Targeted B-tree indexes to eliminate slow DB queries (>200ms)
-- observed on /system-status (145+ slow queries, peak 2289ms) across /history,
-- trailing 30d/90d analytics, Instant DJ mood selection, /library/liked, and
-- Memory Vault / Graph queries.

-- listening_history: keyset cursor paging for /history & trailing-window scans
CREATE INDEX IF NOT EXISTS idx_listening_history_ts_id_desc
    ON listening_history (ts DESC, id DESC);

-- listening_history: covering trailing window + track_id aggregation
CREATE INDEX IF NOT EXISTS idx_listening_history_ts_track
    ON listening_history (ts DESC, track_id);

-- tracks: direct spotify_uri lookup for audio features, DJ & oEmbed enrichment
CREATE INDEX IF NOT EXISTS idx_tracks_spotify_uri
    ON tracks (spotify_uri)
    WHERE spotify_uri IS NOT NULL;

-- track_features: fast mood/energy/valence filtering for Instant Spotify DJ
CREATE INDEX IF NOT EXISTS idx_track_features_energy_valence
    ON track_features (energy, valence)
    WHERE energy IS NOT NULL AND valence IS NOT NULL;

-- saved_tracks: fast /library/liked recent sort and /me/tracks diff sync
CREATE INDEX IF NOT EXISTS idx_saved_tracks_added_at_desc
    ON saved_tracks (added_at DESC);

-- conversation_memory: fast active/pinned/retired filtering for Vault & Graph
CREATE INDEX IF NOT EXISTS idx_conversation_memory_lifecycle_created
    ON conversation_memory (retired_at, pinned_at, created_at DESC);
