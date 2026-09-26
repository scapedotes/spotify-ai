"""Tests for enrichment API routes (POST /api/enrichment/audio, POST /api/enrich, status, history)."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.api.enrich_routes import router
from spotify_ai.enrichment.pipeline import EnrichmentResult


@pytest.fixture()
def client() -> TestClient:
    """Build a minimal FastAPI app with the enrich_routes router."""
    app = FastAPI()
    app.state.db_available = True
    app.include_router(router)
    return TestClient(app, raise_server_exceptions=False)


class TestEnrichRoutes:
    """Verify enrichment REST API endpoints."""

    def test_enrich_audio_endpoint_success(self, client: TestClient) -> None:
        """POST /api/enrichment/audio runs pipeline with mode='audio' and returns 200 JSON."""
        mock_result = EnrichmentResult(
            tracks_processed=2,
            audio_enriched=2,
            errors=0,
            tracks_audio_details=[
                {"track_id": 1, "track_name": "Song 1", "artist_name": "Artist 1"},
                {"track_id": 2, "track_name": "Song 2", "artist_name": "Artist 2"},
            ],
        )

        with (
            patch("spotify_ai.api.enrich_routes.async_session_factory") as mock_sf,
            patch("spotify_ai.api.enrich_routes.EnrichmentPipeline") as MockPipeline,
        ):
            mock_session = AsyncMock()
            mock_session.__aenter__ = AsyncMock(return_value=mock_session)
            mock_session.__aexit__ = AsyncMock(return_value=None)
            mock_sf.return_value = mock_session

            mock_pipeline = MagicMock()
            mock_pipeline.run_all = AsyncMock(return_value=mock_result)
            MockPipeline.return_value = mock_pipeline

            response = client.post("/api/enrichment/audio", json={"limit": 10})

            assert response.status_code == 200
            data = response.json()
            assert data["status"] == "success"
            assert data["tracks_processed"] == 2
            assert data["audio_enriched"] == 2
            assert data["errors"] == 0
            assert len(data["details"]) == 2
            mock_pipeline.run_all.assert_awaited_once_with(
                session=mock_session,
                mode="audio",
                limit=10,
            )

    def test_enrich_audio_endpoint_default_body(self, client: TestClient) -> None:
        """POST /api/enrichment/audio without body uses default limit=100."""
        mock_result = EnrichmentResult(
            tracks_processed=0,
            audio_enriched=0,
            errors=0,
            tracks_audio_details=[],
        )

        with (
            patch("spotify_ai.api.enrich_routes.async_session_factory") as mock_sf,
            patch("spotify_ai.api.enrich_routes.EnrichmentPipeline") as MockPipeline,
        ):
            mock_session = AsyncMock()
            mock_session.__aenter__ = AsyncMock(return_value=mock_session)
            mock_session.__aexit__ = AsyncMock(return_value=None)
            mock_sf.return_value = mock_session

            mock_pipeline = MagicMock()
            mock_pipeline.run_all = AsyncMock(return_value=mock_result)
            MockPipeline.return_value = mock_pipeline

            response = client.post("/api/enrichment/audio")

            assert response.status_code == 200
            data = response.json()
            assert data["status"] == "success"
            mock_pipeline.run_all.assert_awaited_once_with(
                session=mock_session,
                mode="audio",
                limit=100,
            )

    def test_start_enrichment(self, client: TestClient) -> None:
        """POST /api/enrich kicks off a background job and returns 202."""
        with (
            patch("spotify_ai.api.enrich_routes.async_session_factory") as mock_sf,
            patch("asyncio.ensure_future"),
        ):
            mock_session = AsyncMock()
            mock_session.__aenter__ = AsyncMock(return_value=mock_session)
            mock_session.__aexit__ = AsyncMock(return_value=None)
            mock_sf.return_value = mock_session

            response = client.post("/api/enrich", json={"mode": "audio", "limit": 5})

            assert response.status_code == 202
            data = response.json()
            assert "job_id" in data
            assert data["status"] == "started"

    def test_get_enrichment_status_not_found(self, client: TestClient) -> None:
        """GET /api/enrich/status/{job_id} returns 404 for unknown job."""
        with patch("spotify_ai.api.enrich_routes.async_session_factory") as mock_sf:
            mock_session = AsyncMock()
            mock_session.__aenter__ = AsyncMock(return_value=mock_session)
            mock_session.__aexit__ = AsyncMock(return_value=None)
            mock_session.get.return_value = None
            mock_sf.return_value = mock_session

            response = client.get("/api/enrich/status/non-existent-id")
            assert response.status_code == 404
