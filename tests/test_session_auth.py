"""Tests for the single-owner session login — roadmap items A-1 and A-2.

Every assertion here is about behaviour that did not exist before the change:
the app had no login page, no cookie and no gate at all, so this whole module
fails against the previous revision.

Reading the two signals
-----------------------
* A **presented cookie was accepted** when the response re-issues it.  The
  middleware only mints the rolling cookie after ``verify_session_token``
  returns claims, so ``Set-Cookie: spotify_ai_session=…`` is proof of
  authentication — stronger than a status code, which a degraded page can
  return for other reasons.
* A **cookie was rejected** when the response carries no session cookie and is
  either the 401 JSON (``/api/*``) or the redirect to ``/signin`` (a page).
"""

import logging
import time

import pytest
from fastapi.testclient import TestClient

from spotify_ai.api.main import create_app
from spotify_ai.api.session import (
    LOGIN_API_PATH,
    LOGIN_PATH,
    LOGOUT_API_PATH,
    SESSION_AUTH_PATHS,
    SESSION_COOKIE_NAME,
    SESSION_EXEMPT_PATHS,
    SESSION_EXEMPT_PREFIXES,
    is_session_exempt,
    issue_session_token,
    login_url,
    sanitize_next,
    verify_session_token,
)

SECRET = "session-secret-for-tests"
OTHER_SECRET = "a-different-secret"
PASSWORD = "correct horse battery staple"
DAY = 86_400
TTL_DAYS = 90
TTL_SECONDS = TTL_DAYS * DAY

#: Every page the front end serves — each one is behind the gate.
PAGE_PATHS = (
    "/",
    "/chat",
    "/insights",
    "/recommend",
    "/memory",
    "/explore",
    "/visualizer",
    "/cultural",
    "/compatibility",
    "/quiz",
    "/system-status",
    "/digest",
)


def _client(monkeypatch, **env) -> TestClient:
    """A client for an app whose session gate is configured from *env*.

    ``https`` because the cookie is ``Secure``: httpx will not send a secure
    cookie over ``http://``, and every real environment is HTTPS.
    """
    monkeypatch.setenv("SESSION_SECRET", SECRET)
    monkeypatch.setenv("SESSION_PASSWORD", PASSWORD)
    monkeypatch.setenv("API_KEY", "")
    for key, value in env.items():
        monkeypatch.setenv(key, str(value))
    return TestClient(create_app(), base_url="https://testserver")


@pytest.fixture
def client(monkeypatch) -> TestClient:
    return _client(monkeypatch)


def _login(client: TestClient, password: str = PASSWORD, next_: str = "/"):
    return client.post(
        LOGIN_API_PATH,
        data={"password": password, "next": next_},
        follow_redirects=False,
    )


def _cookie_attrs(response) -> dict[str, str]:
    """The ``Set-Cookie`` attributes of *response*'s session cookie."""
    header = response.headers.get("set-cookie", "")
    assert SESSION_COOKIE_NAME in header, f"no session cookie in {header!r}"
    attrs: dict[str, str] = {}
    for part in header.split(";")[1:]:
        key, _, value = part.strip().partition("=")
        attrs[key.lower()] = value
    return attrs


def _assert_authenticated(response) -> None:
    """A response only a verified session can produce (the rolling cookie)."""
    assert SESSION_COOKIE_NAME in response.headers.get("set-cookie", ""), (
        "expected the rolling session cookie — it is only re-issued when the "
        "presented cookie verified"
    )


def _assert_refused(response) -> None:
    """The response never carried a session."""

    def _no_cookie() -> bool:
        return SESSION_COOKIE_NAME not in response.headers.get("set-cookie", "")

    assert _no_cookie(), f"unexpected session cookie on {response.status_code}"


# =========================================================================
# Token functions — the unit under everything else
# =========================================================================


