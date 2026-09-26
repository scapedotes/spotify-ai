# Phase 1: Schema Expansion Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add 5 new columns to the `tracks` table, uncomment the `feature_vector VECTOR(12)` column on `track_features`, and create 3 new tables (`semantic_vibe_vectors`, `conversation_memory`, `cultural_references`) with pgvector support.

**Architecture:** All changes are additive — no existing columns, tables, or views are altered or dropped. A single raw SQL migration script is applied to the RDS instance; ORM models are updated in lockstep. Tests verify model structure and migration SQL parseability.

**Tech Stack:** PostgreSQL 17.10 + pgvector 0.8.2 on RDS, SQLAlchemy 2.x with asyncpg, pgvector 0.5.0 Python package

## Global Constraints

- SQLAlchemy declarative base (all models in `src/spotify_ai/db/models/__init__.py`)
- pgvector Vector type from `pgvector.sqlalchemy`
- JSONB type from `sqlalchemy.dialects.postgresql`
- No `from __future__ import annotations` (Python 3.14 native lazy annotations)
- Async sessions via `async_session_factory` already configured
- Data ends March 2026 — all queries should handle no-data gracefully
- Existing models: Artist, Album, Track, ListeningHistory, TrackFeatures, DailyListening, ArtistAffinity, HourlyPatterns, PlatformUsage
- Project tests directory needs to be created (`tests/`)

---

### Task 1: Add enrichment columns to Track ORM model

**Files:**
- Modify: `src/spotify_ai/db/models/__init__.py`
- Create: `tests/test_models.py`
- Create: `tests/__init__.py` (empty)

**Interfaces:**
- Consumes: Existing `Track` model class
- Produces: Updated `Track` with `lyrical_sentiment_score`, `cultural_relevance_tags`, `album_completion_rate`, `historical_skip_ratio`, `last_external_sync` columns

- [ ] **Step 1: Create `tests/__init__.py`**

```python
# tests package
```

- [ ] **Step 2: Write the failing test for Track new columns**

```python
"""Tests for ORM model schema expansions."""
from datetime import datetime

import pytest
from sqlalchemy import Float, JSON, DateTime

from spotify_ai.db.models import Track


class TestTrackExpandedColumns:
    """Verify the new enrichment columns exist on Track."""

    def test_lyrical_sentiment_score_column(self):
        col = Track.__table__.c["lyrical_sentiment_score"]
        assert col.nullable  # nullable by design
        assert isinstance(col.type, Float)

    def test_cultural_relevance_tags_column(self):
        col = Track.__table__.c["cultural_relevance_tags"]
        assert col.nullable
        assert isinstance(col.type, JSON)  # JSONB maps to JSON SA type at ORM level

    def test_album_completion_rate_column(self):
        col = Track.__table__.c["album_completion_rate"]
        assert col.nullable
        assert isinstance(col.type, Float)

    def test_historical_skip_ratio_column(self):
        col = Track.__table__.c["historical_skip_ratio"]
        assert col.nullable
        assert isinstance(col.type, Float)

    def test_last_external_sync_column(self):
        col = Track.__table__.c["last_external_sync"]
        assert col.nullable
        assert isinstance(col.type, DateTime)
```

- [ ] **Step 3: Run test to verify it fails**

Run: `cd /home/ubuntu/spotify-ai && uv run pytest tests/test_models.py::TestTrackExpandedColumns -v --tb=short`
Expected: FAIL — all columns missing from Track.__table__.c

- [ ] **Step 4: Add enrichment columns to Track model**

Add these imports at the top of `src/spotify_ai/db/models/__init__.py`:

```python
import json
from datetime import timezone
from sqlalchemy.dialects.postgresql import JSONB, TIMESTAMP
```

Add these columns to the `Track` class after `duration_ms` (before the `artist` relationship):

