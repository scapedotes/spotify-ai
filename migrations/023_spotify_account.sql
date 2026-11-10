-- ============================================================================
-- Migration 023: a spotify_tokens row belongs to a Spotify account
--
-- Until this file the table could only answer "a token exists".  It could not
-- answer *whose* token it is, what that token was granted, or whether the
-- account behind it can actually play anything — and the OAuth login (this
-- lane) is the first thing that needs all three:
--
--   * ``spotify_user_id`` — Spotify's own user id from ``/v1/me``.  This is the
--     key a login upserts on, so re-authorizing an account refreshes its row
--     instead of piling up rows nobody can tell apart.  Nullable on purpose:
--     rows mirrored from the Appwrite broker
--     (``services/spotify_token_bridge.py``) and every pre-023 row have no
--     identity yet, and "belongs to nobody we know" is a real state that must
--     be storable.
--   * ``scope`` — the granted-scope string exactly as Spotify returned it.
--     ``services/spotify_scopes.py`` measures the eleven required scopes
--     against it.  Nullable, because "not measured" and "measured, nothing
--     granted" are different facts and only one of them may hide an affordance.
--   * ``display_name`` / ``avatar_url`` / ``product`` — the parts of ``/v1/me``
--     the connection card shows, cached so a page render does not have to call
--     Spotify.  ``product`` is the one that matters functionally: ``premium``
--     is required before the Web Playback SDK will stream at all, and a free
--     account must read as *free*, not as *broken*.
--
-- **The index is partial and unique.**  One row per Spotify account is the
-- invariant; rows without an identity are exempt, so the broker-mirrored rows
-- and the pre-023 history cannot collide with each other.  A plain UNIQUE
-- constraint would reject the second NULL-less legacy row and fail on a table
-- that is already populated.
--
-- **What this file deliberately does NOT do.**  It adds no ``is_active`` flag:
-- the active account is decided by the app session (``api/session.py``), with
-- "newest row" as the fallback that keeps every existing reader working.  A
-- second source of truth for "which account is live" is exactly the class of
-- bug that produced two tokens and one connection.
--
-- ``ALTER TABLE ... ADD COLUMN IF NOT EXISTS`` makes the file re-runnable; the
-- ledger already prevents a second run, and this keeps the manual psql path
-- (`\i`) safe too.
--
-- Apply: uv run python scripts/apply_migrations.py
-- ============================================================================

ALTER TABLE public.spotify_tokens
    ADD COLUMN IF NOT EXISTS spotify_user_id TEXT,
    ADD COLUMN IF NOT EXISTS scope            TEXT,
    ADD COLUMN IF NOT EXISTS display_name     TEXT,
    ADD COLUMN IF NOT EXISTS avatar_url       TEXT,
    ADD COLUMN IF NOT EXISTS product          TEXT;

-- One row per Spotify account; rows with no identity are exempt.
CREATE UNIQUE INDEX IF NOT EXISTS spotify_tokens_spotify_user_id_key
    ON public.spotify_tokens (spotify_user_id)
    WHERE spotify_user_id IS NOT NULL;
