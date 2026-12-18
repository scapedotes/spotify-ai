"""The Spotify broker login must be reachable from desktop and mobile UI."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.api import spotify_routes
from spotify_ai.config.settings import Settings


BASE = Path(__file__).resolve().parents[1] / "src/spotify_ai/web/templates/base.html"


def test_connect_link_present_on_desktop_and_mobile() -> None:
    template = BASE.read_text()
    assert 'href="/api/spotify/connect" data-testid="spotify-connect"' in template
    assert (
        'href="/api/spotify/connect" data-testid="spotify-connect-mobile"' in template
    )
    assert template.count('href="/api/spotify/connect"') == 2


def test_connect_links_reflect_connected_state_without_overclaiming() -> None:
    template = BASE.read_text()
    assert "/static/js/spotify-link.js" in template
    partial = (BASE.parent / "partials" / "_connection_status.html").read_text()
    assert "Connected to Spotify" not in partial
    assert "Connected" in partial


def test_connect_redirects_to_configured_broker(monkeypatch) -> None:
    monkeypatch.delenv("SESSION_SECRET", raising=False)
    monkeypatch.delenv("SESSION_PASSWORD", raising=False)
    monkeypatch.setattr(spotify_routes, "_settings", Settings(spotify_broker_url=""))
    app = FastAPI()
    app.include_router(spotify_routes.router)
    response = TestClient(app).get("/api/spotify/connect", follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"] == "/api/spotify/login"