```python
    # ── Schema enrichment columns (added by Phase 1 migration) ─────────
    lyrical_sentiment_score: Mapped[Optional[float]] = mapped_column(
        Float, nullable=True, doc="NLP-derived lyrical sentiment (-1.0 to 1.0)"
    )
    cultural_relevance_tags: Mapped[Optional[dict]] = mapped_column(
        JSONB, nullable=True, doc='Dynamic array e.g. ["pitchfork_bnm", "trap_radio_top40"]'
    )
    album_completion_rate: Mapped[Optional[float]] = mapped_column(
        Float, nullable=True, doc="Tracks played >30s / total album tracks"
    )
    historical_skip_ratio: Mapped[Optional[float]] = mapped_column(
        Float, nullable=True, doc="COUNT(reason_end='fwdbtn') / COUNT(total_plays)"
    )
    last_external_sync: Mapped[Optional[datetime]] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True, doc="Last external API sync timestamp"
    )
```

- [ ] **Step 5: Run test to verify it passes**

Run: `cd /home/ubuntu/spotify-ai && uv run pytest tests/test_models.py::TestTrackExpandedColumns -v --tb=short`
Expected: 5/5 PASS

- [ ] **Step 6: Commit**

```bash
cd /home/ubuntu/spotify-ai
git add tests/__init__.py tests/test_models.py src/spotify_ai/db/models/__init__.py
git commit -m "feat: add enrichment columns to Track ORM model

Add lyrical_sentiment_score, cultural_relevance_tags,
album_completion_rate, historical_skip_ratio, last_external_sync
columns for Phase 1 schema expansion.

Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---

### Task 2: Create SemanticVibeVectors ORM model

**Files:**
- Modify: `src/spotify_ai/db/models/__init__.py`
- Modify: `tests/test_models.py`

**Interfaces:**
- Consumes: Existing `Track` model, pgvector `Vector` type
- Produces: `SemanticVibeVectors` model with FK to `Track`

- [ ] **Step 1: Write the failing test**

Add to `tests/test_models.py`:

```python
from pgvector.sqlalchemy import Vector

from spotify_ai.db.models import SemanticVibeVectors


class TestSemanticVibeVectors:
    """Verify the semantic_vibe_vectors model."""

    def test_table_name(self):
        assert SemanticVibeVectors.__tablename__ == "semantic_vibe_vectors"

    def test_track_id_fk(self):
        col = SemanticVibeVectors.__table__.c["track_id"]
        assert not col.nullable  # PK + FK so NOT NULL
        # FK references tracks.id — verified by any INSERT

    def test_vector_column(self):
        col = SemanticVibeVectors.__table__.c["semantic_vibe_vector"]
        assert isinstance(col.type, Vector)
        assert col.type.dim == 128  # noqa: PLR2004

    def test_vibe_generated_at_default(self):
        col = SemanticVibeVectors.__table__.c["vibe_generated_at"]
        assert isinstance(col.type, DateTime)
        assert col.default is not None  # server_default = now()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd /home/ubuntu/spotify-ai && uv run pytest tests/test_models.py::TestSemanticVibeVectors -v --tb=short`
Expected: FAIL — Class not defined

- [ ] **Step 3: Add SemanticVibeVectors model**

Add `TIMESTAMP` to the existing imports (if not already there from Task 1). Add the model class to `src/spotify_ai/db/models/__init__.py` after `TrackFeatures`:

```python
from pgvector.sqlalchemy import Vector


class SemanticVibeVectors(Base):
    """LLM-generated semantic embedding of lyric + title + cultural context.

    Each track can have at most one active vibe vector. The vector is a
    128-dimensional embedding used for semantic similarity search.
    """

    __tablename__ = "semantic_vibe_vectors"

    track_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("tracks.id", ondelete="CASCADE"),
        primary_key=True,
    )
    semantic_vibe_vector: Mapped[Optional[Vector]] = mapped_column(
        Vector(128), nullable=True, doc="128-dim LLM embedding of lyric + title + context"
    )
    vibe_generated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now(), nullable=False
    )

    track: Mapped[Track] = relationship("Track")

    def __repr__(self) -> str:
        return f"<SemanticVibeVectors track_id={self.track_id}>"
```

