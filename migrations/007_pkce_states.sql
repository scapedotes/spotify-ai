-- ============================================================================
-- Migration 007: Persistent PKCE State Store
-- Creates the pkce_states table for DB-backed OAuth state management,
-- replacing the in-memory dict that was lost on server restart.
-- ============================================================================
-- Apply: psql -h <host> -U spotify_admin -d spotify -f 007_pkce_states.sql
-- Or use: uv run python scripts/apply_migrations.py
-- ============================================================================

CREATE TABLE IF NOT EXISTS pkce_states (
    state          VARCHAR(128) PRIMARY KEY,
    code_verifier  TEXT NOT NULL,
    expires_at     TIMESTAMPTZ NOT NULL,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_pkce_states_expires_at ON pkce_states (expires_at);

COMMENT ON TABLE pkce_states IS 'Persistent PKCE state for Spotify OAuth flow, survives server restarts';
COMMENT ON COLUMN pkce_states.state IS 'OAuth state parameter (primary key)';
COMMENT ON COLUMN pkce_states.code_verifier IS 'PKCE code verifier for token exchange';
COMMENT ON COLUMN pkce_states.expires_at IS 'Expiration timestamp; entries past this time are stale';
COMMENT ON COLUMN pkce_states.created_at IS 'Row creation timestamp';
