"""Chatbox preferences, per-turn controls and suggestion insights."""

from __future__ import annotations

from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.ai import routes as chat_routes
from spotify_ai.ai import runtime_llm
from spotify_ai.ai.chat_preferences import (
    DEFAULT_PREFERENCES,
    effective_preferences,
    load_preferences,
    normalize_preferences,
    save_preferences,
)
from spotify_ai.ai.routes import SuggestionFacts


def _settings(tmp_path):
    return SimpleNamespace(runtime_dir=str(tmp_path))


def _app(settings) -> FastAPI:
    app = FastAPI()
    app.state.db_available = True
    app.state.chat_services = SimpleNamespace(llm=SimpleNamespace(settings=settings))
    app.include_router(chat_routes.router)
    return app


def test_preferences_persist_and_normalize(tmp_path) -> None:
    settings = _settings(tmp_path)
    assert load_preferences(settings) == DEFAULT_PREFERENCES

    saved = save_preferences(
        settings,
        {
            "response_style": "concise",
            "memory_enabled": False,
            "max_parallel_calls": 99,
            "suggestion_count": "not-a-number",
            "unknown_key": "ignored",
        },
    )
    assert saved["response_style"] == "concise"
    assert saved["memory_enabled"] is False
    assert saved["max_parallel_calls"] == 8
    assert saved["suggestion_count"] == DEFAULT_PREFERENCES["suggestion_count"]
    assert "unknown_key" not in saved
    assert load_preferences(settings) == saved


def test_effective_preferences_applies_override(tmp_path) -> None:
    settings = _settings(tmp_path)
    save_preferences(settings, {"response_style": "detailed"})
    resolved = effective_preferences(settings, {"response_style": "concise"})
    assert resolved["response_style"] == "concise"
    assert resolved["memory_enabled"] is True
    assert (
        normalize_preferences({"learning_depth": "bogus"})["learning_depth"]
        == "balanced"
    )


def test_settings_routes_get_put_delete(tmp_path) -> None:
    settings = _settings(tmp_path)
    client = TestClient(_app(settings))

    first = client.get("/api/chat/settings")
    assert first.status_code == 200
    assert first.headers["cache-control"] == "no-store"
    assert first.json()["settings"] == DEFAULT_PREFERENCES
    assert first.json()["defaults"] == DEFAULT_PREFERENCES

    put = client.put("/api/chat/settings", json={"settings": {"parallel_tools": False}})
    assert put.status_code == 200
    assert put.json()["settings"]["parallel_tools"] is False

    bare = client.put("/api/chat/settings", json={"response_style": "concise"})
    assert bare.status_code == 200
    assert bare.json()["settings"]["response_style"] == "concise"
    assert bare.json()["settings"]["parallel_tools"] is False

    deleted = client.delete("/api/chat/settings")
    assert deleted.status_code == 200
    assert deleted.json()["settings"] == DEFAULT_PREFERENCES


def test_settings_route_rejects_non_object_body(tmp_path) -> None:
    client = TestClient(_app(_settings(tmp_path)))
    response = client.put("/api/chat/settings", json=["not", "an", "object"])
    assert response.status_code == 400


def test_generation_options_include_preference_prompt() -> None:
    options = runtime_llm.generation_from_request(
        reasoning_effort="fast",
        preferences={
            "response_style": "concise",
            "parallel_tools": False,
            "max_parallel_calls": 2,
            "multi_model_mode": "single",
            "learning_depth": "deep",
        },
    )
    assert options is not None
    prompt = options["persona_prompt"] or ""
    assert "Response style: concise" in prompt
    assert "sequentially" in prompt
    assert "stay on the selected model only" in prompt
    assert "Learning depth: deep" in prompt


def test_suggestions_include_insights_heavy_and_depth(monkeypatch, tmp_path) -> None:
    facts = SuggestionFacts(
        top_artists=[{"name": "Radiohead", "plays": 12}],
        top_tracks=[],
        memories=[{"text": "Loves late-night ambient", "type": "preference"}],
        taste_narrative="Late-night electronic with warm analog textures.",
        turn_count=4,
        has_token=False,
    )

    async def fake_loader(session_id=None):
        return facts

    monkeypatch.setattr(chat_routes, "load_suggestion_facts", fake_loader)
    app = _app(_settings(tmp_path))
    body = TestClient(app).get("/api/chat/suggestions").json()

    assert body["depth"] == 4
    assert body["insights"]
    kinds = {item["kind"] for item in body["insights"]}
    assert "preference" in kinds
    assert "taste" in kinds
    assert "learning" in kinds
    for insight in body["insights"]:
        assert insight["label"]
        assert insight["text"]
    for chip in body["suggestions"]:
        assert isinstance(chip["heavy"], bool)