class TestSessionTokens:
    def test_round_trip_carries_the_configured_version_and_ttl(self):
        now = time.time()
        token = issue_session_token(SECRET, ttl_days=TTL_DAYS, token_version=7, now=now)
        claims = verify_session_token(token, SECRET, token_version=7, now=now)
        assert claims is not None
        assert claims.token_version == 7
        assert claims.expires_at == int(now) + TTL_SECONDS

    def test_a_tampered_token_is_rejected(self):
        token = issue_session_token(SECRET, ttl_days=TTL_DAYS, token_version=1)
        payload, _, signature = token.partition(".")
        flipped = "A" if payload[0] != "A" else "B"
        assert (
            verify_session_token(
                f"{flipped}{payload[1:]}.{signature}", SECRET, token_version=1
            )
            is None
        )
        assert (
            verify_session_token(
                f"{payload}.{flipped}{signature[1:]}", SECRET, token_version=1
            )
            is None
        )

    def test_an_expired_token_is_rejected(self):
        now = time.time()
        token = issue_session_token(SECRET, ttl_days=1, token_version=1, now=now)
        assert verify_session_token(token, SECRET, token_version=1, now=now) is not None
        assert (
            verify_session_token(token, SECRET, token_version=1, now=now + 2 * DAY)
            is None
        )

    def test_another_secret_does_not_verify(self):
        token = issue_session_token(SECRET, ttl_days=TTL_DAYS, token_version=1)
        assert verify_session_token(token, OTHER_SECRET, token_version=1) is None

    def test_a_bumped_token_version_does_not_verify(self):
        token = issue_session_token(SECRET, ttl_days=TTL_DAYS, token_version=1)
        assert verify_session_token(token, SECRET, token_version=2) is None

    @pytest.mark.parametrize(
        "token",
        ["", "not-a-token", "a.b.c", "!!!.???", "only-payload."],
    )
    def test_malformed_tokens_are_rejected(self, token):
        assert verify_session_token(token, SECRET, token_version=1) is None


class TestNextSanitising:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("/insights", "/insights"),
            ("/", "/"),
            ("//evil.example", "/"),
            ("https://evil.example", "/"),
            ("javascript:alert(1)", "/"),
            ("", "/"),
        ],
    )
    def test_only_same_origin_paths_survive(self, raw, expected):
        assert sanitize_next(raw) == expected

    def test_login_url_carries_next(self):
        assert login_url("/") == LOGIN_PATH
        assert login_url("/insights") == f"{LOGIN_PATH}?next=/insights"
        assert login_url("//evil.example") == LOGIN_PATH


# =========================================================================
# The exempt set — asserted exactly, so widening it fails here
# =========================================================================


class TestExemptSet:
    def test_the_exempt_set_is_exactly_health_and_static_assets(self):
        # "/sw.js" joins /health: a worker script must be fetchable with no
        # session, or an expired session pins the old worker (and its old cached
        # stylesheet) on the phone forever.
        assert SESSION_EXEMPT_PATHS == frozenset(
            {"/health", "/sw.js", "/manifest.webmanifest"}
        )
        assert SESSION_EXEMPT_PREFIXES == ("/static/",)

    def test_health_is_exempt_because_the_uptime_check_has_no_login(self):
        assert is_session_exempt("/health")
        assert is_session_exempt("/static/style.css")
        assert is_session_exempt("/static/favicon.svg")

    @pytest.mark.parametrize(
        "path",
        [*PAGE_PATHS, "/docs", "/redoc", "/api/system/status", "/api/chat/query"],
    )
    def test_no_data_surface_is_exempt(self, path):
        assert not is_session_exempt(path)

    def test_the_only_other_reachable_paths_are_the_login_machinery(self):
        assert SESSION_AUTH_PATHS == frozenset(
            {LOGIN_PATH, LOGIN_API_PATH, LOGOUT_API_PATH}
        )

    def test_health_answers_without_a_session(self, client):
        response = client.get("/health", follow_redirects=False)
        assert response.status_code in (200, 503)
        assert "location" not in response.headers

    def test_static_answers_without_a_session(self, client):
        response = client.get("/static/does-not-exist", follow_redirects=False)
        assert response.status_code == 404


# =========================================================================
# The gate
# =========================================================================


