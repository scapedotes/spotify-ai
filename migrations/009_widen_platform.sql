-- ============================================================================
-- Migration 009: Widen listening_history.platform
-- Spotify's extended history writes full device descriptions into `platform`,
-- e.g. "Partner google cast_tv;Chromecast;;2.0.0-342-92f0147--1.28.100555"
-- (65 chars) or "Partner google cast_voice;Google_Home_Mini;;2.0.0-671-be56159--1.39.151425"
-- (74 chars).  The original VARCHAR(64) cap aborted the import with
-- psycopg2.errors.StringDataRightTruncation the moment the first Cast/TV device
-- appeared, ~59,000 events into the file.
--
-- PostgreSQL refuses ALTER TYPE on a column a rule depends on, and
-- platform_usage selects listening_history.platform, so the view is dropped and
-- rebuilt from the same definition as migration 004.
-- ============================================================================
-- Apply: uv run python scripts/apply_migrations.py

DROP MATERIALIZED VIEW IF EXISTS platform_usage;

ALTER TABLE listening_history ALTER COLUMN platform TYPE VARCHAR(255);

COMMENT ON COLUMN listening_history.platform IS 'Spotify platform/device string as exported (up to ~80 chars for Cast and TV devices)';

CREATE MATERIALIZED VIEW platform_usage AS
SELECT
    COALESCE(NULLIF(lh.platform, ''), '(unknown)')   AS platform,
    COUNT(*)::int                                    AS plays,
    COALESCE(SUM(lh.ms_played), 0) / 3600000.0       AS hours,
    COUNT(DISTINCT lh.ts::date)::int                 AS active_days
FROM listening_history lh
GROUP BY lh.platform
ORDER BY plays DESC
WITH NO DATA;

CREATE UNIQUE INDEX IF NOT EXISTS idx_platform_usage_platform
    ON platform_usage (platform);

COMMENT ON MATERIALIZED VIEW platform_usage IS
    'Platform aggregate: plays, hours, and active days';

REFRESH MATERIALIZED VIEW platform_usage;
