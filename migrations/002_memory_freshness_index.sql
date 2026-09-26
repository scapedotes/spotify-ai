-- ============================================================================
-- Migration 002: Memory Freshness Index
-- Adds composite index for freshness-based sorting of conversation_memory.
-- Enables efficient "oldest-recalled-first" re-ranking.
-- ============================================================================
-- Apply: psql -h <host> -U spotify_admin -d spotify -f 002_memory_freshness_index.sql
-- ============================================================================

BEGIN;

-- Freshness sort index: rows that were never recalled bubble to the top,
-- then oldest-recalled-first. Used by MemoryStore.recall_all().
CREATE INDEX IF NOT EXISTS idx_conversation_memory_freshness
    ON conversation_memory (
        session_id,
        COALESCE(last_recalled_at, created_at) DESC,
        created_at DESC
    );

COMMIT;
