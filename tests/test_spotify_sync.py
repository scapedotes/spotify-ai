"""Unit tests for Spotify Live Sync Engine & Token Service (spotify_sync.py)."""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import httpx
import pytest
from sqlalchemy.orm import Session

from spotify_ai.db.models import SpotifyToken, Track
from spotify_ai.services.spotify_sync import (
    SPOTIFY_RECENTLY_PLAYED_URL,
    SPOTIFY_TOKEN_URL,
    SpotifySyncService,
    SyncResult,
    SyncStatus,
    ensure_valid_token,
    get_sync_status,
    sync_recently_played,
)


class TestSyncDataClasses:
    """Test defaults and behavior of SyncResult and SyncStatus dataclasses."""

    def test_sync_result_defaults(self):
        res = SyncResult()
        assert res.fetched_count == 0
        assert res.inserted_count == 0
        assert res.duplicate_count == 0
        assert res.status == "success"
        assert res.errors == []

    def test_sync_status_defaults(self):
        status = SyncStatus()
        assert status.last_sync_at is None
        assert status.total_plays == 0
        assert status.token_valid is False
        assert status.token_expires_at is None


class TestTokenManagement:
    """Test ensure_valid_token and _refresh_access_token logic."""

    def test_ensure_valid_token_none_when_no_token_in_db(self):
        db = MagicMock(spec=Session)
        with patch.object(SpotifySyncService, "get_stored_token", return_value=None):
            token_str = SpotifySyncService.ensure_valid_token(db)
            assert token_str is None

    def test_ensure_valid_token_none_when_access_token_empty(self):
        db = MagicMock(spec=Session)
        stored_token = SpotifyToken(id=1, access_token="", refresh_token="ref123")
        with patch.object(
            SpotifySyncService, "get_stored_token", return_value=stored_token
        ):
            token_str = SpotifySyncService.ensure_valid_token(db)
            assert token_str is None

    def test_ensure_valid_token_returns_existing_when_valid(self):
        db = MagicMock(spec=Session)
        future_exp = datetime.now(timezone.utc) + timedelta(hours=1)
        stored_token = SpotifyToken(
            id=1,
            access_token="valid_access_token",
            refresh_token="ref123",
            expires_at=future_exp,
        )
        with patch.object(
            SpotifySyncService, "get_stored_token", return_value=stored_token
        ):
            token_str = SpotifySyncService.ensure_valid_token(db)
            assert token_str == "valid_access_token"

    def test_ensure_valid_token_triggers_refresh_when_expiring(self):
        db = MagicMock(spec=Session)
        expiring_exp = datetime.now(timezone.utc) + timedelta(
            seconds=30
        )  # within 60s window
        stored_token = SpotifyToken(
            id=1,
            access_token="expiring_token",
            refresh_token="ref123",
            expires_at=expiring_exp,
        )

        def mock_handler(request: httpx.Request) -> httpx.Response:
            if request.url == SPOTIFY_TOKEN_URL:
                return httpx.Response(
                    200,
                    json={
                        "access_token": "new_refreshed_access_token",
                        "expires_in": 3600,
                        "token_type": "Bearer",
                    },
                )
            return httpx.Response(404)

        transport = httpx.MockTransport(mock_handler)
        with patch.object(
            SpotifySyncService, "get_stored_token", return_value=stored_token
        ):
            with patch("httpx.Client", return_value=httpx.Client(transport=transport)):
                token_str = SpotifySyncService.ensure_valid_token(db)
                assert token_str == "new_refreshed_access_token"
                assert stored_token.access_token == "new_refreshed_access_token"
                db.commit.assert_called_once()

    def test_refresh_access_token_failure_returns_none(self):
        db = MagicMock(spec=Session)
        stored_token = SpotifyToken(
            id=1,
            access_token="old_token",
            refresh_token="ref123",
            expires_at=datetime.now(timezone.utc),
        )

        def mock_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(400, json={"error": "invalid_grant"})

        transport = httpx.MockTransport(mock_handler)
        with patch("httpx.Client", return_value=httpx.Client(transport=transport)):
            result = SpotifySyncService._refresh_access_token(db, stored_token)
            assert result is None

    def test_refresh_access_token_no_refresh_token(self):
        db = MagicMock(spec=Session)
        stored_token = SpotifyToken(id=1, access_token="old_token", refresh_token="")
        result = SpotifySyncService._refresh_access_token(db, stored_token)
        assert result is None


