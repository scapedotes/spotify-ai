-- ============================================================================
-- Data Migration 001b: Backfill feature_vector from individual float columns
-- ============================================================================
-- This one-time backfill populates the feature_vector column on track_features
-- from its 12 source float columns. Run after 001_schema_expansion.sql.
-- ============================================================================
-- Apply: psql -h <host> -U spotify_admin -d spotify -f 001b_backfill_feature_vector.sql
-- ============================================================================

UPDATE track_features
SET feature_vector = ARRAY[
    danceability,
    energy,
    loudness,
    speechiness,
    acousticness,
    instrumentalness,
    liveness,
    valence,
    tempo,
    key::float8,
    mode::float8,
    time_signature::float8
]::vector
WHERE feature_vector IS NULL;
