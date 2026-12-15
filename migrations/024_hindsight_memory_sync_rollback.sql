-- ============================================================================
-- Rollback for Migration 024: Hindsight memory sync ledger
--
-- Non-destructive to user data: drops only the new sync ledger table and
-- indexes added by 024_hindsight_memory_sync.sql. Never deletes rows from
-- public.conversation_memory.
-- ============================================================================

DROP INDEX IF EXISTS lifecycle.ix_memory_entry_last_evidence;
DROP INDEX IF EXISTS lifecycle.ix_hindsight_sync_status;
DROP TABLE IF EXISTS lifecycle.hindsight_sync_state;
