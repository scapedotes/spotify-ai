"""Tests for Roadmap v5 Phase 3 — Continuous Hindsight Learning, Dynamic Prompts & Memory Graph."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.ai import routes as ai_routes
from spotify_ai.ai.memory import lifecycle as memory_lifecycle
from spotify_ai.ai.memory.write_back import (
    LIVE_PLAYBACK_REPEAT_RULE,
    LIVE_PLAYBACK_SKIP_RULE,
    PROMPT_FEEDBACK_RULE,
    live_playback_candidate,
    prompt_feedback_candidate,
)
from spotify_ai.ai.routes import (
    _DISMISSED_SUGGESTIONS,
    SuggestionFacts,
    router as chat_router,
)
from spotify_ai.api.ui_routes import router as ui_router
from spotify_ai.db.session import get_db
from spotify_ai.services.playback import PlaybackDevice, PlaybackState, TrackInfo
from spotify_ai.services.playback_poller import AdaptivePlaybackPoller


def test_live_playback_and_prompt_feedback_write_back_rules() -> None:
    """Pure Phase 3 write-back rules emit bounded candidates for repeats, skips, and prompt feedback."""
    repeat = live_playback_candidate(
        "repeat", "Gold Guns Girls", "Metric", ms_played=210_000
    )
    assert repeat is not None
    assert repeat.rule == LIVE_PLAYBACK_REPEAT_RULE
    assert repeat.memory_type == "behavioral_pattern"
    assert "replayed Gold Guns Girls by Metric" in repeat.memory_text

    skip = live_playback_candidate(
        "skip", "Slow Interlude", "Artist X", ms_played=9_000
    )
    assert skip is not None
    assert skip.rule == LIVE_PLAYBACK_SKIP_RULE
    assert "skipped Slow Interlude by Artist X" in skip.memory_text

    # Ordinary plays stay in listening_history/app_feedback, not flooding memory
    assert live_playback_candidate("play", "Track A", "Metric") is None

    click = prompt_feedback_candidate(
        "click", "Late-night indie", "Build a late-night indie mix"
    )
    assert click is not None
    assert click.rule == PROMPT_FEEDBACK_RULE
    assert "engage with suggested prompts" in click.memory_text

    dismiss = prompt_feedback_candidate(
        "dismiss", "Podcast stats", "Show my podcast stats"
    )
    assert dismiss is not None
    assert "dismissed suggested prompts" in dismiss.memory_text


def test_suggestions_auto_ground_in_live_poller_and_respect_dismissals(
    monkeypatch,
) -> None:
    """/api/chat/suggestions uses live playback_poller snapshot and excludes dismissed prompts."""
    _DISMISSED_SUGGESTIONS.clear()
    monkeypatch.setattr(
        ai_routes,
        "load_suggestion_facts",
        AsyncMock(
            return_value=SuggestionFacts(
                top_artists=[{"artist": "Metric", "plays": 42}],
                top_tracks=[
                    {"track": "Help I'm Alive", "artist": "Metric", "plays": 12}
                ],
            )
        ),
    )
    app = FastAPI()
    app.include_router(chat_router)
    app.state.db_available = True

    poller = AdaptivePlaybackPoller()
    poller.observe_state(
        PlaybackState(
            available=True,
            is_playing=True,
            device=PlaybackDevice(
                id="d1", name="iPhone", kind="Smartphone", is_active=True
            ),
            track=TrackInfo(
                spotify_id="trk1",
                uri="spotify:track:trk1",
                name="Gold Guns Girls",
                artists="Metric",
                duration_ms=245_000,
            ),
            progress_ms=42_000,
        )
    )
    fake_wb = SimpleNamespace(from_prompt_feedback=AsyncMock(return_value=99))
    app.state.chat_services = SimpleNamespace(
        memory_extractor=SimpleNamespace(write_back=fake_wb)
    )
    app.state.playback_poller = poller

    client = TestClient(app)

    # 1. GET /api/chat/suggestions without active_track picks up Gold Guns Girls from poller
    r1 = client.get("/api/chat/suggestions?session_id=p3-test&limit=4")
    assert r1.status_code == 200
    body1 = r1.json()
    queries1 = [s["query"] for s in body1["suggestions"]]
    assert any("Gold Guns Girls" in q for q in queries1)

    # 2. Dismiss a suggestion via POST /api/chat/suggestions/feedback (also checks write_back)
    dismissed_q = queries1[0]
    r_fb = client.post(
        "/api/chat/suggestions/feedback",
        json={
            "action": "dismiss",
            "label": body1["suggestions"][0]["label"],
            "query": dismissed_q,
            "session_id": "p3-test",
        },
    )
    assert r_fb.status_code == 200
    assert r_fb.json()["ok"] is True
    assert r_fb.json()["remembered"] is True
    fake_wb.from_prompt_feedback.assert_awaited_once()

    # 3. Subsequent GET /api/chat/suggestions excludes the dismissed query from BOTH suggestions and insights
    r2 = client.get("/api/chat/suggestions?session_id=p3-test&limit=4")
    assert r2.status_code == 200
    body2 = r2.json()
    queries2 = [s["query"] for s in body2["suggestions"]]
    insight_queries2 = [str(i.get("query") or "") for i in body2.get("insights", [])]
    assert dismissed_q not in queries2
    assert dismissed_q not in insight_queries2


def test_memory_graph_endpoint_returns_compact_nodes_clusters_and_timeline(
    monkeypatch,
) -> None:
    """GET /api/memory/graph returns total, nodes, edges, theme clusters, and monthly timeline."""
    monkeypatch.setattr(memory_lifecycle, "read_pinned", AsyncMock(return_value={1}))
    monkeypatch.setattr(memory_lifecycle, "read_retired", AsyncMock(return_value={3}))

    m1 = SimpleNamespace(
        id=1,
        memory_type="preference",
        memory_text="Loves indie synthpop and Metric late at night",
        created_at=datetime(2026, 12, 10, tzinfo=UTC),
    )
    m2 = SimpleNamespace(
        id=2,
        memory_type="preference",
        memory_text="Prefers upbeat tempo during morning runs",
        created_at=datetime(2026, 12, 15, tzinfo=UTC),
    )
    m3 = SimpleNamespace(
        id=3,
        memory_type="observation",
        memory_text="Retired memory should be filtered out",
        created_at=datetime(2026, 11, 2, tzinfo=UTC),
    )

    total_res = MagicMock()
    total_res.scalar.return_value = 431
    rows_res = MagicMock()
    rows_res.all.return_value = [(m1, 0.92), (m2, 0.81), (m3, 0.70)]

    db = AsyncMock()
    db.execute = AsyncMock(side_effect=[total_res, rows_res])

    app = FastAPI()
    app.include_router(ui_router)

    async def _fake_db():
        yield db

    app.dependency_overrides[get_db] = _fake_db
    client = TestClient(app)

    resp = client.get("/api/memory/graph?limit=500")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 431
    assert data["returned"] == 2
    assert len(data["nodes"]) == 2
    assert data["nodes"][0]["pinned"] is True
    assert len(data["edges"]) == 1
    assert data["clusters"] == [
        {"type": "preference", "label": "Preference", "count": 2}
    ]
    assert data["timeline"] == [{"month": "2026-12", "count": 2}]
