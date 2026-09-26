"""Tests for the Spotify OAuth 2.0 PKCE authentication flow.

Uses ``unittest.mock`` to simulate the Spotify authorization and token
endpoints without real HTTP calls.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import ANY, AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, urlparse

import httpx
from fastapi.testclient import TestClient

from spotify_ai.api.main import create_app
from spotify_ai.db.models import PkceState, SpotifyToken
from spotify_ai.db.session import get_db


def _create_mock_session(
    token: SpotifyToken | None = None,
    state: str | None = None,
    expired: bool = False,
) -> MagicMock:
    """Create a mock DB session for Spotify OAuth route tests.

    Parameters:
        token: SpotifyToken to return when the token query runs.
        state:  state value to prepare a PkceState lookup for.
        expired: if True, the PkceState will be expired.
    """
    mock_session = MagicMock()
    mock_session.add = MagicMock()
    mock_session.delete = AsyncMock()
    mock_session.flush = AsyncMock()
    mock_session.commit = AsyncMock()

    # Prepare an execute side-effect that handles PkceState and SpotifyToken queries.
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    # Pre-built PkceState row for the given state (if any).
    pkce_row: MagicMock | None = None
    if state is not None:
        pkce_row = MagicMock(spec=PkceState)
        pkce_row.state = state
        pkce_row.code_verifier = "test_code_verifier"
        pkce_row.expires_at = (
            now - timedelta(hours=1) if expired else now + timedelta(hours=1)
        )

    def _execute_side_effect(stmt, *args, **kwargs):
        result = MagicMock()
        stmt_str = str(stmt).lower()
        if "pkce_states" in stmt_str:
            result.scalar_one_or_none.return_value = pkce_row
        elif "spotify_tokens" in stmt_str or "spotifytoken" in stmt_str:
            result.scalar_one_or_none.return_value = token
        else:
            result.scalar_one_or_none.return_value = None
        return result

    mock_session.execute = AsyncMock(side_effect=_execute_side_effect)
    return mock_session


def _override_db(mock_session: MagicMock) -> None:
    """Register a mock session as the FastAPI ``get_db`` dependency override."""

    async def override_get_db():
        yield mock_session

    TestSpotifyLogin.app.dependency_overrides[get_db] = override_get_db
    TestSpotifyCallback.app.dependency_overrides[get_db] = override_get_db
    TestSpotifyRefresh.app.dependency_overrides[get_db] = override_get_db
    TestSpotifyMe.app.dependency_overrides[get_db] = override_get_db
    TestSpotifyRootRoutes.app.dependency_overrides[get_db] = override_get_db


class TestSpotifyLogin:
    """Verify the login redirect endpoint."""

    app = create_app()
    client = TestClient(app)

    def test_login_redirects_to_spotify(self) -> None:
        """Login redirect contains correct scopes and PKCE params."""
        mock_session = _create_mock_session()
        _override_db(mock_session)
        try:
            resp = self.client.get("/api/spotify/login", follow_redirects=False)
            assert resp.status_code == 302
            location = resp.headers["location"]

            assert "accounts.spotify.com/authorize" in location
            assert "response_type=code" in location
            assert "code_challenge_method=S256" in location
            assert "code_challenge=" in location
            assert "state=" in location
            assert "scope=" in location
            assert "user-top-read" in location
            assert "user-read-private" in location
            assert "playlist-modify-public" in location

            # Verify PKCE state was stored in the mock session
            mock_session.add.assert_called_once()
            added = mock_session.add.call_args[0][0]
            assert isinstance(added, PkceState)
            assert added.code_verifier is not None
            assert added.expires_at is not None
            mock_session.commit.assert_called_once()
        finally:
            self.app.dependency_overrides.clear()


class TestSpotifyCallback:
    """Verify the OAuth callback endpoint."""

    app = TestSpotifyLogin.app
    client = TestSpotifyLogin.client

    def _valid_state(self, mock_session: MagicMock) -> str:
        """Call login and extract the state param from the redirect URL.

        The mock session already has ``add`` instrumented so the PkceState
        row is tracked for later retrieval by the callback handler.
        """
        _override_db(mock_session)
        resp = self.client.get("/api/spotify/login", follow_redirects=False)
        assert resp.status_code == 302
        query = urlparse(resp.headers["location"]).query
        return parse_qs(query)["state"][0]

    # ------------------------------------------------------------------
    # Tests
    # ------------------------------------------------------------------

    def test_callback_missing_state_returns_400(self) -> None:
        """Callback with no valid state returns 400."""
        mock_session = _create_mock_session()  # no state prepared
        _override_db(mock_session)
        try:
            resp = self.client.get(
                "/api/spotify/callback?code=mock_code&state=invalid_state"
            )
            assert resp.status_code == 400
            data = resp.json()
            assert "Invalid or expired" in data["detail"]
        finally:
            self.app.dependency_overrides.clear()

    def test_callback_with_error_returns_400(self) -> None:
        """Callback with an error query param returns 400."""
        self.app.dependency_overrides.clear()
        resp = self.client.get(
            "/api/spotify/callback?code=mock&state=mock&error=access_denied"
        )
        assert resp.status_code == 400
        data = resp.json()
        assert "access_denied" in data["detail"]

    @patch("spotify_ai.api.spotify_routes._exchange_code")
    def test_callback_exchanges_code_and_stores_token(
        self, mock_exchange: MagicMock
    ) -> None:
        """Callback exchanges code, stores token, returns success."""
        mock_exchange.return_value = {
            "access_token": "mock_access_token_abc",
            "refresh_token": "mock_refresh_token_xyz",
            "token_type": "Bearer",
            "expires_in": 3600,
        }

        state = "test_valid_state_123"
        mock_session = _create_mock_session(state=state)
        _override_db(mock_session)

        try:
            resp = self.client.get(
                f"/api/spotify/callback?code=test_code&state={state}"
            )
            assert resp.status_code == 200, resp.text
            data = resp.json()
            assert data["status"] == "ok"
            assert data["token_type"] == "Bearer"
            assert data["expires_at"] is not None

            # Verify _exchange_code was called with the right code
            mock_exchange.assert_called_once_with("test_code", ANY)

            # Verify a SpotifyToken was added to the session
            mock_session.add.assert_called()
            added_calls = [
                c.args[0]
                for c in mock_session.add.call_args_list
                if isinstance(c.args[0], SpotifyToken)
            ]
            assert len(added_calls) == 1
            added = added_calls[0]
            assert isinstance(added, SpotifyToken)
            assert added.access_token == "mock_access_token_abc"
            assert added.refresh_token == "mock_refresh_token_xyz"
            mock_session.flush.assert_called_once()
            mock_session.commit.assert_called()
        finally:
            self.app.dependency_overrides.clear()


class TestSpotifyRefresh:
    """Verify the token refresh endpoint."""

    app = TestSpotifyLogin.app
    client = TestSpotifyLogin.client

    # ------------------------------------------------------------------

    def test_refresh_no_token_returns_401(self) -> None:
        """Refresh without a stored token returns 401."""
        mock_session = _create_mock_session()  # no token
        _override_db(mock_session)
        try:
            resp = self.client.get("/api/spotify/refresh")
            assert resp.status_code == 401
            data = resp.json()
            assert "No refresh token" in data["detail"]
        finally:
            self.app.dependency_overrides.clear()

    @patch("spotify_ai.api.spotify_routes._refresh_access_token")
    def test_refresh_updates_stored_token(self, mock_refresh: MagicMock) -> None:
        """Refresh calls Spotify and updates the DB row."""
        stored = SpotifyToken(
            id=1,
            access_token="old_access",
            refresh_token="old_refresh",
            token_type="Bearer",
        )
        mock_session = _create_mock_session(token=stored)
        _override_db(mock_session)

        mock_refresh.return_value = {
            "access_token": "new_access",
            "refresh_token": "new_refresh",
            "token_type": "Bearer",
            "expires_in": 3600,
        }

        try:
            resp = self.client.get("/api/spotify/refresh")
            assert resp.status_code == 200, resp.text
            data = resp.json()
            assert data["status"] == "ok"
            assert data["expires_at"] is not None

            # Verify the in-memory model was updated
            assert stored.access_token == "new_access"
            assert stored.refresh_token == "new_refresh"
            assert stored.expires_at is not None

            mock_refresh.assert_called_once_with("old_refresh")
            mock_session.flush.assert_called_once()
            mock_session.commit.assert_called_once()
        finally:
            self.app.dependency_overrides.clear()


class TestSpotifyMe:
    """Verify the /v1/me profile endpoint."""

    app = TestSpotifyLogin.app
    client = TestSpotifyLogin.client

    # ------------------------------------------------------------------

    def test_me_no_token_returns_401(self) -> None:
        """GET /me without stored token returns 401."""
        mock_session = _create_mock_session()
        _override_db(mock_session)
        try:
            resp = self.client.get("/api/spotify/me")
            assert resp.status_code == 401
            data = resp.json()
            assert "Not authenticated" in data["detail"]
        finally:
            self.app.dependency_overrides.clear()

    def test_me_with_valid_token_calls_spotify_api(self) -> None:
        """GET /me calls Spotify API and returns the profile."""
        token = SpotifyToken(
            id=1,
            access_token="valid_token",
            refresh_token="valid_refresh",
            token_type="Bearer",
        )
        mock_session = _create_mock_session(token=token)
        _override_db(mock_session)

        mock_profile = {
            "display_name": "Test User",
            "id": "test_user_123",
            "email": "test@example.com",
            "country": "US",
            "product": "premium",
        }

        with patch(
            "spotify_ai.api.spotify_routes.httpx.AsyncClient"
        ) as mock_client_cls:
            mock_client = MagicMock()
            mock_client.__aenter__.return_value = mock_client
            mock_client.get = AsyncMock(
                return_value=httpx.Response(200, json=mock_profile)
            )
            mock_client_cls.return_value = mock_client

            try:
                resp = self.client.get("/api/spotify/me")
                assert resp.status_code == 200, resp.text
                data = resp.json()
                assert data["display_name"] == "Test User"
                assert data["id"] == "test_user_123"
                assert data["email"] == "test@example.com"

                # Verify the Spotify API was called with the right token
                mock_client.get.assert_called_once()
                _, kwargs = mock_client.get.call_args
                assert "Authorization" in kwargs["headers"]
                assert kwargs["headers"]["Authorization"] == "Bearer valid_token"
            finally:
                self.app.dependency_overrides.clear()

    def test_me_expired_token_auto_refreshes(self) -> None:
        """GET /me auto-refreshes an expired token before calling Spotify."""
        expired_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(
            hours=1
        )
        token = SpotifyToken(
            id=1,
            access_token="expired_token",
            refresh_token="valid_refresh",
            token_type="Bearer",
            expires_at=expired_at,
        )
        mock_session = _create_mock_session(token=token)
        _override_db(mock_session)

        mock_profile = {"display_name": "Refreshed User", "id": "refreshed_456"}

        with (
            patch(
                "spotify_ai.api.spotify_routes._refresh_access_token"
            ) as mock_refresh,
            patch("spotify_ai.api.spotify_routes.httpx.AsyncClient") as mock_client_cls,
        ):
            mock_refresh.return_value = {
                "access_token": "fresh_token",
                "refresh_token": "new_refresh",
                "expires_in": 3600,
            }

            mock_client = MagicMock()
            mock_client.__aenter__.return_value = mock_client
            mock_client.get = AsyncMock(
                return_value=httpx.Response(200, json=mock_profile)
            )
            mock_client_cls.return_value = mock_client

            try:
                resp = self.client.get("/api/spotify/me")
                assert resp.status_code == 200, resp.text
                data = resp.json()
                assert data["display_name"] == "Refreshed User"

                # Token should have been refreshed in memory
                assert token.access_token == "fresh_token"
                assert token.refresh_token == "new_refresh"

                # Spotify API should be called with the new token
                _, kwargs = mock_client.get.call_args
                assert kwargs["headers"]["Authorization"] == "Bearer fresh_token"
            finally:
                self.app.dependency_overrides.clear()


class TestSpotifyRootRoutes:
    """Verify the root-level routes at /login and /callback."""

    app = TestSpotifyLogin.app
    client = TestSpotifyLogin.client

    def test_root_login_redirects_to_spotify(self) -> None:
        """Root /login redirect contains correct PKCE params."""
        mock_session = _create_mock_session()
        _override_db(mock_session)
        try:
            resp = self.client.get("/login", follow_redirects=False)
            assert resp.status_code == 302
            location = resp.headers["location"]

            assert "accounts.spotify.com/authorize" in location
            assert "response_type=code" in location
            assert "code_challenge_method=S256" in location
            assert "code_challenge=" in location
            assert "state=" in location
        finally:
            self.app.dependency_overrides.clear()

    def test_root_callback_matches_api_behavior(self) -> None:
        """Root /callback with invalid state returns 400 (same as API route)."""
        mock_session = _create_mock_session()
        _override_db(mock_session)
        try:
            resp = self.client.get("/callback?code=mock_code&state=invalid_state")
            assert resp.status_code == 400
            data = resp.json()
            assert "Invalid or expired" in data["detail"]
        finally:
            self.app.dependency_overrides.clear()

    def test_root_callback_with_error_returns_400(self) -> None:
        """Root /callback with error param returns 400."""
        self.app.dependency_overrides.clear()
        resp = self.client.get("/callback?code=mock&state=mock&error=access_denied")
        assert resp.status_code == 400
        data = resp.json()
        assert "access_denied" in data["detail"]
