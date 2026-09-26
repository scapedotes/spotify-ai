"""Tests for System Observability and Telemetry API routes."""

from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.api.system_routes import router


@pytest.fixture()
def client() -> TestClient:
    """Build a minimal FastAPI app with the system router."""
    app = FastAPI()
    app.state.db_available = True
    app.include_router(router)
    return TestClient(app, raise_server_exceptions=False)


class TestSystemRoutes:
    """Verify system telemetry and cache REST API endpoints."""

    def test_get_system_status(self, client: TestClient) -> None:
        """GET /api/system/status should return telemetry and cache info."""
        resp = client.get("/api/system/status")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "ok"
        assert "telemetry" in data
        assert "cache" in data

    def test_get_system_status_contains_telemetry(self, client: TestClient) -> None:
        """Status response should contain telemetry summary."""
        resp = client.get("/api/system/status")
        assert resp.status_code == 200
        data = resp.json()
        telemetry = data["telemetry"]
        # Telemetry should have at least some keys
        assert isinstance(telemetry, dict)

    def test_get_system_status_contains_cache(self, client: TestClient) -> None:
        """Status response should contain cache stats."""
        resp = client.get("/api/system/status")
        assert resp.status_code == 200
        data = resp.json()
        cache = data["cache"]
        assert isinstance(cache, dict)

    def test_flush_query_cache(self, client: TestClient) -> None:
        """POST /api/system/cache/flush should clear the cache."""
        with patch("spotify_ai.api.system_routes.global_query_cache") as mock_cache:
            mock_cache.clear.return_value = 5

            resp = client.post("/api/system/cache/flush")
            assert resp.status_code == 200
            data = resp.json()
            assert data["status"] == "success"
            assert "Successfully flushed" in data["message"]
            assert data["cleared_entries"] == 5

    def test_flush_query_cache_empty(self, client: TestClient) -> None:
        """POST /api/system/cache/flush when cache is empty."""
        with patch("spotify_ai.api.system_routes.global_query_cache") as mock_cache:
            mock_cache.clear.return_value = 0

            resp = client.post("/api/system/cache/flush")
            assert resp.status_code == 200
            data = resp.json()
            assert data["status"] == "success"
            assert data["cleared_entries"] == 0

    def test_flush_query_cache_returns_count(self, client: TestClient) -> None:
        """POST /api/system/cache/flush should return number of cleared entries."""
        with patch("spotify_ai.api.system_routes.global_query_cache") as mock_cache:
            mock_cache.clear.return_value = 42

            resp = client.post("/api/system/cache/flush")
            assert resp.status_code == 200
            data = resp.json()
            assert data["cleared_entries"] == 42
