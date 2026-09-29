-- ============================================================================
-- Rollback for migration 014: second genre source (F-13)
--
-- The provenance rows and the lookup cache are both rebuildable from the
-- sources themselves, so the undo is a drop.  ``artists.genres`` — the only
-- thing a query reads — is not touched either way.
-- ============================================================================

DROP TABLE IF EXISTS genre.genre_source_cache;

DROP TABLE IF EXISTS genre.artist_genre_source;

DROP SCHEMA IF EXISTS genre;
