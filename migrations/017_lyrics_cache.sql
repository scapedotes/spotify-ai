-- ============================================================================
-- Migration 017: the lyrics cache (roadmap F-4)
--
-- F-4's acceptance names this table's job exactly: *"Lyrics render for a fixture
-- track in the cache … the cache records `provider` and `fetched_at`"*, and the
-- provider (LRCLIB) is key-less, so there is no credential anywhere in this
-- file — only the record of who answered and when.
--
-- **Why the row is keyed on the track.**  "What are this track's lyrics" is one
-- fact, so ``track_id`` is the primary key and a re-fetch *replaces* the row and
-- moves ``fetched_at`` forward.  A revision history would make the pane's
-- question ("what do we have for this track") a query over time, and nothing in
-- F-4 asks for that.
--
-- **Why a negative answer is stored.**  ``fetch_status`` distinguishes the
-- provider answering (``found``, ``not_found``) from the provider refusing
-- (``rate_limited`` — a 429 whose ``Retry-After`` is kept in
-- ``retry_after_seconds`` — and ``error``).  Caching ``not_found`` is what lets
-- the pane say "LRCLIB has no lyric for this track" instead of re-asking on
-- every page load, and it is a different fact from "we were not allowed to
-- ask", so the two may never collapse into one NULL row.
--
-- **Why its own schema.**  ``lyrics``, for the reason 014's, 015's and 016's
-- live in ``genre``, ``covers`` and ``studio``: ``scripts/env_check.py``'s
-- schema hash and the drift guard cover ``public`` only, so an item landing
-- beside four others on one database cannot look like schema drift to them.  The
-- ORM mirrors this file (a ``before_create`` hook creates the schema), so
-- ``Base.metadata.create_all`` — the bootstrap and the drift guard's rebuild
-- half — and a migrated database still agree.
--
-- ``created_at``/``fetched_at`` are ``timestamptz`` with ``now()`` defaults: the
-- database's clock is the one authority for "when did we ask".
--
-- Apply: uv run python scripts/apply_migrations.py
-- ============================================================================

CREATE SCHEMA IF NOT EXISTS lyrics;

-- One row per track we have asked the provider about.  ``provider`` and
-- ``fetched_at`` are NOT NULL on purpose: a lyric whose origin and time are
-- unknown is not a cache entry, it is an unattributed string.
CREATE TABLE IF NOT EXISTS lyrics.track_lyrics (
    track_id             INTEGER     NOT NULL REFERENCES tracks (id) ON DELETE CASCADE,
    provider             VARCHAR(32) NOT NULL,
    provider_id          VARCHAR(64),
    match_kind           VARCHAR(16) NOT NULL DEFAULT 'exact',
    instrumental         BOOLEAN     NOT NULL DEFAULT false,
    has_synced           BOOLEAN     NOT NULL DEFAULT false,
    plain_lyrics         TEXT,
    synced_lyrics        TEXT,
    fetch_status         VARCHAR(24) NOT NULL,
    retry_after_seconds  INTEGER,
    detail               TEXT,
    fetched_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (track_id),
    CONSTRAINT ck_track_lyrics_fetch_status CHECK (
        fetch_status IN ('found', 'not_found', 'rate_limited', 'error')
    ),
    CONSTRAINT ck_track_lyrics_match_kind CHECK (
        match_kind IN ('exact', 'search')
    )
);

-- One row per (track, language) a lyric has been translated into.  ``lines`` is
-- a JSON array with one entry per lyric line: the alignment is the contract, and
-- a translation whose line count disagrees with the lyric is refused when read
-- back rather than rendered misaligned.  ``ON DELETE CASCADE``: a translation of
-- a lyric we no longer have is not a fact about anything.
CREATE TABLE IF NOT EXISTS lyrics.track_lyrics_translations (
    track_id    INTEGER     NOT NULL
                    REFERENCES lyrics.track_lyrics (track_id) ON DELETE CASCADE,
    lang        VARCHAR(16) NOT NULL,
    lines       JSONB       NOT NULL,
    provider    VARCHAR(64) NOT NULL,
    mode        VARCHAR(8)  NOT NULL DEFAULT 'synced',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (track_id, lang)
);

COMMENT ON TABLE lyrics.track_lyrics IS
    'The cached lyric of one track (roadmap F-4), with the provider (lrclib) and the time it was fetched: found, not_found, rate_limited or error';
COMMENT ON COLUMN lyrics.track_lyrics.provider IS
    'Who answered the lookup: lrclib for every lyric - recorded so a second provider cannot silently overwrite the provenance of the first';
COMMENT ON COLUMN lyrics.track_lyrics.provider_id IS
    'The provider''s own id for the record, when it gave one (LRCLIB''s numeric id)';
COMMENT ON COLUMN lyrics.track_lyrics.match_kind IS
    'exact | search - the signature endpoint (/api/get) or the name fallback (/api/search) found this record';
COMMENT ON COLUMN lyrics.track_lyrics.instrumental IS
    'The provider marks this track as having no words; the pane states that instead of inventing a lyric';
COMMENT ON COLUMN lyrics.track_lyrics.has_synced IS
    'A timed lyric is stored - the precondition the two modes (synced/plain) read';
COMMENT ON COLUMN lyrics.track_lyrics.plain_lyrics IS
    'The untimed lyric text, exactly as the provider sent it';
COMMENT ON COLUMN lyrics.track_lyrics.synced_lyrics IS
    'The LRC timed lyric text ([mm:ss.xx] per line), exactly as the provider sent it';
COMMENT ON COLUMN lyrics.track_lyrics.fetch_status IS
    'found | not_found (the provider answered) - rate_limited | error (it refused, or the call failed): never collapsed, because "no lyric exists" is not "we could not ask"';
COMMENT ON COLUMN lyrics.track_lyrics.retry_after_seconds IS
    'What a 429 asked us to wait, kept whether or not the wait was inside the client''s cap; it is honoured before any further request';
COMMENT ON COLUMN lyrics.track_lyrics.detail IS
    'The provider''s or the network''s own words for a not-found, rate-limited or errored lookup';
COMMENT ON COLUMN lyrics.track_lyrics.fetched_at IS
    'When this row was written by the database clock - every fetch, including a re-fetch';
COMMENT ON TABLE lyrics.track_lyrics_translations IS
    'One lyric translated into one language (roadmap F-4), one JSON entry per lyric line so it can be shown line for line beside the original';
COMMENT ON COLUMN lyrics.track_lyrics_translations.lang IS
    'A language tag: de, en, pt-BR';
COMMENT ON COLUMN lyrics.track_lyrics_translations.lines IS
    'One entry per lyric line, in order; a different line count is refused when read back rather than shown misaligned';
COMMENT ON COLUMN lyrics.track_lyrics_translations.provider IS
    'Who translated it: llm:<model>';
