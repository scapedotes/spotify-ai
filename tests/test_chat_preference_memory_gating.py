"""Chat preference wiring for memory recall depth and Hindsight/local gating."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

from spotify_ai.ai.memory.hindsight import (
    HindsightMemoryStore,
    reset_hindsight_mirroring_enabled,
    set_hindsight_mirroring_enabled,
)
from spotify_ai.ai.memory.injector import MemoryInjector

ROUTES = Path(__file__).resolve().parents[1] / "src" / "spotify_ai" / "ai" / "routes.py"


def _rows() -> list[dict]:
    return [
        {
            "id": 1,
            "memory_type": "preference",
            "memory_text": "Loves late-night ambient music",
            "similarity": 0.9,
        }
    ]


class _RecordingStore:
    def __init__(self, rows: list[dict] | None = None) -> None:
        self.rows = _rows() if rows is None else rows
        self.calls: list[tuple[str, dict]] = []

    async def recall_hybrid(self, **kwargs):
        self.calls.append(("hybrid", kwargs))
        return list(self.rows)

    async def recall_memories(self, **kwargs):
        self.calls.append(("memories", kwargs))
        return list(self.rows)

    async def recall_all(self, **kwargs):
        self.calls.append(("all", kwargs))
        return list(self.rows)

    async def recall_by_mood(self, **kwargs):
        self.calls.append(("mood", kwargs))
        return list(self.rows)

    async def recall_sentimental(self, **kwargs):
        self.calls.append(("sentimental", kwargs))
        return list(self.rows)


class _HindsightFake(_RecordingStore):
    """Hindsight wrapper over a local store, exposing the only-Hindsight lane."""

    def __init__(self, local: _RecordingStore) -> None:
        super().__init__([])
        self._local = local
        self.hindsight_calls: list[dict] = []

    async def recall_hindsight_only(self, **kwargs):
        self.hindsight_calls.append(kwargs)
        return list(self.rows)


def test_inject_applies_memory_top_k_and_defaults() -> None:
    store = _RecordingStore()
    injector = MemoryInjector(memory_store=store)
    context = [{"role": "user", "content": "What do I like?"}]

    asyncio.run(injector.inject("s1", "What do I like?", context, top_k=8))
    assert store.calls[-1][0] == "hybrid"
    assert store.calls[-1][1]["top_k"] == 8

    empty = _RecordingStore(rows=[])
    injector2 = MemoryInjector(memory_store=empty)
    asyncio.run(injector2.inject("s1", "What do I like?", context, top_k=12))
    assert empty.calls[0][1]["top_k"] == 12
    assert empty.calls[1][0] == "all"
    assert empty.calls[1][1]["top_k"] == 12

    default = _RecordingStore(rows=[])
    injector3 = MemoryInjector(memory_store=default)
    asyncio.run(injector3.inject("s1", "What do I like?", context))
    assert default.calls[0][1]["top_k"] == 5
    assert default.calls[1][1]["top_k"] == 3


def test_memory_and_hindsight_flags_gate_each_source_independently() -> None:
    local = _RecordingStore()
    hindsight = _HindsightFake(local)
    injector = MemoryInjector(memory_store=hindsight)
    context = [{"role": "user", "content": "Recommend something"}]

    # Hindsight off, local on: only local Postgres recall runs.
    asyncio.run(
        injector.inject(
            "s1", "Recommend something", context, use_hindsight=False, use_local=True
        )
    )
    assert local.calls[-1][0] == "hybrid"
    assert hindsight.calls == []
    assert hindsight.hindsight_calls == []

    # Local off, Hindsight on: only the Hindsight lane runs.
    local2 = _RecordingStore()
    hindsight2 = _HindsightFake(local2)
    injector2 = MemoryInjector(memory_store=hindsight2)
    asyncio.run(
        injector2.inject(
            "s1", "Recommend something", context, use_hindsight=True, use_local=False
        )
    )
    assert local2.calls == []
    assert hindsight2.calls == []
    assert hindsight2.hindsight_calls
    assert hindsight2.hindsight_calls[0]["top_k"] == 5

    # Both off: no store is touched and context is unchanged.
    local3 = _RecordingStore()
    hindsight3 = _HindsightFake(local3)
    injector3 = MemoryInjector(memory_store=hindsight3)
    result = asyncio.run(
        injector3.inject(
            "s1", "Recommend something", context, use_hindsight=False, use_local=False
        )
    )
    assert result == context
    assert local3.calls == []
    assert hindsight3.calls == []
    assert hindsight3.hindsight_calls == []


def test_hindsight_store_mirroring_can_be_disabled_per_context() -> None:
    local = AsyncMock()
    local.store_memory = AsyncMock(return_value=7)
    store = HindsightMemoryStore(local, url="http://127.0.0.1:8888", inline_mirror=True)
    store._retain = AsyncMock(return_value=True)

    token = set_hindsight_mirroring_enabled(False)
    try:
        memory_id = asyncio.run(
            store.store_memory("s1", "preference", "Loves ambient music")
        )
    finally:
        reset_hindsight_mirroring_enabled(token)
    assert memory_id == 7
    local.store_memory.assert_awaited_once()
    store._retain.assert_not_awaited()

    token = set_hindsight_mirroring_enabled(True)
    try:
        asyncio.run(store.store_memory("s1", "preference", "Loves ambient music"))
    finally:
        reset_hindsight_mirroring_enabled(token)
    store._retain.assert_awaited_once()


def test_query_route_wires_preferences_into_memory_recall_and_writes() -> None:
    source = ROUTES.read_text(encoding="utf-8")
    assert 'top_k=prefs.get("memory_top_k")' in source
    assert "use_local=use_local_memory" in source
    assert "use_hindsight=use_hindsight_memory" in source
    assert "set_hindsight_mirroring_enabled(" in source
    assert 'prefs.get("hindsight_enabled", True)' in source
