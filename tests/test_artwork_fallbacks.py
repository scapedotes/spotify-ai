"""TASK-007 · artwork preference with deliberate monogram fallbacks.

Covers the helper contract (only safe Spotify CDN artwork URLs are accepted),
the library cards and playlist header (artwork when present, monogram cover
when absent, onerror fallback when a remote image fails to load) and stable
square aspect-ratio markup on mobile and desktop.
"""

import re
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.analytics.schemas import (
    LibraryCounts,
    LibraryGrid,
    LibraryPlaylist,
    PlaylistDetail,
)
from spotify_ai.web import pages
from spotify_ai.web.covers import cover_path, cover_source, spotify_artwork_url

SPOTIFY_ART = "https://i.scdn.co/image/ab67616d0000b273abcdef"
BAD_ART = "javascript:alert(1)"


class TestArtworkHelper:
    def test_accepts_spotify_cdn_artwork(self) -> None:
        assert spotify_artwork_url(SPOTIFY_ART) == SPOTIFY_ART
        assert (
            spotify_artwork_url("https://image-cdn-ak.spotifycdn.com/image/abc")
            == "https://image-cdn-ak.spotifycdn.com/image/abc"
        )
        assert spotify_artwork_url("https://mosaic.scdn.co/640/abc") is not None

    def test_rejects_missing_or_unsafe_urls(self) -> None:
        for value in (
            None,
            "",
            "   ",
            "http://i.scdn.co/image/x",
            BAD_ART,
            "https://evil.example/art.png",
            "https://i.scdn.co/image/with space",
        ):
            assert spotify_artwork_url(value) is None

    def test_cover_source_prefers_artwork_else_monogram_route(self) -> None:
        assert cover_source(SPOTIFY_ART, 7) == SPOTIFY_ART
        assert cover_source(None, 7) == cover_path(7)
        assert cover_source(BAD_ART, 7) == cover_path(7)


class _LibraryStub:
    def __init__(self, cards: list[LibraryPlaylist]) -> None:
        self.cards = cards

    async def library_grid(self, **kwargs: Any) -> LibraryGrid:
        ownership = kwargs.get("ownership", "all")
        cards = [
            card
            for card in self.cards
            if ownership == "all" or card.ownership == ownership
        ]
        return LibraryGrid(
            cards=cards,
            counts=LibraryCounts(
                total=len(cards),
                owned=len([c for c in cards if c.ownership == "owned"]),
                followed=len([c for c in cards if c.ownership == "followed"]),
            ),
            sort=kwargs.get("sort", "custom"),
            filter=ownership,
            query=(kwargs.get("query") or "").strip(),
        )

    async def genre_tags(self) -> list[str]:
        return []


class _PlaylistStub:
    def __init__(self, detail: PlaylistDetail) -> None:
        self.detail = detail

    async def playlist_detail(self, *args: Any, **kwargs: Any) -> PlaylistDetail:
        return self.detail


def _library_client(cards: list[LibraryPlaylist]) -> TestClient:
    app = FastAPI()
    app.state.db_available = True
    app.include_router(pages.router)
    service = _LibraryStub(cards)
    app.dependency_overrides[pages.get_service] = lambda: service
    return TestClient(app, raise_server_exceptions=True)


def _playlist_client(detail: PlaylistDetail) -> TestClient:
    app = FastAPI()
    app.state.db_available = True
    app.include_router(pages.router)
    service = _PlaylistStub(detail)
    app.dependency_overrides[pages.get_service] = lambda: service
    return TestClient(app, raise_server_exceptions=False)


def _detail(image_url: str | None) -> PlaylistDetail:
    return PlaylistDetail(
        id=7,
        name="Rock & Roll",
        spotify_id="abc",
        spotify_url="https://open.spotify.com/playlist/abc",
        ownership="owned",
        owner="willexmen",
        account="willexmen",
        track_count=0,
        total_duration_ms=0,
        rows=[],
        limit=25,
        image_url=image_url,
    )


class TestLibraryCardArtwork:
    def test_card_prefers_spotify_artwork_with_fallback_hook(self) -> None:
        cards = [
            LibraryPlaylist(
                id=7,
                name="Art Playlist",
                ownership="owned",
                spotify_url="https://open.spotify.com/playlist/abc",
                image_url=SPOTIFY_ART,
            )
        ]
        body = _library_client(cards).get("/library").text
        card = re.search(r'<li class="library-card".*?</li>', body, re.S)
        assert card is not None
        markup = card.group(0)
        assert f'src="{SPOTIFY_ART}"' in markup
        assert 'data-cover-kind="spotify"' in markup
        assert f'data-fallback-src="{cover_path(7)}"' in markup
        assert "onerror=" in markup
        assert 'class="library-card-cover"' in markup

    def test_missing_artwork_uses_monogram_cover(self) -> None:
        cards = [LibraryPlaylist(id=8, name="Plain Playlist", ownership="owned")]
        body = _library_client(cards).get("/library").text
        card = re.search(r'<li class="library-card".*?</li>', body, re.S)
        assert card is not None
        markup = card.group(0)
        assert f'src="{cover_path(8)}"' in markup
        assert 'data-cover-kind="monogram"' in markup
        assert "onerror=" not in markup

    def test_invalid_artwork_falls_back_instead_of_rendering_it(self) -> None:
        cards = [
            LibraryPlaylist(
                id=9, name="Unsafe Art", ownership="owned", image_url=BAD_ART
            )
        ]
        body = _library_client(cards).get("/library").text
        assert BAD_ART not in body
        assert f'src="{cover_path(9)}"' in body


class TestPlaylistArtwork:
    def test_playlist_header_renders_artwork_with_fallback(self) -> None:
        body = _playlist_client(_detail(SPOTIFY_ART)).get("/playlist/7").text
        assert 'data-testid="playlist-cover"' in body
        assert f'src="{SPOTIFY_ART}"' in body
        assert 'data-cover-kind="spotify"' in body
        assert f'data-fallback-src="{cover_path(7)}"' in body
        assert "onerror=" in body
        # Stable square aspect ratio on both desktop and mobile.
        assert "aspect-ratio: 1 / 1;" in body
        assert "object-fit: cover;" in body
        assert "@media (max-width: 767px)" in body

    def test_playlist_without_artwork_uses_monogram_cover(self) -> None:
        body = _playlist_client(_detail(None)).get("/playlist/7").text
        assert f'src="{cover_path(7)}"' in body
        assert 'data-cover-kind="monogram"' in body
