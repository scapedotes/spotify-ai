"""Unit and E2E tests for quiz REST endpoints and page route."""

import pytest
from fastapi.testclient import TestClient
from spotify_ai.api.main import create_app


@pytest.fixture
def client():
    app = create_app()
    return TestClient(app)


def test_get_quiz_page(client):
    """GET /quiz should return 200 HTML with quiz wizard elements."""
    resp = client.get("/quiz")
    assert resp.status_code == 200
    assert "Interactive Music Vibe Quiz" in resp.text
    assert "quiz-wizard-section" in resp.text


def test_get_quiz_questions_api(client):
    """GET /api/quiz/questions should return 5 quiz scenario questions."""
    resp = client.get("/api/quiz/questions")
    assert resp.status_code == 200
    data = resp.json()
    assert isinstance(data, list)
    assert len(data) == 5


def test_post_quiz_submit_api(client):
    """POST /api/quiz/submit should evaluate quiz and return archetype."""
    resp = client.post("/api/quiz/submit", json={"choices": [0, 1, 2, 3, 0]})
    assert resp.status_code == 200
    data = resp.json()
    assert "archetype" in data
    assert "audio_features" in data
    assert "recommendations" in data


def test_post_quiz_export_api(client):
    """POST /api/quiz/export should export playlist to Spotify."""
    resp = client.post("/api/quiz/export", json={"choices": [0, 0, 0, 0, 0]})
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "success"
    assert "playlist_title" in data


# --- Unit tests with mocked service ---


class TestQuizRoutesUnit:
    """Verify quiz endpoints with mocked VibeQuizService."""

    def test_submit_quiz_missing_body(self) -> None:
        """POST /api/quiz/submit without body returns 422."""
        from fastapi import FastAPI
        from spotify_ai.api.quiz_routes import router

        app = FastAPI()
        app.state.db_available = True
        app.include_router(router)
        tc = TestClient(app, raise_server_exceptions=False)

        resp = tc.post("/api/quiz/submit", json={})
        assert resp.status_code == 422
