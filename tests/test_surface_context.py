"""F-2 · the chat sheet's context awareness.

The roadmap's acceptance has three halves, and each is asserted here against the
thing that actually decides it:

* **the chip names the entity** -- the routes that have one (track, artist,
  playlist, and the window-shaped pages) are rendered and the chip's own markup
  is read back out of the HTML;
* **clearing it changes the answer for a fixture question** -- the fixture
  question goes through the real ``POST /api/chat/query`` endpoint twice, once
  with the context and once without, and the question the router was handed (and
  so the answer the owner gets) differs;
* **context is never inferred from a page the owner has left** -- the context is
  read out of the document being rendered and stored nowhere, so a page that
  names no entity cannot acquire one, a page fetched *after* an entity page
  cannot inherit it, and a question asked without a context reaches the router
  exactly as it was typed.

The client contract is pinned as text at the end, the way F-1 pins its own:
``chat.js`` sends the context with the turn and drops it when *Clear context* is
pressed.
"""

import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.ai.handlers import HandlerResult, Intent, IntentResult
from spotify_ai.ai.surface_context import (
    SurfaceContext,
    artist_surface,
    period_surface,
    playlist_surface,
    resolve_question,
    track_surface,
)
from spotify_ai.analytics.schemas import ArtistContext, PlaylistDetail, TrackContext
from spotify_ai.web import pages

WEB_DIR = Path(__file__).resolve().parents[1] / "src" / "spotify_ai" / "web"
ENGINE = WEB_DIR / "static" / "chat.js"
SHEET = WEB_DIR / "templates" / "partials" / "_chat_sheet.html"

#: The roadmap's own example, and the entity the chip has to name for it to work.
FIXTURE_QUESTION = "make this playlist tighter"
ROAD_TRIP = "Road Trip 2024"

#: A session id this module owns, so its turns cannot be confused with anybody's.
SESSION = "f2-context-awareness-test"


def _chip(html: str) -> str:
    """The chip element out of a rendered page, attributes and all."""
    start = html.index('data-chat-role="context"')
    end = html.index("</div>", html.index('data-chat-role="context-clear"', start))
    return html[start:end]


class _FakeService:
    """The pages' data source, with no database behind it.

    Only the three entity reads are implemented: the entity routes are the ones
    that need a row to name, and a *missing* row (``MISSING``) is the other half
    -- the 404 case, where there is no entity for the chip to name.
    """

    #: An id no entity has, so the route's "no such row" branch is reachable.
    MISSING = 999

    async def track_context(self, track_id: int) -> TrackContext | None:
        if track_id == self.MISSING:
            return None
        return TrackContext(
            track_id=track_id, name="Roof Garden", artist_name="DJ Roxx", total_plays=12
        )

    async def artist_context(
        self, artist_id: int, period_days: int = 30
    ) -> ArtistContext | None:
        if artist_id == self.MISSING:
            return None
        return ArtistContext(
            artist_id=artist_id,
            name="DJ Roxx",
            total_plays=99,
            period_days=period_days,
            period_label="30 days",
            period_plays=9,
            period_hours=1.5,
            period_tracks=2,
        )

    async def playlist_detail(
        self, playlist_id: int, **kwargs: Any
    ) -> PlaylistDetail | None:
        if playlist_id == self.MISSING:
            return None
        return PlaylistDetail(id=playlist_id, name=ROAD_TRIP, limit=50)


@pytest.fixture
def client() -> TestClient:
    """The shell's pages, a fake service, and no database.

    ``db_available`` is *true* so the entity routes take the service path at
    all; the router's own dependencies never reach a database because the
    first-run gate is off (no ``session_settings`` on this app), which is the
    same shape ``tests/test_chat_layer.py`` builds.
    """
    app = FastAPI()
    app.state.db_available = True
    app.include_router(pages.router)
    app.dependency_overrides[pages.get_service] = lambda: _FakeService()
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def offline_client() -> TestClient:
    """The same pages with the database reported unreachable."""
    app = FastAPI()
    app.state.db_available = False
    app.include_router(pages.router)
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def asked() -> list[str]:
    """The questions the router was handed, in order."""
    return []


