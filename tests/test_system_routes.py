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
        """POST /api/system/cache/flush should clear the cache.

        The collaborator is ``spotify_ai.caching.invalidate_all``: I-10 put the
        flush behind the cache registry so the button and the registry cannot
        disagree about what "flush" means.  Patching
        ``system_routes.global_query_cache`` — which the route no longer
        consults for a flush — used to leave this test asserting 0 against the
        mock's 5, which is exactly the silent divergence the registry removed.
        """
        cleared = {"analytics.query": 3, "config.data_anchor": 2}
        with patch(
            "spotify_ai.api.system_routes.invalidate_all",
            return_value={"cleared": cleared, "generation": 7},
        ) as flush:
            resp = client.post("/api/system/cache/flush")

        assert resp.status_code == 200
        assert flush.call_args.args == ("api.system.cache.flush",)
        data = resp.json()
        assert data["status"] == "success"
        assert "Successfully flushed" in data["message"]
        assert data["cleared_entries"] == 5
        assert data["cleared_by_cache"] == cleared
        assert data["generation"] == 7

    def test_flush_query_cache_empty(self, client: TestClient) -> None:
        """POST /api/system/cache/flush when cache is empty."""
        with patch(
            "spotify_ai.api.system_routes.invalidate_all",
            return_value={"cleared": {}, "generation": 0},
        ):
            resp = client.post("/api/system/cache/flush")

        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "success"
        assert data["cleared_entries"] == 0

    def test_flush_query_cache_returns_count(self, client: TestClient) -> None:
        """POST /api/system/cache/flush should return number of cleared entries.

        The count is the total across every named cache, not one cache's own.
        """
        cleared = {"analytics.query": 40, "ai.tolerance": 1, "web.covers.tokens": 1}
        with patch(
            "spotify_ai.api.system_routes.invalidate_all",
            return_value={"cleared": cleared, "generation": 3},
        ):
            resp = client.post("/api/system/cache/flush")

        assert resp.status_code == 200
        assert resp.json()["cleared_entries"] == 42
