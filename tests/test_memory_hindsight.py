"""Tests for HindsightMemoryStore — Hindsight recall with Postgres fallback.

The wrapper's contract is narrow and worth pinning down:

* writes always land in the local store first, then mirror to Hindsight;
* recall answers from Hindsight and only falls back to Postgres when Hindsight
  fails or returns rows that cannot be mapped;
* everything else is delegated to the local store unchanged.
"""

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from spotify_ai.ai.memory.hindsight import HindsightMemoryStore, cluster_memories
from spotify_ai.db.models import ConversationMemory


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


class TestClusterMemories:
    def test_cluster_by_shared_keywords(self):
        m1 = ConversationMemory(
            id=101,
            memory_type="preference",
            memory_text="User loves late night jazz listening sessions",
            sentiment_score=0.8,
            mood_tag="calm",
        )
        m2 = ConversationMemory(
            id=102,
            memory_type="observation",
            memory_text="User plays jazz playlists every evening",
            sentiment_score=0.6,
            mood_tag="relaxed",
        )
        clusters = cluster_memories([m1, m2], min_cluster_size=2)
        assert len(clusters) == 1
        cl = clusters[0]
        assert cl["topic"] == "Jazz & Instrumental"
        assert set(cl["source_memory_ids"]) == {101, 102}
        assert 0.69 <= cl["avg_sentiment"] <= 0.71
        assert "jazz" in cl["content"].lower()

    def test_cluster_fallback_chunking(self):
        m1 = ConversationMemory(
            id=201,
            memory_type="preference",
            memory_text="Enjoys energetic morning workouts",
            sentiment_score=0.75,
            mood_tag="energetic",
        )
        m2 = ConversationMemory(
            id=202,
            memory_type="observation",
            memory_text="Listens to podcast episodes while cooking dinner",
            sentiment_score=0.55,
            mood_tag="focused",
        )
        clusters = cluster_memories([m1, m2], min_cluster_size=2)
        assert len(clusters) == 1
        cl = clusters[0]
        assert set(cl["source_memory_ids"]) == {201, 202}
        assert cl["topic"] == "Eclectic Listening & Library Favorites"
        assert 0.64 <= cl["avg_sentiment"] <= 0.66

    def test_cluster_empty_and_insufficient_items(self):
        assert cluster_memories([], min_cluster_size=2) == []
        m = ConversationMemory(
            id=301,
            memory_type="preference",
            memory_text="Solo memory item",
            sentiment_score=0.5,
        )
        # Small sets under min_cluster_size fallback to unified cluster
        res = cluster_memories([m], min_cluster_size=2)
        assert len(res) == 1
        assert res[0]["source_memory_ids"] == [301]
        assert res[0]["topic"] == "Unified Music Preferences"


class TestSynthesizeEndpoint:
    def test_endpoint_returns_200_json(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from spotify_ai.api.ui_routes import router
        from spotify_ai.db.session import get_db

        app = FastAPI()
        app.include_router(router)

        fake_insights = [
            {
                "insight_id": 999,
                "content": "Consistent preference for ambient acoustic music during work hours",
                "topic": "ambient",
                "source_memory_ids": [10, 11, 12],
                "created_at": "2026-11-10T22:00:00Z",
            }
        ]

        async def _mock_db():
            yield MagicMock()

        app.dependency_overrides[get_db] = _mock_db

        with patch(
            "spotify_ai.ai.memory.hindsight.run_hindsight_synthesis",
            new_callable=AsyncMock,
            return_value=fake_insights,
        ):
            client = TestClient(app, raise_server_exceptions=False)
            resp = client.post(
                "/api/hindsight/synthesize",
                json={"min_cluster_size": 2, "force": True},
            )
            assert resp.status_code == 200
            data = resp.json()
            assert data["status"] == "success"
            assert data["insights_created"] == 1
            assert len(data["synthesized_memories"]) == 1
            item = data["synthesized_memories"][0]
            assert item["insight_id"] == 999
            assert item["source_memory_ids"] == [10, 11, 12]
            assert item["topic"] == "ambient"
