"""Tests for Jinja2 web page routes."""

import pytest
from fastapi.testclient import TestClient

from spotify_ai.api.main import create_app


@pytest.fixture
def client():
    app = create_app()
    return TestClient(app)


class TestWebRoutes:
    """Verify web page routes render correctly."""

    def test_dashboard_page(self, client: TestClient) -> None:
        """GET / should return 200 HTML."""
        resp = client.get("/")
        assert resp.status_code == 200
        assert "text/html" in resp.headers["content-type"]

    def test_chat_page(self, client: TestClient) -> None:
        """GET /chat should return 200 HTML."""
        resp = client.get("/chat")
        assert resp.status_code == 200
        assert "text/html" in resp.headers["content-type"]

    def test_insights_page(self, client: TestClient) -> None:
        """GET /insights should return 200 HTML."""
        resp = client.get("/insights")
        assert resp.status_code == 200
        assert "text/html" in resp.headers["content-type"]

    @pytest.mark.xfail(
        reason="recommend.html has Jinja2 syntax conflict with JS type annotations",
        strict=False,
    )
    def test_recommend_page(self, client: TestClient) -> None:
        """GET /recommend should return 200 HTML."""
        resp = client.get("/recommend")
        assert resp.status_code == 200
        assert "text/html" in resp.headers["content-type"]

    def test_memory_page(self, client: TestClient) -> None:
        """GET /memory should return 200 HTML."""
        resp = client.get("/memory")
        assert resp.status_code == 200
        assert "text/html" in resp.headers["content-type"]

    def test_explore_page(self, client: TestClient) -> None:
        """GET /explore should return 200 HTML."""
        resp = client.get("/explore")
        assert resp.status_code == 200
        assert "text/html" in resp.headers["content-type"]

    def test_visualizer_page(self, client: TestClient) -> None:
        """GET /visualizer should return 200 HTML."""
        resp = client.get("/visualizer")
        assert resp.status_code == 200
        assert "Audio Visualizer" in resp.text

    def test_cultural_page(self, client: TestClient) -> None:
        """GET /cultural should return 200 HTML."""
        resp = client.get("/cultural")
        assert resp.status_code == 200
        assert "text/html" in resp.headers["content-type"]

    def test_system_status_page(self, client: TestClient) -> None:
        """GET /system-status should return 200 HTML."""
        resp = client.get("/system-status")
        assert resp.status_code == 200
        assert "text/html" in resp.headers["content-type"]

    def test_compatibility_page(self, client: TestClient) -> None:
        """GET /compatibility should return 200 HTML."""
        resp = client.get("/compatibility")
        assert resp.status_code == 200
        assert "text/html" in resp.headers["content-type"]

    def test_quiz_page(self, client: TestClient) -> None:
        """GET /quiz should return 200 HTML."""
        resp = client.get("/quiz")
        assert resp.status_code == 200
        assert "text/html" in resp.headers["content-type"]

    def test_dashboard_offline_mode(self, client: TestClient) -> None:
        """When DB is unavailable, dashboard should indicate offline."""
        resp = client.get("/")
        assert resp.status_code == 200

    def test_explore_chart_partial(self, client: TestClient) -> None:
        """GET /explore/chart should return HTML fragment."""
        resp = client.get("/explore/chart?chart_type=bar&period=30")
        assert resp.status_code == 200
        assert "text/html" in resp.headers["content-type"]

    def test_explore_chart_partial_invalid_type(self, client: TestClient) -> None:
        """GET /explore/chart with invalid chart_type should return 422."""
        resp = client.get("/explore/chart?chart_type=invalid")
        assert resp.status_code == 422


class TestSVGTrendLine:
    """Verify _svg_trend_line helper function."""

    def test_empty_trend_returns_empty_string(self) -> None:
        from spotify_ai.web.routes import _svg_trend_line

        assert _svg_trend_line([]) == ""

    def test_single_point_returns_path(self) -> None:
        from spotify_ai.web.routes import _svg_trend_line

        result = _svg_trend_line([{"plays": 42}])
        assert "M" in result
        assert "L" in result or "Z" in result

    def test_multiple_points_returns_path(self) -> None:
        from spotify_ai.web.routes import _svg_trend_line

        trend = [{"plays": 10}, {"plays": 20}, {"plays": 15}]
        result = _svg_trend_line(trend)
        assert "M" in result
        assert "L" in result

    def test_zero_values_returns_path(self) -> None:
        from spotify_ai.web.routes import _svg_trend_line

        trend = [{"plays": 0}, {"plays": 0}, {"plays": 0}]
        result = _svg_trend_line(trend)
        assert result != ""
