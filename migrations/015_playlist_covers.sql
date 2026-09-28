-- ============================================================================
-- Migration 015: a playlist's chosen cover (roadmap D-10)
--
-- D-10 lets a playlist's cover be *chosen*: from the artwork candidates the
-- database already identifies (the albums the playlist's own tracks belong to),
-- or from an image the owner uploads.  This file is where that choice is kept.
--
-- **Why the candidates are album rows and not images.**  This database holds no
-- image bytes and no artwork URL: ``albums`` is ``id · spotify_uri · name``.
-- The candidate set is therefore what is already here — the album rows — and
-- each candidate is painted deterministically by the app (D-1's gradient
-- covers, keyed by album instead of playlist).  An uploaded image is stored as
-- real bytes: the honest half of "or upload".
--
-- **Why the table is in a ``covers`` schema rather than in ``public``.**  Same
-- reason the migration ledger lives in ``migrations`` and 014's tables live in
-- ``genre``: scripts/env_check.py's schema hash and the drift guard cover
-- ``public`` only, so an item landing beside three others on one database
-- cannot look like schema drift to them.  The ORM mirrors this file (a
-- ``before_create`` hook creates the schema), so ``Base.metadata.create_all``
-- — the bootstrap and the drift guard's rebuild half — and a migrated database
-- still agree.
--
-- Apply: uv run python scripts/apply_migrations.py
-- ============================================================================

CREATE SCHEMA IF NOT EXISTS covers;

-- One row per playlist that has had a cover chosen.  **No row means the
-- generated cover** (D-1's), which is why there is no 'generated' source: the
-- reset is a DELETE, and a playlist the owner never touched carries nothing.
CREATE TABLE IF NOT EXISTS covers.playlist_covers (
    playlist_id INTEGER     NOT NULL REFERENCES user_playlists (id) ON DELETE CASCADE,
    source      VARCHAR(16) NOT NULL,
    album_id    INTEGER     REFERENCES albums (id) ON DELETE SET NULL,
    image_data  BYTEA,
    image_mime  VARCHAR(64),
    image_bytes INTEGER,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (playlist_id),
    CONSTRAINT ck_playlist_covers_source_shape CHECK (
        (
            source = 'album'
            AND album_id IS NOT NULL
            AND image_data IS NULL
            AND image_mime IS NULL
        )
        OR (
            source = 'upload'
            AND image_data IS NOT NULL
            AND image_mime IS NOT NULL
            AND image_bytes IS NOT NULL
        )
    )
);

COMMENT ON TABLE covers.playlist_covers IS
    'The cover chosen for a playlist (roadmap D-10): an album-art candidate, or an uploaded image';
COMMENT ON COLUMN covers.playlist_covers.source IS
    'album | upload - no row at all means the generated cover, so there is no "generated" value';
COMMENT ON COLUMN covers.playlist_covers.album_id IS
    'The candidate album supplying the cover; NULLed if the album leaves the catalogue';
COMMENT ON COLUMN covers.playlist_covers.image_data IS
    'An uploaded image, stored as bytes; the type is sniffed from them, never taken from the client';
COMMENT ON COLUMN covers.playlist_covers.image_mime IS
    'image/png | image/jpeg | image/gif | image/webp - SVG is refused (it would be served from our own origin)';
COMMENT ON COLUMN covers.playlist_covers.image_bytes IS
    'len(image_data), kept so a page can state the stored size without loading the bytes';
