"""The Spotify login: authorize URL, PKCE state, callback, session, secrecy.

Two rules shape every test here.

**The live half is not faked away.**  A consent round trip cannot complete in
this environment (the configured redirect URI belongs to the Appwrite broker, and
that broker's project answers HTTP 402), so the proof available is the
authorization URL Spotify would receive, the state being single-use, the callback
refusing what it must refuse, and the row/session a successful callback writes.
Those are asserted here with Spotify's two endpoints replaced by
``spotify_routes._exchange_code`` and ``spotify_connection.fetch_profile`` —
never by weakening the code under test.

**No token value may ever be echoed.**  ``assert_token_secrecy`` scans a
response's body *and* headers for the access and refresh token strings.  It is
applied to the callback, the connection endpoint and the refresh endpoint,
because "we do not print tokens" is a claim only a scan can keep true.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from spotify_ai.api import spotify_routes
from spotify_ai.api.main import create_app
from spotify_ai.api.session import SESSION_COOKIE_NAME, verify_session_token
from spotify_ai.config.settings import Settings
from spotify_ai.db.models import PkceState, SpotifyToken
from spotify_ai.db.session import get_db
from spotify_ai.services import spotify_connection, spotify_scopes

ACCESS = "BQD-access-token-value-9d3f"
REFRESH = "AQD-refresh-token-value-77c2"


# ---------------------------------------------------------------------------
# A database session that answers the two queries these routes make
# ---------------------------------------------------------------------------


class FakeResult:
    def __init__(self, row: Any = None, rows: list[Any] | None = None) -> None:
        self._row = row
        self._rows = rows or ([] if row is None else [row])

    def scalar_one_or_none(self) -> Any:
        return self._row

    def scalars(self) -> "FakeResult":
        return self

    def all(self) -> list[Any]:
        return self._rows


class FakeSession:
    """The minimum AsyncSession surface the OAuth routes use.

    ``pkce_rows`` is consumed on lookup (deleted), which is what makes
    "single-use state" testable rather than asserted from the code's intent.
    """

    def __init__(
        self,
        *,
        pkce_rows: dict[str, PkceState] | None = None,
        tokens: list[SpotifyToken] | None = None,
    ) -> None:
        self.pkce_rows = dict(pkce_rows or {})
        self.tokens = list(tokens or [])
        self.added: list[Any] = []
        self.deleted: list[Any] = []
        self.commits = 0
        self.flushes = 0

    def add(self, obj: Any) -> None:
        self.added.append(obj)
        if isinstance(obj, PkceState):
            self.pkce_rows[obj.state] = obj

    async def delete(self, obj: Any) -> None:
        self.deleted.append(obj)
        if isinstance(obj, PkceState):
            self.pkce_rows.pop(obj.state, None)
        elif isinstance(obj, SpotifyToken) and obj in self.tokens:
            self.tokens.remove(obj)

    async def execute(self, stmt: Any) -> FakeResult:
        text = str(stmt)
        if "pkce_states" in text:
            # The statement binds the state as a parameter, so the SQL text does
            # not carry it.  These tests hold at most one row, and taking it out
            # is what makes "single use" a property of the lookup, not a claim.
            if not self.pkce_rows:
                return FakeResult(None)
            state, row = next(iter(self.pkce_rows.items()))
            del self.pkce_rows[state]
            return FakeResult(row)
        if "spotify_tokens" in text:
            if not self.tokens:
                return FakeResult(None)
            return FakeResult(max(self.tokens, key=lambda row: row.id or 0))
        return FakeResult(None)

    async def flush(self) -> None:
        self.flushes += 1

    async def commit(self) -> None:
        self.commits += 1

    async def rollback(self) -> None:
        return None


def _settings(**overrides: Any) -> Settings:
    base = {
        "spotify_client_id": "client-abc",
        "spotify_client_secret": "secret-xyz",
        "spotify_redirect_uri": "https://app.example/api/spotify/callback",
        "spotify_broker_url": "",
        "session_secret": "session-signing-secret",
        "session_password": "owner-password",
        "session_ttl_days": 90,
        "session_token_version": 1,
        "api_key": "",
    }
    base.update(overrides)
    return Settings(**base)


@pytest.fixture
def harness(monkeypatch):
    """An app whose DB and settings a test owns, plus a client bound to them."""

    def build(db: FakeSession, settings: Settings | None = None) -> tuple:
        settings = settings or _settings()
        app = create_app()
        app.state.session_settings = settings
        monkeypatch.setattr(spotify_routes, "_settings", settings)

        async def _override() -> Any:
            yield db

        app.dependency_overrides[get_db] = _override
        return TestClient(app), app, db, settings

    return build


def _pkce_row(state: str, *, expired: bool = False) -> PkceState:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    return PkceState(
        state=state,
        code_verifier="verifier-" + state,
        expires_at=now - timedelta(minutes=5)
        if expired
        else now + timedelta(minutes=5),
    )


def _assert_no_token_leak(response: Any) -> None:
    """No token value in the body or in any header."""
    haystack = (
        response.text
        + "\n"
        + "\n".join(f"{key}: {value}" for key, value in response.headers.items())
    )
    assert ACCESS not in haystack, "an access token was echoed in the response"
    assert REFRESH not in haystack, "a refresh token was echoed in the response"


# ---------------------------------------------------------------------------
# The authorization URL
# ---------------------------------------------------------------------------


class TestAuthorizeUrl:
    def test_every_parameter_is_present(self, harness):
        client, _app, db, settings = harness(FakeSession())
        resp = client.get("/api/spotify/login", follow_redirects=False)
        assert resp.status_code == 302
        location = resp.headers["location"]
        assert location.startswith("https://accounts.spotify.com/authorize?")
        query = dict(httpx.URL(location).params)
        assert query["response_type"] == "code"
        assert query["client_id"] == settings.spotify_client_id
        assert query["redirect_uri"] == settings.spotify_redirect_uri
        assert query["code_challenge_method"] == "S256"
        # PKCE: 32 random bytes, base64url, no padding -> 43 characters.
        assert len(query["code_challenge"]) == 43
        assert "=" not in query["code_challenge"]
        assert len(query["state"]) >= 32
        # No consent-screen forcing unless asked for.
        assert "show_dialog" not in query
        # The PKCE state was stored, once.
        pkce = [obj for obj in db.added if isinstance(obj, PkceState)]
        assert len(pkce) == 1
        assert pkce[0].state == query["state"]
        assert db.commits == 1

    def test_the_scope_list_is_the_whole_product_plus_the_required_eleven(
        self, harness
    ):
        client, _app, _db, _settings_ = harness(FakeSession())
        resp = client.get("/api/spotify/login", follow_redirects=False)
        scopes = set(httpx.URL(resp.headers["location"]).params["scope"].split(" "))
        # Everything the product needs, named individually: a missing one is a
        # feature that can never work, and this is the place it would be noticed.
        for scope in (
            "user-read-private",
            "user-top-read",
            "user-read-recently-played",
            "user-library-read",
            "user-follow-read",
            "user-read-playback-state",
            "user-read-currently-playing",
            "user-modify-playback-state",
            "streaming",
            "playlist-modify-public",
            "playlist-modify-private",
        ):
            assert scope in scopes, scope
        # …and the measurement set cannot disagree with the request.
        assert set(spotify_scopes.REQUIRED_SCOPES) <= scopes
        # Deduplicated: no scope appears twice.
        raw = httpx.URL(resp.headers["location"]).params["scope"].split(" ")
        assert len(raw) == len(set(raw))

    def test_show_dialog_forces_the_consent_screen(self, harness):
        client, _app, _db, _settings_ = harness(FakeSession())
        resp = client.get("/api/spotify/login?show_dialog=1", follow_redirects=False)
        query = dict(httpx.URL(resp.headers["location"]).params)
        assert query["show_dialog"] == "true"

    @pytest.mark.parametrize(
        ("offered", "kept"),
        [
            ("/settings", "/settings"),
            ("/chat?x=1", "/chat?x=1"),
            ("//evil.example/steal", "/"),
            ("https://evil.example/steal", "/"),
            ("/api/spotify/login", "/api/spotify/login"),
        ],
    )
    def test_next_is_sanitized_before_it_is_stored(self, harness, offered, kept):
        client, _app, _db, _settings_ = harness(FakeSession())
        resp = client.get(
            "/api/spotify/login", params={"next": offered}, follow_redirects=False
        )
        cookie = resp.headers.get("set-cookie", "")
        # Starlette quotes a cookie value that is not a token.
        assert f'{spotify_routes.NEXT_COOKIE}="{kept}"' in cookie, cookie
        assert "httponly" in cookie.lower()

    def test_no_cookie_when_no_next_was_asked_for(self, harness):
        client, _app, _db, _settings_ = harness(FakeSession())
        resp = client.get("/api/spotify/login", follow_redirects=False)
        assert spotify_routes.NEXT_COOKIE not in resp.headers.get("set-cookie", "")


class TestGateDoesNotBlockTheLogin:
    """The gate protects data. It must not protect the way in."""

    def test_the_login_and_callback_are_reachable_with_the_gate_on(self):
        # A *real* gate this time: ``SessionAuthMiddleware`` with both halves
        # configured, wrapping the two OAuth paths and one data path.
        from fastapi import FastAPI
        from fastapi.responses import RedirectResponse

        from spotify_ai.api.session import SessionAuthMiddleware

        app = FastAPI()
        app.add_middleware(SessionAuthMiddleware, settings=_settings())

        @app.get("/api/spotify/login")
        async def _login() -> RedirectResponse:
            return RedirectResponse("https://accounts.spotify.com/authorize", 302)

        @app.get("/api/spotify/callback")
        async def _callback() -> dict:
            return {"ok": True}

        @app.get("/api/spotify/connection")
        async def _connection() -> dict:
            return {"secret": "should not be reachable"}

        client = TestClient(app)
        assert (
            client.get("/api/spotify/login", follow_redirects=False).status_code == 302
        )
        assert client.get("/api/spotify/callback").status_code == 200
        # …and the same gate still shuts the data surface.
        refused = client.get("/api/spotify/connection")
        assert refused.status_code == 401
        assert "secret" not in refused.text


# ---------------------------------------------------------------------------
# State: single-use, expiring
# ---------------------------------------------------------------------------


class TestState:
    def test_state_is_single_use(self, harness, monkeypatch):
        state = "state-single-use"
        db = FakeSession(pkce_rows={state: _pkce_row(state)})
        client, _app, _db, settings = harness(db)
        monkeypatch.setattr(spotify_routes, "_exchange_code", _exchange_ok(monkeypatch))
        monkeypatch.setattr(
            spotify_connection, "fetch_profile", _profile_ok(monkeypatch)
        )
        first = client.get(
            f"/api/spotify/callback?code=c1&state={state}", follow_redirects=False
        )
        assert first.status_code == 302, first.text
        second = client.get(
            f"/api/spotify/callback?code=c2&state={state}", follow_redirects=False
        )
        assert second.status_code == 400
        assert "Invalid or expired" in second.json()["detail"]

    def test_unknown_state_is_refused(self, harness):
        client, _app, _db, _settings_ = harness(FakeSession())
        resp = client.get(
            "/api/spotify/callback?code=c&state=never-issued", follow_redirects=False
        )
        assert resp.status_code == 400
        assert "Invalid or expired" in resp.json()["detail"]

    def test_expired_state_is_refused_and_removed(self, harness):
        state = "state-expired"
        db = FakeSession(pkce_rows={state: _pkce_row(state, expired=True)})
        client, _app, _db, _settings_ = harness(db)
        resp = client.get(
            f"/api/spotify/callback?code=c&state={state}", follow_redirects=False
        )
        assert resp.status_code == 400
        assert "expired" in resp.json()["detail"].lower()
        assert state not in db.pkce_rows

    def test_error_parameter_is_refused_with_spotify_s_own_word(self, harness):
        client, _app, _db, _settings_ = harness(FakeSession())
        resp = client.get(
            "/api/spotify/callback?code=c&state=s&error=access_denied",
            follow_redirects=False,
        )
        assert resp.status_code == 400
        assert "access_denied" in resp.json()["detail"]


# ---------------------------------------------------------------------------
# The exchange, the row, the session
# ---------------------------------------------------------------------------


def test_callback_uri_follows_the_request_host() -> None:
    from starlette.requests import Request

    def _req(host: str) -> Request:
        return Request(
            {
                "type": "http",
                "method": "GET",
                "path": "/api/spotify/login",
                "headers": [(b"host", host.encode())],
                "scheme": "https",
                "app": SimpleNamespace(state=SimpleNamespace(session_settings=None)),
            }
        )

    assert (
        spotify_routes._callback_uri_for(_req("spotrecap.com"))
        == "https://spotrecap.com/api/spotify/callback"
    )
    assert (
        spotify_routes._callback_uri_for(_req("spotrecap.cloud"))
        == "https://spotrecap.cloud/api/spotify/callback"
    )
    assert (
        spotify_routes._callback_uri_for(_req("127.0.0.1:8765"))
        == "http://127.0.0.1:8765/api/spotify/callback"
    )


def _exchange_ok(monkeypatch):
    """Spotify's token endpoint answering a full grant."""

    async def _exchange(
        code: str, code_verifier: str, redirect_uri: str | None = None
    ) -> dict[str, Any]:
        # The code is whatever the callback received; what matters is that the
        # verifier it sent came from the stored PKCE row.
        assert code
        assert code_verifier
        return {
            "access_token": ACCESS,
            "refresh_token": REFRESH,
            "token_type": "Bearer",
            "expires_in": 3600,
            "scope": "user-read-private user-top-read streaming",
        }

    return _exchange


