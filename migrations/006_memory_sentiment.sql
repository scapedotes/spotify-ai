-- Migration 006: Add sentiment & mood columns to conversation_memory.
--
-- These columns enable semantic-vs-sentimental memory differentiation:
--   sentiment_score  FLOAT  — 0.0 (negative) to 1.0 (positive), 0.5 neutral
--   mood_tag         VARCHAR(32) — human-readable label (happy, sad, etc.)

ALTER TABLE conversation_memory
    ADD COLUMN IF NOT EXISTS sentiment_score FLOAT,
    ADD COLUMN IF NOT EXISTS mood_tag VARCHAR(32);
