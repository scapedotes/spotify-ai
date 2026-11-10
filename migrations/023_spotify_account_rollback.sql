-- ============================================================================
-- Rollback for 023: a spotify_tokens row belongs to a Spotify account
--
-- Drops the identity columns and their index.  It does **not** delete any row:
-- the token pair in each row is why the app can talk to Spotify at all, and a
-- rollback of a schema decision must not log the owner out.  Dropping
-- ``spotify_user_id`` merges nothing — the rows stay as distinct as they were,
-- they simply stop claiming an owner, which is precisely the pre-023 state.
--
-- What is lost, stated plainly: after this rollback the app can no longer tell
-- whose token it holds, so two accounts would again be two indistinguishable
-- rows, and the connection card falls back to "one token exists".  The tokens
-- themselves, and therefore playback and every analytics read, keep working.
--
-- Apply: uv run python scripts/apply_migrations.py --rollback
-- ============================================================================

DROP INDEX IF EXISTS public.spotify_tokens_spotify_user_id_key;

ALTER TABLE public.spotify_tokens
    DROP COLUMN IF EXISTS product,
    DROP COLUMN IF EXISTS avatar_url,
    DROP COLUMN IF EXISTS display_name,
    DROP COLUMN IF EXISTS scope,
    DROP COLUMN IF EXISTS spotify_user_id;
