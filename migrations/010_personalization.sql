-- ============================================================================
-- Migration 010: Personalization, learning and chat persistence
--
-- Adds the storage the continuous-learning layer needs:
--   app_feedback       every explicit + implicit taste signal
--   chat_sessions      durable chat sessions
--   chat_messages      every chat turn with provider/model/intent metadata
--   taste_profiles     versioned, recomputable taste model per user
--   taste_snapshots    period-over-period snapshots for drift detection
--   learning_runs      audit trail for ingest/enrich/learn/digest jobs
--   sync_state         bookkeeping cursors for continuous Spotify ingest
--   artists.genres     Spotify artist genres (the genre analytics source)
-- ============================================================================
-- Apply: uv run python scripts/apply_migrations.py
-- ============================================================================

-- ── Taste signals ───────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS app_feedback (
    id          BIGSERIAL PRIMARY KEY,
    user_id     VARCHAR(64) NOT NULL DEFAULT 'default',
    signal      VARCHAR(32) NOT NULL,
    track_id    BIGINT REFERENCES tracks (id) ON DELETE SET NULL,
    artist_id   BIGINT REFERENCES artists (id) ON DELETE SET NULL,
    playlist_id BIGINT,
    weight      REAL NOT NULL DEFAULT 1.0,
    source      VARCHAR(32) NOT NULL DEFAULT 'ui',
    context     JSONB NOT NULL DEFAULT '{}'::jsonb,
    note        TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_app_feedback_created_at ON app_feedback (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_app_feedback_track ON app_feedback (track_id);
CREATE INDEX IF NOT EXISTS idx_app_feedback_artist ON app_feedback (artist_id);
CREATE INDEX IF NOT EXISTS idx_app_feedback_signal ON app_feedback (signal);
CREATE INDEX IF NOT EXISTS idx_app_feedback_user_time ON app_feedback (user_id, created_at DESC);

COMMENT ON TABLE app_feedback IS 'Explicit + implicit taste signals (like/skip/save/queue) feeding the learning engine';

-- ── Chat persistence ────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS chat_sessions (
    session_id  VARCHAR(128) PRIMARY KEY,
    title       TEXT,
    started_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    turn_count  INTEGER NOT NULL DEFAULT 0,
    last_intent VARCHAR(48),
    archived    BOOLEAN NOT NULL DEFAULT FALSE,
    metadata    JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE INDEX IF NOT EXISTS idx_chat_sessions_updated ON chat_sessions (updated_at DESC);

CREATE TABLE IF NOT EXISTS chat_messages (
    id         BIGSERIAL PRIMARY KEY,
    session_id VARCHAR(128) NOT NULL REFERENCES chat_sessions (session_id) ON DELETE CASCADE,
    role       VARCHAR(16) NOT NULL,
    content    TEXT NOT NULL DEFAULT '',
    intent     VARCHAR(48),
    provider   VARCHAR(32),
    model      VARCHAR(64),
    latency_ms INTEGER,
    tool_calls JSONB NOT NULL DEFAULT '[]'::jsonb,
    sources    JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_chat_messages_session ON chat_messages (session_id, id);
CREATE INDEX IF NOT EXISTS idx_chat_messages_created ON chat_messages (created_at DESC);

COMMENT ON TABLE chat_messages IS 'Durable chat turns; the in-memory ConversationManager is a cache in front of this';

-- ── Taste model ─────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS taste_profiles (
    id                 BIGSERIAL PRIMARY KEY,
    user_id            VARCHAR(64) NOT NULL DEFAULT 'default',
    computed_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    class              VARCHAR(24) NOT NULL DEFAULT 'rolling',
    lookback_days      INTEGER NOT NULL DEFAULT 365,
    version            INTEGER NOT NULL DEFAULT 1,
    confidence         REAL NOT NULL DEFAULT 0,
    sample_plays       INTEGER NOT NULL DEFAULT 0,
    feature_prefs      JSONB NOT NULL DEFAULT '{}'::jsonb,
    artist_affinity    JSONB NOT NULL DEFAULT '[]'::jsonb,
    genre_affinity     JSONB NOT NULL DEFAULT '[]'::jsonb,
    mood_mix           JSONB NOT NULL DEFAULT '{}'::jsonb,
    context_patterns   JSONB NOT NULL DEFAULT '{}'::jsonb,
    novelty_preference REAL,
    energy_preference  REAL,
    valence_preference REAL,
    diversity_score    REAL,
    narrative          TEXT,
    metrics            JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE INDEX IF NOT EXISTS idx_taste_profiles_user_time ON taste_profiles (user_id, computed_at DESC);

COMMENT ON TABLE taste_profiles IS 'Versioned taste model recomputed by the learning engine; never overwritten in place';

CREATE TABLE IF NOT EXISTS taste_snapshots (
    id            BIGSERIAL PRIMARY KEY,
    user_id       VARCHAR(64) NOT NULL DEFAULT 'default',
    period_start  DATE NOT NULL,
    period_end    DATE NOT NULL,
    plays         INTEGER NOT NULL DEFAULT 0,
    hours         REAL NOT NULL DEFAULT 0,
    distinct_artists INTEGER NOT NULL DEFAULT 0,
    top_artists   JSONB NOT NULL DEFAULT '[]'::jsonb,
    top_tracks    JSONB NOT NULL DEFAULT '[]'::jsonb,
    top_genres    JSONB NOT NULL DEFAULT '[]'::jsonb,
    feature_means JSONB NOT NULL DEFAULT '{}'::jsonb,
    drift_score   REAL,
    narrative     TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (user_id, period_start, period_end)
);

COMMENT ON TABLE taste_snapshots IS 'Per-period listening snapshots used for drift and era comparisons';

-- ── Job audit + ingest bookkeeping ──────────────────────────────────────────
CREATE TABLE IF NOT EXISTS learning_runs (
    id              BIGSERIAL PRIMARY KEY,
    kind            VARCHAR(48) NOT NULL,
    status          VARCHAR(24) NOT NULL DEFAULT 'running',
    started_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at     TIMESTAMPTZ,
    items_processed INTEGER NOT NULL DEFAULT 0,
    items_created   INTEGER NOT NULL DEFAULT 0,
    details         JSONB NOT NULL DEFAULT '{}'::jsonb,
    error           TEXT
);

CREATE INDEX IF NOT EXISTS idx_learning_runs_kind_time ON learning_runs (kind, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_learning_runs_status ON learning_runs (status);

CREATE TABLE IF NOT EXISTS sync_state (
    source      VARCHAR(48) PRIMARY KEY,
    cursor      TEXT,
    last_run_at TIMESTAMPTZ,
    last_status VARCHAR(24),
    last_error  TEXT,
    items_total BIGINT NOT NULL DEFAULT 0,
    details     JSONB NOT NULL DEFAULT '{}'::jsonb
);

COMMENT ON TABLE sync_state IS 'Per-source ingest cursors for continuous Spotify ingest jobs';

-- ── Artist genres (genre analytics + genre affinity learning) ───────────────
ALTER TABLE artists ADD COLUMN IF NOT EXISTS genres JSONB NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE artists ADD COLUMN IF NOT EXISTS genre_synced_at TIMESTAMPTZ;
ALTER TABLE artists ADD COLUMN IF NOT EXISTS popularity INTEGER;

CREATE INDEX IF NOT EXISTS idx_artists_genres ON artists USING GIN (genres);
CREATE INDEX IF NOT EXISTS idx_artists_genre_synced ON artists (genre_synced_at);
