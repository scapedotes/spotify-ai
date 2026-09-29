-- ============================================================================
-- Migration 022: the memory lifecycle ledger (roadmap F-10)
--
-- F-10 gives every stored memory a life: how important it is, how many times it
-- has been restated (consolidation), what superseded it, and — through decay —
-- when it stops being worth recalling.  That is per-memory state beside
-- ``conversation_memory``, and it lives here rather than as columns on the
-- public table for one measured reason.
--
-- **Why its own table in the `lifecycle` schema, not columns on the table.**
-- ``migrations/expected_schema_hash.txt`` and ``expected_rebuild_hash.txt`` pin
-- the ``public`` schema, and ``tests/test_schema_reconciliation.py`` reconciles
-- live against a from-scratch rebuild.  Adding a column to
-- ``public.conversation_memory`` would move that hash, so the guard would fail on
-- a database where this file has not been applied — which is exactly the state
-- H-9's 021 is in ("written, not applied to live").  A table in the ``lifecycle``
-- schema, beside 021's ``data_erasure_log``, is invisible to a guard that covers
-- ``public`` only, so this migration can be written, tested and applied at the
-- owner's convenience without ever breaking the reconciliation.
--
-- **Why ``memory_id`` is the primary key.**  There is exactly one life per
-- memory: a second row for the same id would be two answers to "how important is
-- this?", which is the class of bug this table exists to prevent.  The foreign key
-- carries ``ON DELETE CASCADE``, so erasing a memory (H-9's path, or the
-- browser's delete) takes its ledger row with it and cannot leave an orphan
-- claiming importance for a memory that is gone.
--
-- **Why retirement is *not* here.**  Retirement already has one home — F-11's
-- flag in ``sync_state``, read and written only through
-- ``spotify_ai/ai/memory/lifecycle.py``, and already rendered by the browser.  A
-- second ``retired_at`` column would be a second truth, so the decay sweep
-- retires through that same seam instead of writing here.
--
-- ``superseded_by`` self-references the *memory*, not this table, so the trail
-- points at the row a reader can open — and ``ON DELETE SET NULL`` keeps the
-- survivor from blocking the erasure of what it superseded.
--
-- Apply: uv run python scripts/apply_migrations.py
-- ============================================================================

CREATE TABLE IF NOT EXISTS lifecycle.memory_entry (
    memory_id        BIGINT           PRIMARY KEY
                     REFERENCES public.conversation_memory(id) ON DELETE CASCADE,
    dedupe_key       VARCHAR(128),
    importance       DOUBLE PRECISION NOT NULL DEFAULT 0.5,
    merge_count      INTEGER          NOT NULL DEFAULT 0,
    superseded_by    BIGINT           REFERENCES public.conversation_memory(id)
                     ON DELETE SET NULL,
    last_evidence_at TIMESTAMPTZ,
    created_at       TIMESTAMPTZ      NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ      NOT NULL DEFAULT now(),
    CONSTRAINT ck_memory_entry_importance CHECK (importance >= 0 AND importance <= 1)
);

-- The lookup the write path makes on every candidate: "is this fact already
-- stored?".  Partial index on the rows that can answer it (a retired or
-- superseded row is never a merge target, so it need not be in the index).
CREATE INDEX IF NOT EXISTS ix_memory_entry_dedupe_key
    ON lifecycle.memory_entry (dedupe_key)
    WHERE dedupe_key IS NOT NULL AND superseded_by IS NULL;

-- The sweep's access path: lowest importance first, so a bounded pass spends its
-- budget on the rows most likely to be retired.
CREATE INDEX IF NOT EXISTS ix_memory_entry_importance
    ON lifecycle.memory_entry (importance);

COMMENT ON TABLE lifecycle.memory_entry IS
    'One life per stored memory (roadmap F-10): identity for consolidation, importance, and how often the fact has been restated. Cascade-deleted with its memory.';
COMMENT ON COLUMN lifecycle.memory_entry.memory_id IS
    'The conversation_memory row this ledger describes — one row per memory, never two';
COMMENT ON COLUMN lifecycle.memory_entry.dedupe_key IS
    'The identity of the statement (spotify_ai.ai.memory.lifecycle.dedupe_key): what makes two memories the same fact. NULL for rows written before F-10, which the lookup still matches by reading their text';
COMMENT ON COLUMN lifecycle.memory_entry.importance IS
    'How much the memory is worth, 0..1; decayed by age since last_evidence_at to decide retirement (the sweep only retires below PROTECT_IMPORTANCE)';
COMMENT ON COLUMN lifecycle.memory_entry.merge_count IS
    'How many times this fact has been restated and merged instead of duplicated — the visible number that says consolidation happened';
COMMENT ON COLUMN lifecycle.memory_entry.superseded_by IS
    'The newer memory that replaced this one, or NULL; a superseded row is kept for the trail and is never a merge target';
COMMENT ON COLUMN lifecycle.memory_entry.last_evidence_at IS
    'When this memory was last supported by evidence — recalled into context, or restated in a turn. The clock decay reads.';
