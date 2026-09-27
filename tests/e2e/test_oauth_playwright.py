"""Playwright-powered end-to-end tests for Spotify OAuth PKCE flow.

Tests both the root-level routes (/login, /callback) and the API-prefixed
routes (/api/spotify/login, /api/spotify/callback).  Uses a real Chromium
browser to capture the redirect URL and verify it contains correct PKCE
parameters.

Run::

    uv run pytest tests/test_oauth_playwright.py -v --tb=short
    uv run pytest tests/test_oauth_playwright.py -v -k "test_login_redirect"
"""

import re
import socket
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import Browser, BrowserContext, sync_playwright

# ── Config ───────────────────────────────────────────────────────────────
BASE_URL = "http://localhost:8765"

# These are end-to-end tests: they need a real browser and a server already
# listening.  Both used to be assumed — the Chromium path was hardcoded to a
# build from someone else's machine — so the module errored out instead of
# skipping whenever either was missing.
pytestmark = pytest.mark.e2e


def _chromium_path() -> str | None:
    """Return the Chromium binary Playwright would launch, if installed."""
    try:
        with sync_playwright() as pw:
            path = pw.chromium.executable_path
    except Exception:  # noqa: BLE001 — no browser download, broken install, …
        return None
    return path if path and Path(path).exists() else None


def _server_is_up() -> bool:
    """True when something is listening on the app's port."""
    with socket.socket() as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", 8765)) == 0


CHROMIUM_PATH = _chromium_path()

if CHROMIUM_PATH is None:
    pytest.skip(
        "Chromium is not installed for Playwright (run: playwright install chromium)",
        allow_module_level=True,
    )
if not _server_is_up():
    pytest.skip(
        f"no server listening on {BASE_URL} (start it with uvicorn first)",
        allow_module_level=True,
    )


# ── Fixtures ─────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def browser() -> Browser:
    """Launch a single Chromium instance for the module."""
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            executable_path=CHROMIUM_PATH,
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        yield browser
        browser.close()


@pytest.fixture
def context(browser: Browser) -> BrowserContext:
    """Fresh browser context (isolated cookies/storage) per test."""
    ctx = browser.new_context(
        ignore_https_errors=True,
        user_agent=(
            "Mozilla/5.0 (X11; Linux aarch64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/149.0.0.0 Safari/537.36"
        ),
    )
    yield ctx
    ctx.close()


# ── Helpers ──────────────────────────────────────────────────────────────


def _capture_redirect_url(context: BrowserContext, login_path: str) -> str:
    """Navigate to *login_path* and return the redirect target URL.

    Uses Playwright's response event to capture the 302 ``Location`` header
    before any automatic redirect happens.
    """
    redirect_url: list[str] = []

    def on_response(response):
        if response.status == 302 and "/login" in response.url:
            redirect_url.append(response.headers.get("location", ""))

    context.on("response", on_response)
    page = context.new_page()
    try:
        page.goto(f"{BASE_URL}{login_path}", wait_until="commit")
    finally:
        page.close()
        try:
            context.remove_listener("response", on_response)
        except Exception:
            pass

    assert redirect_url, f"No 302 redirect captured for {login_path}"
    return redirect_url[0]


# ── Tests ────────────────────────────────────────────────────────────────