class TestEntityResolution:
    """Test resolve_entity mapping for Artist, Album, and Track."""

    def test_resolve_entity_no_uri_returns_none(self):
        db = MagicMock(spec=Session)
        track_id = SpotifySyncService.resolve_entity(db, {})
        assert track_id is None

    def test_resolve_entity_existing_track(self):
        db = MagicMock(spec=Session)
        existing_track = Track(id=42, spotify_uri="spotify:track:123", name="Test Song")
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = existing_track
        db.execute.return_value = mock_result

        track_id = SpotifySyncService.resolve_entity(
            db, {"uri": "spotify:track:123", "name": "Test Song"}
        )
        assert track_id == 42

    def test_resolve_entity_creates_new_track_artist_album(self):
        db = MagicMock(spec=Session)

        mock_res_none = MagicMock()
        mock_res_none.scalar_one_or_none.return_value = None
        db.execute.side_effect = [mock_res_none, mock_res_none, mock_res_none]

        track_data = {
            "uri": "spotify:track:new_track_1",
            "name": "Brand New Song",
            "duration_ms": 200000,
            "artists": [{"uri": "spotify:artist:art_1", "name": "The Artist"}],
            "album": {"uri": "spotify:album:alb_1", "name": "The Album"},
        }

        added_objects = []

        def mock_add(obj):
            if isinstance(obj, Track):
                obj.id = 99
            added_objects.append(obj)

        db.add.side_effect = mock_add

        track_id = SpotifySyncService.resolve_entity(db, track_data)

        assert track_id == 99
        assert db.add.call_count == 3  # Artist, Album, Track
        assert db.flush.call_count == 3


