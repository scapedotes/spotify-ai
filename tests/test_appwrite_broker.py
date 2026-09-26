"""Tests for the Appwrite-hosted Spotify OAuth broker client.

Covers configuration detection, token retrieval and refresh behaviour, the two
Appwrite response envelopes (flat document vs ``data``-wrapped row), and the
precedence of the broker over the Postgres token row in ``SpotifyService``.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from spotify_ai.config.settings import Settings
from spotify_ai.services import appwrite_broker
from spotify_ai.services.appwrite_broker import AppwriteSpotifyBroker

BROKER_URL = "https://auth.lunaclone.me"
APPWRITE_URL = "https://fra.cloud.appwrite.io/v1"


def _settings(**overrides: Any) -> Settings:
    """Build broker-configured Settings, accepting field overrides."""
    base: dict[str, Any] = {
        "spotify_broker_url": BROKER_URL,
        "appwrite_endpoint": APPWRITE_URL,
        "appwrite_project_id": "69e55525003b3a548682",
        "appwrite_api_key": "test-key",
    }
    base.update(overrides)
    return Settings(**base)


def _document(expires_in_seconds: int = 3600, token: str = "fresh-token") -> dict:
    """Return an Appwrite token document with the given expiry offset."""
    expires_at = datetime.now(UTC) + timedelta(seconds=expires_in_seconds)
    return {
        "$id": "current",
        "access_token": token,
        "refresh_token": "refresh-token",
        "token_type": "Bearer",
        "expires_at": expires_at.isoformat(),
        "scope": "user-read-private",
    }


class _Recorder:
    """Records requests and answers them from a scripted handler."""

    def __init__(self, handler) -> None:
        self.requests: list[httpx.Request] = []
        self._handler = handler
        self._transport = httpx.MockTransport(self._dispatch)

    def _dispatch(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._handler(request)

    def client_for(self, broker: AppwriteSpotifyBroker) -> AppwriteSpotifyBroker:
        broker._client = httpx.Client(transport=self._transport)
        return broker

    @property
    def methods(self) -> list[str]:
        return [r.method for r in self.requests]


class TestConfiguration:
    def test_configured_when_all_fields_present(self) -> None:
        assert AppwriteSpotifyBroker(_settings()).configured is True

    @pytest.mark.parametrize(
        "field",
        [
            "spotify_broker_url",
            "appwrite_endpoint",
            "appwrite_project_id",
            "appwrite_api_key",
        ],
    )
    def test_not_configured_when_any_field_missing(self, field: str) -> None:
        broker = AppwriteSpotifyBroker(_settings(**{field: ""}))
        assert broker.configured is False

    def test_urls_are_derived_from_settings(self) -> None:
        broker = AppwriteSpotifyBroker(_settings())
        assert broker.login_url == f"{BROKER_URL}/login"
        assert broker.refresh_url == f"{BROKER_URL}/refresh"
        assert broker.me_url == f"{BROKER_URL}/me"
        assert broker.document_url == (
            f"{APPWRITE_URL}/databases/lunaclone/collections/spotify_tokens/documents/current"
        )

    def test_endpoint_trailing_slash_is_tolerated(self) -> None:
        broker = AppwriteSpotifyBroker(_settings(appwrite_endpoint=f"{APPWRITE_URL}/"))
        assert broker.document_url.startswith(f"{APPWRITE_URL}/databases")

    def test_unconfigured_broker_makes_no_request(self) -> None:
        rec = _Recorder(lambda r: httpx.Response(500))
        broker = rec.client_for(AppwriteSpotifyBroker(_settings(appwrite_api_key="")))
        assert broker.get_valid_access_token() is None
        assert rec.requests == []


class TestTokenRetrieval:
    def test_fresh_token_is_returned_without_refresh(self) -> None:
        rec = _Recorder(lambda r: httpx.Response(200, json=_document(3600, "abc")))
        broker = rec.client_for(AppwriteSpotifyBroker(_settings()))
        assert broker.get_valid_access_token() == "abc"
        assert rec.methods == ["GET"]

    def test_expired_token_triggers_refresh_then_reread(self) -> None:
        state = {"refreshed": False}

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "POST":
                state["refreshed"] = True
                return httpx.Response(200, json={"status": "ok"})
            body = (
                _document(3600, "new-token")
                if state["refreshed"]
                else _document(-10, "old")
            )
            return httpx.Response(200, json=body)

        rec = _Recorder(handler)
        broker = rec.client_for(AppwriteSpotifyBroker(_settings()))
        assert broker.get_valid_access_token() == "new-token"
        assert rec.methods == ["GET", "POST", "GET"]
        assert rec.requests[1].url.path.endswith("/refresh")

    def test_missing_expiry_is_treated_as_expired(self) -> None:
        doc = {"access_token": "no-expiry"}
        rec = _Recorder(lambda r: httpx.Response(200, json=doc))
        broker = rec.client_for(AppwriteSpotifyBroker(_settings()))
        assert broker.get_valid_access_token() == "no-expiry"
        assert rec.methods.count("POST") == 1

    def test_refresh_failure_still_returns_stored_token(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "POST":
                return httpx.Response(500, text="boom")
            return httpx.Response(200, json=_document(-60, "stale-but-usable"))

        rec = _Recorder(handler)
        broker = rec.client_for(AppwriteSpotifyBroker(_settings()))
        assert broker.get_valid_access_token() == "stale-but-usable"

    def test_refresh_without_persist_is_flagged(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """A broker refresh that does not move the stored token must warn."""
        import logging

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "POST":
                return httpx.Response(200, json={"status": "ok"})
            return httpx.Response(200, json=_document(-30, "never-updated"))

        rec = _Recorder(handler)
        broker = rec.client_for(AppwriteSpotifyBroker(_settings()))
        with caplog.at_level(logging.WARNING):
            assert broker.get_valid_access_token() == "never-updated"
        assert any("unchanged" in record.message for record in caplog.records)

    def test_force_refresh_skips_the_freshness_check(self) -> None:
        rec = _Recorder(lambda r: httpx.Response(200, json=_document(3600, "t")))
        broker = rec.client_for(AppwriteSpotifyBroker(_settings()))
        assert broker.get_valid_access_token(force_refresh=True) == "t"
        assert "POST" in rec.methods

    def test_appwrite_error_returns_none(self) -> None:
        rec = _Recorder(lambda r: httpx.Response(401, json={"message": "nope"}))
        broker = rec.client_for(AppwriteSpotifyBroker(_settings()))
        assert broker.get_valid_access_token() is None

    def test_data_wrapped_document_is_unwrapped(self) -> None:
        rec = _Recorder(
            lambda r: httpx.Response(200, json={"data": _document(3600, "wrapped")})
        )
        broker = rec.client_for(AppwriteSpotifyBroker(_settings()))
        assert broker.get_valid_access_token() == "wrapped"

    def test_empty_token_value_returns_none(self) -> None:
        doc = _document(3600)
        doc["access_token"] = ""
        rec = _Recorder(lambda r: httpx.Response(200, json=doc))
        broker = rec.client_for(AppwriteSpotifyBroker(_settings()))
        assert broker.get_valid_access_token() is None

    def test_network_failure_returns_none(self) -> None:
        def boom(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("no route to host")

        rec = _Recorder(boom)
        broker = rec.client_for(AppwriteSpotifyBroker(_settings()))
        assert broker.get_valid_access_token() is None

    def test_token_expiry_metadata(self) -> None:
        rec = _Recorder(lambda r: httpx.Response(200, json=_document(1800)))
        broker = rec.client_for(AppwriteSpotifyBroker(_settings()))
        expiry = broker.token_expiry()
        assert expiry is not None
        assert expiry > datetime.now(UTC)


class TestProfile:
    def test_profile_unwraps_data_envelope(self) -> None:
        payload = {"status": "ok", "data": {"id": "willexmen", "product": "premium"}}
        rec = _Recorder(lambda r: httpx.Response(200, json=payload))
        broker = rec.client_for(AppwriteSpotifyBroker(_settings()))
        assert broker.profile() == {"id": "willexmen", "product": "premium"}

    def test_profile_returns_none_on_error(self) -> None:
        rec = _Recorder(lambda r: httpx.Response(502, text="bad gateway"))
        broker = rec.client_for(AppwriteSpotifyBroker(_settings()))
        assert broker.profile() is None


class TestParseExpiry:
    def test_offset_suffix_is_parsed(self) -> None:
        parsed = appwrite_broker._parse_expiry("2026-07-26T20:15:46.042+00:00")
        assert parsed is not None and parsed.tzinfo is not None

    def test_zulu_suffix_is_parsed(self) -> None:
        parsed = appwrite_broker._parse_expiry("2026-07-26T20:15:46.042Z")
        assert parsed is not None and parsed.tzinfo is not None

    def test_naive_value_is_assumed_utc(self) -> None:
        parsed = appwrite_broker._parse_expiry("2026-07-26T20:15:46")
        assert parsed is not None and parsed.tzinfo is not None

    def test_invalid_value_returns_none(self) -> None:
        assert appwrite_broker._parse_expiry("not-a-date") is None
        assert appwrite_broker._parse_expiry(None) is None
        assert appwrite_broker._parse_expiry("") is None


class TestServicePrecedence:
    """SpotifyService must prefer the broker when it is configured."""

    def test_broker_token_wins_over_database_row(self) -> None:
        from spotify_ai.services import spotify_service

        class _FakeBroker:
            configured = True

            def __init__(self, settings=None) -> None:
                pass

            def get_valid_access_token(self, force_refresh: bool = False) -> str:
                return "broker-token"

            def fetch_token_document(self) -> dict | None:
                # The service mirrors this document into spotify_tokens; the
                # fake has no document to mirror.
                return None

            def close(self) -> None:
                pass

        original = spotify_service.AppwriteSpotifyBroker
        spotify_service.AppwriteSpotifyBroker = _FakeBroker
        try:
            assert (
                spotify_service.SpotifyService.get_valid_access_token(None)
                == "broker-token"
            )
        finally:
            spotify_service.AppwriteSpotifyBroker = original

    def test_falls_back_to_database_token(self) -> None:
        from spotify_ai.services import spotify_service

        row = type("row", (), {"access_token": "db-token", "expires_at": None})()

        class _EmptyBroker:
            configured = False

            def __init__(self, settings=None) -> None:
                pass

            def close(self) -> None:
                pass

        class _Sync:
            @staticmethod
            def get_stored_token(db: object) -> object:
                return row

            @staticmethod
            def _is_token_expiring(
                expires_at: object, buffer_seconds: int = 60
            ) -> bool:
                return False

        original_broker = spotify_service.AppwriteSpotifyBroker
        original_sync = spotify_service.SpotifySyncService
        spotify_service.AppwriteSpotifyBroker = _EmptyBroker
        spotify_service.SpotifySyncService = _Sync
        try:
            assert (
                spotify_service.SpotifyService.get_valid_access_token(None)
                == "db-token"
            )
        finally:
            spotify_service.AppwriteSpotifyBroker = original_broker
            spotify_service.SpotifySyncService = original_sync

    def test_no_token_anywhere_returns_none(self) -> None:
        from spotify_ai.services import spotify_service

        class _EmptyBroker:
            configured = False

            def __init__(self, settings=None) -> None:
                pass

            def close(self) -> None:
                pass

        class _Sync:
            @staticmethod
            def get_stored_token(db: object) -> None:
                return None

        original_broker = spotify_service.AppwriteSpotifyBroker
        original_sync = spotify_service.SpotifySyncService
        spotify_service.AppwriteSpotifyBroker = _EmptyBroker
        spotify_service.SpotifySyncService = _Sync
        try:
            assert spotify_service.SpotifyService.get_valid_access_token(None) is None
        finally:
            spotify_service.AppwriteSpotifyBroker = original_broker
            spotify_service.SpotifySyncService = original_sync
