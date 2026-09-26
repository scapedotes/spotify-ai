"""Phase 2 UI routes tests — track feedback and memory browser endpoints."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.api.ui_routes import router


@pytest.fixture()
def client() -> TestClient:
    """Build a minimal FastAPI app with the ui_routes router."""
    app = FastAPI()
    app.include_router(router)
    return TestClient(app, raise_server_exceptions=False)


# ---------------------------------------------------------------------------
# POST /api/feedback/track
# ---------------------------------------------------------------------------


class TestTrackFeedback:
    """Tests for POST /api/feedback/track."""

    def test_like_decreases_skip_ratio(self, client: TestClient) -> None:
        """A 'like' action should nudge skip_ratio down by 0.05."""
        mock_track = MagicMock()
        mock_track.historical_skip_ratio = 0.5

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_track

        mock_db = AsyncMock(spec=AsyncSession)
        mock_db.execute.return_value = mock_result

        with patch("spotify_ai.api.ui_routes.get_db", return_value=mock_db):
            pass  # DB is injected via FastAPI DI; we test logic separately.

        # Direct logic test
        import asyncio

        from spotify_ai.api.ui_routes import TrackFeedback, track_feedback

        feedback = TrackFeedback(track_uri="spotify:track:abc", action="like")

        async def _run() -> None:
            result = await track_feedback(feedback, mock_db)
            assert result.ok is True
            assert "like" in result.message

        asyncio.run(_run())
        # skip ratio should have decreased
        assert mock_track.historical_skip_ratio == pytest.approx(0.45, abs=1e-6)

    def test_dislike_increases_skip_ratio(self) -> None:
        """A 'dislike' action should increase skip_ratio by 0.15."""
        import asyncio

        from spotify_ai.api.ui_routes import TrackFeedback, track_feedback

        mock_track = MagicMock()
        mock_track.historical_skip_ratio = 0.5

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_track

        mock_db = AsyncMock(spec=AsyncSession)
        mock_db.execute.return_value = mock_result

        feedback = TrackFeedback(track_uri="spotify:track:abc", action="dislike")

        async def _run() -> None:
            result = await track_feedback(feedback, mock_db)
            assert result.ok is True

        asyncio.run(_run())
        assert mock_track.historical_skip_ratio == pytest.approx(0.65, abs=1e-6)

    def test_skip_increases_skip_ratio(self) -> None:
        """A 'skip' action should increase skip_ratio by 0.08."""
        import asyncio

        from spotify_ai.api.ui_routes import TrackFeedback, track_feedback

        mock_track = MagicMock()
        mock_track.historical_skip_ratio = 0.5

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_track

        mock_db = AsyncMock(spec=AsyncSession)
        mock_db.execute.return_value = mock_result

        feedback = TrackFeedback(track_uri="spotify:track:abc", action="skip")

        async def _run() -> None:
            result = await track_feedback(feedback, mock_db)
            assert result.ok is True

        asyncio.run(_run())
        assert mock_track.historical_skip_ratio == pytest.approx(0.58, abs=1e-6)

    def test_skip_ratio_clamped_to_1(self) -> None:
        """Skip ratio should not exceed 1.0."""
        import asyncio

        from spotify_ai.api.ui_routes import TrackFeedback, track_feedback

        mock_track = MagicMock()
        mock_track.historical_skip_ratio = 0.95

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_track

        mock_db = AsyncMock(spec=AsyncSession)
        mock_db.execute.return_value = mock_result

        feedback = TrackFeedback(track_uri="spotify:track:abc", action="dislike")

        async def _run() -> None:
            await track_feedback(feedback, mock_db)

        asyncio.run(_run())
        assert mock_track.historical_skip_ratio <= 1.0

    def test_skip_ratio_clamped_to_0(self) -> None:
        """Skip ratio should not go below 0.0."""
        import asyncio

        from spotify_ai.api.ui_routes import TrackFeedback, track_feedback

        mock_track = MagicMock()
        mock_track.historical_skip_ratio = 0.02

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_track

        mock_db = AsyncMock(spec=AsyncSession)
        mock_db.execute.return_value = mock_result

        feedback = TrackFeedback(track_uri="spotify:track:abc", action="like")

        async def _run() -> None:
            await track_feedback(feedback, mock_db)

        asyncio.run(_run())
        assert mock_track.historical_skip_ratio >= 0.0

    def test_404_for_unknown_track(self) -> None:
        """Returns 404 when track_uri is not in the database."""
        import asyncio

        from fastapi import HTTPException

        from spotify_ai.api.ui_routes import TrackFeedback, track_feedback

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None

        mock_db = AsyncMock(spec=AsyncSession)
        mock_db.execute.return_value = mock_result

        feedback = TrackFeedback(track_uri="spotify:track:MISSING", action="like")

        async def _run() -> None:
            with pytest.raises(HTTPException) as exc_info:
                await track_feedback(feedback, mock_db)
            assert exc_info.value.status_code == 404

        asyncio.run(_run())

    def test_none_skip_ratio_treated_as_zero(self) -> None:
        """historical_skip_ratio=None should be treated as 0.0 (no crash)."""
        import asyncio

        from spotify_ai.api.ui_routes import TrackFeedback, track_feedback

        mock_track = MagicMock()
        mock_track.historical_skip_ratio = None  # NULL in DB

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_track

        mock_db = AsyncMock(spec=AsyncSession)
        mock_db.execute.return_value = mock_result

        feedback = TrackFeedback(track_uri="spotify:track:abc", action="skip")

        async def _run() -> None:
            result = await track_feedback(feedback, mock_db)
            assert result.ok is True

        asyncio.run(_run())
        assert mock_track.historical_skip_ratio == pytest.approx(0.08, abs=1e-6)


# ---------------------------------------------------------------------------
# GET /api/memory
# ---------------------------------------------------------------------------


class TestListMemories:
    """Tests for GET /api/memory."""

    def test_returns_list_of_memory_items(self) -> None:
        """Should map ConversationMemory rows to MemoryItem dicts."""
        import asyncio

        from spotify_ai.api.ui_routes import list_memories

        mem1 = MagicMock()
        mem1.id = 1
        mem1.memory_text = "User prefers upbeat music"
        mem1.memory_type = "preference"
        mem1.created_at = None
        mem1.sentiment_score = None
        mem1.mood_tag = None

        mock_scalars = MagicMock()
        mock_scalars.all.return_value = [mem1]

        mock_result = MagicMock()
        mock_result.scalars.return_value = mock_scalars
        mock_result.scalar.return_value = 1

        mock_db = AsyncMock(spec=AsyncSession)
        mock_db.execute.return_value = mock_result

        async def _run() -> None:
            items = await list_memories(db=mock_db, limit=50, offset=0, search=None)
            assert items.total == 1
            assert len(items.memories) == 1
            assert items.memories[0].id == 1
            assert items.memories[0].content == "User prefers upbeat music"
            assert items.memories[0].category == "preference"

        asyncio.run(_run())

    def test_empty_returns_empty_list(self) -> None:
        """Returns [] when no memories exist."""
        import asyncio

        from spotify_ai.api.ui_routes import list_memories

        mock_scalars = MagicMock()
        mock_scalars.all.return_value = []

        mock_result = MagicMock()
        mock_result.scalars.return_value = mock_scalars
        mock_result.scalar.return_value = 0

        mock_db = AsyncMock(spec=AsyncSession)
        mock_db.execute.return_value = mock_result

        async def _run() -> None:
            items = await list_memories(db=mock_db, limit=50, offset=0, search=None)
            assert items.memories == []
            assert items.total == 0

        asyncio.run(_run())


# ---------------------------------------------------------------------------
# DELETE /api/memory/{memory_id}
# ---------------------------------------------------------------------------


class TestDeleteMemory:
    """Tests for DELETE /api/memory/{memory_id}."""

    def test_delete_existing_memory(self) -> None:
        """Should return ok=True when rowcount > 0."""
        import asyncio

        from spotify_ai.api.ui_routes import delete_memory

        mock_result = MagicMock()
        mock_result.rowcount = 1

        mock_db = AsyncMock(spec=AsyncSession)
        mock_db.execute.return_value = mock_result

        async def _run() -> None:
            resp = await delete_memory(42, mock_db)
            assert resp.ok is True
            assert "42" in resp.message

        asyncio.run(_run())

    def test_delete_nonexistent_memory_raises_404(self) -> None:
        """Should raise 404 HTTPException when rowcount == 0."""
        import asyncio

        from fastapi import HTTPException

        from spotify_ai.api.ui_routes import delete_memory

        mock_result = MagicMock()
        mock_result.rowcount = 0

        mock_db = AsyncMock(spec=AsyncSession)
        mock_db.execute.return_value = mock_result

        async def _run() -> None:
            with pytest.raises(HTTPException) as exc_info:
                await delete_memory(999, mock_db)
            assert exc_info.value.status_code == 404

        asyncio.run(_run())