class TestSyncRecentlyPlayed:
    """Test sync_recently_played ingestion, deduplication, and error handling."""

    def test_sync_recently_played_no_token(self):
        db = MagicMock(spec=Session)
        with patch.object(SpotifySyncService, "ensure_valid_token", return_value=None):
            result = SpotifySyncService.sync_recently_played(db)
            assert result.status == "no_token"
            assert result.fetched_count == 0
            assert "No valid Spotify OAuth token available" in result.errors[0]

    def test_sync_recently_played_success_ingestion(self):
        db = MagicMock(spec=Session)
        mock_token = "valid_token_123"

        sample_api_response = {
            "items": [
                {
                    "track": {
                        "uri": "spotify:track:song1",
                        "name": "Song 1",
                        "duration_ms": 180000,
                        "artists": [{"uri": "spotify:artist:a1", "name": "Artist 1"}],
                        "album": {"uri": "spotify:album:al1", "name": "Album 1"},
                    },
                    "played_at": "2026-07-26T20:00:00.000Z",
                },
                {
                    "track": {
                        "uri": "spotify:track:song2",
                        "name": "Song 2",
                        "duration_ms": 210000,
                        "artists": [{"uri": "spotify:artist:a2", "name": "Artist 2"}],
                        "album": {"uri": "spotify:album:al2", "name": "Album 2"},
                    },
                    "played_at": "2026-07-26T20:05:00.000Z",
                },
            ]
        }

        def mock_handler(request: httpx.Request) -> httpx.Response:
            if SPOTIFY_RECENTLY_PLAYED_URL in str(request.url):
                return httpx.Response(200, json=sample_api_response)
            return httpx.Response(404)

        transport = httpx.MockTransport(mock_handler)

        with patch.object(
            SpotifySyncService, "ensure_valid_token", return_value=mock_token
        ):
            with patch("httpx.Client", return_value=httpx.Client(transport=transport)):
                with patch.object(
                    SpotifySyncService, "resolve_entity", side_effect=[101, 102]
                ):
                    mock_insert_res = MagicMock()
                    mock_insert_res.fetchall.return_value = [(1,), (2,)]
                    db.execute.return_value = mock_insert_res

                    result = SpotifySyncService.sync_recently_played(db, limit=50)

                    assert result.status == "success"
                    assert result.fetched_count == 2
                    assert result.inserted_count == 2
                    assert result.duplicate_count == 0
                    db.commit.assert_called_once()

    def test_sync_recently_played_deduplication(self):
        db = MagicMock(spec=Session)
        mock_token = "valid_token_123"

        sample_api_response = {
            "items": [
                {
                    "track": {
                        "uri": "spotify:track:song1",
                        "name": "Song 1",
                        "duration_ms": 180000,
                    },
                    "played_at": "2026-07-26T20:00:00.000Z",
                }
            ]
        }

        def mock_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=sample_api_response)

        transport = httpx.MockTransport(mock_handler)

        with patch.object(
            SpotifySyncService, "ensure_valid_token", return_value=mock_token
        ):
            with patch("httpx.Client", return_value=httpx.Client(transport=transport)):
                with patch.object(
                    SpotifySyncService, "resolve_entity", return_value=101
                ):
                    mock_insert_res = MagicMock()
                    mock_insert_res.fetchall.return_value = []
                    db.execute.return_value = mock_insert_res

                    result = SpotifySyncService.sync_recently_played(db)

                    assert result.status == "success"
                    assert result.fetched_count == 1
                    assert result.inserted_count == 0
                    assert result.duplicate_count == 1

    def test_sync_recently_played_rate_limit_429(self):
        db = MagicMock(spec=Session)

        def mock_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(429, headers={"Retry-After": "15"})

        transport = httpx.MockTransport(mock_handler)

        with patch.object(
            SpotifySyncService, "ensure_valid_token", return_value="tok123"
        ):
            with patch("httpx.Client", return_value=httpx.Client(transport=transport)):
                result = SpotifySyncService.sync_recently_played(db)

                assert result.status == "error"
                assert "Rate limited by Spotify API (429)" in result.errors[0]
                assert "Retry after 15s" in result.errors[0]

    def test_sync_recently_played_api_500_error(self):
        db = MagicMock(spec=Session)

        def mock_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, text="Internal Server Error")

        transport = httpx.MockTransport(mock_handler)

        with patch.object(
            SpotifySyncService, "ensure_valid_token", return_value="tok123"
        ):
            with patch("httpx.Client", return_value=httpx.Client(transport=transport)):
                result = SpotifySyncService.sync_recently_played(db)

                assert result.status == "error"
                assert "Spotify API error (500)" in result.errors[0]

    def test_sync_recently_played_db_exception_rolls_back(self):
        db = MagicMock(spec=Session)

        sample_api_response = {
            "items": [
                {
                    "track": {
                        "uri": "spotify:track:song1",
                        "name": "Song 1",
                        "duration_ms": 180000,
                    },
                    "played_at": "2026-07-26T20:00:00.000Z",
                }
            ]
        }

        def mock_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=sample_api_response)

        transport = httpx.MockTransport(mock_handler)

        with patch.object(
            SpotifySyncService, "ensure_valid_token", return_value="tok123"
        ):
            with patch("httpx.Client", return_value=httpx.Client(transport=transport)):
                with patch.object(
                    SpotifySyncService, "resolve_entity", return_value=101
                ):
                    db.execute.side_effect = Exception("DB Connection Lost")

                    result = SpotifySyncService.sync_recently_played(db)

                    assert result.status == "error"
                    assert "Database batch insertion failed" in result.errors[0]
                    db.rollback.assert_called_once()


