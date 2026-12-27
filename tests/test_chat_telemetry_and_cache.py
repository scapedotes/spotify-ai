"""Chat suggestion freshness, listening cache and assistant latency persistence."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.ai import routes as chat_routes
from spotify_ai.ai.handlers import HandlerResult, Intent, IntentResult
from spotify_ai.ai.routes import SuggestionFacts


def _facts() -> SuggestionFacts:
    return SuggestionFacts(
        plays=[
            {
                "track": "Vessel",
                "artist": "Nine Inch Nails",
                "uri": "spotify:track:abc",
                "ts": None,
            }
        ],
        top_artists=[
            {"name": "Radiohead", "plays": 12},
            {"name": "Nine Inch Nails", "plays": 7},
        ],
        top_tracks=[
            {
                "name": "Pyramid Song",
                "artist": "Radiohead",
                "uri": "spotify:track:def",
                "plays": 9,
            }
        ],
        last_intent="create_playlist",
        has_token=True,
        rediscover_count=6,
        total_tracks=14,
    )


def _suggestions_app() -> FastAPI:
    app = FastAPI()
    app.state.db_available = True
    app.include_router(chat_routes.router)
    return app


@pytest.fixture(autouse=True)
def _clean_suggestion_state():
    chat_routes.clear_suggestion_facts_cache()
    chat_routes._ROTATION_COUNTER.clear()
    chat_routes._ROTATION_LAST.clear()
    yield
    chat_routes.clear_suggestion_facts_cache()
    chat_routes._ROTATION_COUNTER.clear()
    chat_routes._ROTATION_LAST.clear()


class TestSuggestionsCache:
    def test_conversation_context_is_fresh_on_every_request(self, monkeypatch) -> None:
        initial = _facts()
        initial.turn_count = 2
        initial.last_message = "Explore ambient jazz"
        updated = _facts()
        updated.turn_count = 2
        updated.last_message = "Discover piano nocturnes"
        loader = AsyncMock(side_effect=[initial, updated])
        monkeypatch.setattr(chat_routes, "load_suggestion_facts", loader)
        client = TestClient(_suggestions_app())
        params = {"surface": "context", "limit": 8, "session_id": "fresh-context"}

        first = client.get("/api/chat/suggestions", params=params)
        second = client.get("/api/chat/suggestions", params=params)
        assert first.status_code == 200 and second.status_code == 200
        assert loader.await_count == 2
        first_text = " ".join(chip["query"] for chip in first.json()["suggestions"])
        second_text = " ".join(chip["query"] for chip in second.json()["suggestions"])
        assert "Explore ambient jazz" in first_text
        assert "Explore ambient jazz" not in second_text
        assert "Discover piano nocturnes" in second_text

    def test_second_call_reloads_context_and_still_rotates(self, monkeypatch) -> None:
        calls = 0

        async def fake_loader(session_id=None):
            nonlocal calls
            calls += 1
            return _facts()

        monkeypatch.setattr(chat_routes, "load_suggestion_facts", fake_loader)
        client = TestClient(_suggestions_app())
        params = {"surface": "sheet", "limit": 4, "session_id": "cache-session"}

        first = client.get("/api/chat/suggestions", params=params)
        second = client.get("/api/chat/suggestions", params=params)

        assert first.status_code == 200
        assert second.status_code == 200
        assert calls == 2
        one = [chip["query"] for chip in first.json()["suggestions"]]
        two = [chip["query"] for chip in second.json()["suggestions"]]
        assert one != two

    def test_refresh_invalidates_listening_cache(self, monkeypatch) -> None:
        calls = 0

        async def fake_loader(session_id=None):
            nonlocal calls
            calls += 1
            return _facts()

        monkeypatch.setattr(chat_routes, "load_suggestion_facts", fake_loader)
        client = TestClient(_suggestions_app())
        params = {"surface": "context", "limit": 3, "session_id": "refresh-session"}

        assert client.get("/api/chat/suggestions", params=params).status_code == 200
        assert calls == 1

        chat_routes._SUGGESTION_FACTS_CACHE["listening"] = (float("inf"), {})
        refreshed = client.get(
            "/api/chat/suggestions", params={**params, "refresh": "true"}
        )
        assert refreshed.status_code == 200
        assert calls == 2
        assert "listening" not in chat_routes._SUGGESTION_FACTS_CACHE

        assert client.get("/api/chat/suggestions", params=params).status_code == 200
        assert calls == 3


class TestLatencyTelemetry:
    def test_chat_turn_persists_measured_latency_ms(
        self, monkeypatch, tmp_path
    ) -> None:
        append_turn = AsyncMock()
        ensure_session = AsyncMock()
        monkeypatch.setattr(chat_routes.ChatStore, "append_turn", append_turn)
        monkeypatch.setattr(chat_routes.ChatStore, "ensure_session", ensure_session)

        conversation = MagicMock(
            spec=[
                "get_context_async",
                "add_turn",
                "add_turn_async",
                "_enable_persistence",
            ]
        )
        conversation._enable_persistence = True
        conversation.get_context_async = AsyncMock(return_value=[])
        conversation.add_turn = MagicMock()

        router = MagicMock()

        async def fake_route(
            question: str,
            context=None,
            session_id: str = "default",
            on_text=None,
        ) -> tuple[IntentResult, HandlerResult]:
            return (
                IntentResult(intent=Intent.QUERY_DB, confidence=0.9, params={}),
                HandlerResult(
                    intent=Intent.QUERY_DB,
                    context={},
                    answer="answer to: " + question,
                ),
            )

        router.route = AsyncMock(side_effect=fake_route)
        router.generate_response = AsyncMock(return_value="answer")

        injector = MagicMock(spec=["inject", "used_memories", "recall_telemetry"])
        injector.inject = AsyncMock(return_value=[])
        injector.used_memories = None
        injector.recall_telemetry = None

        extractor = MagicMock()
        extractor.extract = AsyncMock(return_value=[])

        llm = SimpleNamespace(
            settings=SimpleNamespace(
                runtime_dir=str(tmp_path),
                llm_model="deepseek-v4.1-flash",
                llm_provider="opencode_go",
            ),
            _active_provider="opencode_go",
            _active_model="deepseek-v4.1-flash",
        )

        app = FastAPI()
        app.include_router(chat_routes.router)
        app.state.chat_services = SimpleNamespace(
            llm=llm,
            router=router,
            conversation=conversation,
            memory_injector=injector,
            memory_extractor=extractor,
            memory_store=None,
        )

        response = TestClient(app).post(
            "/api/chat/query",
            json={"question": "top artists", "session_id": "latency-test"},
        )

        assert response.status_code == 200
        assert '"done"' in response.text
        ensure_session.assert_awaited_once()
        append_turn.assert_awaited_once()
        kwargs = append_turn.await_args.kwargs
        assert isinstance(kwargs["latency_ms"], int)
        assert kwargs["latency_ms"] >= 0
        assert kwargs["intent"] == "query_db"
        assert kwargs["provider"] == "opencode_go"
        assert kwargs["model"] == "deepseek-v4.1-flash"
        conversation.add_turn.assert_called_once()
