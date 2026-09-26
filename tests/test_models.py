"""Tests for ORM model schema expansions."""

from pathlib import Path

from pgvector.sqlalchemy import Vector
from spotify_ai.db.models import (
    ConversationMemory,
    CulturalReference,
    SemanticVibeVectors,
    Track,
    TrackFeatures,
)
from spotify_ai.db.schema_context import get_schema_context
from sqlalchemy import JSON, DateTime, Float, String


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


class TestSemanticVibeVectors:
    """Verify the semantic_vibe_vectors model."""

    def test_table_name(self):
        assert SemanticVibeVectors.__tablename__ == "semantic_vibe_vectors"

    def test_track_id_fk(self):
        col = SemanticVibeVectors.__table__.c["track_id"]
        assert not col.nullable  # PK + FK so NOT NULL

    def test_vector_column(self):
        col = SemanticVibeVectors.__table__.c["semantic_vibe_vector"]
        assert isinstance(col.type, Vector)
        assert col.type.dim == 128

    def test_vibe_generated_at_default(self):
        col = SemanticVibeVectors.__table__.c["vibe_generated_at"]
        assert isinstance(col.type, DateTime)
        # server_default=func.now() sets .server_default, not .default
        assert col.server_default is not None


class TestConversationMemory:
    """Verify the conversation_memory model."""

    def test_table_name(self):
        assert ConversationMemory.__tablename__ == "conversation_memory"

    def test_columns_exist(self):
        for col_name in (
            "session_id",
            "memory_type",
            "memory_text",
            "created_at",
            "last_recalled_at",
        ):
            assert col_name in ConversationMemory.__table__.c, (
                f"Missing column: {col_name}"
            )

    def test_memory_vector_type(self):
        col = ConversationMemory.__table__.c["memory_vector"]
        assert isinstance(col.type, Vector)
        assert col.type.dim == 768

    def test_memory_type_column(self):
        col = ConversationMemory.__table__.c["memory_type"]
        assert isinstance(col.type, String)

    def test_bigserial_pk(self):
        col = ConversationMemory.__table__.c["id"]
        assert col.primary_key
        assert col.autoincrement is True or col.autoincrement == "auto"


class TestCulturalReference:
    """Verify the cultural_references model."""

    def test_table_name(self):
        assert CulturalReference.__tablename__ == "cultural_references"

    def test_columns_exist(self):
        for col_name in (
            "artist_name",
            "source_type",
            "source_url",
            "reference_text",
            "active",
        ):
            assert col_name in CulturalReference.__table__.c, (
                f"Missing column: {col_name}"
            )

    def test_active_default_true(self):
        col = CulturalReference.__table__.c["active"]
        assert (
            col.default is not None and col.default.arg is True
        )  # server_default or default True

    def test_source_type_column(self):
        col = CulturalReference.__table__.c["source_type"]
        assert isinstance(col.type, String)


class TestTrackFeaturesVector:
    """Verify the feature_vector column is active."""

    def test_feature_vector_column_exists(self):
        col = TrackFeatures.__table__.c["feature_vector"]
        assert isinstance(col.type, Vector)
        assert col.type.dim == 12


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


class TestMigrationSQL:
    """Verify the SQL migration scripts exist and have expected content."""

    def test_upgrade_migration_exists(self):
        path = Path("migrations/001_schema_expansion.sql")
        assert path.exists(), "Migration script missing"
        content = path.read_text()
        assert "ALTER TABLE tracks ADD COLUMN" in content
        assert "CREATE TABLE IF NOT EXISTS semantic_vibe_vectors" in content
        assert "CREATE TABLE IF NOT EXISTS conversation_memory" in content
        assert "CREATE TABLE IF NOT EXISTS cultural_references" in content
        assert "USING hnsw" in content

    def test_rollback_migration_exists(self):
        path = Path("migrations/001_rollback.sql")
        assert path.exists(), "Rollback script missing"
        content = path.read_text()
        assert "DROP TABLE IF EXISTS cultural_references" in content
        assert "DROP TABLE IF EXISTS conversation_memory" in content
        assert "DROP TABLE IF EXISTS semantic_vibe_vectors" in content
        assert "DROP INDEX IF EXISTS idx_feature_vector" in content
        assert "ALTER TABLE tracks DROP COLUMN IF EXISTS" in content
