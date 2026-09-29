-- ============================================================================
-- Rollback for 015 (roadmap D-10) — manual, operator-invoked undo.
--
-- The ledger lives in ``migrations.schema_migrations``; apply_migrations.py
-- never runs a ``*_rollback.sql`` file and never records one.  Run this by hand
-- to undo 015:
--
--     psql "$DSN" -f migrations/015_playlist_covers_rollback.sql
--
-- The table holds only choices the owner made (no imported data is lost), and
-- dropping it returns every playlist to its generated cover.
-- ============================================================================

DROP TABLE IF EXISTS covers.playlist_covers;

-- Only if nothing else has taken up the schema since.
DROP SCHEMA IF EXISTS covers;
