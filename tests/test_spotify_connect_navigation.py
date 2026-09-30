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
    assert 'href="/api/spotify/connect" data-testid="spotify-connect-mobile"' in template
    assert template.count('href="/api/spotify/connect"') == 2


def test_connect_redirects_to_configured_broker(monkeypatch) -> None:
    monkeypatch.setenv("SPOTIFY_BROKER_URL", "https://auth.lunaclone.me")
    monkeypatch.setenv("APPWRITE_ENDPOINT", "https://fra.cloud.appwrite.io/v1")
    monkeypatch.setenv("APPWRITE_PROJECT_ID", "project")
    monkeypatch.setenv("APPWRITE_API_KEY", "test-key")
    monkeypatch.delenv("SESSION_SECRET", raising=False)
    monkeypatch.delenv("SESSION_PASSWORD", raising=False)
    monkeypatch.setattr(spotify_routes, "_settings", Settings())
    app = FastAPI()
    app.include_router(spotify_routes.router)
    response = TestClient(app).get("/api/spotify/connect", follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"] == "https://auth.lunaclone.me/login"
