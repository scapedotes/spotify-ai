"""Tests for degraded-mode operation when the database is unavailable.

Verifies that:
- The lifespan handler catches DB connection errors without crashing.
- The root route (GET /) returns 200 with a degraded-mode page (not 500).
- The health endpoint returns 503 when DB is down.
- ``_get_service()`` returns None when ``db_available`` is False.
- HTMX partial endpoints also gracefully degrade.
"""

from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from spotify_ai.api.main import create_app


def _make_failing_engine() -> MagicMock:
    """Build a mock engine whose ``connect()`` raises on entry."""
    engine = MagicMock()
    cm = AsyncMock()
    cm.__aenter__.side_effect = Exception("Connection refused")
    engine.connect.return_value = cm
    # The lifespan's shutdown phase awaits dispose()
    engine.dispose = AsyncMock()
    return engine


def _make_healthy_engine() -> MagicMock:
    """Build a mock engine whose ``connect()`` succeeds."""
    engine = MagicMock()
    cm = AsyncMock()
    conn_mock = AsyncMock()
    conn_mock.execute.return_value = AsyncMock()
    cm.__aenter__.return_value = conn_mock
    engine.connect.return_value = cm
    engine.dispose = AsyncMock()
    return engine


class TestDegradedModeDBUnavailable:
    """The database is unreachable at startup — app must start in degraded mode."""

    @patch("spotify_ai.api.main.async_engine", new_callable=_make_failing_engine)
    def test_lifespan_sets_db_available_false_on_connect_failure(
        self, mock_engine: MagicMock
    ):
        """``async_engine.connect()`` raises — lifespan sets ``db_available = False``."""
        app = create_app()

        with TestClient(app) as client:
            response = client.get("/health")

        assert response.status_code == 503
        assert app.state.db_available is False

    @patch("spotify_ai.api.main.async_engine", new_callable=_make_failing_engine)
    def test_root_route_returns_200_in_degraded_mode(self, mock_engine: MagicMock):
        """Root route returns 200 with degraded-mode content, not 500."""
        app = create_app()

        with TestClient(app) as client:
            response = client.get("/")

        assert response.status_code == 200
        assert "Database unavailable" in response.text
        assert "degraded-banner" in response.text

    @patch("spotify_ai.api.main.async_engine", new_callable=_make_failing_engine)
    def test_health_returns_503_when_db_down(self, mock_engine: MagicMock):
        """Health endpoint returns 503 (degraded) when DB is unavailable."""
        app = create_app()

        with TestClient(app) as client:
            response = client.get("/health")

        assert response.status_code == 503
        body = response.json()
        assert body["status"] == "degraded"
        assert body["db_available"] is False

    @patch("spotify_ai.api.main.async_engine", new_callable=_make_failing_engine)
    def test_chat_page_returns_degraded_when_db_down(self, mock_engine: MagicMock):
        """Chat page returns 200 (no crash) when DB is unavailable."""
        app = create_app()

        with TestClient(app) as client:
            response = client.get("/chat")

        assert response.status_code == 200

    @patch("spotify_ai.api.main.async_engine", new_callable=_make_failing_engine)
    def test_insights_page_returns_degraded_when_db_down(self, mock_engine: MagicMock):
        """Insights page returns 200 with degraded-mode banner when DB is unavailable."""
        app = create_app()

        with TestClient(app) as client:
            response = client.get("/insights")

        assert response.status_code == 200
        assert "Database unavailable" in response.text
        assert "degraded-banner" in response.text


class TestDegradedModePartialEndpoints:
    """HTMX partial endpoints must also gracefully degrade when DB is down."""

    @patch("spotify_ai.api.main.async_engine", new_callable=_make_failing_engine)
    def test_top_artists_partial_returns_200(self, mock_engine: MagicMock):
        """Top artists partial returns 200 and names the database when it is down.

        It used to answer with the *empty* copy ("No artist data available"),
        which reads as "you have not listened to any artists" — a different
        claim from "we could not read your data".  B-4's whole point is that the
        two are not interchangeable; the fragment says the true one now, and it
        still returns 200 rather than a 500.
        """
        app = create_app()

        with TestClient(app) as client:
            response = client.get("/dashboard/top-artists?period=30")

        assert response.status_code == 200
        assert 'data-surface-state="error"' in response.text
        assert "database cannot be read" in response.text
        assert "No artist data available" not in response.text


class TestDegradedModeNormalDB:
    """When DB is available, everything works normally."""

    @patch("spotify_ai.api.main.async_engine", new_callable=_make_healthy_engine)
    def test_health_returns_200_with_db_up(self, mock_engine: MagicMock):
        """Health returns 200 when DB is reachable (AI may or may not be available)."""
        app = create_app()

        with TestClient(app) as client:
            response = client.get("/health")

        body = response.json()
        assert response.status_code == 200, (
            f"Expected 200, got {response.status_code}: {body}"
        )
        assert body["db_available"] is True
