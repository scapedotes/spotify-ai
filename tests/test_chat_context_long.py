"""Tests for long-context conversation handling in ConversationManager.

Covers the DB load-merge path (messages from PostgreSQL merged with in-memory
turns instead of replacing them), robust compaction for odd message counts,
entity-preserving rolling summaries, character budgets, accurate usage
telemetry, and the rolling-summary storage hooks.
"""

import math
from unittest.mock import AsyncMock, MagicMock

import pytest

from spotify_ai.ai.context import ConversationManager


def _msg(role: str, content: str) -> MagicMock:
    return MagicMock(role=role, content=content)


def _mock_factory(rows: list | Exception) -> MagicMock:
    """Return a session factory whose execute returns *rows* (newest first)."""
    mock_session = AsyncMock()
    if isinstance(rows, Exception):
        mock_session.execute.side_effect = rows
    else:
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = rows
        mock_session.execute.return_value = mock_result
    factory = MagicMock()
    factory.return_value.__aenter__.return_value = mock_session
    return factory


def _rows_for_turns(first: int, last: int) -> list[MagicMock]:
    """Build DB rows (newest first) for turns first..last inclusive."""
    rows: list[MagicMock] = []
    for i in range(last, first - 1, -1):
        rows.append(_msg("assistant", f"A{i}"))
        rows.append(_msg("user", f"Q{i}"))
    return rows


@pytest.mark.asyncio
async def test_get_context_async_merges_db_load_with_memory() -> None:
    manager = ConversationManager()
    manager._session_factory = _mock_factory(_rows_for_turns(1, 5))
    # Memory has the older turns the previous (smaller) load cached.
    manager.add_turn("s-merge", "Q1", "A1")
    manager.add_turn("s-merge", "Q2", "A2")

    ctx = await manager.get_context_async("s-merge", n_last=10)

    assert len(ctx) == 10
    assert [m["content"] for m in ctx[::2]] == ["Q1", "Q2", "Q3", "Q4", "Q5"]
    assert [m["content"] for m in ctx[1::2]] == ["A1", "A2", "A3", "A4", "A5"]
    # Cache now holds the full merged thread, not just the caller's slice.
    assert len(manager._sessions["s-merge"]) == 10


@pytest.mark.asyncio
async def test_get_context_async_keeps_unpersisted_memory_tail() -> None:
    manager = ConversationManager()
    manager._session_factory = _mock_factory(_rows_for_turns(1, 4))
    for i in range(1, 7):
        manager.add_turn("s-tail", f"Q{i}", f"A{i}")

    ctx = await manager.get_context_async("s-tail", n_last=10)

    assert len(ctx) == 12
    assert [m["content"] for m in ctx[::2]] == [f"Q{i}" for i in range(1, 7)]
    assert ctx[-2] == {"role": "user", "content": "Q6"}


@pytest.mark.asyncio
async def test_get_context_async_loads_beyond_n_last_for_compaction() -> None:
    manager = ConversationManager()
    manager._session_factory = _mock_factory(_rows_for_turns(1, 24))

    ctx = await manager.get_context_async("s-big", n_last=2)

    # Caller still gets only its requested slice...
    assert len(ctx) == 4
    assert ctx[-2]["content"] == "Q24"
    # ...but the cache holds all 24 turns so compaction summarises the thread.
    assert len(manager._sessions["s-big"]) == 48
    _, usage = manager.get_compacted_context("s-big", keep_recent_turns=8)
    assert usage["turns"] == 24
    assert usage["compacted"] is True


@pytest.mark.asyncio
async def test_get_context_async_merge_is_idempotent() -> None:
    manager = ConversationManager()
    manager._session_factory = _mock_factory(_rows_for_turns(1, 6))

    first = await manager.get_context_async("s-idem", n_last=10)
    second = await manager.get_context_async("s-idem", n_last=10)

    assert first == second
    assert len(manager._sessions["s-idem"]) == 12


def test_compacted_context_survives_odd_message_counts() -> None:
    manager = ConversationManager(enable_persistence=False)
    for i in range(1, 5):
        manager.add_turn("s-odd", f"Q{i}", f"A{i}")
    # Trailing user message with no assistant answer yet (odd total = 9).
    manager._sessions["s-odd"].append({"role": "user", "content": "Q5 pending"})

    result, usage = manager.get_compacted_context("s-odd", keep_recent_turns=2)

    assert usage["turns"] == 5
    assert usage["window_messages"] == len(result)
    assert usage["compacted"] is True
    assert result[0]["role"] == "user"
    assert "[Rolling summary" in result[0]["content"]
    assert result[-1]["content"] == "Q5 pending"


