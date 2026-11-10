"""The connection: is it alive, as whom, and what was it actually granted.

Every Spotify call here goes through ``httpx.MockTransport``, so these tests
answer with exactly the bytes Spotify's two endpoints would send — a 200 with a
token, a 401, a 402 from a broker-shaped intermediary — and never touch the
network.  The database is :class:`tests.test_spotify_oauth.FakeSession`, which
answers the queries these functions make.

Three claims are worth stating because each one is a way the app could lie:

* ``verify`` reports ``connected: True`` **only** after ``/v1/me`` answered 200;
  a 401 or a timeout yields ``connected: False`` with the real reason and
  ``verified_at: None``.
* "missing scope" is measured against the stored granted string, not guessed
  from the requested list.
* nothing in any state, log line or payload contains a token value.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import pytest

from spotify_ai.config.settings import Settings
from spotify_ai.db.models import SpotifyToken
from spotify_ai.services import spotify_connection, spotify_scopes
from tests.test_spotify_oauth import ACCESS, REFRESH, FakeSession

FULL_SCOPE = " ".join(spotify_scopes.REQUIRED_SCOPES)

PROFILE = {
    "id": "spotify-user-1",
    "display_name": "Ada Listener",
    "product": "premium",
    "images": [{"url": "https://img.example/a.jpg"}],
}


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


def _settings(**overrides: Any) -> Settings:
    base = {
        "spotify_client_id": "client-abc",
        "spotify_client_secret": "secret-xyz",
        "spotify_redirect_uri": "https://app.example/api/spotify/callback",
        "spotify_broker_url": "https://auth.lunaclone.me",
        "api_key": "",
        "session_secret": "",
        "session_password": "",
    }
    base.update(overrides)
    return Settings(**base)


def _row(
    *,
    access: str = ACCESS,
    refresh: str = REFRESH,
    expires_in: int | None = 3600,
    scope: str | None = FULL_SCOPE,
    user_id: str | None = "spotify-user-1",
) -> SpotifyToken:
    now = datetime.now(timezone.utc)
    return SpotifyToken(
        id=1,
        access_token=access,
        refresh_token=refresh,
        token_type="Bearer",
        expires_at=now + timedelta(seconds=expires_in)
        if expires_in is not None
        else None,
        scope=scope,
        spotify_user_id=user_id,
    )


class Recorder:
    """A ``MockTransport`` handler that records what it was asked for."""

    def __init__(self) -> None:
        self.calls: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        if request.url.host == "api.spotify.com":
            return httpx.Response(200, json=PROFILE)
        if request.url.host == "accounts.spotify.com":
            return httpx.Response(
                200,
                json={
                    "access_token": "refreshed-access",
                    "token_type": "Bearer",
                    "expires_in": 3600,
                    "scope": FULL_SCOPE,
                },
            )
        return httpx.Response(404)

    @property
    def token_calls(self) -> int:
        return sum(1 for call in self.calls if call.url.host == "accounts.spotify.com")

    @property
    def me_calls(self) -> int:
        return sum(1 for call in self.calls if call.url.host == "api.spotify.com")


def _client(handler: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _state_text(state: Any) -> str:
    return json.dumps(state.as_dict())


# ---------------------------------------------------------------------------
# verify()
# ---------------------------------------------------------------------------


class TestVerify:
    def test_a_live_me_answer_is_the_only_thing_that_sets_connected(self):
        recorder = Recorder()
        row = _row()
        db = FakeSession(tokens=[row])

        async def go():
            async with _client(recorder.handler) as client:
                return await spotify_connection.verify(
                    db, settings=_settings(), client=client
                )

        state = _run(go())
        assert state.connected is True
        assert state.verified_at is not None
        assert state.needs_reauth is False
        assert state.reason is None
        assert state.account == {
            "id": "spotify-user-1",
            "display_name": "Ada Listener",
            "avatar_url": "https://img.example/a.jpg",
            "product": "premium",
        }
        # The identity is cached on the row, so a page render need not call out.
        assert row.display_name == "Ada Listener"
        assert row.product == "premium"
        assert row.avatar_url == "https://img.example/a.jpg"
        # A fresh token is not refreshed.
        assert recorder.token_calls == 0
        assert db.commits >= 1
        # The bearer header is what Spotify saw…
        assert recorder.calls[0].headers["authorization"] == f"Bearer {ACCESS}"
        # …and the state never carries it.
        assert ACCESS not in _state_text(state)

    def test_a_401_without_a_refresh_token_is_a_typed_revocation(self):
        recorder = Recorder()

        def handler(request: httpx.Request) -> httpx.Response:
            recorder.calls.append(request)
            if request.url.host == "api.spotify.com":
                return httpx.Response(401, json={"error": {"status": 401}})
            return httpx.Response(400, json={"error": "invalid_grant"})

        row = _row(refresh="", expires_in=3600)
        db = FakeSession(tokens=[row])

        async def go():
            async with _client(handler) as client:
                return await spotify_connection.verify(
                    db, settings=_settings(), client=client
                )

        state = _run(go())
        assert state.connected is False
        assert state.verified_at is None
        assert state.needs_reauth is True
        assert "401" in (state.reason or "")
        assert state.refreshable is False
        assert ACCESS not in _state_text(state)

    def test_a_revoked_token_is_refreshed_once_and_retried(self):
        seen = {"me": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "api.spotify.com":
                seen["me"] += 1
                if seen["me"] == 1:
                    return httpx.Response(401, json={})
                return httpx.Response(
                    200,
                    json=PROFILE,
                    request=request,
                )
            return httpx.Response(
                200,
                json={"access_token": "refreshed-access", "expires_in": 3600},
                request=request,
            )

        row = _row()
        db = FakeSession(tokens=[row])

        async def go():
            async with _client(handler) as client:
                return await spotify_connection.verify(
                    db, settings=_settings(), client=client
                )

        state = _run(go())
        assert seen["me"] == 2, "the retry must actually happen"
        assert state.connected is True
        # The row now holds the refreshed token, and the app kept the old
        # refresh token because Spotify omitted a new one.
        assert row.access_token == "refreshed-access"
        assert row.refresh_token == REFRESH

    def test_no_account_is_connected_and_says_so(self):
        db = FakeSession()

        async def go():
            return await spotify_connection.verify(db, settings=_settings())

        state = _run(go())
        assert state.connected is False
        assert state.account is None
        assert state.needs_reauth is True
        assert "no Spotify account is connected" in (state.reason or "")
        assert state.scopes["measured"] is False

    def test_a_402_broker_is_a_typed_honest_reason(self):
        """A broker-shaped 402 must not be reported as a wrong password.

        402 is neither "revoked" nor "Spotify is down": it is an intermediary
        refusing to serve, and the state has to carry that status through so the
        page can say *which* problem it is.
        """

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "api.spotify.com":
                return httpx.Response(402, text="<html>quota</html>", request=request)
            return httpx.Response(402, text="<html>quota</html>", request=request)

        db = FakeSession(tokens=[_row(expires_in=60)])

        async def go():
            async with _client(handler) as client:
                return await spotify_connection.verify(
                    db, settings=_settings(), client=client
                )

        state = _run(go())
        assert state.connected is False
        assert state.verified_at is None
        reason = state.reason or ""
        assert "402" in reason, reason
        # 402 is not an authorization verdict: the token is not "bad", the
        # intermediary refused.  Re-consent must not be demanded for it.
        assert state.needs_reauth is False

    def test_a_timeout_is_reported_not_swallowed(self):
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("too slow", request=request)

        db = FakeSession(tokens=[_row()])

        async def go():
            async with _client(handler) as client:
                return await spotify_connection.verify(
                    db, settings=_settings(), client=client
                )

        state = _run(go())
        assert state.connected is False
        assert "unreachable" in (state.reason or "").lower()


# ---------------------------------------------------------------------------
# refresh-before-expiry
# ---------------------------------------------------------------------------


class TestRefresh:
    def test_a_token_inside_the_skew_is_refreshed_before_it_expires(self):
        recorder = Recorder()
        row = _row(expires_in=spotify_connection.REFRESH_SKEW - 60)
        db = FakeSession(tokens=[row])

        async def go():
            async with _client(recorder.handler) as client:
                return await spotify_connection.refresh_if_needed(
                    db, settings=_settings(), client=client
                )

        state = _run(go())
        assert recorder.token_calls == 1
        assert row.access_token == "refreshed-access"
        # refresh_if_needed never claims a proof it did not make.
        assert state.verified_at is None
        assert state.connected is True
        assert state.expires_in_seconds and state.expires_in_seconds > 3000

    def test_a_healthy_token_is_not_refreshed(self):
        recorder = Recorder()
        row = _row(expires_in=3600)
        db = FakeSession(tokens=[row])

        async def go():
            async with _client(recorder.handler) as client:
                return await spotify_connection.refresh_if_needed(
                    db, settings=_settings(), client=client
                )

        state = _run(go())
        assert recorder.token_calls == 0
        assert row.access_token == ACCESS
        assert state.refreshable is True

    def test_an_expiring_token_with_no_refresh_token_needs_reauth(self):
        db = FakeSession(tokens=[_row(refresh="", expires_in=60)])

        async def go():
            return await spotify_connection.refresh_if_needed(db, settings=_settings())

        state = _run(go())
        assert state.connected is False
        assert state.needs_reauth is True
        assert "no refresh token" in (state.reason or "")

    def test_the_refresh_grant_raises_a_typed_error_on_402(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(402, text="quota", request=request)

        async def go():
            async with _client(handler) as client:
                return await spotify_connection.refresh_access_token(
                    REFRESH, settings=_settings(), client=client
                )

        with pytest.raises(spotify_connection.SpotifyAuthError) as excinfo:
            _run(go())
        assert excinfo.value.status_code == 402
        assert "402" in str(excinfo.value)
        assert REFRESH not in str(excinfo.value)


class TestNoTokenInLogs:
    def test_a_failed_verify_logs_the_reason_and_not_the_token(self, caplog):
        """A log line is a place a token could escape; this scans for it."""

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "api.spotify.com":
                return httpx.Response(401, json={}, request=request)
            return httpx.Response(400, json={"error": "invalid_grant"}, request=request)

        db = FakeSession(tokens=[_row()])

        async def go():
            async with _client(handler) as client:
                return await spotify_connection.verify(
                    db, settings=_settings(), client=client
                )

        with caplog.at_level(logging.DEBUG):
            state = _run(go())
        logged = "\n".join(record.getMessage() for record in caplog.records)
        assert state.connected is False
        assert ACCESS not in logged
        assert REFRESH not in logged


# ---------------------------------------------------------------------------
# Scope measurement
# ---------------------------------------------------------------------------


class TestRecordedScopes:
    def test_missing_scopes_are_measured_from_the_granted_string(self):
        row = _row(scope=None)
        db = FakeSession(tokens=[row])

        async def go():
            return await spotify_connection.record_granted_scopes(
                db, "user-read-private user-top-read streaming"
            )

        report = _run(go())
        assert report.measured is True
        granted = {"user-read-private", "user-top-read", "streaming"}
        # ``granted`` is what was asked for *and* is on the required list; the
        # measurement is against REQUIRED_SCOPES, so the subset is the claim.
        assert report.granted == frozenset(
            granted & set(spotify_scopes.REQUIRED_SCOPES)
        )
        assert "user-read-private" in report.granted
        assert set(report.missing) == set(spotify_scopes.REQUIRED_SCOPES) - granted
        # …and the measurement was stored on the row.
        assert row.scope == "user-read-private user-top-read streaming"

    def test_an_unmeasured_token_says_not_measured_rather_than_nothing_granted(self):
        row = _row(scope=None)
        db = FakeSession(tokens=[row])

        async def go():
            return await spotify_connection.record_granted_scopes(db, None)

        report = _run(go())
        assert report.measured is False
        assert row.scope is None

    def test_the_connection_state_exposes_granted_missing_and_required(self):
        recorder = Recorder()
        db = FakeSession(tokens=[_row(scope="user-read-private streaming")])

        async def go():
            async with _client(recorder.handler) as client:
                return await spotify_connection.verify(
                    db, settings=_settings(), client=client
                )

        state = _run(go())
        assert state.scopes["measured"] is True
        assert "user-read-private" in state.scopes["granted"]
        assert set(state.scopes["missing"]) == (
            set(spotify_scopes.REQUIRED_SCOPES) - {"user-read-private", "streaming"}
        )
        assert set(state.scopes["required"]) == set(spotify_scopes.REQUIRED_SCOPES)


# ---------------------------------------------------------------------------
# Disconnect
# ---------------------------------------------------------------------------


class TestDisconnect:
    def _app(self, db: FakeSession, settings: Settings):
        from fastapi.testclient import TestClient

        from spotify_ai.api import spotify_routes
        from spotify_ai.api.main import create_app
        from spotify_ai.db.session import get_db

        app = create_app()
        app.state.session_settings = settings

        async def _override() -> Any:
            yield db

        app.dependency_overrides[get_db] = _override
        return TestClient(app), spotify_routes

    def test_disconnect_removes_the_active_account_and_keeps_the_others(
        self, monkeypatch
    ):
        from tests.test_spotify_oauth import FakeResult

        mine = _row(user_id="spotify-user-1")
        other = SpotifyToken(
            id=2,
            access_token="other-access",
            refresh_token="other-refresh",
            token_type="Bearer",
            spotify_user_id="spotify-user-2",
        )

        class _ScopedSession(FakeSession):
            """Honours the one filtered token query the disconnect route makes.

            The bound parameter is not visible in the rendered SQL, so the test
            answers that query with the account it is about — which is the
            filter being tested ("delete *this* account, not every row").
            """

            async def execute(self, stmt):  # type: ignore[override]
                text = str(stmt).lower()
                # The route's account filter is the only token query with a
                # WHERE clause; the "newest row" read has none.
                if "spotify_tokens" in text and "where" in text:
                    return FakeResult(mine, [mine])
                return await super().execute(stmt)

        db = _ScopedSession(tokens=[mine, other])
        settings = _settings()
        client, routes = self._app(db, settings)
        monkeypatch.setattr(routes, "_settings", settings)

        resp = client.post("/api/spotify/disconnect")
        assert resp.status_code == 200, resp.text
        payload = resp.json()
        assert payload["removed_rows"] == 1
        # The deleted account is gone; with no session claim the reader falls
        # back to the newest remaining row — the single-owner behaviour, still
        # pointing at the account that was *not* disconnected.
        assert payload["account"]["id"] == "spotify-user-2"
        assert "other-access" not in resp.text
        assert [row.spotify_user_id for row in db.tokens] == ["spotify-user-2"]
        assert ACCESS not in resp.text

    def test_disconnecting_nothing_is_not_an_error(self, monkeypatch):
        db = FakeSession()
        settings = _settings()
        client, routes = self._app(db, settings)
        monkeypatch.setattr(routes, "_settings", settings)
        resp = client.post("/api/spotify/disconnect")
        assert resp.status_code == 200
        assert resp.json()["removed_rows"] == 0


# ---------------------------------------------------------------------------
# The connection endpoint
# ---------------------------------------------------------------------------


class TestConnectionEndpoint:
    def test_the_endpoint_returns_state_and_never_a_token(self, monkeypatch):
        from fastapi.testclient import TestClient

        from spotify_ai.api import spotify_routes
        from spotify_ai.api.main import create_app
        from spotify_ai.db.session import get_db

        db = FakeSession(tokens=[_row(expires_in=3600)])
        settings = _settings(session_secret="", session_password="")
        app = create_app()
        app.state.session_settings = settings
        monkeypatch.setattr(spotify_routes, "_settings", settings)

        async def _override() -> Any:
            yield db

        app.dependency_overrides[get_db] = _override
        client = TestClient(app)
        resp = client.get("/api/spotify/connection")
        assert resp.status_code == 200, resp.text
        payload = resp.json()
        assert payload["connected"] is True
        assert payload["account"]["id"] == "spotify-user-1"
        assert payload["scopes"]["measured"] is True
        assert "refreshable" in payload and payload["refreshable"] is True
        body = resp.text
        assert ACCESS not in body
        assert REFRESH not in body

    def test_the_endpoint_is_a_read_only_page_surface(self):
        from spotify_ai.api.security import is_page_surface

        assert is_page_surface("/api/spotify/connection", "GET")
        assert not is_page_surface("/api/spotify/connection", "POST")
        assert is_page_surface("/api/spotify/disconnect", "POST")


# ---------------------------------------------------------------------------
# Stay-connected: the interval is registered, and it is the right interval
# ---------------------------------------------------------------------------


class TestRefresher:
    def test_the_default_interval_is_inside_the_token_lifetime(self):
        interval = spotify_connection.REFRESHER_INTERVAL_SECONDS
        assert interval >= 60
        assert interval < 3600, "a token lives 3600s; waking later would miss it"
        assert interval > spotify_connection.REFRESH_SKEW

    def test_start_registers_a_running_task_and_stop_cancels_it(self):
        async def go():
            refresher = spotify_connection.ConnectionRefresher(interval_seconds=60)
            task = refresher.start()
            assert refresher.running is True
            assert refresher._task is task
            assert not task.done()
            status = refresher.status()
            assert status["interval_seconds"] == 60
            await refresher.stop()
            assert refresher.running is False
            assert task.cancelled() or task.done()

        _run(go())

    def test_a_short_interval_is_floored_so_a_misconfiguration_cannot_hammer(self):
        refresher = spotify_connection.ConnectionRefresher(interval_seconds=1)
        assert refresher.interval_seconds == 60

    def test_ensure_refresher_is_idempotent_on_the_app(self):
        class _State:
            pass

        class _App:
            state = _State()

        async def go():
            app = _App()
            first = spotify_connection.ensure_refresher(app)
            second = spotify_connection.ensure_refresher(app)
            assert first is second
            assert app.state.spotify_connection_refresher is first
            assert first.status()["running"] is True
            await first.stop()

        _run(go())
