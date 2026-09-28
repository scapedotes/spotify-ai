-- ============================================================================
-- Migration 016: the provenance of an in-app copy (roadmap D-8)
--
-- D-8 makes a copy *in-app*: a new playlist row, a new set of
-- ``playlist_tracks`` membership rows, and — the part that makes it a copy
-- rather than a look-alike — a row here saying which playlist it was copied
-- from.  The roadmap acceptance names this exactly: *"a copy in-app is a new row
-- set with a provenance link to its source"*.
--
-- **Why the link is a table and not a column on ``user_playlists``.**  A column
-- would be a change to ``public``, which ``scripts/env_check.py``'s schema hash
-- and the drift guard compare byte for byte against a recorded golden hash —
-- so an item landing beside three others on one database would look like schema
-- drift to them, and the *other* items' work would have to be re-verified
-- because of this one.  The table lives in its own ``studio`` schema for the
-- same reason 014's live in ``genre`` and 015's in ``covers``: the hash covers
-- ``public`` only.  The ORM mirrors this file (a ``before_create`` hook creates
-- the schema), so ``Base.metadata.create_all`` — the bootstrap and the drift
-- guard's rebuild half — and a migrated database still agree.
--
-- ``source_playlist_id`` is ``ON DELETE SET NULL``, deliberately: deleting the
-- original must not delete the copy.  The copy's rows are its own either way,
-- and a copy whose source is gone is still a playlist, not an error.  The
-- copy's own row is ``ON DELETE CASCADE``: provenance without the playlist it
-- describes is not a fact about anything.
--
-- Apply: uv run python scripts/apply_migrations.py
-- ============================================================================

CREATE SCHEMA IF NOT EXISTS studio;

-- One row per playlist this app created by copying.  ``copy_playlist_id`` is the
-- primary key: how a playlist came to exist is one fact, not a history.
CREATE TABLE IF NOT EXISTS studio.playlist_copies (
    copy_playlist_id   INTEGER     NOT NULL REFERENCES user_playlists (id) ON DELETE CASCADE,
    source_playlist_id INTEGER     REFERENCES user_playlists (id) ON DELETE SET NULL,
    op                 VARCHAR(16) NOT NULL,
    copied_rows        INTEGER     NOT NULL,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (copy_playlist_id),
    CONSTRAINT ck_playlist_copies_op CHECK (
        op IN ('copy', 'merge', 'split', 'order', 'shuffle', 'dedupe')
    )
);

COMMENT ON TABLE studio.playlist_copies IS
    'The provenance of an in-app copy (roadmap D-8): which playlist a new row set was copied from, and by which operation';
COMMENT ON COLUMN studio.playlist_copies.copy_playlist_id IS
    'The playlist that was created by copying; the primary key, so a playlist has one provenance row';
COMMENT ON COLUMN studio.playlist_copies.source_playlist_id IS
    'The playlist it was copied from; NULLed rather than cascading, because a copy outlives its original';
COMMENT ON COLUMN studio.playlist_copies.op IS
    'copy | merge | split | order | shuffle | dedupe - a plain duplicate, or the saved result of one of D-5''s edits';
COMMENT ON COLUMN studio.playlist_copies.copied_rows IS
    'How many membership rows the copy was written with, so a copy can be checked against its row set without counting it again';