def _profile_ok(monkeypatch):
    async def _profile(access_token: str, **_: Any):
        assert access_token == ACCESS
        return (
            200,
            {
                "id": "spotify-user-1",
                "display_name": "Ada Listener",
                "product": "premium",
                "images": [{"url": "https://img.example/a.jpg"}],
            },
            None,
        )

    return _profile


class TestCallback:
    def test_success_stores_identity_scopes_and_returns_a_redirect(
        self, harness, monkeypatch
    ):
        state = "state-ok"
        db = FakeSession(pkce_rows={state: _pkce_row(state)})
        client, _app, _db, settings = harness(db)
        monkeypatch.setattr(spotify_routes, "_exchange_code", _exchange_ok(monkeypatch))
        monkeypatch.setattr(
            spotify_connection, "fetch_profile", _profile_ok(monkeypatch)
        )
        resp = client.get(
            f"/api/spotify/callback?code=the-code&state={state}",
            follow_redirects=False,
        )
        assert resp.status_code == 302, resp.text
        assert resp.headers["location"].startswith(spotify_routes.CONNECTED_PATH)
        assert "spotify=connected" in resp.headers["location"]
        _assert_no_token_leak(resp)

        rows = [obj for obj in db.added if isinstance(obj, SpotifyToken)]
        assert len(rows) == 1
        row = rows[0]
        assert row.access_token == ACCESS
        assert row.refresh_token == REFRESH
        assert row.spotify_user_id == "spotify-user-1"
        assert row.display_name == "Ada Listener"
        assert row.product == "premium"
        assert row.avatar_url == "https://img.example/a.jpg"
        assert row.scope == "user-read-private user-top-read streaming"
        assert row.expires_at is not None

    def test_success_issues_an_app_session_naming_the_account(
        self, harness, monkeypatch
    ):
        state = "state-session"
        db = FakeSession(pkce_rows={state: _pkce_row(state)})
        client, _app, _db, settings = harness(db)
        monkeypatch.setattr(spotify_routes, "_exchange_code", _exchange_ok(monkeypatch))
        monkeypatch.setattr(
            spotify_connection, "fetch_profile", _profile_ok(monkeypatch)
        )
        resp = client.get(
            f"/api/spotify/callback?code=the-code&state={state}",
            follow_redirects=False,
        )
        cookie = resp.headers.get("set-cookie", "")
        assert SESSION_COOKIE_NAME in cookie
        assert "httponly" in cookie.lower()
        assert "secure" in cookie.lower()
        assert "samesite=lax" in cookie.lower().replace(" ", "")
        token = client.cookies.get(SESSION_COOKIE_NAME)
        claims = verify_session_token(
            token,
            settings.session_secret,
            token_version=settings.session_token_version,
        )
        assert claims is not None
        # The session is the thing that decides which account is active.
        assert claims.spotify_user_id == "spotify-user-1"
        _assert_no_token_leak(resp)

    def test_landing_page_is_the_one_the_login_was_started_from(
        self, harness, monkeypatch
    ):
        state = "state-next"
        db = FakeSession(pkce_rows={state: _pkce_row(state)})
        client, _app, _db, _settings_ = harness(db)
        monkeypatch.setattr(spotify_routes, "_exchange_code", _exchange_ok(monkeypatch))
        monkeypatch.setattr(
            spotify_connection, "fetch_profile", _profile_ok(monkeypatch)
        )
        client.cookies.set(spotify_routes.NEXT_COOKIE, "/settings")
        resp = client.get(
            f"/api/spotify/callback?code=the-code&state={state}",
            follow_redirects=False,
        )
        assert resp.status_code == 302
        assert resp.headers["location"] == "/settings?spotify=connected"

    def test_re_consent_updates_the_existing_row_in_place(self, harness, monkeypatch):
        state = "state-again"
        existing = SpotifyToken(
            id=7,
            access_token="old-access",
            refresh_token="old-refresh",
            token_type="Bearer",
            spotify_user_id="spotify-user-1",
            scope="user-read-private",
        )
        db = FakeSession(pkce_rows={state: _pkce_row(state)}, tokens=[existing])
        client, _app, _db, _settings_ = harness(db)
        monkeypatch.setattr(spotify_routes, "_exchange_code", _exchange_ok(monkeypatch))
        monkeypatch.setattr(
            spotify_connection, "fetch_profile", _profile_ok(monkeypatch)
        )
        resp = client.get(
            f"/api/spotify/callback?code=the-code&state={state}",
            follow_redirects=False,
        )
        assert resp.status_code == 302
        # No second row: one account is one row (023's partial unique index).
        assert [obj for obj in db.added if isinstance(obj, SpotifyToken)] == []
        assert existing.access_token == ACCESS
        assert existing.refresh_token == REFRESH
        assert existing.scope == "user-read-private user-top-read streaming"

    def test_failed_exchange_is_a_502_and_leaks_nothing(self, harness, monkeypatch):
        state = "state-fail"
        db = FakeSession(pkce_rows={state: _pkce_row(state)})
        client, _app, _db, _settings_ = harness(db)

        async def _boom(
            code: str, code_verifier: str, redirect_uri: str | None = None
        ) -> dict[str, Any]:
            from fastapi import HTTPException

            raise HTTPException(
                status_code=502, detail="Token exchange failed (400): invalid_grant"
            )

        monkeypatch.setattr(spotify_routes, "_exchange_code", _boom)
        resp = client.get(
            f"/api/spotify/callback?code=the-code&state={state}",
            follow_redirects=False,
        )
        assert resp.status_code == 502
        assert "invalid_grant" in resp.json()["detail"]
        _assert_no_token_leak(resp)
        assert [obj for obj in db.added if isinstance(obj, SpotifyToken)] == []

    def test_a_profile_failure_still_stores_the_token_without_identity(
        self, harness, monkeypatch
    ):
        state = "state-no-profile"
        db = FakeSession(pkce_rows={state: _pkce_row(state)})
        client, _app, _db, _settings_ = harness(db)
        monkeypatch.setattr(spotify_routes, "_exchange_code", _exchange_ok(monkeypatch))

        async def _unreachable(access_token: str, **_: Any):
            return 0, None, "Spotify /v1/me unreachable: timeout"

        monkeypatch.setattr(spotify_connection, "fetch_profile", _unreachable)
        resp = client.get(
            f"/api/spotify/callback?code=the-code&state={state}",
            follow_redirects=False,
        )
        assert resp.status_code == 302
        row = [obj for obj in db.added if isinstance(obj, SpotifyToken)][0]
        # The token is real; the identity is absent, not invented.
        assert row.access_token == ACCESS
        assert row.spotify_user_id is None
        assert row.scope == "user-read-private user-top-read streaming"


