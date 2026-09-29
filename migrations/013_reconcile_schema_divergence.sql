-- ============================================================================
-- Migration 013: Reconcile the live schema with a from-scratch rebuild (KI-023)
--
-- A from-scratch rebuild (ORM bootstrap + migrations 001..012) did not
-- reproduce the live schema:
--   * 8 columns were `double precision` in a rebuild but `real` on live, because
--     the ORM declares them `Float` (→ double precision) and the ORM bootstrap
--     creates the tables before migration 010's `CREATE TABLE IF NOT EXISTS`,
--     so 010's `REAL` never wins on a rebuild while it *did* win on live;
--   * 3 uniqueness guarantees existed on live only, for the same reason: the
--     ORM created `taste_snapshots` without the unique, so 010's inline
--     `UNIQUE (user_id, period_start, period_end)` was a silent no-op, and the
--     two named play/position uniques were created out of band and never
--     written down in any migration.
--
-- Decision (per difference, KI-023): the migration and the live database are
-- the intent for these columns — 010 chose `REAL` deliberately for the
-- learning-metric columns and live matches it — so this migration makes a
-- **rebuild** converge onto live.  Every statement is guarded, so running it
-- against live (already real, already unique) is a no-op.
--
-- Apply: uv run python scripts/apply_migrations.py
-- ============================================================================

-- ── 1. The 8 learning-metric columns: double precision → real when needed ───
-- Only fires where the column is still `double precision` (a rebuild); on live
-- the guard finds `real` and does nothing, so no table is rewritten.

DO $$
DECLARE
    rec record;
BEGIN
    FOR rec IN
        SELECT * FROM (VALUES
            ('app_feedback',   'weight'),
            ('taste_profiles', 'confidence'),
            ('taste_profiles', 'diversity_score'),
            ('taste_profiles', 'energy_preference'),
            ('taste_profiles', 'novelty_preference'),
            ('taste_profiles', 'valence_preference'),
            ('taste_snapshots','drift_score'),
            ('taste_snapshots','hours')
        ) AS t(tbl, col)
    LOOP
        IF EXISTS (
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = current_schema()
              AND table_name  = rec.tbl
              AND column_name = rec.col
              AND data_type   = 'double precision'
        ) THEN
            EXECUTE format(
                'ALTER TABLE %I ALTER COLUMN %I TYPE REAL', rec.tbl, rec.col
            );
        END IF;
    END LOOP;
END $$;

-- ── 2. taste_snapshots uniqueness (010's inline UNIQUE, lost on a rebuild) ──

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'taste_snapshots'::regclass
          AND conname  = 'taste_snapshots_user_id_period_start_period_end_key'
    ) THEN
        ALTER TABLE taste_snapshots
            ADD CONSTRAINT taste_snapshots_user_id_period_start_period_end_key
            UNIQUE (user_id, period_start, period_end);
    END IF;
END $$;

-- ── 3. The two out-of-band unique indexes, now written down ─────────────────
-- A play is unique per (ts, track_id, ms_played); a track has one position per
-- playlist.  Both exist on live and are required for idempotent ingest, so a
-- rebuild must carry them too.

CREATE UNIQUE INDEX IF NOT EXISTS uq_listening_history_play
    ON listening_history (ts, track_id, ms_played);

CREATE UNIQUE INDEX IF NOT EXISTS uq_playlist_tracks_position
    ON playlist_tracks (playlist_id, "position");