def test_compaction_preserves_entities_from_old_turns() -> None:
    manager = ConversationManager(enable_persistence=False)
    for i in range(1, 31):
        manager.add_turn(
            "s-entity",
            f"Turn {i}: compare artist Artist_{i} and track Track_{i}?",
            (
                f"Answer {i}: you played Artist_{i} and Track_{i} about {i * 11} times "
                f"in 2026. Decision: keep Artist_{i} in the workout playlist."
            ),
        )

    compacted, usage = manager.get_compacted_context(
        "s-entity", keep_recent_turns=8, max_chars=6000
    )
    summary = compacted[0]["content"]

    assert usage["compacted"] is True
    assert usage["window_messages"] <= 18
    # Entities from the very first turn survive even though it is far older
    # than the 8 kept turns.
    assert "Artist_1" in summary
    assert "Track_1" in summary
    assert "11" in summary
    assert "decision" in summary.lower()
    # Recent turns stay verbatim.
    assert "Turn 30" in compacted[-2]["content"]


def test_compaction_respects_max_chars_and_reports_usage() -> None:
    manager = ConversationManager(enable_persistence=False)
    for i in range(1, 31):
        manager.add_turn(
            "s-budget",
            f"Question {i} " + ("q" * 300),
            f"Answer {i} " + ("a" * 300),
        )

    compacted, usage = manager.get_compacted_context(
        "s-budget", keep_recent_turns=8, max_chars=4000
    )
    total_chars = sum(len(str(m["content"])) for m in compacted)

    assert total_chars <= 4000
    assert usage["turns"] == 30
    assert usage["window_messages"] == len(compacted)
    assert usage["estimated_tokens"] == math.ceil(total_chars / 4)
    assert usage["estimated_tokens"] <= usage["max_tokens"]
    assert 0 <= usage["pct"] <= 100
    assert usage["compacted"] is True


def test_compaction_stays_uncompacted_under_limits() -> None:
    manager = ConversationManager(enable_persistence=False)
    for i in range(1, 4):
        manager.add_turn("s-small", f"Q{i}", f"A{i}")

    result, usage = manager.get_compacted_context(
        "s-small", keep_recent_turns=8, max_chars=24000
    )

    assert len(result) == 6
    assert usage["turns"] == 3
    assert usage["window_messages"] == 6
    assert usage["compacted"] is False
    assert usage["summary_present"] is False


def test_usage_matches_effective_window() -> None:
    manager = ConversationManager(enable_persistence=False)
    for i in range(1, 13):
        manager.add_turn("s-usage", f"Q{i}", f"A{i}")

    compacted, usage = manager.get_compacted_context(
        "s-usage", keep_recent_turns=4, max_chars=24000
    )

    assert usage["turns"] == 12
    assert usage["window_messages"] == len(compacted) == 10  # summary pair + 4 turns
    assert usage["summarized_turns"] == 8
    chars = sum(len(str(m["content"])) for m in compacted)
    assert usage["estimated_tokens"] == math.ceil(chars / 4)
    assert usage["chars"] == chars
    assert usage["max_tokens"] == 6000
    assert usage["pct"] == min(100, round((usage["estimated_tokens"] / 6000) * 100))


def test_rolling_summary_hooks_roundtrip() -> None:
    manager = ConversationManager(enable_persistence=False)
    assert manager.get_summary("s-hook") is None

    manager.store_summary("s-hook", "[Rolling summary of 2 earlier turns]\n- T1: x")
    stored = manager.get_summary("s-hook")
    assert stored is not None
    assert stored["summary"].startswith("[Rolling summary")
    assert stored["updated_at"] > 0

    # Entry survives independent calls; clear removes it.
    manager.clear("s-hook")
    assert manager.get_summary("s-hook") is None


@pytest.mark.asyncio
async def test_rolling_summary_async_hooks() -> None:
    manager = ConversationManager(enable_persistence=False)
    await manager.store_summary_async("s-async", "summary text", up_to_turn=3)
    stored = await manager.get_summary_async("s-async")
    assert stored is not None
    assert stored["summary"] == "summary text"
    assert stored["up_to_turn"] == 3


def test_compaction_stores_summary_for_reuse() -> None:
    manager = ConversationManager(enable_persistence=False)
    for i in range(1, 21):
        manager.add_turn("s-store", f"Q{i}", f"A{i}")

    compacted, _ = manager.get_compacted_context("s-store", keep_recent_turns=4)
    stored = manager.get_summary("s-store")

    assert stored is not None
    assert stored["summary"] == compacted[0]["content"]
    assert stored["up_to_turn"] == 16
    assert stored["total_turns"] == 20
