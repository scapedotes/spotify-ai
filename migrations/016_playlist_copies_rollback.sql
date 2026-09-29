-- ============================================================================
-- Rollback for 016 (roadmap D-8) — manual, operator-invoked undo.
--
-- The ledger lives in ``migrations.schema_migrations``; apply_migrations.py
-- never runs a ``*_rollback.sql`` file and never records one.  Run this by hand
-- to undo 016:
--
--     psql "$DSN" -f migrations/016_playlist_copies_rollback.sql
--
-- The table holds only provenance this app wrote when it made a copy.  Dropping
-- it does **not** delete any copy: the copied playlists and their rows are in
-- ``user_playlists``/``playlist_tracks`` and stay there, they simply stop saying
-- where they came from.
-- ============================================================================

DROP TABLE IF EXISTS studio.playlist_copies;

-- Only if nothing else has taken up the schema since.
DROP SCHEMA IF EXISTS studio;