class TestGetSyncStatus:
    """Test get_sync_status statistics and status retrieval."""

    def test_get_sync_status_with_valid_token(self):
        db = MagicMock(spec=Session)
        now_dt = datetime.now(timezone.utc)

        mock_res_count = MagicMock()
        mock_res_count.scalar.return_value = 500

        mock_res_max_ts = MagicMock()
        mock_res_max_ts.scalar.return_value = now_dt

        token = SpotifyToken(
            id=1, access_token="tok123", expires_at=now_dt + timedelta(hours=2)
        )
        mock_res_token = MagicMock()
        mock_res_token.scalar_one_or_none.return_value = token

        db.execute.side_effect = [mock_res_count, mock_res_max_ts, mock_res_token]

        status = SpotifySyncService.get_sync_status(db)

        assert status.total_plays == 500
        assert status.last_sync_at == now_dt
        assert status.token_valid is True
        assert status.token_expires_at == token.expires_at

    def test_get_sync_status_no_token(self):
        db = MagicMock(spec=Session)

        mock_res_count = MagicMock()
        mock_res_count.scalar.return_value = 0

        mock_res_max_ts = MagicMock()
        mock_res_max_ts.scalar.return_value = None

        mock_res_fallback_ts = MagicMock()
        mock_res_fallback_ts.scalar.return_value = None

        mock_res_token = MagicMock()
        mock_res_token.scalar_one_or_none.return_value = None

        db.execute.side_effect = [
            mock_res_count,
            mock_res_max_ts,
            mock_res_fallback_ts,
            mock_res_token,
        ]

        status = SpotifySyncService.get_sync_status(db)

        assert status.total_plays == 0
        assert status.last_sync_at is None
        assert status.token_valid is False
        assert status.token_expires_at is None


class TestTopLevelAliases:
    """Verify top-level function aliases dispatch to SpotifySyncService."""

    def test_aliases(self):
        db = MagicMock(spec=Session)
        with patch.object(
            SpotifySyncService, "ensure_valid_token", return_value="tok"
        ) as mock_evt:
            assert ensure_valid_token(db) == "tok"
            mock_evt.assert_called_once_with(db)

        with patch.object(
            SpotifySyncService, "sync_recently_played", return_value=SyncResult()
        ) as mock_srp:
            res = sync_recently_played(db, limit=20)
            assert res == SyncResult()
            mock_srp.assert_called_once_with(db, limit=20)

        with patch.object(
            SpotifySyncService, "get_sync_status", return_value=SyncStatus()
        ) as mock_gss:
            st = get_sync_status(db)
            assert st == SyncStatus()
            mock_gss.assert_called_once_with(db)


class TestTokenManagementStress:
    """Stress tests for boundary conditions in token lifecycle and refresh."""

    def test_token_expiring_exactly_at_now(self):
        now = datetime.now(timezone.utc)
        assert SpotifySyncService._is_token_expiring(now, buffer_seconds=0) is True

    def test_token_expiring_in_59_seconds_triggers_refresh(self):
        db = MagicMock(spec=Session)
        expiring_exp = datetime.now(timezone.utc) + timedelta(seconds=59)
        stored_token = SpotifyToken(
            id=1,
            access_token="expiring_token",
            refresh_token="ref123",
            expires_at=expiring_exp,
        )

        def mock_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "access_token": "new_refreshed_token",
                    "expires_in": 3600,
                    "refresh_token": "new_ref_token",
                    "token_type": "Bearer",
                },
            )

        transport = httpx.MockTransport(mock_handler)
        with patch.object(
            SpotifySyncService, "get_stored_token", return_value=stored_token
        ):
            with patch("httpx.Client", return_value=httpx.Client(transport=transport)):
                token_str = SpotifySyncService.ensure_valid_token(db)
                assert token_str == "new_refreshed_token"
                assert stored_token.refresh_token == "new_ref_token"

    def test_token_expiring_in_61_seconds_does_not_trigger_refresh(self):
        db = MagicMock(spec=Session)
        valid_exp = datetime.now(timezone.utc) + timedelta(seconds=61)
        stored_token = SpotifyToken(
            id=1,
            access_token="still_valid_token",
            refresh_token="ref123",
            expires_at=valid_exp,
        )
        with patch.object(
            SpotifySyncService, "get_stored_token", return_value=stored_token
        ):
            token_str = SpotifySyncService.ensure_valid_token(db)
            assert token_str == "still_valid_token"

    def test_refresh_access_token_missing_access_token_field(self):
        db = MagicMock(spec=Session)
        stored_token = SpotifyToken(
            id=1, access_token="old_token", refresh_token="ref123"
        )

        def mock_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200, json={"expires_in": 3600}
            )  # missing access_token

        transport = httpx.MockTransport(mock_handler)
        with patch("httpx.Client", return_value=httpx.Client(transport=transport)):
            res = SpotifySyncService._refresh_access_token(db, stored_token)
            assert res is None

    def test_refresh_access_token_httpx_timeout_exception(self):
        db = MagicMock(spec=Session)
        stored_token = SpotifyToken(
            id=1, access_token="old_token", refresh_token="ref123"
        )

        with patch(
            "httpx.Client.post",
            side_effect=httpx.TimeoutException("Connection timed out"),
        ):
            res = SpotifySyncService._refresh_access_token(db, stored_token)
            assert res is None

    def test_token_with_naive_datetime(self):
        naive_now = datetime.now()
        res = SpotifySyncService._is_token_expiring(naive_now, buffer_seconds=60)
        assert isinstance(res, bool)


