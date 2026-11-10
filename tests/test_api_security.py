"""Tests for API key authentication and rate limiting middleware."""

import re
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.api.main import create_app
from spotify_ai.api.security import (
    PUBLIC_API_PATHS,
    UNKEYED_API_PATHS,
    AuthRateLimitMiddleware,
    TokenBucket,
    is_page_surface,
)
from spotify_ai.config.settings import Settings


@pytest.fixture
def client(monkeypatch):
    # ``create_app`` builds its own ``Settings()`` from the environment, so a
    # developer ``.env`` carrying API_KEY would 401 these requests.  Pin it.
    monkeypatch.setenv("API_KEY", "")
    app = create_app()
    return TestClient(app)


@pytest.fixture
def auth_client(monkeypatch):
    monkeypatch.setenv("API_KEY", "test-key-123")
    settings = Settings(
        api_key="test-key-123",
        rate_limit_analytics=1000,
        rate_limit_enrichment=1000,
        rate_limit_chat=1000,
    )
    app = create_app()
    app.add_middleware(AuthRateLimitMiddleware, settings=settings)
    return TestClient(app)


@pytest.fixture
def restricted_client(monkeypatch):
    monkeypatch.setenv("API_KEY", "")
    settings = Settings(
        api_key="",
        rate_limit_analytics=5,
        rate_limit_enrichment=5,
        rate_limit_chat=5,
    )
    app = create_app()
    app.add_middleware(AuthRateLimitMiddleware, settings=settings)
    return TestClient(app)


# =========================================================================
# TokenBucket unit tests
# =========================================================================


class TestTokenBucket:
    def test_consume_returns_true_when_tokens_available(self):
        bucket = TokenBucket(capacity=10, refill_rate=10.0)
        assert bucket.consume() is True
        assert bucket.remaining == 9

    def test_consume_returns_false_when_empty(self):
        bucket = TokenBucket(capacity=1, refill_rate=0.0)
        assert bucket.consume() is True
        assert bucket.consume() is False

    def test_refills_over_time(self):
        bucket = TokenBucket(capacity=5, refill_rate=10.0)
        for _ in range(5):
            bucket.consume()
        assert bucket.consume() is False
        time.sleep(0.15)
        assert bucket.consume() is True

    def test_remaining_property(self):
        bucket = TokenBucket(capacity=10, refill_rate=1.0)
        assert bucket.remaining == 10
        bucket.consume()
        assert bucket.remaining == 9


# =========================================================================
# Excluded paths are always accessible
# =========================================================================


class TestExcludedPaths:
    def test_health_is_accessible_without_auth(self, auth_client):
        resp = auth_client.get("/health")
        assert resp.status_code in (200, 503)

    def test_static_is_accessible_without_auth(self, auth_client):
        resp = auth_client.get("/static/does-not-exist")
        assert resp.status_code == 404

    def test_docs_is_accessible_without_auth(self, auth_client):
        resp = auth_client.get("/docs")
        assert resp.status_code in (200, 301, 307)

    def test_web_page_accessible_without_auth(self, auth_client):
        resp = auth_client.get("/")
        assert resp.status_code in (200, 500)


# =========================================================================
# API key authentication
# =========================================================================


class TestApiKeyAuth:
    _SAFE_PATH = "/api/system/status"

    def test_missing_key_returns_401(self, auth_client):
        resp = auth_client.get(self._SAFE_PATH)
        assert resp.status_code == 401

    def test_wrong_key_returns_401(self, auth_client):
        resp = auth_client.get(self._SAFE_PATH, headers={"X-API-Key": "wrong-key"})
        assert resp.status_code == 401

    def test_correct_x_api_key_header(self, auth_client):
        resp = auth_client.get(self._SAFE_PATH, headers={"X-API-Key": "test-key-123"})
        assert resp.status_code == 200

    def test_correct_bearer_token(self, auth_client):
        resp = auth_client.get(
            self._SAFE_PATH,
            headers={"Authorization": "Bearer test-key-123"},
        )
        assert resp.status_code == 200

    def test_no_auth_when_api_key_not_set(self, client):
        resp = client.get(self._SAFE_PATH)
        assert resp.status_code == 200


# =========================================================================
# Rate limiting
# =========================================================================


class TestRateLimiting:
    _SAFE_PATH = "/api/system/status"

    def test_rate_limit_headers_present(self, restricted_client):
        resp = restricted_client.get(self._SAFE_PATH)
        assert resp.status_code in (200, 429)
        if resp.status_code == 200:
            assert "X-RateLimit-Limit" in resp.headers
            assert "X-RateLimit-Remaining" in resp.headers

    def test_rate_limit_exceeded(self, restricted_client):
        for _ in range(6):
            resp = restricted_client.get(self._SAFE_PATH)
        assert resp.status_code == 429
        assert resp.json() == {"detail": "Rate limit exceeded"}

    def test_rate_limit_same_ip_shared(self, restricted_client):
        resp1 = restricted_client.get("/api/system/status")
        resp2 = restricted_client.get("/api/system/status")
        remaining1 = int(resp1.headers.get("X-RateLimit-Remaining", 0))
        remaining2 = int(resp2.headers.get("X-RateLimit-Remaining", 0))
        assert remaining2 < remaining1


