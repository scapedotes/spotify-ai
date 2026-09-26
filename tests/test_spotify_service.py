"""Unit and Hypothesis property tests for SpotifyService & playlist sync routes."""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

from hypothesis import given
import hypothesis.strategies as st
import httpx

from spotify_ai.db.models import SpotifyToken
from spotify_ai.services.spotify_service import SpotifyService
from spotify_ai.services.spotify_sync import SpotifySyncService


def test_is_token_expiring_fresh():
    """Fresh token (expiring in 1 hour) should not be marked as expiring."""
    future = datetime.now(timezone.utc) + timedelta(hours=1)
    assert not SpotifySyncService._is_token_expiring(future)


def test_is_token_expiring_expired():
    """Past token should be marked as expiring."""
    past = datetime.now(timezone.utc) - timedelta(minutes=5)
    assert SpotifySyncService._is_token_expiring(past)


@given(st.integers(min_value=0, max_value=59))
def test_is_token_expiring_property_within_buffer(seconds_left):
    """Token expiring within buffer (60s) should always return True."""
    exp = datetime.now(timezone.utc) + timedelta(seconds=seconds_left)
    assert SpotifySyncService._is_token_expiring(exp, buffer_seconds=60)


def test_get_valid_access_token_valid():
    mock_db = MagicMock()
    token = SpotifyToken(
        access_token="valid_access_token",
        refresh_token="valid_refresh_token",
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
    )
    with patch.object(SpotifySyncService, "get_stored_token", return_value=token):
        tok = SpotifyService.get_valid_access_token(mock_db)
        assert tok == "valid_access_token"


def test_get_valid_access_token_refresh_success():
    mock_db = MagicMock()
    token = SpotifyToken(
        access_token="old_access_token",
        refresh_token="valid_refresh_token",
        expires_at=datetime.now(timezone.utc) - timedelta(minutes=10),
    )
    with (
        patch.object(SpotifySyncService, "get_stored_token", return_value=token),
        patch.object(
            SpotifySyncService,
            "_refresh_access_token",
            return_value="new_refreshed_token",
        ),
    ):
        tok = SpotifyService.get_valid_access_token(mock_db)
        assert tok == "new_refreshed_token"


def test_search_track_uri_success():
    transport = httpx.MockTransport(
        lambda req: httpx.Response(
            200,
            json={
                "tracks": {
                    "items": [
                        {
                            "name": "Blinding Lights",
                            "uri": "spotify:track:0VjIjW4GlUZAMYd2vXMi3b",
                        }
                    ]
                }
            },
        )
    )
    with patch("httpx.Client", return_value=httpx.Client(transport=transport)):
        uri = SpotifyService.search_track_uri(
            "test_token", "Blinding Lights", "The Weeknd"
        )
        assert uri == "spotify:track:0VjIjW4GlUZAMYd2vXMi3b"


def test_create_playlist_success():
    transport = httpx.MockTransport(
        lambda req: httpx.Response(
            201,
            json={
                "id": "pl_12345",
                "external_urls": {
                    "spotify": "https://open.spotify.com/playlist/pl_12345"
                },
            },
        )
    )
    with patch("httpx.Client", return_value=httpx.Client(transport=transport)):
        res = SpotifyService.create_playlist("test_token", "user123", "My Playlist")
        assert res is not None
        assert res["id"] == "pl_12345"


def test_add_tracks_to_playlist_success():
    transport = httpx.MockTransport(
        lambda req: httpx.Response(201, json={"snapshot_id": "snap_123"})
    )
    with patch("httpx.Client", return_value=httpx.Client(transport=transport)):
        ok = SpotifyService.add_tracks_to_playlist(
            "test_token", "pl_12345", ["spotify:track:t1", "spotify:track:t2"]
        )
        assert ok is True


def test_export_playlist_full_flow():
    mock_db = MagicMock()
    tracks = [
        {
            "track_name": "Song 1",
            "artist_name": "Artist 1",
            "spotify_uri": "spotify:track:s1",
        },
        {
            "track_name": "Song 2",
            "artist_name": "Artist 2",
            "spotify_uri": "spotify:track:s2",
        },
    ]

    with (
        patch.object(SpotifyService, "get_valid_access_token", return_value="token123"),
        patch.object(
            SpotifyService, "get_current_user_profile", return_value={"id": "user123"}
        ),
        patch.object(
            SpotifyService,
            "create_playlist",
            return_value={
                "id": "pl_new",
                "external_urls": {
                    "spotify": "https://open.spotify.com/playlist/pl_new"
                },
            },
        ),
        patch.object(SpotifyService, "add_tracks_to_playlist", return_value=True),
    ):
        res = SpotifyService.export_playlist(
            db=mock_db,
            playlist_name="Test Export Playlist",
            tracks=tracks,
        )
        assert res.success is True
        assert res.playlist_id == "pl_new"
        assert res.spotify_url == "https://open.spotify.com/playlist/pl_new"
        assert res.resolved_uris_count == 2


def test_run_scheduled_auto_sync_dry_run():
    mock_db = MagicMock()
    mock_db.execute.return_value.scalars.return_value.all.return_value = []

    res = SpotifyService.run_scheduled_auto_sync(db=mock_db, dry_run=True)
    assert res["dry_run"] is True
    assert res["status"] == "success"
    assert res["candidate_tracks_count"] > 0
    assert "[DRY RUN]" in res["message"]
