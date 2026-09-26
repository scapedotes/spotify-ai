"""Live smoke tests for enrichment services — run against real RDS PostgreSQL.

These tests verify that enrichment services produce correct output with real
data from the production database and, where configured, external APIs
(Genius, NewsAPI, Discogs, LLM proxy).

All tests are marked ``live`` and will skip gracefully when the RDS connection
points to localhost (unconfigured).

Usage::

    cd /home/ubuntu/spotify-ai
    uv run pytest smoke/ -v --tb=short -m live
"""

from __future__ import annotations

import logging
import os

import pytest
import pytest_asyncio
from spotify_ai.config.settings import Settings
from spotify_ai.db.queries import (
    get_daily_trend,
    get_top_artists,
    get_top_tracks,
    get_total_hours,
    get_total_plays,
)
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

logger = logging.getLogger(__name__)

# Module-level marker: pytest-asyncio handles all async tests in this module.
pytestmark = pytest.mark.asyncio


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def settings() -> Settings:
    """Return application settings (reads from .env at project root)."""
    return Settings()


@pytest_asyncio.fixture
async def session() -> AsyncSession:
    """Yield a real async DB session backed by a fresh engine per call.

    We create the engine per fixture call (not session-scoped) to avoid
    event-loop affinity issues with asyncpg connection pools under
    pytest-asyncio strict mode.
    """
    s = Settings()
    dsn = s.rds_async_dsn
    if not dsn or "localhost" in dsn or "127.0.0.1" in dsn:
        pytest.skip("RDS not configured (rds_async_dsn points to localhost)")

    engine = create_async_engine(dsn, pool_size=1, max_overflow=0, echo=False)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        try:
            yield session
        finally:
            await session.close()
            await engine.dispose()


@pytest_asyncio.fixture
async def known_track(session: AsyncSession) -> tuple[int, str, str]:
    """Return ``(track_id, track_name, artist_name)`` for a real track.

    Skips the calling test if the tracks or artists table is empty.
    """
    result = await session.execute(
        text(
            "SELECT t.id, t.name, a.name "
            "FROM tracks t "
            "JOIN artists a ON a.id = t.artist_id "
            "WHERE a.name IS NOT NULL AND t.name IS NOT NULL "
            "LIMIT 1"
        )
    )
    row = result.fetchone()
    if row is None:
        pytest.skip("No tracks with associated artists found in the database")
    return (row[0], row[1], row[2])


# ---------------------------------------------------------------------------
# Database connectivity
# ---------------------------------------------------------------------------


class TestDatabaseConnection:
    """Verify RDS PostgreSQL is reachable and has expected schema."""

    @pytest.mark.live
    async def test_can_connect(self, session: AsyncSession) -> None:
        """Run SELECT 1 — should return [(1,)]."""
        result = await session.execute(text("SELECT 1 AS num"))
        rows = result.all()
        assert len(rows) >= 1
        assert rows[0][0] == 1

    @pytest.mark.live
    async def test_tables_exist(self, session: AsyncSession) -> None:
        """Verify core tables (tracks, artists, listening_history) exist."""
        result = await session.execute(
            text(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'public' ORDER BY table_name"
            )
        )
        tables = {row[0] for row in result.all()}
        for required in ("tracks", "artists", "listening_history"):
            assert required in tables, f"Missing required table: {required}"


# ---------------------------------------------------------------------------
# Query execution
# ---------------------------------------------------------------------------


class TestQueryExecution:
    """Verify queries execute against real data and return rows."""

    @pytest.mark.live
    async def test_top_artists_returns_results(self, session: AsyncSession) -> None:
        """get_top_artists returns at least one row with name and plays."""
        stmt = get_top_artists(period_days=365, limit=5)
        result = await session.execute(stmt)
        rows = result.all()
        assert len(rows) > 0, (
            "get_top_artists returned no rows — listening_history may be empty"
        )
        assert len(rows) <= 5
        row = rows[0]
        assert row[0] is not None, "Artist name is None"
        assert row[1] is not None and row[1] >= 0, f"Plays is invalid: {row[1]}"

    @pytest.mark.live
    async def test_top_tracks_returns_results(self, session: AsyncSession) -> None:
        """get_top_tracks returns at least one row with track info."""
        stmt = get_top_tracks(period_days=365, limit=5)
        result = await session.execute(stmt)
        rows = result.all()
        assert len(rows) > 0, (
            "get_top_tracks returned no rows — listening_history may be empty"
        )
        assert len(rows) <= 5

    @pytest.mark.live
    async def test_total_plays_returns_number(self, session: AsyncSession) -> None:
        """get_total_plays returns a positive integer."""
        stmt = get_total_plays()
        result = await session.execute(stmt)
        row = result.one()
        assert row.total_plays > 0, (
            "total_plays should be > 0 — listening_history may be empty"
        )

    @pytest.mark.live
    async def test_total_hours_returns_number(self, session: AsyncSession) -> None:
        """get_total_hours returns a positive number."""
        stmt = get_total_hours()
        result = await session.execute(stmt)
        row = result.one()
        assert row.total_hours > 0, (
            "total_hours should be > 0 — listening_history may only contain zero-ms entries"
        )

    @pytest.mark.live
    async def test_daily_trend_returns_rows(self, session: AsyncSession) -> None:
        """get_daily_trend returns at least one row."""
        # Use 365 days to cover all data; last listen in the DB is 2026-03-31.
        days = 365
        stmt = get_daily_trend(days=days)
        result = await session.execute(stmt)
        rows = result.all()
        assert len(rows) > 0, (
            "get_daily_trend returned no rows — daily_listening view may be empty"
        )