class TestGate:
    @pytest.mark.parametrize("path", PAGE_PATHS)
    def test_unauthenticated_page_requests_redirect_to_the_login_page(
        self, client, path
    ):
        response = client.get(path, follow_redirects=False)
        assert response.status_code == 302
        assert response.headers["location"] == login_url(path)

    def test_unauthenticated_api_requests_return_401_and_never_data(self, client):
        response = client.get("/api/system/status", follow_redirects=False)
        assert response.status_code == 401
        assert response.json() == {"detail": "Unauthorized"}
        _assert_refused(response)

    def test_the_login_page_itself_renders_a_password_form(self, client):
        response = client.get(LOGIN_PATH, follow_redirects=False)
        assert response.status_code == 200
        assert 'type="password"' in response.text
        assert f'action="{LOGIN_API_PATH}"' in response.text
        assert response.headers["cache-control"] == "no-store"

    def test_the_gate_is_off_when_no_secret_is_configured(self, monkeypatch):
        # Unset (the local-dev and test-suite default): the app behaves exactly
        # as it did before this feature existed — nothing is redirected.
        monkeypatch.delenv("SESSION_SECRET", raising=False)
        monkeypatch.delenv("SESSION_PASSWORD", raising=False)
        plain = TestClient(create_app(), base_url="https://testserver")
        response = plain.get("/", follow_redirects=False)
        assert response.status_code in (200, 500)
        assert response.headers.get("location") is None

    def test_a_valid_api_key_still_works_without_a_session(self, monkeypatch):
        # A-1 must not change the behaviour of requests carrying a valid key:
        # scripts, the CLI and the deploy smoke test keep working.
        keyed = _client(monkeypatch, API_KEY="test-key-123")
        response = keyed.get(
            "/api/system/status",
            headers={"X-API-Key": "test-key-123"},
            follow_redirects=False,
        )
        assert response.status_code != 401
        bearer = keyed.get(
            "/api/system/status",
            headers={"Authorization": "Bearer test-key-123"},
            follow_redirects=False,
        )
        assert bearer.status_code != 401


# =========================================================================
# Logging in
# =========================================================================