@pytest.fixture
def chat_client(asked: list[str]) -> Any:
    """The real app, its rails stubbed, its answers echoing the question.

    The echo is the point: the router's answer is a function of the question it
    was handed, so "the answer changed" is measurable without an LLM.  The two
    ``ChatStore`` writes are stubbed so this module's turns never land in the
    shared database; nothing else about the turn is.
    """
    with (
        patch("spotify_ai.ai.routes.LLMClient"),
        patch("spotify_ai.ai.routes.EmbeddingService"),
        patch("spotify_ai.ai.routes.MemoryStore"),
        patch("spotify_ai.ai.routes.MemoryExtractor"),
        patch("spotify_ai.ai.routes.MemoryInjector"),
        patch("spotify_ai.ai.routes.NaturalLanguageQueryEngine"),
        patch("spotify_ai.ai.routes.HybridRecommender"),
        patch("spotify_ai.ai.routes.Router"),
        patch(
            "spotify_ai.services.chat_store.ChatStore.ensure_session", new=AsyncMock()
        ),
        patch("spotify_ai.services.chat_store.ChatStore.append_turn", new=AsyncMock()),
    ):

        async def _route(
            question: str, context: Any = None, session_id: str = "default"
        ) -> Any:
            asked.append(question)
            return (
                IntentResult(intent=Intent.QUERY_DB, confidence=0.9, params={}),
                HandlerResult(
                    intent=Intent.QUERY_DB,
                    context={},
                    answer=f"answer to: {question}",
                ),
            )

        from spotify_ai.ai.routes import create_chat_services

        services = create_chat_services()
        services.router = MagicMock()
        services.router.route = AsyncMock(side_effect=_route)
        services.memory_injector = MagicMock()
        services.memory_injector.inject = AsyncMock(return_value=[])
        services.memory_extractor = MagicMock()
        services.memory_extractor.extract = AsyncMock()

        from spotify_ai.api.main import create_app

        app = create_app()
        app.state.chat_services = services
        yield TestClient(app)


# ---------------------------------------------------------------------------
# 1. The chip names the entity
# ---------------------------------------------------------------------------


class TestTheChipNamesTheEntity:
    def test_each_builder_names_its_entity(self) -> None:
        playlist = playlist_surface(3, ROAD_TRIP)
        assert playlist.kind == "playlist"
        assert playlist.label == ROAD_TRIP
        assert playlist.reference == "3"
        assert ROAD_TRIP in playlist.chip_name()

        artist = artist_surface(4, "DJ Roxx")
        assert (artist.kind, artist.label, artist.reference) == (
            "artist",
            "DJ Roxx",
            "4",
        )
        assert "DJ Roxx" in artist.chip_name()

        track = track_surface(7, "Roof Garden")
        assert (track.kind, track.label, track.reference) == (
            "track",
            "Roof Garden",
            "7",
        )
        assert "Roof Garden" in track.chip_name()

        window = period_surface(90, "90 days")
        assert (window.kind, window.label, window.reference) == (
            "period",
            "90 days",
            "90",
        )
        assert "90 days" in window.chip_name()

    def test_the_track_page_names_its_track(self, client: TestClient) -> None:
        html = client.get("/track/7").text
        chip = _chip(html)
        assert 'data-chat-context-kind="track"' in chip
        assert 'data-chat-context-label="Roof Garden"' in chip
        assert 'data-chat-context-reference="7"' in chip
        assert "Track: Roof Garden" in chip
        # The chip is clearable, and by a real named control (B-8).
        assert 'data-chat-role="context-clear"' in chip
        assert 'aria-label="Clear the page context"' in chip
        assert "hidden" not in chip

    def test_the_artist_page_names_its_artist(self, client: TestClient) -> None:
        html = client.get("/artist/4?period=90d").text
        chip = _chip(html)
        assert 'data-chat-context-kind="artist"' in chip
        assert 'data-chat-context-label="DJ Roxx"' in chip
        assert 'data-chat-context-reference="4"' in chip
        assert "Artist: DJ Roxx" in chip

    def test_the_playlist_page_names_its_playlist(self, client: TestClient) -> None:
        html = client.get("/playlist/3").text
        chip = _chip(html)
        assert 'data-chat-context-kind="playlist"' in chip
        assert f'data-chat-context-label="{ROAD_TRIP}"' in chip
        assert 'data-chat-context-reference="3"' in chip
        assert f"Playlist: {ROAD_TRIP}" in chip

    @pytest.mark.parametrize("path", ["/insights?period=90d", "/explore?period=90d"])
    def test_the_window_pages_name_their_period(
        self, offline_client: TestClient, path: str
    ) -> None:
        """A window-shaped page knows which window -- the same one it renders.

        Run against the database-less shell (the same app F-1's own page sweep
        uses): the chip is the *page's* statement about itself, so it has to be
        there whether or not the panel behind it could be read.
        """
        label = pages._period_context("90d")["period_label"]
        chip = _chip(offline_client.get(path).text)
        assert 'data-chat-context-kind="period"' in chip
        assert f'data-chat-context-label="{label}"' in chip
        assert 'data-chat-context-reference="90"' in chip

    def test_the_dashboard_names_the_window_its_numbers_are_counted_over(
        self, offline_client: TestClient
    ) -> None:
        label = pages._period_context(None)["period_label"]
        chip = _chip(offline_client.get("/").text)
        assert 'data-chat-context-kind="period"' in chip
        assert f'data-chat-context-label="{label}"' in chip