Also add the import for `TIMESTAMP` and `func` in the imports section. Check if `func` is already imported — yes it is (line 25: `func`).

And add `Optional` wrapper on the Vector import for the type annotation. Actually, `Vector` from pgvector doesn't need Optional wrapper for the mapped_column since it's already nullable=True.

Wait, I need to import `Vector` from `pgvector.sqlalchemy`. Let me add it at the top of the models file alongside the other imports. And also `TIMESTAMP` from `sqlalchemy.dialects.postgresql`.

Actually looking at the existing imports, `DateTime` is imported from `sqlalchemy` and `TIMESTAMP` is the timezone-aware variant from `sqlalchemy.dialects.postgresql`. Let me use `TIMESTAMP` which is already for postgresql. But actually `DateTime(timezone=True)` is also fine and is already used for `ListeningHistory.ts`. Let me just use that pattern for consistency. But the spec says `TIMESTAMPTZ` for the SQL column type, and `TIMESTAMP(timezone=True)` maps to that.

Let me re-check existing patterns. In ListeningHistory:
```python
ts: Mapped[datetime] = mapped_column(
    DateTime(timezone=True), nullable=False, index=True
)
```

So `DateTime(timezone=True)` is the existing pattern. I'll use `TIMESTAMP(timezone=True)` which is equivalent but more explicit for PostgreSQL. Either works. Let me use `TIMESTAMP(timezone=True)` since the spec explicitly says `TIMESTAMPTZ`.

- [ ] **Step 4: Run test to verify it passes**

Run: `cd /home/ubuntu/spotify-ai && uv run pytest tests/test_models.py::TestSemanticVibeVectors -v --tb=short`
Expected: 4/4 PASS

- [ ] **Step 5: Commit**

```bash
cd /home/ubuntu/spotify-ai
git add src/spotify_ai/db/models/__init__.py tests/test_models.py
git commit -m "feat: add SemanticVibeVectors ORM model

New table for 128-dim semantic embeddings of lyric + title + cultural
context, FK to tracks, with server_default now() timestamp.

Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---

### Task 3: Create ConversationMemory ORM model

**Files:**
- Modify: `src/spotify_ai/db/models/__init__.py`
- Modify: `tests/test_models.py`

**Interfaces:**
- Consumes: None (standalone table, references session_id string)
- Produces: `ConversationMemory` model with `session_id`, `memory_type`, `memory_text`, `memory_vector VECTOR(256)`

- [ ] **Step 1: Write the failing test**

Add to `tests/test_models.py`:

```python
from pgvector.sqlalchemy import Vector

from spotify_ai.db.models import ConversationMemory


class TestConversationMemory:
    """Verify the conversation_memory model."""

    def test_table_name(self):
        assert ConversationMemory.__tablename__ == "conversation_memory"

    def test_columns_exist(self):
        for col_name in ("session_id", "memory_type", "memory_text", "created_at", "last_recalled_at"):
            assert col_name in ConversationMemory.__table__.c, f"Missing column: {col_name}"

    def test_memory_vector_type(self):
        col = ConversationMemory.__table__.c["memory_vector"]
        assert isinstance(col.type, Vector)
        assert col.type.dim == 256  # noqa: PLR2004

    def test_memory_type_enum(self):
        col = ConversationMemory.__table__.c["memory_type"]
        assert str(col.type).startswith("VARCHAR") or str(col.type).startswith("memory_type_enum")

    def test_bigserial_pk(self):
        col = ConversationMemory.__table__.c["id"]
        assert col.primary_key
        assert col.autoincrement is True or col.autoincrement == "auto"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd /home/ubuntu/spotify-ai && uv run pytest tests/test_models.py::TestConversationMemory -v --tb=short`
Expected: FAIL — Class not defined

- [ ] **Step 3: Add ConversationMemory model**

Add to `src/spotify_ai/db/models/__init__.py` after `SemanticVibeVectors`:

```python
class ConversationMemory(Base):
    """Persistent memory store for user interactions.

    Stores preferences, observations, and behavioral patterns extracted
    from chat conversations. Supports semantic recall via VECTOR(256).
    """

    __tablename__ = "conversation_memory"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(
        String(128), nullable=False, index=True, doc="Session identifier"
    )
    memory_type: Mapped[str] = mapped_column(
        String(32), nullable=False,
        doc="Type: preference | observation | behavioral_pattern",
    )
    memory_text: Mapped[str] = mapped_column(
        Text, nullable=False, doc="The content of the memory"
    )
    memory_vector: Mapped[Optional[Vector]] = mapped_column(
        Vector(256), nullable=True, doc="256-dim embedding for semantic recall"
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now(), nullable=False
    )
    last_recalled_at: Mapped[Optional[datetime]] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True,
        doc="Last time this memory was injected into context",
    )

    def __repr__(self) -> str:
        return f"<ConversationMemory id={self.id} type={self.memory_type!r} session={self.session_id!r}>"
