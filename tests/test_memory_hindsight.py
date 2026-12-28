"""Tests for HindsightMemoryStore — Hindsight recall with Postgres fallback.

The wrapper's contract is narrow and worth pinning down:

* writes always land in the local store first, then mirror to Hindsight;
* recall answers from Hindsight and only falls back to Postgres when Hindsight
  fails or returns rows that cannot be mapped;
* everything else is delegated to the local store unchanged.
"""

import asyncio
import json
import time
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from spotify_ai.ai.memory.hindsight import HindsightMemoryStore, cluster_memories
from spotify_ai.db.models import ConversationMemory


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _local_store() -> MagicMock:
    store = MagicMock()
    store.store_memory = AsyncMock(return_value=42)
    store.record_hindsight_delivery = AsyncMock()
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
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "bank_id": "spotify-ai",
                    "items_count": 1,
                    "async": False,
                },
            )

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
        assert local.store_memory.await_args.kwargs["mirror_to_hindsight"] is True
        local.record_hindsight_delivery.assert_awaited_once_with(42, success=True)
        assert len(captured) == 1
        assert captured[0]["items"][0]["content"] == "likes jazz"
        tag = captured[0]["document_tags"][0]
        assert tag.startswith("spotify-ai:")
        payload = json.loads(tag.split(":", 1)[1])
        assert payload["memory_id"] == 42
        assert payload["session_id"] == "s1"
        assert payload["memory_type"] == "preference"

    def test_mirror_failure_keeps_local_write(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, json={"error": "extraction failed"})

        local = _local_store()
        store = HindsightMemoryStore(
            local,
            url="http://hindsight.test",
            inline_mirror=True,
            client=_client(handler),
        )

        async def run():
            return await store.store_memory("s1", "preference", "likes jazz")

        assert asyncio.run(run()) == 42
        local.store_memory.assert_awaited_once()
        local.record_hindsight_delivery.assert_awaited_once_with(42, success=False)

    def test_unsuccessful_retention_response_keeps_delivery_pending(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "success": False,
                    "bank_id": "spotify-ai",
                    "items_count": 0,
                    "async": False,
                },
            )

        local = _local_store()
        store = HindsightMemoryStore(
            local,
            url="http://hindsight.test",
            bank="spotify-ai",
            inline_mirror=True,
            client=_client(handler),
        )

        assert asyncio.run(store.store_memory("s1", "preference", "likes jazz")) == 42
        local.record_hindsight_delivery.assert_awaited_once_with(42, success=False)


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
        assert store.last_recall_source == "postgres_fallback"
        assert "unmappable" in (store.last_fallback_reason or "")

    def test_recall_hybrid_error_reports_source_and_reason(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, json={"error": "boom"})

        local = _local_store()
        store = HindsightMemoryStore(
            local, url="http://hindsight.test", client=_client(handler)
        )

        async def run():
            return await store.recall_hybrid(session_id="s1", query_text="query")

        rows = asyncio.run(run())
        assert rows == [{"id": 1, "memory_text": "from postgres"}]
        assert store.last_recall_source == "postgres_fallback"
        assert "HTTPStatusError" in (store.last_fallback_reason or "")

    def test_local_lane_winning_does_not_leave_stale_reason(self):
        local = _local_store()
        store = HindsightMemoryStore(
            local,
            url="http://hindsight.test",
            recall_wait_timeout=0.05,
        )

        async def slow_hindsight(query_text: str, top_k: int):
            await asyncio.sleep(0.3)
            return [{"id": 99, "memory_text": "late hindsight"}]

        setattr(store, "_recall", slow_hindsight)
        store.last_fallback_reason = "stale reason from a previous turn"

        async def run():
            return await store.recall_hybrid(session_id="s1", query_text="query")

        rows = asyncio.run(run())
        assert rows == [{"id": 1, "memory_text": "from postgres"}]
        assert store.last_recall_source == "postgres_fallback"
        assert store.last_fallback_reason == "hindsight_lane_slower_than_postgres"

    def test_recall_waits_for_slower_hindsight_over_faster_local(self):
        local = _local_store()
        store = HindsightMemoryStore(
            local,
            url="http://hindsight.test",
            recall_wait_timeout=1.0,
        )

        async def slower_hindsight(query_text: str, top_k: int):
            await asyncio.sleep(0.15)
            return [{"id": 99, "memory_text": "from hindsight"}]

        setattr(store, "_recall", slower_hindsight)

        async def run():
            return await store.recall_hybrid(session_id="s1", query_text="query")

        rows = asyncio.run(run())
        assert rows == [{"id": 99, "memory_text": "from hindsight"}]
        assert store.last_recall_source == "hindsight"
        assert store.last_fallback_reason is None
        local.recall_hybrid.assert_awaited_once()

    def test_recall_query_is_collapsed_and_capped(self):
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(json.loads(request.content)["query"])
            return httpx.Response(200, json={"results": []})

        local = _local_store()
        store = HindsightMemoryStore(
            local,
            url="http://hindsight.test",
            max_query_chars=64,
            client=_client(handler),
        )

        async def run():
            return await store.recall_memories("s1", "word " * 100)

        asyncio.run(run())
        assert len(seen) == 1
        assert len(seen[0]) <= 64
        assert "  " not in seen[0]

    def test_cache_hit_clears_stale_fallback_reason(self):
        local = _local_store()
        store = HindsightMemoryStore(local, url="http://hindsight.test")
        store._recall_cache[(store._bank, "s1", "query", 5)] = (
            time.monotonic(),
            [{"id": 5, "memory_text": "cached"}],
        )
        store.last_fallback_reason = "stale"

        async def run():
            return await store.recall_hybrid(session_id="s1", query_text="query")

        rows = asyncio.run(run())
        assert rows == [{"id": 5, "memory_text": "cached"}]
        assert store.last_recall_source == "hindsight_cache"
        assert store.last_fallback_reason is None

    def test_both_lanes_failing_reports_fallback_not_stale(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, json={"error": "boom"})

        local = _local_store()
        local.recall_hybrid = AsyncMock(side_effect=RuntimeError("postgres down"))
        store = HindsightMemoryStore(
            local, url="http://hindsight.test", client=_client(handler)
        )
        store.last_fallback_reason = "stale"

        async def run():
            return await store.recall_hybrid(session_id="s1", query_text="query")

        rows = asyncio.run(run())
        assert rows == []
        assert store.last_recall_source == "postgres_fallback"
        assert store.last_fallback_reason
        assert store.last_fallback_reason != "stale"

    def test_recall_all_stays_local(self):
        local = _local_store()
        store = HindsightMemoryStore(local, url="http://hindsight.test")

        async def run():
            return await store.recall_all("s1", top_k=3)

        rows = asyncio.run(run())
        assert rows == [{"id": 3, "memory_text": "all"}]
        local.recall_all.assert_awaited_once_with("s1", 3, None)


