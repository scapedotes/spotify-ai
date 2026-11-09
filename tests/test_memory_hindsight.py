"""Tests for HindsightMemoryStore — Hindsight recall with Postgres fallback.

The wrapper's contract is narrow and worth pinning down:

* writes always land in the local store first, then mirror to Hindsight;
* recall answers from Hindsight and only falls back to Postgres when Hindsight
  fails or returns rows that cannot be mapped;
* everything else is delegated to the local store unchanged.
"""

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import httpx

from spotify_ai.ai.memory.hindsight import HindsightMemoryStore


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _local_store() -> MagicMock:
    store = MagicMock()
    store.store_memory = AsyncMock(return_value=42)
    store.recall_hybrid = AsyncMock(
        return_value=[{"id": 1, "memory_text": "from postgres"}]
    )
    store.recall_memories = AsyncMock(
        return_value=[{"id": 2, "memory_text": "from postgres mem"}]
    )
    store.recall_all = AsyncMock(return_value=[{"id": 3, "memory_text": "all"}])
    return store


class TestStoreMemory:
    def test_write_lands_in_postgres_then_mirrors_to_hindsight(self):
        captured: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(json.loads(request.content))
            return httpx.Response(200, json={"ok": True})

        local = _local_store()
        store = HindsightMemoryStore(
            local,
            url="http://hindsight.test",
            bank="spotify-ai",
            client=_client(handler),
        )

        async def run():
            return await store.store_memory(
                "s1",
                "preference",
                "likes jazz",
                sentiment_score=0.8,
                mood_tag="happy",
            )

        assert asyncio.run(run()) == 42
        local.store_memory.assert_awaited_once()
        assert len(captured) == 1
        assert captured[0]["items"][0]["content"] == "likes jazz"
        tag = captured[0]["document_tags"][0]
        assert tag.startswith("spotify-ai:")
        payload = json.loads(tag.split(":", 1)[1])
        assert payload["memory_id"] == 42
        assert payload["session_id"] == "s1"
        assert payload["memory_type"] == "preference"


class TestRecall:
    def test_recall_uses_hindsight_when_it_answers(self):
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.path.endswith("/memories/recall")
            assert json.loads(request.content)["query"] == "what do I like?"
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "text": "likes jazz",
                            "document_tags": [
                                'spotify-ai:{"memory_id":7,"memory_type":"preference"}'
                            ],
                        }
                    ]
                },
            )

        local = _local_store()
        store = HindsightMemoryStore(
            local, url="http://hindsight.test", client=_client(handler)
        )

        async def run():
            return await store.recall_hybrid(
                session_id="s1", query_text="what do I like?"
            )

        rows = asyncio.run(run())
        assert rows[0]["id"] == 7
        assert rows[0]["memory_text"] == "likes jazz"
        assert rows[0]["memory_type"] == "preference"
        local.recall_hybrid.assert_not_awaited()

    def test_recall_falls_back_to_postgres_on_error(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, json={"error": "boom"})

        local = _local_store()
        store = HindsightMemoryStore(
            local, url="http://hindsight.test", client=_client(handler)
        )

        async def run():
            return await store.recall_memories("s1", "query")

        rows = asyncio.run(run())
        assert rows == [{"id": 2, "memory_text": "from postgres mem"}]
        local.recall_memories.assert_awaited_once()

    def test_unmappable_results_fall_back(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"results": [{"no_text": True}]})

        local = _local_store()
        store = HindsightMemoryStore(
            local, url="http://hindsight.test", client=_client(handler)
        )

        async def run():
            return await store.recall_hybrid(session_id="s1", query_text="query")

        rows = asyncio.run(run())
        assert rows == [{"id": 1, "memory_text": "from postgres"}]
        local.recall_hybrid.assert_awaited_once()

    def test_recall_all_stays_local(self):
        local = _local_store()
        store = HindsightMemoryStore(local, url="http://hindsight.test")

        async def run():
            return await store.recall_all("s1", top_k=3)

        rows = asyncio.run(run())
        assert rows == [{"id": 3, "memory_text": "all"}]
        local.recall_all.assert_awaited_once_with("s1", 3, None)


class TestDelegation:
    def test_unknown_attribute_delegates_to_local(self):
        local = _local_store()
        local.merge_memory = AsyncMock(return_value="merged")
        store = HindsightMemoryStore(local, url="http://hindsight.test")
        assert store.merge_memory is local.merge_memory