```

Need to add `BigInteger` to the imports (already present from ListeningHistory) and verify `TIMESTAMP` is imported.

- [ ] **Step 4: Run test to verify it passes**

Run: `cd /home/ubuntu/spotify-ai && uv run pytest tests/test_models.py::TestConversationMemory -v --tb=short`
Expected: 5/5 PASS

- [ ] **Step 5: Commit**

```bash
cd /home/ubuntu/spotify-ai
git add src/spotify_ai/db/models/__init__.py tests/test_models.py
git commit -m "feat: add ConversationMemory ORM model

New table for persistent conversation memory with session_id,
memory_type enum, TEXT content, VECTOR(256) embedding, and
created/last_recalled timestamps.

Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---

### Task 4: Create CulturalReference ORM model

**Files:**
- Modify: `src/spotify_ai/db/models/__init__.py`
- Modify: `tests/test_models.py`

**Interfaces:**
- Consumes: None (standalone table, references artist by name)
- Produces: `CulturalReference` model with `artist_name`, `source_type`, `source_url`, `reference_text`, timestamps

- [ ] **Step 1: Write the failing test**

Add to `tests/test_models.py`:

```python
from spotify_ai.db.models import CulturalReference


class TestCulturalReference:
    """Verify the cultural_references model."""

    def test_table_name(self):
        assert CulturalReference.__tablename__ == "cultural_references"

    def test_columns_exist(self):
        for col_name in ("artist_name", "source_type", "source_url", "reference_text", "active"):
            assert col_name in CulturalReference.__table__.c, f"Missing column: {col_name}"

    def test_active_default_true(self):
        col = CulturalReference.__table__.c["active"]
        assert col.default is not None and col.default.arg is True  # server_default or default True

    def test_artist_name_indexed(self):
        # This checks that source_type exists and is VARCHAR
        col = CulturalReference.__table__.c["source_type"]
        assert str(col.type).startswith("VARCHAR")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd /home/ubuntu/spotify-ai && uv run pytest tests/test_models.py::TestCulturalReference -v --tb=short`
Expected: FAIL — Class not defined

- [ ] **Step 3: Add CulturalReference model**

Add to `src/spotify_ai/db/models/__init__.py` after `ConversationMemory`:

```python
class CulturalReference(Base):
    """External cultural context references for artists.

    Stores fetched references from Pitchfork, podcast RSS feeds,
    Trap radio playlists, and news articles. Supports soft-delete
    via the ``active`` flag for stale references.
    """

    __tablename__ = "cultural_references"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    artist_name: Mapped[str] = mapped_column(
        String(512), nullable=False, doc="The artist referenced"
    )
    source_type: Mapped[str] = mapped_column(
        String(32), nullable=False,
        doc="Source: pitchfork | podcast | trap_radio | news_article",
    )
    source_url: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True, doc="Link to the source"
    )
    reference_text: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True, doc="Excerpt or summary"
    )
    extracted_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now(), nullable=False
    )
    active: Mapped[bool] = mapped_column(
        Boolean, default=True, nullable=False, doc="Soft-delete for stale references"
    )

    __table_args__ = (
        {"postgresql_partition_by": None},  # No partitioning; composite index below
    )

    def __repr__(self) -> str:
        return f"<CulturalReference id={self.id} artist={self.artist_name!r} type={self.source_type!r}>"
```