# ---------------------------------------------------------------------------
# 2. A page that names no entity names no entity
# ---------------------------------------------------------------------------


class TestAPageThatNamesNoEntityNamesNothing:
    @pytest.mark.parametrize("path", ["/library", "/history"])
    def test_a_page_without_an_entity_renders_a_hidden_chip_with_no_kind(
        self, offline_client: TestClient, path: str
    ) -> None:
        chip = _chip(offline_client.get(path).text)
        assert "hidden" in chip
        assert "data-chat-context-kind" not in chip
        assert "data-chat-context-label" not in chip
        assert "data-chat-context-reference" not in chip

    def test_a_missing_track_claims_no_track(self, client: TestClient) -> None:
        """404 is "there is no such track", which is not a name to answer with."""
        response = client.get(f"/track/{_FakeService.MISSING}")
        assert response.status_code == 404
        chip = _chip(response.text)
        assert "hidden" in chip
        assert "data-chat-context-kind" not in chip

    def test_a_missing_artist_claims_no_artist(self, client: TestClient) -> None:
        response = client.get(f"/artist/{_FakeService.MISSING}")
        assert response.status_code == 404
        assert "data-chat-context-kind" not in _chip(response.text)

    def test_a_missing_playlist_claims_no_playlist(self, client: TestClient) -> None:
        response = client.get(f"/playlist/{_FakeService.MISSING}")
        assert response.status_code == 404
        assert "data-chat-context-kind" not in _chip(response.text)

    def test_a_playlist_that_could_not_be_read_claims_no_playlist(
        self, offline_client: TestClient
    ) -> None:
        """The read *failed*, which is the third case -- and still not a name.

        ``_playlist_detail`` returns ``_PLAYLIST_READ_FAILED``, not ``None``:
        "we could not read it" must not be answered with a playlist's name, and
        it must not be conflated with "there is no such playlist" either.
        """
        response = offline_client.get("/playlist/3")
        assert response.status_code == 200
        chip = _chip(response.text)
        assert "hidden" in chip
        assert "data-chat-context-kind" not in chip

    def test_a_track_page_whose_read_failed_claims_no_track(
        self, offline_client: TestClient
    ) -> None:
        """Degraded is not a name either: no row, no chip."""
        response = offline_client.get("/track/7")
        assert response.status_code == 200
        assert "data-chat-context-kind" not in _chip(response.text)


# ---------------------------------------------------------------------------
# 3. Clearing it changes the answer
# ---------------------------------------------------------------------------


def _sse_answers(response_text: str) -> list[str]:
    """Every ``text`` event's content, in order."""
    return [
        json.loads(line[6:])["content"]
        for line in response_text.splitlines()
        if line.startswith("data: ") and json.loads(line[6:]).get("type") == "text"
    ]


class TestClearingItChangesTheAnswer:
    """The fixture question through the real endpoint, twice."""

    def test_the_context_pins_the_question_and_so_changes_the_answer(
        self, chat_client: TestClient, asked: list[str]
    ) -> None:
        context = playlist_surface(3, ROAD_TRIP).model_dump()

        without = _sse_answers(
            chat_client.post(
                "/api/chat/query",
                json={"question": FIXTURE_QUESTION, "session_id": SESSION},
            ).text
        )
        with_context = _sse_answers(
            chat_client.post(
                "/api/chat/query",
                json={
                    "question": FIXTURE_QUESTION,
                    "session_id": SESSION,
                    "context": context,
                },
            ).text
        )

        assert without and with_context, "the endpoint produced no answer at all"
        assert without != with_context, "clearing the chip did not change the answer"
        # Cleared: the router hears exactly what the owner typed.
        assert without[0] == f"answer to: {FIXTURE_QUESTION}"
        # Set: "this playlist" is pinned to the entity the chip names.
        assert ROAD_TRIP in with_context[0]
        assert with_context[0] == (
            f'answer to: make the playlist "{ROAD_TRIP}" tighter'
        )
        assert asked == [
            FIXTURE_QUESTION,
            resolve_question(FIXTURE_QUESTION, playlist_surface(3, ROAD_TRIP)),
        ]


# ---------------------------------------------------------------------------
# 4. Context is never inferred from a page the owner has left
# ---------------------------------------------------------------------------