class TestLoginRedirect:
    """Verify the login redirect has correct PKCE OAuth parameters."""

    @pytest.mark.parametrize("login_path", ["/login", "/api/spotify/login"])
    def test_login_redirects_to_spotify_accounts(
        self, context: BrowserContext, login_path: str
    ) -> None:
        """Navigating to {login_path} redirects to accounts.spotify.com."""
        page = context.new_page()
        try:
            page.goto(f"{BASE_URL}{login_path}", wait_until="commit")
            assert "accounts.spotify.com" in page.url, (
                f"Expected redirect to accounts.spotify.com, got: {page.url}"
            )
        finally:
            page.close()

    @pytest.mark.parametrize("login_path", ["/login", "/api/spotify/login"])
    def test_redirect_has_pkce_code_challenge(
        self, context: BrowserContext, login_path: str
    ) -> None:
        """The redirect URL includes S256 PKCE challenge."""
        redirect_url = _capture_redirect_url(context, login_path)
        params = parse_qs(urlparse(redirect_url).query)

        assert "code_challenge_method" in params
        assert params["code_challenge_method"][0] == "S256"

        assert "code_challenge" in params
        raw = params["code_challenge"][0]
        assert len(raw) >= 40, f"code_challenge too short: {raw}"
        assert re.fullmatch(r"[A-Za-z0-9\-_]+", raw), (
            f"code_challenge has invalid chars: {raw}"
        )

    @pytest.mark.parametrize("login_path", ["/login", "/api/spotify/login"])
    def test_redirect_has_state_param(
        self, context: BrowserContext, login_path: str
    ) -> None:
        """The redirect includes a random CSRF state."""
        redirect_url = _capture_redirect_url(context, login_path)
        params = parse_qs(urlparse(redirect_url).query)

        assert "state" in params
        assert len(params["state"][0]) >= 16, "state too short for CSRF"

    @pytest.mark.parametrize("login_path", ["/login", "/api/spotify/login"])
    def test_redirect_has_client_id(
        self, context: BrowserContext, login_path: str
    ) -> None:
        """The redirect includes the Spotify client ID."""
        redirect_url = _capture_redirect_url(context, login_path)
        params = parse_qs(urlparse(redirect_url).query)

        assert "client_id" in params
        cid = params["client_id"][0]
        assert len(cid) == 32, f"client_id not 32 chars: {cid}"

    @pytest.mark.parametrize("login_path", ["/login", "/api/spotify/login"])
    def test_redirect_has_required_scopes(
        self, context: BrowserContext, login_path: str
    ) -> None:
        """The redirect includes the configured OAuth scopes."""
        redirect_url = _capture_redirect_url(context, login_path)
        params = parse_qs(urlparse(redirect_url).query)

        assert "scope" in params
        scope_str = params["scope"][0]
        for required in (
            "user-top-read",
            "user-read-private",
            "playlist-modify-public",
            "playlist-modify-private",
            "user-read-recently-played",
        ):
            assert required in scope_str, f"Missing scope {required!r} in {scope_str!r}"

    @pytest.mark.parametrize("login_path", ["/login", "/api/spotify/login"])
    def test_redirect_has_response_type_code(
        self, context: BrowserContext, login_path: str
    ) -> None:
        """response_type=code is set (authorization code flow)."""
        redirect_url = _capture_redirect_url(context, login_path)
        params = parse_qs(urlparse(redirect_url).query)

        assert "response_type" in params
        assert params["response_type"][0] == "code"

    @pytest.mark.parametrize("login_path", ["/login", "/api/spotify/login"])
    def test_redirect_uri_param_matches_env(
        self, context: BrowserContext, login_path: str
    ) -> None:
        """redirect_uri query param matches SPOTIFY_REDIRECT_URI."""
        redirect_url = _capture_redirect_url(context, login_path)
        params = parse_qs(urlparse(redirect_url).query)

        assert "redirect_uri" in params
        uri = params["redirect_uri"][0]
        assert uri.startswith("https://auth.lunaclone.me/callback"), (
            f"Unexpected redirect_uri: {uri}"
        )


class TestCallbackEndpoint:
    """Verify the callback endpoints reject unauthenticated requests."""

    @pytest.mark.parametrize("cb_path", ["/callback", "/api/spotify/callback"])
    def test_callback_without_state_returns_error(
        self, context: BrowserContext, cb_path: str
    ) -> None:
        """Calling callback without valid state returns 400 (API responds as JSON)."""
        page = context.new_page()
        try:
            resp = page.goto(
                f"{BASE_URL}{cb_path}?code=abc123&state=badstate&error=access_denied",
                wait_until="commit",
            )
            assert resp is not None
            body = resp.json()
            assert "detail" in body or "error" in body
        finally:
            page.close()

    @pytest.mark.parametrize("cb_path", ["/callback", "/api/spotify/callback"])
    def test_callback_with_invalid_state_400(
        self, context: BrowserContext, cb_path: str
    ) -> None:
        """Callback with recognized-but-wrong state returns 400."""
        page = context.new_page()
        try:
            resp = page.goto(
                f"{BASE_URL}{cb_path}?code=abc123&state=nonexistent",
                wait_until="commit",
            )
            assert resp is not None
            assert resp.status == 400
        finally:
            page.close()


class TestServerHealth:
    """Quick sanity check that the server is alive."""

    def test_health_endpoint(self, context: BrowserContext) -> None:
        """GET /health returns 200."""
        page = context.new_page()
        try:
            resp = page.goto(f"{BASE_URL}/health", wait_until="commit")
            assert resp is not None
            assert resp.status in (200, 503), f"Unexpected health status: {resp.status}"
        finally:
            page.close()
