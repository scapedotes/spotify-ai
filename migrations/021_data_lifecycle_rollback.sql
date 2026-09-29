-- ============================================================================
-- Rollback for 021 (roadmap H-9) — manual, operator-invoked undo.
--
-- The ledger lives in ``migrations.schema_migrations``; apply_migrations.py
-- never runs a ``*_rollback.sql`` file and never records one.  Run this by hand
-- to undo 021:
--
--     psql "$DSN" -f migrations/021_data_lifecycle_rollback.sql
--
-- The table holds only the audit rows this app wrote about its own erasures; it
-- holds no Spotify catalogue data and no owner content.  Dropping it loses the
-- erasure trail, so do this only if the whole item is being reverted: the
-- application refuses to erase anything while the table is missing
-- (``ErasureAuditUnavailable``) rather than deleting without a proof.
-- ============================================================================

DROP TABLE IF EXISTS lifecycle.data_erasure_log;

-- Only if nothing else has taken up the schema since.
DROP SCHEMA IF EXISTS lifecycle;