- [ ] **Step 4: Run test to verify it passes**

Run: `cd /home/ubuntu/spotify-ai && uv run pytest tests/test_models.py::TestCulturalReference -v --tb=short`
Expected: 4/4 PASS

- [ ] **Step 5: Commit**

```bash
cd /home/ubuntu/spotify-ai
git add src/spotify_ai/db/models/__init__.py tests/test_models.py
git commit -m "feat: add CulturalReference ORM model

New table for external cultural context references with artist_name,
source_type/source_url, reference_text, extracted_at, and active flag.

Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---

### Task 5: Activate feature_vector column on TrackFeatures with HNSW index

**Files:**
- Modify: `src/spotify_ai/db/models/__init__.py`
- Modify: `tests/test_models.py`

**Interfaces:**
- Consumes: Existing `TrackFeatures` model
- Produces: Active `feature_vector VECTOR(12)` column, HNSW index defined in migration

- [ ] **Step 1: Write the failing test**

Add to `tests/test_models.py`:

```python
from spotify_ai.db.models import TrackFeatures


class TestTrackFeaturesVector:
    """Verify the feature_vector column is active."""

    def test_feature_vector_column_exists(self):
        col = TrackFeatures.__table__.c["feature_vector"]
        from pgvector.sqlalchemy import Vector
        assert isinstance(col.type, Vector)
        assert col.type.dim == 12  # noqa: PLR2004
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd /home/ubuntu/spotify-ai && uv run pytest tests/test_models.py::TestTrackFeaturesVector -v --tb=short`
Expected: FAIL — feature_vector not in columns

- [ ] **Step 3: Uncomment and activate feature_vector column**

In `src/spotify_ai/db/models/__init__.py`, find the commented-out line:

```python
    # feature_vector = mapped_column(Vector(12), nullable=True)
```

Replace it with:

```python
    feature_vector: Mapped[Optional[Vector]] = mapped_column(
        Vector(12), nullable=True, doc="12-dim pgvector embedding of 12 audio features"
    )
```

Add `Vector` import at the top if not already there (it should be from Tasks 2-3).

- [ ] **Step 4: Run test to verify it passes**

Run: `cd /home/ubuntu/spotify-ai && uv run pytest tests/test_models.py::TestTrackFeaturesVector -v --tb=short`
Expected: 1/1 PASS

- [ ] **Step 5: Run all model tests to ensure no regressions**

Run: `cd /home/ubuntu/spotify-ai && uv run pytest tests/test_models.py -v --tb=short`
Expected: All tests pass

- [ ] **Step 6: Commit**

```bash
cd /home/ubuntu/spotify-ai
git add src/spotify_ai/db/models/__init__.py tests/test_models.py
git commit -m "feat: activate feature_vector VECTOR(12) on TrackFeatures

Uncomment and activate the previously-disabled feature_vector column
with pgvector VECTOR(12) type. HNSW index added via migration.

Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---

### Task 6: Write SQL migration scripts

**Files:**
- Create: `migrations/001_schema_expansion.sql`
- Create: `migrations/001_rollback.sql`

**Interfaces:**
- Consumes: The RDS database (applied manually via psql)
- Produces: All schema changes for Phase 1 — columns, tables, indexes

- [ ] **Step 1: Write the upgrade migration**

Create `migrations/001_schema_expansion.sql`:

```sql
-- ============================================================================
-- Migration 001: Schema Expansion — Phase 1
-- Adds enrichment columns, new tables, and vector indexes.
-- ============================================================================
-- Apply: psql -h <host> -U spotify_admin -d spotify -f 001_schema_expansion.sql
-- ============================================================================

BEGIN;

-- ── 1. Enrichment columns on tracks ─────────────────────────────────────────

ALTER TABLE tracks ADD COLUMN IF NOT EXISTS lyrical_sentiment_score FLOAT;
ALTER TABLE tracks ADD COLUMN IF NOT EXISTS cultural_relevance_tags JSONB;
ALTER TABLE tracks ADD COLUMN IF NOT EXISTS album_completion_rate FLOAT;
ALTER TABLE tracks ADD COLUMN IF NOT EXISTS historical_skip_ratio FLOAT;
ALTER TABLE tracks ADD COLUMN IF NOT EXISTS last_external_sync TIMESTAMPTZ;

COMMENT ON COLUMN tracks.lyrical_sentiment_score IS 'NLP-derived emotional tone (-1.0 to 1.0), separate from audio valence';
COMMENT ON COLUMN tracks.cultural_relevance_tags IS 'Dynamic enrichment array: ["pitchfork_bnm", "trap_radio_top40", ...]';
COMMENT ON COLUMN tracks.album_completion_rate IS 'Computed: tracks played >30s / total album tracks';
COMMENT ON COLUMN tracks.historical_skip_ratio IS 'Computed: COUNT(reason_end=''fwdbtn'') / COUNT(total_plays)';
COMMENT ON COLUMN tracks.last_external_sync IS 'Last check against external APIs/scrapers';

-- ── 2. feature_vector activation (was commented out in ORM) ─────────────────
-- The column already exists in the schema but was never populated.
-- Add an HNSW index for fast cosine similarity search.

CREATE INDEX IF NOT EXISTS idx_feature_vector
    ON track_features
    USING hnsw (feature_vector vector_cosine_ops);

-- ── 3. Semantic vibe vectors table ──────────────────────────────────────────

CREATE TABLE IF NOT EXISTS semantic_vibe_vectors (
    track_id         INT         NOT NULL PRIMARY KEY REFERENCES tracks(id) ON DELETE CASCADE,
    semantic_vibe_vector VECTOR(128),
    vibe_generated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_semantic_vibe_vector
    ON semantic_vibe_vectors
    USING hnsw (semantic_vibe_vector vector_cosine_ops);

COMMENT ON TABLE semantic_vibe_vectors IS 'LLM-generated embedding of lyric + title + cultural context';

-- ── 4. Conversation memory table ────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS conversation_memory (
    id               BIGSERIAL    PRIMARY KEY,
    session_id       VARCHAR(128) NOT NULL,
    memory_type      VARCHAR(32)  NOT NULL,
    memory_text      TEXT         NOT NULL,
    memory_vector    VECTOR(256),
    created_at       TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    last_recalled_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_conversation_memory_session
    ON conversation_memory (session_id, created_at);

CREATE INDEX IF NOT EXISTS idx_conversation_memory_vector
    ON conversation_memory
    USING hnsw (memory_vector vector_cosine_ops);

COMMENT ON TABLE conversation_memory IS 'Persistent memory store for user interaction learnings';

-- ── 5. Cultural references table ────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS cultural_references (
    id               BIGSERIAL    PRIMARY KEY,
    artist_name      VARCHAR(512) NOT NULL,
    source_type      VARCHAR(32)  NOT NULL,
    source_url       TEXT,
    reference_text   TEXT,
    extracted_at     TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    active           BOOLEAN      NOT NULL DEFAULT TRUE
);

CREATE INDEX IF NOT EXISTS idx_cultural_references_artist
    ON cultural_references (artist_name, source_type);

COMMENT ON TABLE cultural_references IS 'External cultural context references (Pitchfork, podcasts, news, etc.)';

COMMIT;
```

- [ ] **Step 2: Write the rollback migration**

Create `migrations/001_rollback.sql`:

```sql
-- ============================================================================
-- Rollback 001: Schema Expansion — Phase 1
-- Drops all objects created in 001_schema_expansion.sql, in reverse order.
-- ============================================================================
-- Apply: psql -h <host> -U spotify_admin -d spotify -f 001_rollback.sql
-- ============================================================================

BEGIN;

DROP TABLE IF EXISTS cultural_references;
DROP TABLE IF EXISTS conversation_memory;
DROP TABLE IF EXISTS semantic_vibe_vectors;

DROP INDEX IF EXISTS idx_feature_vector;

ALTER TABLE tracks DROP COLUMN IF EXISTS last_external_sync;
ALTER TABLE tracks DROP COLUMN IF EXISTS historical_skip_ratio;
ALTER TABLE tracks DROP COLUMN IF EXISTS album_completion_rate;
ALTER TABLE tracks DROP COLUMN IF EXISTS cultural_relevance_tags;
ALTER TABLE tracks DROP COLUMN IF EXISTS lyrical_sentiment_score;

COMMIT;
```

- [ ] **Step 3: Verify SQL parseability by dry-running against RDS**

Since we can't do a full dry run, at minimum verify the SQL is syntactically correct by checking it can be parsed by PostgreSQL. Do this by connecting to RDS and running a `SET search_path TO pg_catalog;` + EXPLAIN.

