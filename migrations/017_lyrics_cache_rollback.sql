-- ============================================================================
-- Rollback for 017 (roadmap F-4) — manual, operator-invoked undo.
--
-- The ledger lives in ``migrations.schema_migrations``; apply_migrations.py
-- never runs a ``*_rollback.sql`` file and never records one.  Run this by hand
-- to undo 017:
--
--     psql "$DSN" -f migrations/017_lyrics_cache_rollback.sql
--
-- The tables hold only what this app fetched from the key-less provider and
-- translated itself.  Dropping them loses no Spotify data and no catalogue row:
-- the pane falls back to its "no lyric cached for this track" state, and the
-- fetch button re-asks LRCLIB.  The lyrics themselves are not ours to keep.
--
-- ``track_lyrics_translations`` is dropped first because it references
-- ``track_lyrics``; the cascade would take it anyway, but the order makes the
-- dependency explicit.
-- ============================================================================

DROP TABLE IF EXISTS lyrics.track_lyrics_translations;
DROP TABLE IF EXISTS lyrics.track_lyrics;

-- Only if nothing else has taken up the schema since.
DROP SCHEMA IF EXISTS lyrics;