# ---------------------------------------------------------------------------
# Lyrics service (requires Genius API key)
# ---------------------------------------------------------------------------


class TestLyricsServiceLive:
    """Live integration test for LyricsService against Genius API."""

    @pytest.mark.live
    async def test_fetch_lyrics_for_real_track(
        self,
        session: AsyncSession,
        known_track: tuple[int, str, str],
    ) -> None:
        """Call LyricsService.enrich_track with a real track from the database."""
        genius_key = os.environ.get("GENIUS_ACCESS_TOKEN") or os.environ.get(
            "GENIUS_API_KEY"
        )
        if not genius_key:
            pytest.skip("GENIUS_ACCESS_TOKEN / GENIUS_API_KEY not configured")

        from spotify_ai.enrichment.lyrics_service import LyricsService

        track_id, track_name, artist_name = known_track
        svc = LyricsService()
        try:
            score, lyrics = await svc.enrich_track(
                track_id=track_id,
                track_name=track_name,
                artist_name=artist_name,
            )
        except Exception:
            logger.exception("LyricsService raised unexpectedly")
            pytest.fail("LyricsService.enrich_track raised an unhandled exception")

        # Graceful degradation: if Genius is unreachable, returns (None, None)
        if score is not None:
            assert -1.0 <= score <= 1.0, f"Sentiment score {score} outside [-1.0, 1.0]"
        if lyrics is not None:
            assert isinstance(lyrics, str) and len(lyrics) > 0


# ---------------------------------------------------------------------------
# Cultural service (requires NewsAPI key)
# ---------------------------------------------------------------------------


class TestCulturalServiceLive:
    """Live integration test for CulturalService against NewsAPI / Discogs."""

    @pytest.mark.live
    async def test_cultural_for_real_artist(
        self,
        known_track: tuple[int, str, str],
    ) -> None:
        """Call CulturalService.enrich_artist with a real artist name."""
        newsapi_key = os.environ.get("NEWSAPI_API_KEY")
        if not newsapi_key:
            pytest.skip("NEWSAPI_API_KEY not configured")

        from spotify_ai.enrichment.cultural_service import CulturalService

        _, _, artist_name = known_track
        svc = CulturalService()
        try:
            tags = await svc.enrich_artist(artist_name)
        except Exception:
            logger.exception("CulturalService raised unexpectedly")
            pytest.fail("CulturalService.enrich_artist raised an unhandled exception")

        assert isinstance(tags, list), (
            f"Expected list of tags, got {type(tags).__name__}"
        )
        valid_tags = {"news_highlight", "discogs_featured"}
        for tag in tags:
            assert tag in valid_tags, (
                f"Unexpected tag {tag!r}; expected one of {valid_tags}"
            )


# ---------------------------------------------------------------------------
# Vibe vector service
# ---------------------------------------------------------------------------


class TestVibeVectorServiceLive:
    """Live integration test for VibeVectorService (requires LLM endpoint)."""

    @pytest.mark.live
    async def test_generate_vector(
        self,
        session: AsyncSession,
        known_track: tuple[int, str, str],
    ) -> None:
        """Generate a 128-dim vibe vector for a real track from the database."""
        llm_available = os.environ.get("FCC_PROXY_URL") or os.environ.get(
            "ANTHROPIC_API_KEY"
        )
        if not llm_available:
            pytest.skip(
                "No LLM endpoint configured (FCC_PROXY_URL or ANTHROPIC_API_KEY)"
            )

        from spotify_ai.enrichment.vibe_vector_service import VibeVectorService

        track_id, track_name, artist_name = known_track
        svc = VibeVectorService()
        try:
            vector = await svc.enrich_track(
                track_id=track_id,
                track_name=track_name,
                artist_name=artist_name,
                session=session,
            )
        except Exception:
            logger.exception("VibeVectorService raised unexpectedly")
            pytest.fail("VibeVectorService.enrich_track raised an unhandled exception")
        finally:
            # Cleanup: remove the vibe vector we may have inserted
            await session.execute(
                text("DELETE FROM semantic_vibe_vectors WHERE track_id = :tid"),
                {"tid": track_id},
            )
            await session.commit()

        if vector is not None:
            assert isinstance(vector, list), f"Expected list, got {type(vector)}"
            assert len(vector) == 128, (
                f"Expected 128-dim vector, got {len(vector)} dims"
            )
            for val in vector:
                assert isinstance(val, float), f"Vector element {val!r} is not a float"
        else:
            logger.info(
                "Vibe vector was None for %s - %s (LLM may be unavailable)",
                artist_name,
                track_name,
            )