class TestLogin:
    def test_the_right_password_lands_on_the_target_and_sets_the_cookie(self, client):
        response = _login(client, next_="/insights")
        assert response.status_code == 303
        assert response.headers["location"] == "/insights"
        assert response.headers["cache-control"] == "no-store"
        attrs = _cookie_attrs(response)
        assert "httponly" in attrs
        assert "secure" in attrs
        assert attrs["samesite"].lower() == "lax"
        assert attrs["path"] == "/"
        assert attrs["max-age"] == str(TTL_SECONDS)

    def test_the_cookie_expires_ninety_days_out(self, client):
        response = _login(client)
        attrs = _cookie_attrs(response)
        # Max-Age is the normative expiry; this Starlette emits no Expires date.
        assert attrs["max-age"] == str(TTL_SECONDS)
        # The signed payload agrees: its exp claim is ~90 days out.
        claims = verify_session_token(
            client.cookies.get(SESSION_COOKIE_NAME, ""),
            SECRET,
            token_version=1,
        )
        assert claims is not None
        assert abs(claims.expires_at - (time.time() + TTL_SECONDS)) < 60

    def test_next_never_leaves_the_origin(self, client):
        response = _login(client, next_="//evil.example")
        assert response.status_code == 303
        assert response.headers["location"] == "/"

    def test_a_signed_in_visitor_is_not_asked_again(self, client):
        _login(client)
        response = client.get(LOGIN_PATH, follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == "/"

    def test_the_wrong_password_is_rejected_limited_and_logged(
        self, monkeypatch, caplog
    ):
        caplog.set_level(logging.INFO)
        limited = _client(monkeypatch, RATE_LIMIT_LOGIN=3)

        for _ in range(3):
            response = _login(limited, password="not-the-password")
            assert response.status_code == 401
            assert "Wrong password" in response.text
            _assert_refused(response)

        blocked = _login(limited, password="not-the-password")
        assert blocked.status_code == 429
        assert blocked.headers["X-RateLimit-Category"] == "login"
        _assert_refused(blocked)

        assert "Login failed" in caplog.text

    def test_the_right_password_is_logged_too(self, client, caplog):
        caplog.set_level(logging.INFO)
        _login(client)
        assert "Login succeeded" in caplog.text

    def test_the_login_form_works_even_when_an_api_key_is_configured(self, monkeypatch):
        # The login form is a plain HTML form: it cannot carry a key.  The
        # password — rate-limited and logged — is what protects that surface.
        keyed = _client(monkeypatch, API_KEY="test-key-123")
        response = _login(keyed, next_="/chat")
        assert response.status_code == 303
        assert response.headers["location"] == "/chat"
        _assert_authenticated(response)

        # The sign-out button in the sidebar is in the same position.
        signed_out = keyed.post(LOGOUT_API_PATH, follow_redirects=False)
        assert signed_out.status_code == 303
        assert signed_out.headers["location"] == LOGIN_PATH

    def test_a_half_configured_gate_stays_off_and_says_so(self, monkeypatch, caplog):
        # ``SESSION_SECRET`` is a name other tools on this host already use, so
        # a lone secret must not close the app — it would lock the owner out of
        # their own local app with a credential that is not theirs.  Both
        # halves are required, and either half alone is loud.
        caplog.set_level(logging.WARNING, logger="spotify_ai.api.session")
        monkeypatch.setenv("SESSION_SECRET", SECRET)
        monkeypatch.setenv("SESSION_PASSWORD", "")
        monkeypatch.setenv("API_KEY", "")
        secret_only = TestClient(create_app(), base_url="https://testserver")

        assert secret_only.get("/", follow_redirects=False).status_code in (200, 500)
        assert "SESSION_PASSWORD is not" in caplog.text

        caplog.clear()
        monkeypatch.setenv("SESSION_SECRET", "")
        monkeypatch.setenv("SESSION_PASSWORD", PASSWORD)
        password_only = TestClient(create_app(), base_url="https://testserver")

        assert password_only.get("/", follow_redirects=False).status_code in (200, 500)
        assert "SESSION_SECRET is not" in caplog.text

    def test_the_login_route_is_a_no_op_when_the_gate_is_off(self, monkeypatch):
        monkeypatch.setenv("SESSION_SECRET", "")
        monkeypatch.setenv("SESSION_PASSWORD", "")
        unwalled = TestClient(create_app(), base_url="https://testserver")
        response = unwalled.post(
            LOGIN_API_PATH,
            data={"password": PASSWORD, "next": "/insights"},
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert response.headers["location"] == "/"
        _assert_refused(response)


# =========================================================================
# A-2 — session durability, and what must not end it
# =========================================================================


class TestDurability:
    def _request_with_cookie(self, client: TestClient, token: str):
        return client.get(
            "/",
            headers={"Cookie": f"{SESSION_COOKIE_NAME}={token}"},
            follow_redirects=False,
        )

    def test_the_session_survives_a_deploy_or_a_fresh_instance(self, client):
        # A deploy, an instance restart, scale-to-zero and a DB failover all
        # reduce to: another process answers, with no shared in-memory state and
        # no session table to consult.  A brand-new app is exactly that.
        _login(client)
        token = client.cookies.get(SESSION_COOKIE_NAME)
        assert token

        fresh_instance = TestClient(create_app(), base_url="https://testserver")
        response = self._request_with_cookie(fresh_instance, token)
        _assert_authenticated(response)
        assert response.status_code in (200, 500)

    def test_day_89_still_authenticates_and_the_expiry_rolls_forward(self, monkeypatch):
        token_89_days_in = issue_session_token(
            SECRET,
            ttl_days=TTL_DAYS,
            token_version=1,
            now=time.time() - 89 * DAY,
        )
        # It is genuinely old: one more day and it would be dead.
        assert (
            verify_session_token(
                token_89_days_in, SECRET, token_version=1, now=time.time() + 2 * DAY
            )
            is None
        )

        rolling = _client(monkeypatch)
        response = self._request_with_cookie(rolling, token_89_days_in)
        _assert_authenticated(response)

        renewed = rolling.cookies.get(SESSION_COOKIE_NAME)
        assert renewed is not None
        assert renewed != token_89_days_in
        claims = verify_session_token(
            renewed, SECRET, token_version=1, now=time.time() + 89 * DAY
        )
        assert claims is not None
        assert claims.expires_at > time.time() + 89 * DAY

    def test_a_cookie_signed_with_another_secret_is_rejected(self, monkeypatch):
        foreign = issue_session_token(OTHER_SECRET, ttl_days=TTL_DAYS, token_version=1)
        victim = _client(monkeypatch)
        response = self._request_with_cookie(victim, foreign)
        assert response.status_code == 302
        _assert_refused(response)
        assert (
            victim.get("/api/system/status", follow_redirects=False).status_code == 401
        )

    def test_a_bumped_token_version_rejects_every_existing_cookie(self, monkeypatch):
        stale = issue_session_token(SECRET, ttl_days=TTL_DAYS, token_version=1)

        before = _client(monkeypatch, SESSION_TOKEN_VERSION=1)
        _assert_authenticated(self._request_with_cookie(before, stale))

        # "Sign out everywhere": the same cookie, a fresh deploy that raised the
        # version.  No secret rotation, no session table.
        after = _client(monkeypatch, SESSION_TOKEN_VERSION=2)
        response = self._request_with_cookie(after, stale)
        assert response.status_code == 302
        _assert_refused(response)

    def test_sign_out_clears_the_cookie_and_returns_to_the_login_page(self, client):
        _login(client)
        response = client.post(LOGOUT_API_PATH, follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == LOGIN_PATH
        attrs = _cookie_attrs(response)
        assert attrs["max-age"] == "0"
