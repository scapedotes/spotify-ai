-- ============================================================================
-- Migration 026: Roadmap v6 persistent learning + playlist undo snapshots
--
-- * Promotes memory `pinned`/`retired` flags from `sync_state` JSONB to
--   first-class indexed timestamps on `conversation_memory` (P3.1).
-- * Persists suggested-prompt dismissals/feedback across restarts (P3.1/P3.2).
-- * Stores natural-language learning Directives (P3.4).
-- * Stores 24h DB-backed playlist undo snapshots (P2.4).
--
-- Apply: uv run python scripts/apply_migrations.py
-- ============================================================================

ALTER TABLE public.conversation_memory
    ADD COLUMN IF NOT EXISTS pinned_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS retired_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS ix_conversation_memory_pinned_at
    ON public.conversation_memory (pinned_at)
    WHERE pinned_at IS NOT NULL;

CREATE INDEX IF NOT EXISTS ix_conversation_memory_retired_at
    ON public.conversation_memory (retired_at)
    WHERE retired_at IS NOT NULL;

CREATE TABLE IF NOT EXISTS public.prompt_feedback (
    id           BIGSERIAL PRIMARY KEY,
    session_key  VARCHAR(160) NOT NULL,
    action       VARCHAR(16)  NOT NULL,
    label        VARCHAR(200) NOT NULL DEFAULT '',
    query        VARCHAR(500) NOT NULL DEFAULT '',
    kind         VARCHAR(64),
    created_at   TIMESTAMPTZ  NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_prompt_feedback_session_key
    ON public.prompt_feedback (session_key, created_at DESC);

CREATE INDEX IF NOT EXISTS ix_prompt_feedback_dismissed
    ON public.prompt_feedback (session_key, query)
    WHERE action = 'dismiss';

CREATE TABLE IF NOT EXISTS public.learning_directive (
    id           BIGSERIAL PRIMARY KEY,
    directive    VARCHAR(500) NOT NULL,
    enabled      BOOLEAN NOT NULL DEFAULT TRUE,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.playlist_undo_snapshot (
    id            BIGSERIAL PRIMARY KEY,
    playlist_id   VARCHAR(64) NOT NULL,
    playlist_name VARCHAR(200) NOT NULL DEFAULT '',
    previous_uris JSONB NOT NULL DEFAULT '[]'::jsonb,
    new_uris      JSONB NOT NULL DEFAULT '[]'::jsonb,
    reason        VARCHAR(200) NOT NULL DEFAULT '',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at    TIMESTAMPTZ NOT NULL,
    undone_at     TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS ix_playlist_undo_snapshot_playlist
    ON public.playlist_undo_snapshot (playlist_id, created_at DESC);

CREATE INDEX IF NOT EXISTS ix_playlist_undo_snapshot_expires
    ON public.playlist_undo_snapshot (expires_at);

CREATE TABLE IF NOT EXISTS public.mcp_server (
    id           BIGSERIAL PRIMARY KEY,
    name         VARCHAR(64)  NOT NULL UNIQUE,
    url          VARCHAR(512) NOT NULL,
    enabled      BOOLEAN      NOT NULL DEFAULT TRUE,
    bearer_token VARCHAR(512) NOT NULL DEFAULT '',
    description  VARCHAR(200) NOT NULL DEFAULT '',
    created_at   TIMESTAMPTZ  NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ  NOT NULL DEFAULT now()
);
