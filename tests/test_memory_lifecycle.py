"""Retirement — the flag that takes a memory out of recall (roadmap F-11).

Two halves:

* **Offline** — the parsing of the stored flag, the drop-from-recall rule, and
  the injector that applies it.  These are the acceptance's "a retired memory
  stops being recalled", asserted without a database.
* **Live** — the read/write round trip against ``sync_state``, which is where the
  flag is stored until F-10 adds the lifecycle column (see
  ``spotify_ai/ai/memory/lifecycle.py`` for why).  The test restores whatever it
  found, so it leaves the store exactly as it was.
"""

import asyncio
from contextlib import asynccontextmanager
from typing import Any

import pytest

from spotify_ai.ai.memory.injector import MemoryInjector
from spotify_ai.ai.memory.lifecycle import (
    filter_unretired,
    is_retired,
    retired_map,
)

#: An id no real conversation_memory row can hold — the live test's sentinel.
_SENTINEL_ID = 2**61


# ---------------------------------------------------------------------------
# The stored flag's shape
# ---------------------------------------------------------------------------


class TestRetiredFlagParsing:
    """A corrupt or absent flag reads as "nothing is retired", never an error."""

    @pytest.mark.parametrize(
        "details",
        [
            None,
            {},
            {"other": 1},
            {"retired_at": None},
            {"retired_at": []},
            {"retired_at": "12"},
            "not a dict",
            42,
        ],
    )
    def test_unreadable_payloads_read_as_empty(self, details: Any) -> None:
        assert retired_map(details) == {}

    def test_reads_ids_and_stamps(self) -> None:
        stored = {"retired_at": {"7": "2026-09-27T10:00:00+00:00", "9": "x"}}
        assert retired_map(stored) == {7: "2026-09-27T10:00:00+00:00", 9: "x"}

    def test_skips_keys_that_are_not_ids(self) -> None:
        assert retired_map({"retired_at": {"7": "x", "seven": "y"}}) == {7: "x"}

    def test_is_retired_tolerates_a_missing_id(self) -> None:
        assert is_retired({}, None) is False
        assert is_retired({7: "x"}, 7) is True
        assert is_retired({7: "x"}, 8) is False


# ---------------------------------------------------------------------------
# The recall filter
# ---------------------------------------------------------------------------


class TestRecallFilter:
    """``filter_unretired`` is the one rule the recall path applies."""

    def test_drops_only_retired_rows_and_keeps_order(self) -> None:
        memories = [{"id": 1}, {"id": 2}, {"id": 3}]
        kept = filter_unretired(memories, {2: "2026-09-27T10:00:00+00:00"})
        assert [m["id"] for m in kept] == [1, 3]

    def test_no_flags_returns_the_same_list_untouched(self) -> None:
        memories = [{"id": 1}, {"id": 2}]
        assert filter_unretired(memories, {}) is memories

    def test_a_row_without_an_id_is_kept(self) -> None:
        kept = filter_unretired([{"memory_text": "no id"}], {1: "x"})
        assert len(kept) == 1


# ---------------------------------------------------------------------------
# The injector applies it
# ---------------------------------------------------------------------------


class _FakeStore:
    """A store whose recall result is fixed, so the filter is what is under test."""

    def __init__(self, memories: list[dict[str, Any]]) -> None:
        self._memories = memories
        self.recalled = 0

    async def recall_memories(self, **_: Any) -> list[dict[str, Any]]:
        self.recalled += 1
        return list(self._memories)

    async def recall_all(self, **_: Any) -> list[dict[str, Any]]:
        self.recalled += 1
        return list(self._memories)


def _memories() -> list[dict[str, Any]]:
    return [
        {"id": 1, "memory_type": "preference", "memory_text": "likes drums"},
        {"id": 2, "memory_type": "observation", "memory_text": "retired fact"},
    ]


