"""HTTP method and error-status compatibility on the public app."""

import pytest
from fastapi.testclient import TestClient

from spotify_ai.api.main import create_app


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("API_KEY", "")
    return TestClient(create_app())


@pytest.fixture
def keyed_client(monkeypatch):
    monkeypatch.setenv("API_KEY", "test-key-123")
    return TestClient(create_app())


class TestHeadOnGetRoutes:
    """HEAD is part of every GET resource; FastAPI taught the app 405."""

    def test_head_root_is_200_with_no_body(self, client):
        resp = client.head("/")
        assert resp.status_code == 200
        assert resp.content == b""
        assert int(resp.headers.get("content-length", "0")) > 0

    def test_head_chat_page_is_200(self, client):
        assert client.head("/chat").status_code == 200

    def test_head_health_mirrors_get(self, client):
        resp = client.head("/health")
        # Same status as GET — in the test process there is no DB, so the
        # liveness probe legitimately answers 503 (degraded) instead of 200.
        assert resp.status_code == client.get("/health").status_code
        assert resp.headers["content-type"].startswith("application/json")

    def test_head_static_asset_is_200(self, client):
        assert client.head("/static/favicon.svg").status_code == 200

    def test_head_robots_is_200(self, client):
        assert client.head("/robots.txt").status_code == 200

    def test_post_only_api_still_405_on_head(self, client):
        assert client.head("/api/chat/query").status_code == 405

    def test_get_still_works_after_head(self, client):
        resp = client.get("/robots.txt")
        assert resp.status_code == 200
        assert "Disallow" in resp.text


class TestUnknownPaths:
    def test_unknown_api_path_is_404_not_401(self, keyed_client):
        # No API key supplied: an endpoint that does not exist must not look
        # like a locked door — the router's 404 is the truthful answer.
        resp = keyed_client.get("/api/nope")
        assert resp.status_code == 404

    def test_unknown_api_path_with_key_is_404(self, keyed_client):
        resp = keyed_client.get("/api/nope", headers={"X-API-Key": "test-key-123"})
        assert resp.status_code == 404

    def test_real_api_endpoint_without_key_is_still_401(self, keyed_client):
        resp = keyed_client.get("/api/system/status")
        assert resp.status_code == 401

    def test_browser_404_is_html(self, client):
        resp = client.get("/nope", headers={"Accept": "text/html"})
        assert resp.status_code == 404
        assert resp.headers["content-type"].startswith("text/html")
        assert "Page not found" in resp.text

    def test_script_404_stays_json(self, client):
        resp = client.get("/nope")
        assert resp.status_code == 404
        assert resp.headers["content-type"].startswith("application/json")
        assert resp.json() == {"detail": "Not Found"}

    def test_api_404_stays_json_even_for_browsers(self, client):
        resp = client.get("/api/nope", headers={"Accept": "text/html"})
        assert resp.status_code == 404
        assert resp.headers["content-type"].startswith("application/json")

    def test_browser_405_is_html(self, client):
        resp = client.post("/", headers={"Accept": "text/html"})
        assert resp.status_code == 405
        assert resp.headers["content-type"].startswith("text/html")
        assert "Method not allowed" in resp.text


class TestRobots:
    def test_robots_is_plain_text_disallow(self, client):
        resp = client.get("/robots.txt")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/plain")
        assert resp.text == "User-agent: *\nDisallow: /\n"