class TestInjectorTelemetry:
    def test_recall_telemetry_returns_safe_fields(self):
        from spotify_ai.ai.memory.injector import MemoryInjector

        store = MagicMock()
        store.last_recall_source = "postgres_fallback"
        store.last_fallback_reason = "HTTPStatusError: 500"
        store._bank = "spotify-ai"
        injector = MemoryInjector(store)
        assert injector.recall_telemetry() == {
            "source": "postgres_fallback",
            "fallback_reason": "HTTPStatusError: 500",
            "bank": "spotify-ai",
        }

    def test_recall_telemetry_hides_mock_objects(self):
        from spotify_ai.ai.memory.injector import MemoryInjector

        injector = MemoryInjector(MagicMock())
        telemetry = injector.recall_telemetry()
        assert telemetry == {
            "source": "postgres",
            "fallback_reason": None,
            "bank": None,
        }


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

    def test_background_synthesize_and_status(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from spotify_ai.api.ui_routes import router
        from spotify_ai.db.session import get_db

        app = FastAPI()
        app.include_router(router)

        async def _mock_db():
            yield MagicMock()

        app.dependency_overrides[get_db] = _mock_db

        async def _fake_bg(*args, **kwargs):
            return None

        with patch(
            "spotify_ai.api.ui_routes._run_background_synthesis",
            side_effect=_fake_bg,
        ):
            client = TestClient(app)
            resp = client.post(
                "/api/hindsight/synthesize",
                json={"background": True, "include_rebuild": True},
            )
            assert resp.status_code == 200
            data = resp.json()
            assert data["status"] == "running"
            assert data["job_id"]
            st = client.get(f"/api/hindsight/synthesize/status?job_id={data['job_id']}")
            assert st.status_code == 200
            assert st.json()["job_id"] == data["job_id"]


class TestDefaultHindsightFactoryAndTelemetry:
    def test_default_settings_enable_hindsight(self, monkeypatch):
        from spotify_ai.ai.memory import build_memory_store
        from spotify_ai.config.settings import Settings

        monkeypatch.delenv("HINDSIGHT_URL", raising=False)
        s = Settings()
        assert s.hindsight_url == "http://127.0.0.1:8888"
        assert s.hindsight_bank == "spotify-ai"

        local = _local_store()
        built = build_memory_store(local, s)
        assert isinstance(built, HindsightMemoryStore)

        disabled = build_memory_store(local, Settings(hindsight_url="off"))
        assert disabled is local

    def test_telemetry_and_health_and_mirror_batch(self):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/health":
                return httpx.Response(200, json={"status": "healthy"})
            if request.url.path.endswith("/stats"):
                return httpx.Response(
                    200,
                    json={
                        "bank_id": "spotify-ai",
                        "total_nodes": 12,
                        "total_documents": 6,
                        "total_observations": 4,
                    },
                )
            if request.method == "PUT":
                return httpx.Response(200, json={"bank_id": "spotify-ai"})
            if request.url.path.endswith("/memories"):
                return httpx.Response(200, json={"success": True, "items_count": 2})
            return httpx.Response(500, json={"error": "recall down"})

        local = _local_store()
        store = HindsightMemoryStore(
            local,
            url="http://127.0.0.1:8888",
            bank="spotify-ai",
            client=_client(handler),
        )

        async def run():
            health = await store.health_status()
            mirrored = await store.mirror_batch(
                [
                    {
                        "id": 1,
                        "memory_text": "Loves 2023 UK post-punk",
                        "memory_type": "preference",
                    },
                    {
                        "id": 2,
                        "memory_text": "Late-night ambient sessions",
                        "memory_type": "observation",
                    },
                ]
            )
            rows = await store.recall_hybrid(session_id="s1", query_text="test")
            return health, mirrored, rows

        health, mirrored, rows = asyncio.run(run())
        assert health["reachable"] is True
        assert health["bank_memories"] == 12
        assert mirrored == 2
        assert rows == [{"id": 1, "memory_text": "from postgres"}]
        assert store.last_recall_source == "postgres_fallback"
        assert "HTTPStatusError" in (store.last_fallback_reason or "")


class TestSemanticThreeSourceConsolidation:
    def test_derive_semantic_candidates_handles_partial_or_mock_sessions(self):
        from spotify_ai.ai.memory.rebuild import MemoryRebuilder

        fake_session = MagicMock()
        # Simulate savepoint context returning empty results safely
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=None)
        cm.__aexit__ = AsyncMock(return_value=False)
        fake_session.begin_nested = MagicMock(return_value=cm)
        empty_res = MagicMock()
        empty_res.fetchall = MagicMock(return_value=[])
        fake_session.execute = AsyncMock(return_value=empty_res)

        rebuilder = MemoryRebuilder(store=_local_store(), write_back=MagicMock())
        cands = asyncio.run(rebuilder.derive_semantic_candidates(fake_session))
        assert cands == []


