"""Tests for Roadmap v5 Phase 1 — Owner Auth Gate & Security Hardening."""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.api.session import (
    LOGIN_API_PATH,
    SESSION_COOKIE_NAME,
    SessionAuthMiddleware,
    get_session_settings,
    is_spotify_user_allowed,
    redact_internal_url,
    router as session_router,
    session_gate_enabled,
)
from spotify_ai.config.settings import Settings


def _build_gated_app(settings: Settings) -> FastAPI:
    app = FastAPI()
    app.include_router(session_router)
    app.dependency_overrides[get_session_settings] = lambda: settings
    app.add_middleware(SessionAuthMiddleware, settings=settings)

    @app.get("/settings")
    async def settings_page() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/mcp")
    async def mcp_endpoint() -> dict[str, bool]:
        return {"ok": True}

    return app


def test_owner_access_pin_enables_gate_and_authenticates() -> None:
    """OWNER_ACCESS_PIN activates the session gate and unlocks /signin without SESSION_PASSWORD."""
    settings = Settings(
        session_secret="super-secret-signing-key",
        session_password="",
        owner_access_pin="847291",
    )
    assert session_gate_enabled(settings) is True

    app = _build_gated_app(settings)
    client = TestClient(app, follow_redirects=False)

    # Unauthenticated page request redirects to /signin
    r_page = client.get("/settings")
    assert r_page.status_code == 302
    assert r_page.headers["location"] == "/signin?next=/settings"

    # Unauthenticated /mcp returns 401 JSON (never redirects)
    r_mcp = client.post("/mcp")
    assert r_mcp.status_code == 401
    assert r_mcp.json() == {"detail": "Unauthorized"}

    # Wrong PIN rejected
    r_bad = client.post(
        LOGIN_API_PATH, data={"password": "000000", "next": "/settings"}
    )
    assert r_bad.status_code == 401

    # Valid OWNER_ACCESS_PIN sets session cookie and unlocks both /settings and /mcp
    r_ok = client.post(LOGIN_API_PATH, data={"password": "847291", "next": "/settings"})
    assert r_ok.status_code == 303
    assert SESSION_COOKIE_NAME in r_ok.cookies

    client.cookies.set(SESSION_COOKIE_NAME, r_ok.cookies[SESSION_COOKIE_NAME])
    assert client.get("/settings").status_code == 200
    assert client.post("/mcp").status_code == 200


def test_owner_spotify_user_id_allowlist() -> None:
    """OWNER_SPOTIFY_USER_ID restricts Spotify OAuth to the configured owner account."""
    open_settings = Settings(owner_spotify_user_id="")
    assert is_spotify_user_allowed("anyone", open_settings) is True
    assert is_spotify_user_allowed(None, open_settings) is True

    locked_settings = Settings(owner_spotify_user_id="willexmen")
    assert is_spotify_user_allowed("willexmen", locked_settings) is True
    assert is_spotify_user_allowed("  WILLEXMEN ", locked_settings) is True
    assert is_spotify_user_allowed("intruder_user", locked_settings) is False
    assert is_spotify_user_allowed("", locked_settings) is False
    assert is_spotify_user_allowed(None, locked_settings) is False


def test_redact_internal_gateway_urls() -> None:
    """Loopback gateway URLs are masked for unauthenticated callers and preserved when authenticated."""
    assert (
        redact_internal_url("http://127.0.0.1:4000/v1", authenticated=False)
        == "[local-gateway]"
    )
    assert (
        redact_internal_url("http://localhost:20128/v1", authenticated=False)
        == "[local-gateway]"
    )
    assert (
        redact_internal_url("https://api.deepseek.com/v1", authenticated=False)
        == "https://api.deepseek.com/v1"
    )
    assert (
        redact_internal_url("http://127.0.0.1:4000/v1", authenticated=True)
        == "http://127.0.0.1:4000/v1"
    )