class TestMalformedPayloadsAndBoundaryStress:
    """Stress tests for malformed payloads, zero ms_played, missing attributes, and boundary inputs."""

    def test_payload_missing_items_key(self):
        db = MagicMock(spec=Session)
        transport = httpx.MockTransport(lambda req: httpx.Response(200, json={}))
        with patch.object(
            SpotifySyncService, "ensure_valid_token", return_value="tok123"
        ):
            with patch("httpx.Client", return_value=httpx.Client(transport=transport)):
                res = SpotifySyncService.sync_recently_played(db)
                assert res.status == "success"
                assert res.fetched_count == 0
                assert res.inserted_count == 0

    def test_payload_item_missing_track_or_played_at(self):
        db = MagicMock(spec=Session)
        payload = {
            "items": [
                {"played_at": "2026-07-26T20:00:00Z"},  # missing track
                {"track": {"uri": "spotify:track:song1"}},  # missing played_at
            ]
        }
        transport = httpx.MockTransport(lambda req: httpx.Response(200, json=payload))
        with patch.object(
            SpotifySyncService, "ensure_valid_token", return_value="tok123"
        ):
            with patch("httpx.Client", return_value=httpx.Client(transport=transport)):
                res = SpotifySyncService.sync_recently_played(db)
                assert res.status == "success"
                assert res.fetched_count == 2
                assert res.inserted_count == 0

    def test_payload_item_invalid_iso_timestamp(self):
        db = MagicMock(spec=Session)
        payload = {
            "items": [
                {
                    "track": {"uri": "spotify:track:song1", "name": "Song 1"},
                    "played_at": "invalid-timestamp-format",
                }
            ]
        }
        transport = httpx.MockTransport(lambda req: httpx.Response(200, json=payload))
        with patch.object(
            SpotifySyncService, "ensure_valid_token", return_value="tok123"
        ):
            with patch("httpx.Client", return_value=httpx.Client(transport=transport)):
                res = SpotifySyncService.sync_recently_played(db)
                assert res.status == "partial_success"
                assert res.fetched_count == 1
                assert res.inserted_count == 0
                assert len(res.errors) == 1
                assert "Failed to process play item" in res.errors[0]

    def test_payload_non_dict_item_in_items_list(self):
        db = MagicMock(spec=Session)
        payload = {"items": [None]}
        transport = httpx.MockTransport(lambda req: httpx.Response(200, json=payload))
        with patch.object(
            SpotifySyncService, "ensure_valid_token", return_value="tok123"
        ):
            with patch("httpx.Client", return_value=httpx.Client(transport=transport)):
                with pytest.raises(AttributeError):
                    SpotifySyncService.sync_recently_played(db)

    def test_payload_zero_ms_played(self):
        db = MagicMock(spec=Session)
        payload = {
            "items": [
                {
                    "track": {
                        "uri": "spotify:track:song1",
                        "name": "Song 1",
                        "duration_ms": 0,
                    },
                    "played_at": "2026-07-26T20:00:00.000Z",
                }
            ]
        }
        transport = httpx.MockTransport(lambda req: httpx.Response(200, json=payload))
        with patch.object(
            SpotifySyncService, "ensure_valid_token", return_value="tok123"
        ):
            with patch("httpx.Client", return_value=httpx.Client(transport=transport)):
                with patch.object(
                    SpotifySyncService, "resolve_entity", return_value=101
                ):
                    mock_insert_res = MagicMock()
                    mock_insert_res.fetchall.return_value = [(1,)]
                    db.execute.return_value = mock_insert_res

                    res = SpotifySyncService.sync_recently_played(db)
                    assert res.status == "success"
                    assert res.fetched_count == 1
                    assert res.inserted_count == 1
                    assert res.duplicate_count == 0

    def test_payload_non_json_response(self):
        db = MagicMock(spec=Session)
        transport = httpx.MockTransport(
            lambda req: httpx.Response(200, text="Internal Gateway HTML Error")
        )
        with patch.object(
            SpotifySyncService, "ensure_valid_token", return_value="tok123"
        ):
            with patch("httpx.Client", return_value=httpx.Client(transport=transport)):
                res = SpotifySyncService.sync_recently_played(db)
                assert res.status == "error"
                assert "HTTP request failed" in res.errors[0]

    def test_sync_limit_capped_at_50(self):
        db = MagicMock(spec=Session)
        requested_limit = 100
        captured_params = {}

        def mock_handler(request: httpx.Request) -> httpx.Response:
            captured_params.update(dict(request.url.params))
            return httpx.Response(200, json={"items": []})

        transport = httpx.MockTransport(mock_handler)
        with patch.object(
            SpotifySyncService, "ensure_valid_token", return_value="tok123"
        ):
            with patch("httpx.Client", return_value=httpx.Client(transport=transport)):
                res = SpotifySyncService.sync_recently_played(db, limit=requested_limit)
                assert res.status == "success"
                assert captured_params.get("limit") == "50"


