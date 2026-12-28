"""Regression tests for Roadmap v6 Phase 0 foundation fixes."""

import asyncio
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import yaml
from fastapi.testclient import TestClient

from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.analytics.cache import global_query_cache
from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.api.main import create_app
from spotify_ai.api.security import AuthRateLimitMiddleware, _is_same_origin_browser
from spotify_ai.api.session import (
    SESSION_COOKIE_NAME,
    SessionAuthMiddleware,
    issue_session_token,
)
from spotify_ai.config.settings import Settings
from spotify_ai.db.queries import get_daily_trend_live
from spotify_ai.services.playback import devices_from_payload

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
STATIC = ROOT / "src" / "spotify_ai" / "web" / "static"
TEMPLATES = ROOT / "src" / "spotify_ai" / "web" / "templates"


def test_oembed_proxy_uses_httpx_not_httpx2() -> None:
    """oembed_proxy must use top-level httpx.AsyncClient (no httpx2 NameError/ModuleNotFoundError)."""
    app = create_app()
    client = TestClient(app)

    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "thumbnail_url": "https://i.scdn.co/image/test",
                "title": "Test Track",
                "author_name": "Test Artist",
                "html": "<iframe></iframe>",
            },
        )

    transport = httpx.MockTransport(_handler)
    real_async_client = httpx.AsyncClient

    def _patched_client(*args: object, **kwargs: object) -> httpx.AsyncClient:
        kwargs.pop("timeout", None)
        return real_async_client(transport=transport)

    with patch(
        "spotify_ai.api.ui_routes.httpx.AsyncClient", side_effect=_patched_client
    ):
        resp = client.get("/api/ui/oembed?url=spotify:track:4uLU6hMCjMI75M1A2tKUQC")

    assert resp.status_code == 200
    body = resp.json()
    assert body["title"] == "Test Track"
    assert body["thumbnail_url"] == "https://i.scdn.co/image/test"


def test_same_origin_accepts_x_forwarded_host() -> None:
    """Reverse-proxied browser fetches with X-Forwarded-Host match Origin/Referer."""
    req = MagicMock()
    req.headers = {
        "host": "127.0.0.1:8765",
        "x-forwarded-host": "spotrecap.com",
        "origin": "https://spotrecap.com",
    }
    assert _is_same_origin_browser(req) is True


def test_authenticated_session_cookie_reaches_memory_and_mcp_without_401() -> None:
    """Valid owner session cookie must not be 401'd by AuthRateLimitMiddleware on UI APIs."""
    settings = Settings(
        api_key="super-secret-api-key",
        session_secret="test-session-secret-0123456789abcdef",
        session_password="owner-password",
    )
    app = create_app()
    # Replace middleware settings with our keyed + session-gated Settings
    for mw in app.user_middleware:
        if mw.cls in (AuthRateLimitMiddleware, SessionAuthMiddleware):
            mw.kwargs["settings"] = settings
    app.middleware_stack = app.build_middleware_stack()

    token = issue_session_token(
        settings.session_secret, ttl_days=7, token_version=1, spotify_user_id="owner"
    )
    client = TestClient(app)
    client.cookies.set(SESSION_COOKIE_NAME, token)

    resp = client.get("/api/mcp/servers")
    assert resp.status_code == 200
    assert "servers" in resp.json()


def test_daily_trend_falls_back_to_live_listening_history() -> None:
    """When daily_listening MV returns empty rows, daily_trend falls back to listening_history."""
    stmt = get_daily_trend_live(days=30)
    assert "listening_history" in str(stmt)

    global_query_cache.clear()
    service = AnalyticsService(AsyncMock(spec=AsyncSession))
    call_count = 0

    async def _fake_fetch_all(
        query: object, params: object = None
    ) -> list[dict[str, object]]:
        nonlocal call_count
        call_count += 1
        sql = str(query)
        if "FROM daily_listening" in sql:
            return []
        if "FROM listening_history" in sql and "ms_played" in sql:
            return [{"date": date(2026, 3, 20), "plays": 12, "hours": 0.75}]
        if "skip_rate" in sql:
            return [{"date": date(2026, 3, 20), "skip_rate": 0.25}]
        return []

    with patch.object(service, "_fetch_all", side_effect=_fake_fetch_all):
        rows = asyncio.run(service.daily_trend(days=30))

    assert len(rows) == 1
    assert rows[0].plays == 12
    assert rows[0].hours == 0.75
    assert rows[0].skip_rate == 0.25
    assert call_count == 3


def test_devices_from_payload_deduplicates_web_players_preferring_active() -> None:
    """Duplicate Hermes Web Player entries collapse to one, preferring the active device."""
    payload = {
        "devices": [
            {
                "id": "d1",
                "name": "Hermes Web Player",
                "type": "Computer",
                "is_active": False,
            },
            {
                "id": "d2",
                "name": "Hermes Web Player",
                "type": "Computer",
                "is_active": True,
            },
            {
                "id": "d3",
                "name": "Hermes Web Player",
                "type": "Computer",
                "is_active": False,
            },
            {"id": "d4", "name": "iPhone", "type": "Smartphone", "is_active": False},
        ]
    }
    devices = devices_from_payload(payload)
    assert len(devices) == 2
    assert devices[0].id == "d2"
    assert devices[0].is_active is True
    assert devices[1].name == "iPhone"


def test_root_manifest_and_dark_first_local_fonts() -> None:
    """/manifest.webmanifest serves 200 JSON, dark theme is default, and fonts are self-hosted."""
    app = create_app()
    client = TestClient(app)

    resp = client.get("/manifest.webmanifest")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/manifest+json")
    assert resp.json()["display"] == "standalone"

    fonts_resp = client.get("/static/css/fonts.css")
    assert fonts_resp.status_code == 200
    assert "@font-face" in fonts_resp.text

    base_html = (TEMPLATES / "base.html").read_text(encoding="utf-8")
    assert 'else "dark"' in base_html
    assert "fonts.googleapis.com" not in base_html
    assert "/static/css/fonts.css" in base_html


def test_workflow_bloat_pruned_and_mirror_manual_only() -> None:
    """No aw-*.lock.yml workflows remain and gitlab-mirror.yml is manual workflow_dispatch only."""
    aw_files = list(WORKFLOWS.glob("aw-*"))
    assert aw_files == []

    mirror_path = WORKFLOWS / "gitlab-mirror.yml"
    if mirror_path.exists():
        mirror = yaml.safe_load(mirror_path.read_text(encoding="utf-8"))
        on_block = mirror.get("on") or mirror.get(True)
        assert list(on_block.keys()) == ["workflow_dispatch"]
    # P5.4: the workflow directory is pruned to the four core workflows.
    assert len(list(WORKFLOWS.glob("*.yml"))) <= 4
