"""Tests for ConversationManager PostgreSQL persistence and graceful degradation."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.exc import DBAPIError, OperationalError

from spotify_ai.ai.context import ConversationManager


class TestConversationManagerPersistence:
    """Verify PostgreSQL persistence and graceful in-memory degradation."""

    @pytest.mark.asyncio
    async def test_get_context_async_loads_from_db(self) -> None:
        manager = ConversationManager()
        mock_msg1 = MagicMock(role="user", content="Favorite genre?")
        mock_msg2 = MagicMock(role="assistant", content="Rock")

        mock_session = AsyncMock()
        mock_result = MagicMock()
        # Returned newest first (descending id)
        mock_result.scalars.return_value.all.return_value = [mock_msg2, mock_msg1]
        mock_session.execute.return_value = mock_result

        mock_factory = MagicMock()
        mock_factory.return_value.__aenter__.return_value = mock_session
        manager._session_factory = mock_factory

        ctx = await manager.get_context_async("session-db", n_last=1)
        assert len(ctx) == 2
        assert ctx[0] == {"role": "user", "content": "Favorite genre?"}
        assert ctx[1] == {"role": "assistant", "content": "Rock"}

    @pytest.mark.asyncio
    async def test_get_context_async_db_error_degrades_to_memory(self) -> None:
        manager = ConversationManager()
        manager.add_turn("session-degrade", "Q in mem", "A in mem")

        mock_session = AsyncMock()
        mock_session.execute.side_effect = OperationalError(
            "connection timeout", params=None, orig=Exception()
        )
        mock_factory = MagicMock()
        mock_factory.return_value.__aenter__.return_value = mock_session
        manager._session_factory = mock_factory

        # Must not raise; must return memory turns
        ctx = await manager.get_context_async("session-degrade")
        assert len(ctx) == 2
        assert ctx[0] == {"role": "user", "content": "Q in mem"}
        assert ctx[1] == {"role": "assistant", "content": "A in mem"}

    @pytest.mark.asyncio
    async def test_add_turn_async_persists_to_db(self) -> None:
        manager = ConversationManager()
        with (
            patch(
                "spotify_ai.services.chat_store.ChatStore.append_turn",
                new_callable=AsyncMock,
            ) as mock_append,
            patch(
                "spotify_ai.services.chat_store.ChatStore.ensure_session",
                new_callable=AsyncMock,
            ) as mock_ensure,
        ):
            await manager.add_turn_async("session-1", "Hello", "Hi", intent="query_db")
            assert len(manager.get_context("session-1")) == 2
            mock_ensure.assert_awaited_once_with("session-1")
            mock_append.assert_awaited_once_with(
                "session-1",
                "Hello",
                "Hi",
                intent="query_db",
                provider=None,
                model=None,
                tool_calls=[],
                sources=[],
            )

    @pytest.mark.asyncio
    async def test_add_turn_async_db_error_graceful_degrade(self) -> None:
        manager = ConversationManager()
        with (
            patch(
                "spotify_ai.services.chat_store.ChatStore.append_turn",
                side_effect=DBAPIError(
                    "write failed", params=None, orig=Exception()
                ),
            ),
            patch(
                "spotify_ai.services.chat_store.ChatStore.ensure_session",
                new_callable=AsyncMock,
            ),
        ):
            # Must not raise
            await manager.add_turn_async("session-1", "Hello", "Hi")
            assert len(manager.get_context("session-1")) == 2
            assert manager.get_context("session-1")[0]["content"] == "Hello"

    @pytest.mark.asyncio
    async def test_get_history_async_from_db_and_fallback(self) -> None:
        manager = ConversationManager()
        mock_history = [{"turn": 1, "question": "Q1", "answer": "A1"}]
        with patch(
            "spotify_ai.services.chat_store.ChatStore.history",
            new_callable=AsyncMock,
            return_value=mock_history,
        ):
            res = await manager.get_history_async("sess-hist")
            assert res == mock_history

        # When DB raises, fallback to in-memory
        manager.add_turn("sess-fallback", "Qmem", "Amem")
        with patch(
            "spotify_ai.services.chat_store.ChatStore.history",
            side_effect=OperationalError("down", params=None, orig=Exception()),
        ):
            res = await manager.get_history_async("sess-fallback")
            assert len(res) == 1
            assert res[0]["question"] == "Qmem"

    @pytest.mark.asyncio
    async def test_clear_async_cleans_both(self) -> None:
        manager = ConversationManager()
        manager.add_turn("sess-del", "Q", "A")
        with patch(
            "spotify_ai.services.chat_store.ChatStore.delete",
            new_callable=AsyncMock,
        ) as mock_delete:
            await manager.clear_async("sess-del")
            assert "sess-del" not in manager.active_sessions
            mock_delete.assert_awaited_once_with("sess-del")
