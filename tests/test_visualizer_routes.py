"""Unit and integration tests for Audio Visualizer REST endpoints and page route."""

import pytest
from fastapi.testclient import TestClient

from spotify_ai.api.main import create_app


@pytest.fixture
def client():
    app = create_app()
    return TestClient(app)


def test_get_visualizer_page(client):
    """GET /visualizer should return 200 HTML page with visualizer title."""
    resp = client.get("/visualizer")
    assert resp.status_code == 200
    assert "Audio Visualizer" in resp.text
    assert "visualizer-canvas" in resp.text


def test_get_sample_tracks_endpoint(client):
    """GET /api/visualizer/sample-tracks should return a list of sample tracks with audio features."""
    resp = client.get("/api/visualizer/sample-tracks?limit=5")
    assert resp.status_code == 200
    data = resp.json()
    assert isinstance(data, list)
    assert len(data) > 0
    track = data[0]
    assert "track_id" in track
    assert "track_name" in track
    assert "audio_features" in track
    assert "energy" in track["audio_features"]
    assert "valence" in track["audio_features"]
    assert "tempo" in track["audio_features"]


def test_get_track_visualizer_features_endpoint(client):
    """GET /api/visualizer/track-features/{track_id} should return features for specific track."""
    resp = client.get("/api/visualizer/track-features/1")
    assert resp.status_code == 200
    data = resp.json()
    assert data["track_id"] == 1
    assert "track_name" in data
    assert "audio_features" in data
    assert "energy" in data["audio_features"]


# --- Unit tests with isolated router ---


class TestVisualizerRoutesUnit:
    """Verify visualizer endpoints with mocked dependencies."""

    def test_sample_tracks_invalid_limit_low(self) -> None:
        """GET with limit below 1 should return 422."""
        from fastapi import FastAPI
        from spotify_ai.api.visualizer_routes import router

        app = FastAPI()
        app.state.db_available = True
        app.include_router(router)

        async def override_get_db():
            from unittest.mock import AsyncMock

            yield AsyncMock()

        from spotify_ai.db.session import get_db

        app.dependency_overrides[get_db] = override_get_db

        tc = TestClient(app, raise_server_exceptions=False)
        resp = tc.get("/api/visualizer/sample-tracks?limit=0")
        assert resp.status_code == 422

    def test_sample_tracks_invalid_limit_high(self) -> None:
        """GET with limit above 50 should return 422."""
        from fastapi import FastAPI
        from spotify_ai.api.visualizer_routes import router

        app = FastAPI()
        app.state.db_available = True
        app.include_router(router)

        async def override_get_db():
            from unittest.mock import AsyncMock

            yield AsyncMock()

        from spotify_ai.db.session import get_db

        app.dependency_overrides[get_db] = override_get_db

        tc = TestClient(app, raise_server_exceptions=False)
        resp = tc.get("/api/visualizer/sample-tracks?limit=100")
        assert resp.status_code == 422

    def test_get_track_features_fallback(self) -> None:
        """Unknown track_id should return fallback data."""
        from unittest.mock import AsyncMock, MagicMock

        from fastapi import FastAPI
        from spotify_ai.api.visualizer_routes import router

        app = FastAPI()
        app.state.db_available = True
        app.include_router(router)

        async def override_get_db():
            mock_session = AsyncMock()
            mock_result = MagicMock()
            mock_result.first.return_value = None
            mock_session.execute = AsyncMock(return_value=mock_result)
            yield mock_session

        from spotify_ai.db.session import get_db

        app.dependency_overrides[get_db] = override_get_db

        tc = TestClient(app, raise_server_exceptions=False)
        resp = tc.get("/api/visualizer/track-features/99999")
        assert resp.status_code == 200
        data = resp.json()
        assert data["track_id"] == 99999
        assert "Sample Track" in data["track_name"]
        assert "audio_features" in data

    def test_get_track_features_invalid_id_type(self) -> None:
        """GET with non-integer track_id should return 422."""
        from fastapi import FastAPI
        from spotify_ai.api.visualizer_routes import router

        app = FastAPI()
        app.state.db_available = True
        app.include_router(router)

        async def override_get_db():
            from unittest.mock import AsyncMock

            yield AsyncMock()

        from spotify_ai.db.session import get_db

        app.dependency_overrides[get_db] = override_get_db

        tc = TestClient(app, raise_server_exceptions=False)
        resp = tc.get("/api/visualizer/track-features/abc")
        assert resp.status_code == 422
