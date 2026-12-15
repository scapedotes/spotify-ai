-- ============================================================================
-- Migration 024: Hindsight memory sync ledger & legacy lifecycle backfill
--
-- Keeps all new tables inside the ``lifecycle`` schema (beside 021 and 022)
-- so ``public`` schema reconciliation hashes remain untouched and the migration
-- is 100% idempotent and non-destructive.
--
-- What this migration does:
--   1. Creates ``lifecycle.hindsight_sync_state`` to track per-memory Hindsight
--      mirror status, vector embedding generation, and last sync error/timestamp.
--   2. Adds indexes for fast Hindsight sync sweeps and recency-ordered recall.
--   3. Idempotently backfills every legacy ``public.conversation_memory`` row
--      into ``lifecycle.memory_entry`` and ``lifecycle.hindsight_sync_state``
--      (ON CONFLICT DO NOTHING) without losing or overwriting existing rows.
--
-- Apply: python scripts/apply_migrations.py
-- Rollback: migrations/024_hindsight_memory_sync_rollback.sql
-- ============================================================================

CREATE SCHEMA IF NOT EXISTS lifecycle;

CREATE TABLE IF NOT EXISTS lifecycle.hindsight_sync_state (
    memory_id        BIGINT       PRIMARY KEY
                     REFERENCES public.conversation_memory(id) ON DELETE CASCADE,
    sync_status      VARCHAR(24)  NOT NULL DEFAULT 'pending',
    hindsight_doc_id VARCHAR(128),
    vector_ready     BOOLEAN      NOT NULL DEFAULT FALSE,
    last_synced_at   TIMESTAMPTZ,
    last_error       TEXT,
    updated_at       TIMESTAMPTZ  NOT NULL DEFAULT now(),
    CONSTRAINT ck_hindsight_sync_status
        CHECK (sync_status IN ('pending', 'synced', 'local_only', 'failed'))
);

CREATE INDEX IF NOT EXISTS ix_hindsight_sync_status
    ON lifecycle.hindsight_sync_state (sync_status, updated_at DESC);

CREATE INDEX IF NOT EXISTS ix_memory_entry_last_evidence
    ON lifecycle.memory_entry (last_evidence_at DESC NULLS LAST);

-- Backfill legacy conversation_memory rows into lifecycle.memory_entry
-- without touching any already-tracked rows.
INSERT INTO lifecycle.memory_entry (
    memory_id,
    dedupe_key,
    importance,
    merge_count,
    last_evidence_at,
    created_at,
    updated_at
)
SELECT
    cm.id,
    md5(lower(trim(regexp_replace(COALESCE(cm.memory_text, ''), '\s+', ' ', 'g')))),
    CASE
        WHEN cm.memory_type = 'preference' THEN 0.75
        WHEN cm.memory_type = 'behavioral_pattern' THEN 0.65
        ELSE 0.55
    END,
    0,
    COALESCE(cm.created_at, now()),
    COALESCE(cm.created_at, now()),
    now()
FROM public.conversation_memory cm
WHERE NOT EXISTS (
    SELECT 1 FROM lifecycle.memory_entry me WHERE me.memory_id = cm.id
)
ON CONFLICT (memory_id) DO NOTHING;

-- Seed lifecycle.hindsight_sync_state for all memories so the sync worker
-- knows which rows already have 768-dim vectors vs need backfill.
INSERT INTO lifecycle.hindsight_sync_state (
    memory_id,
    sync_status,
    vector_ready,
    updated_at
)
SELECT
    cm.id,
    CASE WHEN cm.memory_vector IS NOT NULL THEN 'synced' ELSE 'pending' END,
    (cm.memory_vector IS NOT NULL),
    now()
FROM public.conversation_memory cm
ON CONFLICT (memory_id) DO NOTHING;

COMMENT ON TABLE lifecycle.hindsight_sync_state IS
    'Tracks per-memory Hindsight mirror & 768-dim vector backfill status (Migration 024). Cascade-deleted with conversation_memory.';