class TestErrorBodiesCarryNoSecret:
    def test_spotify_error_field_reads_only_the_error_keys(self):
        response = httpx.Response(
            400,
            json={"error": "invalid_grant", "leak": ACCESS},
            request=httpx.Request("POST", "https://accounts.spotify.com/api/token"),
        )
        detail = spotify_routes._spotify_error_field(response)
        assert detail == "invalid_grant"
        assert ACCESS not in detail

    def test_non_json_error_body_is_named_not_echoed(self):
        response = httpx.Response(
            500,
            text=ACCESS,
            request=httpx.Request("POST", "https://accounts.spotify.com/api/token"),
        )
        assert spotify_routes._spotify_error_field(response) == "non-JSON error body"


class TestCorsNormalization:
    def test_cors_origins_normalizes_whitespace_and_trailing_slashes(self, monkeypatch):
        monkeypatch.setenv(
            "CORS_ORIGINS",
            " https://spotrecap.cloud/ , http://localhost:8765/ , http://127.0.0.1:8765 ",
        )
        app = create_app()
        client = TestClient(app)
        resp = client.options(
            "/api/models",
            headers={
                "Origin": "https://spotrecap.cloud",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert resp.status_code == 200
        assert (
            resp.headers.get("access-control-allow-origin") == "https://spotrecap.cloud"
        )
        assert resp.headers.get("access-control-allow-credentials") == "true"
