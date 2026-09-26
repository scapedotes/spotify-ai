-- ============================================================================
-- Migration 005: Persistent Enrichment Jobs
-- Creates the enrichment_jobs table referenced by enrich_routes.
-- ============================================================================
-- Apply: psql -h <host> -U spotify_admin -d spotify -f 005_enrichment_jobs.sql
-- Or use: uv run python scripts/apply_migrations.py
-- ============================================================================

CREATE TABLE IF NOT EXISTS enrichment_jobs (
    job_id         VARCHAR(36) PRIMARY KEY,
    status         VARCHAR(32) NOT NULL DEFAULT 'pending',
    mode           VARCHAR(32) NOT NULL DEFAULT 'all',
    limit_tracks   INTEGER NOT NULL DEFAULT 100,
    started_at     TIMESTAMPTZ,
    completed_at   TIMESTAMPTZ,
    result         JSONB,
    error          TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_enrichment_jobs_status ON enrichment_jobs (status);
CREATE INDEX IF NOT EXISTS idx_enrichment_jobs_created_at ON enrichment_jobs (created_at DESC);

COMMENT ON TABLE enrichment_jobs IS 'Persistent enrichment pipeline job tracking';
