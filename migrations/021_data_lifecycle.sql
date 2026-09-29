-- ============================================================================
-- Migration 021: the erasure audit log (roadmap H-9)
--
-- H-9's acceptance clause is *"An erasure request removes the data and the audit
-- row proves it"*, and this table is that proof.  ``DELETE /api/gdpr/data``
-- writes one row here **first**, commits it on its own, and only then runs a
-- single ``DELETE`` against the application tables; when the deletion ends (or
-- fails) the same row is completed with the per-table counts.  The row therefore
-- describes what was removed even though the data it describes is gone.
--
-- **Why its own schema.**  ``lifecycle``, for the reason 014's, 015's, 016's and
-- 017's live in ``genre``, ``covers``, ``studio`` and ``lyrics``: the schema hash
-- and the drift guard cover ``public`` only, so a new audit table beside five
-- others on one database cannot look like schema drift to them.  The ORM mirrors
-- this file (a ``before_create`` hook creates the schema), so
-- ``Base.metadata.create_all`` — the bootstrap and the drift guard's rebuild
-- half — and a migrated database still agree.
--
-- **Why it is never swept.**  Retention windows live in one place
-- (``spotify_ai.services.data_lifecycle``) and the audit window is ``None``:
-- retiring the evidence would defeat the point of writing it.
--
-- ``requested_at`` is ``timestamptz`` with a ``now()`` default, so the database's
-- clock — not the caller's — is the authority for "when did the erasure happen".
--
-- Apply: uv run python scripts/apply_migrations.py
-- ============================================================================

CREATE SCHEMA IF NOT EXISTS lifecycle;

-- One row per erasure request.  ``status`` tells a completed run from a failed
-- one; ``rows_deleted``/``detail`` say how much was removed, which is what makes
-- this a proof rather than a record that something was asked for.
CREATE TABLE IF NOT EXISTS lifecycle.data_erasure_log (
    id             BIGSERIAL   PRIMARY KEY,
    scope          VARCHAR(64) NOT NULL DEFAULT 'all',
    status         VARCHAR(16) NOT NULL DEFAULT 'started',
    requested_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at    TIMESTAMPTZ,
    tables_cleared INTEGER     NOT NULL DEFAULT 0,
    rows_deleted   BIGINT      NOT NULL DEFAULT 0,
    detail         JSONB       NOT NULL DEFAULT '{}'::jsonb,
    error          TEXT,
    CONSTRAINT ck_data_erasure_status CHECK (
        status IN ('started', 'completed', 'failed')
    )
);

COMMENT ON TABLE lifecycle.data_erasure_log IS
    'One erasure request per row (roadmap H-9), written before the deletion and kept after it: the proof that the data was removed';
COMMENT ON COLUMN lifecycle.data_erasure_log.scope IS
    'What the request covered: ''all'' for the GDPR delete-all path, so a future scoped request is distinguishable in the same trail';
COMMENT ON COLUMN lifecycle.data_erasure_log.status IS
    'started (written before any DELETE) | completed | failed - the row outlives the data it records either way';
COMMENT ON COLUMN lifecycle.data_erasure_log.requested_at IS
    'When the audit row was written, from the database clock - strictly before the first DELETE of the erasure';
COMMENT ON COLUMN lifecycle.data_erasure_log.tables_cleared IS
    'How many tables the erasure actually emptied (missing tables are skipped)';
COMMENT ON COLUMN lifecycle.data_erasure_log.rows_deleted IS
    'How many rows the erasure removed, summed across tables';
COMMENT ON COLUMN lifecycle.data_erasure_log.detail IS
    'Per-table row counts as JSON, keyed by table name: what "proves it" points at';
COMMENT ON COLUMN lifecycle.data_erasure_log.error IS
    'The failure, when status is ''failed'' - the one case where the audit row matters most';