class TestRateLimitCategories:
    def test_enrichment_limit_lower_than_analytics(self):
        settings = Settings(
            api_key="",
            rate_limit_analytics=100,
            rate_limit_enrichment=3,
            rate_limit_chat=100,
        )
        from spotify_ai.api.security import _resolve_limit

        assert _resolve_limit("/api/enrich/status", settings) == 3
        assert _resolve_limit("/api/cultural/news", settings) == 3
        assert _resolve_limit("/api/system/status", settings) == 100

    def test_chat_uses_separate_limit(self):
        settings = Settings(
            api_key="",
            rate_limit_analytics=100,
            rate_limit_enrichment=100,
            rate_limit_chat=3,
        )
        from spotify_ai.api.security import _resolve_limit

        assert _resolve_limit("/api/chat/query", settings) == 3
        assert _resolve_limit("/api/system/status", settings) == 100

    def test_health_not_rate_limited(self, restricted_client):
        for _ in range(20):
            resp = restricted_client.get("/health")
            assert resp.status_code in (200, 503)


# =========================================================================
# Same-origin page exemption
# =========================================================================


class TestSameOriginPageExemption:
    """UI surfaces must be reachable from our own pages without a key."""

    def test_same_origin_page_call_needs_no_key(self, auth_client):
        resp = auth_client.get(
            "/api/recommend/loop-state",
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        assert resp.status_code != 401

    def test_referer_host_fallback_needs_no_key(self, auth_client):
        resp = auth_client.get(
            "/api/taste/profile",
            headers={"Referer": "http://testserver/insights"},
        )
        assert resp.status_code != 401

    def test_cross_site_browser_call_still_needs_a_key(self, auth_client):
        resp = auth_client.get(
            "/api/recommend/loop-state",
            headers={
                "Sec-Fetch-Site": "cross-site",
                "Referer": "https://evil.example/recommend",
            },
        )
        assert resp.status_code == 401

    def test_script_call_without_headers_still_needs_a_key(self, auth_client):
        assert auth_client.get("/api/recommend/loop-state").status_code == 401

    def test_exemption_is_scoped_to_ui_surfaces(self, auth_client):
        resp = auth_client.get(
            "/api/stats",
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        assert resp.status_code == 401

    def test_key_still_works_on_ui_surfaces(self, auth_client):
        resp = auth_client.get(
            "/api/recommend/loop-state",
            headers={"X-API-Key": "test-key-123"},
        )
        assert resp.status_code != 401

    def test_system_status_read_needs_no_key_from_a_page(self, auth_client):
        resp = auth_client.get(
            "/api/system/status",
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        assert resp.status_code != 401

    def test_system_job_trigger_still_needs_a_key(self, auth_client):
        """Only GET/HEAD are exempt: the POST triggers stay key-protected."""
        resp = auth_client.post(
            "/api/system/learning/run/taste",
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        assert resp.status_code == 401

    def test_system_status_from_a_script_still_needs_a_key(self, auth_client):
        assert auth_client.get("/api/system/status").status_code == 401

    def test_oauth_login_and_callback_are_public(self, auth_client):
        """The OAuth dance cannot carry a key: navigation, then a cross-site
        redirect from Spotify.  Both must reach the handler."""
        for path in ("/api/spotify/login", "/api/spotify/callback"):
            resp = auth_client.get(path, follow_redirects=False)
            assert resp.status_code != 401, path

    def test_other_spotify_endpoints_still_need_a_key(self, auth_client):
        assert auth_client.get("/api/spotify/broker-status").status_code == 401


# =========================================================================
# Every /api call a page makes must be reachable from that page
# =========================================================================

UI_SOURCE_DIRS = (
    Path("src/spotify_ai/web/templates"),
    Path("src/spotify_ai/web/static"),
)

URL_RE = re.compile(r"""["'`](/api/[A-Za-z0-9_/-]+)""")
METHOD_RE = re.compile(r"""method:\s*["']([A-Za-z]+)["']""")
#: How far past the URL to look for a ``method:`` declaration.
METHOD_WINDOW = 120


def _page_api_calls() -> list[tuple[str, str, str]]:
    """(path, method, source file) for every ``/api/...`` literal in the UI.

    The method comes from a nearby ``method: "POST"`` when the call declares
    one, and defaults to GET — which is what ``fetch`` does.
    """
    calls: list[tuple[str, str, str]] = []
    for root in UI_SOURCE_DIRS:
        for file in sorted(root.rglob("*")):
            if not file.is_file() or file.suffix not in {".html", ".js"}:
                continue
            text = file.read_text()
            for match in URL_RE.finditer(text):
                url = match.group(1).rstrip("/") or match.group(1)
                window = text[match.end() : match.end() + METHOD_WINDOW]
                declared = METHOD_RE.search(window)
                method = declared.group(1).upper() if declared else "GET"
                calls.append((url, method, str(file)))
    return calls


@pytest.fixture
def decision_client(monkeypatch) -> TestClient:
    """A bare app with a catch-all route: only the middleware decides.

    The real endpoints would hit the database (or the LLM, for ``/api/chat``);
    this isolates the question these tests ask — is the request let through?
    """
    monkeypatch.setenv("API_KEY", "test-key-123")
    settings = Settings(
        api_key="test-key-123",
        rate_limit_analytics=1000,
        rate_limit_enrichment=1000,
        rate_limit_chat=1000,
    )
    app = FastAPI()

    @app.api_route("/{path:path}", methods=["GET", "POST", "DELETE"])
    async def catch_all(path: str) -> dict[str, bool]:
        return {"reached_the_endpoint": True}

    app.add_middleware(AuthRateLimitMiddleware, settings=settings)
    return TestClient(app)


class TestEveryPageCallIsAllowed:
    """A page whose own fetch 401s is a broken page, not a security win.

    ``/chat`` shipped that way: ``chat.js`` posts to ``/api/chat/query``, the
    path was never added to the middleware's page surfaces, and every question
    came back "HTTP 401: Unauthorized".  The same held for the quiz,
    compatibility, cultural and visualizer pages, CSV export, the playlist
    buttons and the cache-flush button.  The scan below is what keeps the next
    page from repeating it.
    """

    def test_the_scan_finds_the_pages(self) -> None:
        """Guard the guard: an empty or truncated scan proves nothing."""
        calls = _page_api_calls()
        paths = {url for url, _, _ in calls}
        assert len(calls) >= 20, f"scan found only {len(calls)} calls"
        assert "/api/chat/query" in paths
        assert "/api/system/cache/flush" in paths

    def test_no_page_calls_a_key_protected_endpoint(self) -> None:
        # ``UNKEYED_API_PATHS`` is the second, narrower allowlist: endpoints a
        # browser must reach with no key but which are still rate-limited (the
        # login form has no way to carry a key; its password is the credential).
        offenders = [
            f"{method} {url}  ({source})"
            for url, method, source in _page_api_calls()
            if url not in PUBLIC_API_PATHS
            and url not in UNKEYED_API_PATHS
            and not is_page_surface(url, method)
        ]
        assert not offenders, (
            "these calls would 401 in a browser — add each surface to "
            "UI_API_PREFIXES or UI_ACTION_API_PATHS in api/security.py:\n  "
            + "\n  ".join(offenders)
        )

    def test_the_predicate_still_protects_everything_else(self) -> None:
        """The exemption must stay a UI allowlist, not a blanket."""
        for path, method in (
            ("/api/gdpr/export", "GET"),
            ("/api/system/learning/run/taste", "POST"),
            ("/api/stats", "GET"),
            ("/api/spotify/broker-status", "GET"),
        ):
            assert not is_page_surface(path, method), f"{method} {path}"

    @pytest.mark.parametrize(
        ("path", "method"),
        [
            ("/api/chat/query", "POST"),
            ("/api/chat/history", "GET"),
            ("/api/quiz/questions", "GET"),
            ("/api/compatibility/blend", "GET"),
            ("/api/cultural/references", "GET"),
            ("/api/visualizer/sample-tracks", "GET"),
            ("/api/enrich/status", "GET"),
            ("/api/export", "GET"),
            ("/api/spotify/playlists/export", "GET"),
            ("/api/system/cache/flush", "POST"),
            ("/api/system/llm/health", "GET"),
        ],
    )
    def test_page_surfaces_pass_with_a_same_origin_signal(
        self, decision_client: TestClient, path: str, method: str
    ) -> None:
        resp = decision_client.request(
            method, path, headers={"Sec-Fetch-Site": "same-origin"}
        )
        assert resp.status_code != 401, f"{method} {path} is unreachable from its page"

    @pytest.mark.parametrize(
        ("path", "method"),
        [
            ("/api/chat/query", "POST"),
            ("/api/quiz/questions", "GET"),
            ("/api/export", "GET"),
            ("/api/system/cache/flush", "POST"),
            ("/api/system/llm/health", "GET"),
        ],
    )
    def test_the_same_surfaces_still_need_a_key_off_a_page(
        self, decision_client: TestClient, path: str, method: str
    ) -> None:
        """No browser signal means no exemption — curl still gets a 401."""
        assert decision_client.request(method, path).status_code == 401