class TestDeduplicationAndNetworkStress:
    """Stress tests for duplicate play handling and network failures."""

    def test_deduplication_collisions_multiple_identical_items_in_batch(self):
        db = MagicMock(spec=Session)
        payload = {
            "items": [
                {
                    "track": {
                        "uri": "spotify:track:song1",
                        "name": "Song 1",
                        "duration_ms": 180000,
                    },
                    "played_at": "2026-07-26T20:00:00.000Z",
                },
                {
                    "track": {
                        "uri": "spotify:track:song1",
                        "name": "Song 1",
                        "duration_ms": 180000,
                    },
                    "played_at": "2026-07-26T20:00:00.000Z",
                },
            ]
        }
        transport = httpx.MockTransport(lambda req: httpx.Response(200, json=payload))
        with patch.object(
            SpotifySyncService, "ensure_valid_token", return_value="tok123"
        ):
            with patch("httpx.Client", return_value=httpx.Client(transport=transport)):
                with patch.object(
                    SpotifySyncService, "resolve_entity", return_value=101
                ):
                    mock_insert_res = MagicMock()
                    mock_insert_res.fetchall.return_value = [(1,)]
                    db.execute.return_value = mock_insert_res

                    res = SpotifySyncService.sync_recently_played(db)
                    assert res.status == "success"
                    assert res.fetched_count == 2
                    assert res.inserted_count == 1
                    assert res.duplicate_count == 1

    def test_rate_limit_429_without_retry_after_header(self):
        db = MagicMock(spec=Session)
        transport = httpx.MockTransport(lambda req: httpx.Response(429))
        with patch.object(
            SpotifySyncService, "ensure_valid_token", return_value="tok123"
        ):
            with patch("httpx.Client", return_value=httpx.Client(transport=transport)):
                res = SpotifySyncService.sync_recently_played(db)
                assert res.status == "error"
                assert (
                    "Rate limited by Spotify API (429). Retry after 5s" in res.errors[0]
                )

    def test_http_500_error_response(self):
        db = MagicMock(spec=Session)
        transport = httpx.MockTransport(
            lambda req: httpx.Response(500, text="Internal Server Error")
        )
        with patch.object(
            SpotifySyncService, "ensure_valid_token", return_value="tok123"
        ):
            with patch("httpx.Client", return_value=httpx.Client(transport=transport)):
                res = SpotifySyncService.sync_recently_played(db)
                assert res.status == "error"
                assert "Spotify API error (500)" in res.errors[0]