class TestMemoryPinEndpoints:
    def test_pin_and_unpin_roundtrip_with_mock_db(self):
        from datetime import UTC, datetime
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from spotify_ai.api.ui_routes import router
        from spotify_ai.db.session import get_db

        app = FastAPI()
        app.include_router(router)
        row = ConversationMemory(
            id=55,
            session_id="global",
            memory_type="preference",
            memory_text="Loves Burial late at night",
            created_at=datetime.now(UTC),
        )
        pinned_state: dict[int, str] = {}

        async def _mock_db():
            yield MagicMock()

        app.dependency_overrides[get_db] = _mock_db

        async def _fake_set_pinned(_db, mid, flag):
            if flag:
                pinned_state[mid] = "2026-12-14T00:00:00Z"
            else:
                pinned_state.pop(mid, None)
            return flag

        with (
            patch("spotify_ai.api.ui_routes._load_memory", AsyncMock(return_value=row)),
            patch(
                "spotify_ai.ai.memory.lifecycle.read_retired",
                AsyncMock(return_value={}),
            ),
            patch(
                "spotify_ai.ai.memory.lifecycle.read_pinned",
                AsyncMock(side_effect=lambda _db: dict(pinned_state)),
            ),
            patch(
                "spotify_ai.ai.memory.lifecycle.set_pinned",
                side_effect=_fake_set_pinned,
            ),
            patch("spotify_ai.api.ui_routes._mirror_memory_to_hindsight", AsyncMock()),
        ):
            client = TestClient(app)
            p_res = client.post("/api/memory/55/pin")
            assert p_res.status_code == 200
            assert p_res.json()["pinned"] is True

            u_res = client.post("/api/memory/55/unpin")
            assert u_res.status_code == 200
            assert u_res.json()["pinned"] is False
