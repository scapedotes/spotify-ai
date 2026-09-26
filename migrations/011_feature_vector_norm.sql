-- ============================================================================
-- Migration 011: Normalised 12-d feature vector for meaningful similarity
--
-- ``track_features.feature_vector`` stores raw values (loudness in dB, tempo in
-- BPM), so cosine distance between raw vectors is dominated by those magnitudes
-- and every pair looks nearly parallel (similarity ≈ 1.0).  This migration adds
-- a normalised twin — every dimension scaled into 0..1 — with its own HNSW
-- cosine index, which is what the taste engine's candidate search queries.
-- ============================================================================
-- Apply: uv run python scripts/apply_migrations.py
-- ============================================================================

ALTER TABLE track_features
    ADD COLUMN IF NOT EXISTS feature_vector_norm vector(12);

UPDATE track_features
SET feature_vector_norm = ARRAY[
        danceability,
        energy,
        LEAST(1.0, GREATEST(0.0, (loudness + 60.0) / 60.0)),
        speechiness,
        acousticness,
        instrumentalness,
        liveness,
        valence,
        LEAST(1.0, GREATEST(0.0, tempo / 250.0)),
        LEAST(1.0, GREATEST(0.0, key::float8 / 11.0)),
        mode::float8,
        LEAST(1.0, GREATEST(0.0, (time_signature::float8 - 3.0) / 4.0))
    ]::vector(12)
WHERE feature_vector_norm IS NULL
  AND danceability IS NOT NULL
  AND energy IS NOT NULL
  AND loudness IS NOT NULL
  AND valence IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_feature_vector_norm
    ON track_features USING hnsw (feature_vector_norm vector_cosine_ops);

COMMENT ON COLUMN track_features.feature_vector_norm IS
    'Normalised 0..1 twin of feature_vector; the taste engine ranks candidates on this';
