-- ============================================================================
-- Migration 004: Materialized Views for Analytics
-- Creates the materialized views referenced by the ORM and query modules.
-- These provide pre-aggregated data for the dashboard and API endpoints.
-- ============================================================================
-- Apply: psql -h <host> -U spotify_admin -d spotify -f 004_materialized_views.sql
-- ============================================================================

BEGIN;

-- ── 0. Resolve ORM create_all collision ─────────────────────────────────────
-- The ORM maps these aggregates with info={"is_view": True}, but SQLAlchemy
-- create_all still materializes them as REGULAR tables on a fresh DB. A regular
-- table of the same name makes `CREATE MATERIALIZED VIEW IF NOT EXISTS` a
-- silent no-op (a relation already exists), after which COMMENT fails with
-- '"daily_listening" is not a materialized view'. These tables are only ever
-- created empty by create_all and never populated as regular tables, so drop
-- them first; existing materialized views (relkind 'm') are untouched.
DO $$
DECLARE
    rel record;
BEGIN
    FOR rel IN
        SELECT c.relname
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE c.relkind = 'r'
          AND n.nspname = 'public'
          AND c.relname IN ('daily_listening', 'artist_affinity', 'hourly_patterns', 'platform_usage')
    LOOP
        EXECUTE format('DROP TABLE IF EXISTS %I', rel.relname);
    END LOOP;
END $$;

-- ── 1. daily_listening ──────────────────────────────────────────────────────
-- One row per day: total plays, hours, unique tracks, and skip rate.

CREATE MATERIALIZED VIEW IF NOT EXISTS daily_listening AS
SELECT
    lh.ts::date                                    AS day,
    COUNT(*)::int                                  AS plays,
    COALESCE(SUM(lh.ms_played), 0) / 3600000.0     AS hours_listened,
    COUNT(DISTINCT lh.track_id)::int               AS unique_tracks,
    ROUND(
        (COUNT(*) FILTER (WHERE lh.skipped = TRUE)::float
            / NULLIF(COUNT(*)::float, 0))::numeric,
        4
    )                                              AS skip_rate
FROM listening_history lh
GROUP BY lh.ts::date
ORDER BY lh.ts::date
WITH NO DATA;

CREATE UNIQUE INDEX IF NOT EXISTS idx_daily_listening_day
    ON daily_listening (day);

COMMENT ON MATERIALIZED VIEW daily_listening IS
    'Daily aggregate: plays, hours, unique tracks, and skip rate';

-- ── 2. artist_affinity ──────────────────────────────────────────────────────
-- Rolling artist affinity: total plays, listening time, skip rate, active days.

CREATE MATERIALIZED VIEW IF NOT EXISTS artist_affinity AS
SELECT
    a.id,
    a.name,
    COUNT(*)::int                                    AS plays,
    COALESCE(SUM(lh.ms_played), 0)::bigint           AS total_ms,
    ROUND(
        (COUNT(*) FILTER (WHERE lh.skipped = TRUE)::float
            / NULLIF(COUNT(*)::float, 0))::numeric,
        4
    )                                                AS skip_rate,
    COUNT(DISTINCT lh.ts::date)::int                 AS days_listened
FROM listening_history lh
JOIN tracks t ON t.id = lh.track_id
JOIN artists a ON a.id = t.artist_id
GROUP BY a.id, a.name
ORDER BY plays DESC
WITH NO DATA;

CREATE UNIQUE INDEX IF NOT EXISTS idx_artist_affinity_id
    ON artist_affinity (id);

COMMENT ON MATERIALIZED VIEW artist_affinity IS
    'Rolling artist affinity: plays, total listening time, skip rate, and active days';

-- ── 3. hourly_patterns ──────────────────────────────────────────────────────
-- One row per hour-of-day: plays, average play duration, and skip rate.

CREATE MATERIALIZED VIEW IF NOT EXISTS hourly_patterns AS
SELECT
    EXTRACT(HOUR FROM lh.ts)::int                    AS hour,
    COUNT(*)::int                                    AS plays,
    AVG(lh.ms_played)                               AS avg_play_ms,
    ROUND(
        (COUNT(*) FILTER (WHERE lh.skipped = TRUE)::float
            / NULLIF(COUNT(*)::float, 0))::numeric,
        4
    )                                                AS skip_rate
FROM listening_history lh
GROUP BY EXTRACT(HOUR FROM lh.ts)
ORDER BY hour
WITH NO DATA;

CREATE UNIQUE INDEX IF NOT EXISTS idx_hourly_patterns_hour
    ON hourly_patterns (hour);

COMMENT ON MATERIALIZED VIEW hourly_patterns IS
    'Hour-of-day patterns: plays, average play duration, and skip rate';

-- ── 4. platform_usage ───────────────────────────────────────────────────────
-- Aggregate usage metrics per listening platform.

CREATE MATERIALIZED VIEW IF NOT EXISTS platform_usage AS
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

COMMIT;

-- ── Refresh all views (populates them for the first time) ─────────────────

REFRESH MATERIALIZED VIEW daily_listening;
REFRESH MATERIALIZED VIEW artist_affinity;
REFRESH MATERIALIZED VIEW hourly_patterns;
REFRESH MATERIALIZED VIEW platform_usage;