class TestTheContextIsNeverInferredFromAPageTheOwnerHasLeft:
    def test_no_context_means_the_question_is_untouched(self) -> None:
        assert resolve_question(FIXTURE_QUESTION, None) == FIXTURE_QUESTION

    def test_another_surfaces_entity_does_not_answer_this_question(self) -> None:
        """A *track* context cannot pin "this playlist" -- it is not that entity."""
        assert (
            resolve_question(FIXTURE_QUESTION, track_surface(7, "Roof Garden"))
            == FIXTURE_QUESTION
        )

    def test_a_question_that_already_names_the_entity_is_left_alone(self) -> None:
        """A context adds a name; it never repeats one."""
        already = f'how many tracks are in the playlist "{ROAD_TRIP}"?'
        assert resolve_question(already, playlist_surface(3, ROAD_TRIP)) == already

    def test_the_engine_cannot_carry_a_context_between_documents(self) -> None:
        """There is no store: the context is read from the markup, nowhere else."""
        engine = ENGINE.read_text(encoding="utf-8")
        for absent in (
            "localStorage.setItem",
            "sessionStorage.setItem",
            "document.cookie =",
        ):
            assert absent not in engine, absent
        # It is read out of the chip, and only ever out of the chip.
        assert "function readContext()" in engine
        assert 'contextEl.getAttribute("data-chat-context-kind")' in engine
        assert "contextEl.hidden" in engine

    def test_a_page_fetched_after_an_entity_page_does_not_inherit_it(
        self, client: TestClient
    ) -> None:
        """The next page's chip describes the next page, not the last one."""
        first = _chip(client.get("/artist/4").text)
        assert 'data-chat-context-kind="artist"' in first
        assert "DJ Roxx" in first

        second = _chip(client.get("/playlist/3").text)
        assert 'data-chat-context-kind="playlist"' in second
        assert ROAD_TRIP in second
        assert "DJ Roxx" not in second, "the artist page's entity leaked into this one"

    def test_a_second_turn_without_a_context_is_not_answered_with_the_firsts(
        self, chat_client: TestClient, asked: list[str]
    ) -> None:
        """The *server* keeps no context either: leaving the page is not a state.

        Two requests, one after the other: the first carries a playlist, the
        second carries nothing.  If the server remembered anything about the
        first, the second question would come out pinned -- which is exactly the
        inference the roadmap forbids.
        """
        chat_client.post(
            "/api/chat/query",
            json={
                "question": FIXTURE_QUESTION,
                "session_id": SESSION,
                "context": playlist_surface(3, ROAD_TRIP).model_dump(),
            },
        )
        after = _sse_answers(
            chat_client.post(
                "/api/chat/query",
                json={"question": FIXTURE_QUESTION, "session_id": SESSION},
            ).text
        )
        assert asked[-1] == FIXTURE_QUESTION
        assert after[0] == f"answer to: {FIXTURE_QUESTION}"
        assert ROAD_TRIP not in after[0]


# ---------------------------------------------------------------------------
# The client contract, pinned as text (the way F-1 pins its own)
# ---------------------------------------------------------------------------


class TestTheEngineCarriesAndClearsTheContext:
    def test_the_turn_carries_the_context_only_while_the_chip_is_set(self) -> None:
        engine = ENGINE.read_text(encoding="utf-8")
        assert "if (state.context) payload.context = state.context;" in engine
        assert "body: JSON.stringify(payload)" in engine

    def test_clearing_the_chip_drops_the_context_for_this_document(self) -> None:
        engine = ENGINE.read_text(encoding="utf-8")
        assert "function clearContext()" in engine
        assert 'contextClear.addEventListener("click"' in engine
        assert 'contextEl.removeAttribute("data-chat-context-kind")' in engine
        assert 'root.removeAttribute("data-chat-context")' in engine
        assert "state.context = null" in engine

    def test_the_chip_lives_in_the_sheet_rather_than_a_second_surface(self) -> None:
        """F-1's sheet is the only chat surface; the chip is part of it."""
        sheet = SHEET.read_text(encoding="utf-8")
        assert 'data-chat-role="context"' in sheet
        assert 'data-chat-role="context-clear"' in sheet
        html = _chip(_rendered_sheet(SurfaceContext(kind="playlist", label=ROAD_TRIP)))
        assert f'data-chat-context-label="{ROAD_TRIP}"' in html


def _rendered_sheet(context: SurfaceContext) -> str:
    """Render the sheet partial the way ``base.html`` includes it."""
    template = pages.templates.get_template("partials/_chat_sheet.html")
    return template.render(chat_context=context, chat_page_surface=False)