def _inject(injector: MemoryInjector) -> list[dict[str, Any]]:
    return asyncio.run(
        injector.inject(
            "session-1", "what do I like?", [{"role": "user", "content": "hi"}]
        )
    )


class TestInjectorDropsRetired:
    """A retired memory must not reach the model's context."""

    def test_retired_memory_is_absent_from_the_injected_context(self) -> None:
        async def retirement() -> dict[int, str]:
            return {2: "2026-09-27T10:00:00+00:00"}

        store = _FakeStore(_memories())
        injector = MemoryInjector(memory_store=store, retirement=retirement)
        context = _inject(injector)

        assert store.recalled == 1
        system = context[0]
        assert system["role"] == "system"
        assert "likes drums" in system["content"]
        assert "retired fact" not in system["content"]

    def test_without_a_reader_nothing_is_filtered(self) -> None:
        injector = MemoryInjector(memory_store=_FakeStore(_memories()))
        context = _inject(injector)
        assert "retired fact" in context[0]["content"]

    def test_an_unreadable_flag_fails_open_and_still_recalls(self) -> None:
        """A broken flag store must not blank recall; the owner can still see it."""

        async def retirement() -> dict[int, str]:
            raise RuntimeError("flag store down")

        injector = MemoryInjector(
            memory_store=_FakeStore(_memories()), retirement=retirement
        )
        context = _inject(injector)
        assert "likes drums" in context[0]["content"]


# ---------------------------------------------------------------------------
# The live store (the part that needs the database)
# ---------------------------------------------------------------------------


@pytest.mark.live
@asynccontextmanager
async def _live_session() -> Any:
    """A throwaway, pool-free session bound to the caller's event loop.

    An async engine is bound to the loop that opened it, and every ``asyncio.run``
    here — and every ``TestClient`` portal — is a new loop, so a pooled connection
    from the previous one surfaces as "attached to a different loop".  This is the
    pattern the neighbouring live suites use (see ``tests/test_tempo_breakdown.py``).
    """
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.pool import NullPool

    from spotify_ai.db.session import async_engine

    engine = create_async_engine(async_engine.url, poolclass=NullPool)
    try:
        async with AsyncSession(engine) as session:
            yield session
    finally:
        await engine.dispose()


def _run(coro_fn: Any) -> Any:
    """Run *coro_fn* on a fresh loop and a fresh engine, committing the result."""

    async def _main() -> Any:
        async with _live_session() as session:
            try:
                result = await coro_fn(session)
                await session.commit()
                return result
            except Exception:
                await session.rollback()
                raise

    return asyncio.run(_main())


class TestRetirementStoreRoundTrip:
    """``set_retired`` / ``read_retired`` / ``count_retired`` against live."""

    def test_retire_then_restore_leaves_the_store_as_found(self) -> None:
        from spotify_ai.ai.memory import lifecycle

        async def _main(session: Any) -> None:
            before = await lifecycle.read_retired(session)
            assert _SENTINEL_ID not in before

            await lifecycle.set_retired(session, _SENTINEL_ID, True)
            retired = await lifecycle.read_retired(session)
            assert _SENTINEL_ID in retired
            assert retired[_SENTINEL_ID]

            await lifecycle.set_retired(session, _SENTINEL_ID, False)
            after = await lifecycle.read_retired(session)
            assert _SENTINEL_ID not in after
            # The rest of the map is untouched by the round trip.
            assert after == {k: v for k, v in before.items() if k != _SENTINEL_ID}

        _run(_main)

    def test_count_retired_counts_stored_rows_only(self) -> None:
        from spotify_ai.ai.memory import lifecycle

        async def _main(session: Any) -> None:
            before = await lifecycle.count_retired(session)
            await lifecycle.set_retired(session, _SENTINEL_ID, True)
            # The sentinel names no row, so the count must not move.
            assert await lifecycle.count_retired(session) == before
            await lifecycle.set_retired(session, _SENTINEL_ID, False)

        _run(_main)
