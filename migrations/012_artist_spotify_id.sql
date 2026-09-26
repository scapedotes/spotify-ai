-- ============================================================================
-- Migration 012: Real Spotify artist IDs
--
-- The imported history identifies artists by synthetic ``local:artist:<hash>``
-- URIs (the export format), so no Spotify endpoint can be queried from them.
-- This column caches the real Spotify artist ID once the genre sync resolves it
-- by name, which keeps the resolution cost to one search per artist, ever.
-- ============================================================================
-- Apply: uv run python scripts/apply_migrations.py
-- ============================================================================

ALTER TABLE artists ADD COLUMN IF NOT EXISTS spotify_id VARCHAR(64);

CREATE INDEX IF NOT EXISTS idx_artists_spotify_id ON artists (spotify_id);

COMMENT ON COLUMN artists.spotify_id IS
    'Real Spotify artist ID, resolved by name when spotify_uri is a synthetic local: URI';