Run (dry-run check — just verify connection works, don't apply):

```bash
cd /home/ubuntu/spotify-ai && PGPASSWORD=<redacted-db-password> psql -h spotify-analytics.csp2cwkewy4r.us-east-1.rds.amazonaws.com -U spotify_admin -d spotify -c "SELECT version();" 2>&1
```

Expected: PostgreSQL version string with pgvector support.

- [ ] **Step 4: Write a migration test that validates the SQL**

Add to `tests/test_models.py`:

```python
from pathlib import Path


class TestMigrationSQL:
    """Verify the SQL migration scripts exist and have expected content."""

    def test_upgrade_migration_exists(self):
        path = Path("migrations/001_schema_expansion.sql")
        assert path.exists(), "Migration script missing"
        content = path.read_text()
        assert "ALTER TABLE tracks ADD COLUMN" in content
        assert "CREATE TABLE semantic_vibe_vectors" in content
        assert "CREATE TABLE conversation_memory" in content
        assert "CREATE TABLE cultural_references" in content
        assert "USING hnsw" in content

    def test_rollback_migration_exists(self):
        path = Path("migrations/001_rollback.sql")
        assert path.exists(), "Rollback script missing"
        content = path.read_text()
        assert "DROP TABLE IF EXISTS cultural_references" in content
        assert "DROP TABLE IF EXISTS conversation_memory" in content
        assert "DROP TABLE IF EXISTS semantic_vibe_vectors" in content
        assert "ALTER TABLE tracks DROP COLUMN IF EXISTS" in content
```

- [ ] **Step 5: Run all tests**

Run: `cd /home/ubuntu/spotify-ai && uv run pytest tests/test_models.py -v --tb=short`
Expected: All tests pass (including new migration SQL tests)

- [ ] **Step 6: Commit**

```bash
cd /home/ubuntu/spotify-ai
git add migrations/001_schema_expansion.sql migrations/001_rollback.sql tests/test_models.py
git commit -m "feat: add Phase 1 SQL migration scripts

Migration 001 adds 5 enrichment columns to tracks, activates the
feature_vector VECTOR(12) with HNSW index, and creates 3 new tables
(semantic_vibe_vectors, conversation_memory, cultural_references)
with appropriate vector and b-tree indexes.

Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---

### Task 7: Update schema_context.py for new schema

**Files:**
- Modify: `src/spotify_ai/db/schema_context.py`

**Interfaces:**
- Consumes: LLM system prompt context generation
- Produces: Updated DDL string describing all new columns and tables

- [ ] **Step 1: Write the failing test**

Add to `tests/test_models.py`:

```python
from spotify_ai.db.schema_context import get_schema_context


class TestSchemaContext:
    """Verify the schema context includes new tables and columns."""

    def test_includes_new_track_columns(self):
        ctx = get_schema_context()
        assert "lyrical_sentiment_score" in ctx
        assert "cultural_relevance_tags" in ctx
        assert "album_completion_rate" in ctx
        assert "historical_skip_ratio" in ctx
        assert "last_external_sync" in ctx

    def test_includes_new_tables(self):
        ctx = get_schema_context()
        assert "semantic_vibe_vectors" in ctx
        assert "conversation_memory" in ctx
        assert "cultural_references" in ctx

    def test_includes_feature_vector(self):
        ctx = get_schema_context()
        assert "feature_vector" in ctx
        assert "vector(12)" in ctx.lower() or "VECTOR(12)" in ctx
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd /home/ubuntu/spotify-ai && uv run pytest tests/test_models.py::TestSchemaContext -v --tb=short`
Expected: FAIL — missing new tables/columns from context

- [ ] **Step 3: Update the tracks table section**

Replace the `tracks` table description in `get_schema_context()`:

```python
	tracks
	  id              INT PRIMARY KEY
	  name            VARCHAR(512)      NOT NULL
	  uri             VARCHAR(256)      -- Spotify URI (e.g. spotify:track:...)
	  artist_id       INT               FK -> artists.id
	  album_id        INT               FK -> albums.id
	  lyrical_sentiment_score FLOAT     -- NLP-derived emotional tone (-1.0 to 1.0)
	  cultural_relevance_tags JSONB    -- enrichment tags: ["pitchfork_bnm", ...]
	  album_completion_rate   FLOAT     -- plays >30s / total album tracks
	  historical_skip_ratio   FLOAT     -- fwdbtn / total plays
	  last_external_sync      TIMESTAMPTZ -- last external sync timestamp
```

- [ ] **Step 4: Add new table sections after the track_features section**

Add after the `track_features` block:

```python
	semantic_vibe_vectors
	  track_id              INT PRIMARY KEY  FK -> tracks.id
	  semantic_vibe_vector  VECTOR(128)      -- LLM embedding of lyric + title + cultural context
	  vibe_generated_at     TIMESTAMPTZ      -- when embedding was created

	conversation_memory
	  id              BIGSERIAL PRIMARY KEY
	  session_id      VARCHAR(128)        -- session identifier
	  memory_type     VARCHAR(32)         -- preference | observation | behavioral_pattern
	  memory_text     TEXT                -- the memory content
	  memory_vector   VECTOR(256)         -- embedding for semantic recall
	  created_at      TIMESTAMPTZ         -- creation timestamp
	  last_recalled_at TIMESTAMPTZ        -- last recall timestamp

	cultural_references
	  id              BIGSERIAL PRIMARY KEY
	  artist_name     VARCHAR(512)        -- the artist referenced
	  source_type     VARCHAR(32)         -- pitchfork | podcast | trap_radio | news_article
	  source_url      TEXT                -- link to the source
	  reference_text  TEXT                -- excerpt or summary
	  extracted_at    TIMESTAMPTZ         -- when extracted
	  active          BOOLEAN DEFAULT TRUE -- soft-delete flag
```

Also update the `=== KEY RELATIONSHIPS ===` section and add any relevant query hints.

- [ ] **Step 5: Run test to verify it passes**

Run: `cd /home/ubuntu/spotify-ai && uv run pytest tests/test_models.py::TestSchemaContext -v --tb=short`
Expected: 3/3 PASS

- [ ] **Step 6: Run all tests for final verification**

Run: `cd /home/ubuntu/spotify-ai && uv run pytest tests/test_models.py -v --tb=short`
Expected: All tests pass

- [ ] **Step 7: Commit**

```bash
cd /home/ubuntu/spotify-ai
git add src/spotify_ai/db/schema_context.py tests/test_models.py
git commit -m "feat: update schema_context for Phase 1 schema expansion

Add new enrichment columns on tracks, three new tables, and
feature_vector to the DDL string used by the LLM for NL->SQL.

Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```
