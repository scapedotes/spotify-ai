"""Unit and E2E tests for compatibility REST endpoints and page route."""

import pytest
from fastapi.testclient import TestClient
from spotify_ai.api.main import create_app


@pytest.fixture
def client():
    app = create_app()
    return TestClient(app)


def test_get_compatibility_page(client):
    """GET /compatibility should return 200 HTML with compatibility elements."""
    resp = client.get("/compatibility")
    assert resp.status_code == 200
    assert "Multi-User Taste Compatibility" in resp.text
    assert "Pairwise Compatibility Index" in resp.text


def test_get_profiles_api(client):
    """GET /api/compatibility/profiles should return user profiles list."""
    resp = client.get("/api/compatibility/profiles")
    assert resp.status_code == 200
    data = resp.json()
    assert isinstance(data, list)
    assert len(data) >= 1


def test_compare_tastes_api(client):
    """GET /api/compatibility/compare/1/2 should return compatibility analysis."""
    resp = client.get("/api/compatibility/compare/1/2")
    assert resp.status_code == 200
    data = resp.json()
    assert "overall_percentage" in data
    assert "compatibility_label" in data


def test_post_blend_api(client):
    """POST /api/compatibility/blend should generate AI blend playlist."""
    resp = client.post(
        "/api/compatibility/blend",
        json={"user_a_name": "Alex", "user_b_name": "Sam", "limit": 20},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert "title" in data
    assert "tracks" in data
