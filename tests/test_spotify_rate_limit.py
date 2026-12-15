"""Tests for centralized Spotify Web API rate-limit guard & playlist 429 recovery."""

from __future__ import annotations

import httpx
import pytest

from spotify_ai.services import playlist_creation
from spotify_ai.services.spotify_rate_limit import (
    get_cached_me,
    get_cached_search,
    is_quota_blocked,
    mark_quota_blocked,
    reset_rate_limit_state,
    set_cached_me,
    set_cached_search,
    spotify_request_async,
    spotify_request_sync,
)


@pytest.fixture(autouse=True)
def _clean_rl_state():
    reset_rate_limit_state()
    yield
    reset_rate_limit_state()


@pytest.mark.asyncio
async def test_create_playlist_recovers_from_429_when_adding_tracks() -> None:
    """Playlist creation must retry POST /playlists/{id}/tracks after 429 Retry-After."""
    track_add_attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal track_add_attempts
        if request.url.path.endswith("/me"):
            return httpx.Response(200, json={"id": "user1", "display_name": "Test"})
        if request.url.path.endswith("/users/user1/playlists"):
            return httpx.Response(
                201,
                json={
                    "id": "2iwiFY46rvPnNiEbkLnb80",
                    "uri": "spotify:playlist:2iwiFY46rvPnNiEbkLnb80",
                    "name": "Late Night Mix",
                    "external_urls": {
                        "spotify": "https://open.spotify.com/playlist/2iwiFY46rvPnNiEbkLnb80"
                    },
                },
            )
        if request.url.path.endswith("/playlists/2iwiFY46rvPnNiEbkLnb80/tracks"):
            track_add_attempts += 1
            if track_add_attempts == 1:
                return httpx.Response(
                    429, headers={"Retry-After": "1"}, json={"error": {"status": 429}}
                )
            return httpx.Response(201, json={"snapshot_id": "snap1"})
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await playlist_creation.create_playlist(
            client,
            name="Late Night Mix",
            track_uris=["spotify:track:aaa", "spotify:track:bbb"],
        )

    assert res["ok"] is True
    assert res["id"] == "2iwiFY46rvPnNiEbkLnb80"
    assert res["added"] == 2
    assert track_add_attempts == 2


@pytest.mark.asyncio
async def test_rate_limit_fast_fails_on_quota_exceeded_or_huge_retry_after() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if "quota" in str(request.url):
            return httpx.Response(
                429,
                headers={"Retry-After": "2"},
                json={"error": {"status": 429, "reason": "QUOTA_EXCEEDED"}},
            )
        return httpx.Response(429, headers={"Retry-After": "3600"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        r_quota = await spotify_request_async(
            client, "GET", "https://api.spotify.com/v1/quota"
        )
        assert r_quota.status_code == 429
        assert calls == 1

        r_long = await spotify_request_async(
            client, "GET", "https://api.spotify.com/v1/long", max_wait_s=15.0
        )
        assert r_long.status_code == 429
        assert calls == 2


class _CountingAsyncTransport(httpx.AsyncBaseTransport):
    calls = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        type(self).calls += 1
        return httpx.Response(200, json={"ok": True})


class _CountingSyncTransport(httpx.BaseTransport):
    calls = 0

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        type(self).calls += 1
        return httpx.Response(200, json={"ok": True})


@pytest.mark.asyncio
async def test_quota_pause_fast_fails_without_reaching_the_network() -> None:
    """A restarted process must not send real traffic during a persisted pause."""
    mark_quota_blocked(3600)
    assert is_quota_blocked() > 0
    _CountingAsyncTransport.calls = 0
    async with httpx.AsyncClient(transport=_CountingAsyncTransport()) as client:
        response = await spotify_request_async(
            client, "POST", "https://api.spotify.com/v1/users/me/playlists"
        )
    assert response.status_code == 429
    assert response.json()["error"]["reason"] == "QUOTA_EXCEEDED"
    assert float(response.headers["Retry-After"]) > 0
    assert _CountingAsyncTransport.calls == 0


def test_quota_pause_fast_fails_sync_calls_too() -> None:
    mark_quota_blocked(3600)
    _CountingSyncTransport.calls = 0
    with httpx.Client(transport=_CountingSyncTransport()) as client:
        response = spotify_request_sync(
            client, "GET", "https://api.spotify.com/v1/me/player"
        )
    assert response.status_code == 429
    assert _CountingSyncTransport.calls == 0


@pytest.mark.asyncio
async def test_create_playlist_does_not_start_an_orphan_during_quota_pause() -> None:
    mark_quota_blocked(3600)
    result = await playlist_creation.create_playlist(
        "fake-token-not-sent",
        name="Must not create",
        track_uris=["spotify:track:aaa"],
    )
    assert result["ok"] is False
    assert result["error"]["status"] == 429


def test_me_and_search_ttl_caches_roundtrip() -> None:
    set_cached_me("tok-1", {"ok": True, "user_id": "u1"})
    assert get_cached_me("tok-1") == {"ok": True, "user_id": "u1"}
    assert get_cached_me("tok-other") is None

    set_cached_search("k1", {"uri": "spotify:track:xyz"})
    assert get_cached_search("k1") == {"uri": "spotify:track:xyz"}
