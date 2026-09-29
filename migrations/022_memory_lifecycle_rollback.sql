-- ============================================================================
-- Rollback for 022: the memory lifecycle ledger (roadmap F-10)
--
-- Drops the ledger, not the schema: ``lifecycle`` is shared with 021's
-- ``data_erasure_log``, which is the proof that an erasure happened and must
-- outlive the feature that wrote it.  Dropping the schema here would take that
-- evidence with it, so this rollback is deliberately narrower than the migration.
--
-- The memories themselves are untouched either way: this table only ever held
-- judgements *about* them (importance, identity, merge counts), and every one of
-- those is recomputed from the memory text if the feature is reinstalled.
--
-- Apply: uv run python scripts/apply_migrations.py --rollback
-- ============================================================================

DROP TABLE IF EXISTS lifecycle.memory_entry;
