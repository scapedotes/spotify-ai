-- ============================================================================
-- Migration 003: Enrichment Columns
-- Ensures enrichment-related columns exist on the tracks table and adds
-- a sync-freshness index for the pipeline query.
-- ============================================================================

-- lyrical_sentiment_score: NLP-derived lyrical sentiment (-1.0 to 1.0)
ALTER TABLE tracks
    ADD COLUMN IF NOT EXISTS lyrical_sentiment_score DOUBLE PRECISION;

-- cultural_relevance_tags: Dynamic JSONB array of enrichment tags
ALTER TABLE tracks
    ADD COLUMN IF NOT EXISTS cultural_relevance_tags JSONB;

-- album_completion_rate: tracks played >30s / total album tracks
ALTER TABLE tracks
    ADD COLUMN IF NOT EXISTS album_completion_rate DOUBLE PRECISION;

-- historical_skip_ratio: fwdbtn / total plays
ALTER TABLE tracks
    ADD COLUMN IF NOT EXISTS historical_skip_ratio DOUBLE PRECISION;

-- last_external_sync: timestamp of last external sync
ALTER TABLE tracks
    ADD COLUMN IF NOT EXISTS last_external_sync TIMESTAMPTZ;

-- Sync-freshness index for pipeline query
CREATE INDEX IF NOT EXISTS idx_tracks_last_external_sync
    ON tracks (last_external_sync ASC NULLS FIRST);
