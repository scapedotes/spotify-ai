"""F-4 · the pane's routes: rendered from the cache, and its two actions.

The roadmap's acceptance reads as a sequence of answers a *reader* gets, so these
tests read the HTML a browser would get:

* **"lyrics render for a fixture track in the cache"** — the fixture track's
  cached lyric arrives on the page, timed, with its provenance;
* **"a missing lyric shows a stated empty state, not an error"** — the response
  is 200 with a title and a reason in it, and the card is not blank;
* **"sync mode degrades to plain when no timed lyrics exist"** — the rendered
  card says which mode it is really in and why;
* **"the cache records provider and fetched_at"** — the page prints both off the
  record it was handed, and the pane never renders without them;
* and the *shape* of the actions: reading the pane calls no provider, the fetch
  press asks with the exact signature (album + duration in seconds) and answers
  303 (so a refresh cannot fire a second request), and the translate press states
  its outcome — including a refusal.

Nothing here reaches the network or the database: the session and the pane
service are injected as dependencies, which is exactly why the routes take them.
"""

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.db.session import get_db
from spotify_ai.lyrics.lrclib import LyricPayload, LrclibLookup
from spotify_ai.lyrics.pane import (
    EMPTY_NOT_CACHED_TITLE,
    EMPTY_NOT_FOUND_TITLE,
    LyricsRecord,
    build_pane,
)
from spotify_ai.lyrics.service import TranslationOutcome
from spotify_ai.web import lyrics_routes
from spotify_ai.web.lyrics_routes import get_pane_service, router

TRACK_ID = 11213
FETCHED_AT = datetime(2026, 9, 29, 9, 30, tzinfo=UTC)
PLAIN = "Is this the real life?\nIs this just fantasy?"
SYNCED = "[00:12.00] Is this the real life?\n[00:17.12] Is this just fantasy?"
FIXTURE_ROW = SimpleNamespace(
    track_id=TRACK_ID,
    track_name="Bohemian Rhapsody",
    artist_name="Queen",
    album_name="A Night at the Opera",
    duration_ms=354_000,
)
TEMPLATES = Path(lyrics_routes.__file__).resolve().parent / "templates"


def _found(**overrides: Any) -> LyricsRecord:
    values: dict[str, Any] = {
        "track_id": TRACK_ID,
        "provider": "lrclib",
        "fetch_status": "found",
        "fetched_at": FETCHED_AT,
        "provider_id": "3396226",
        "match_kind": "exact",
        "plain_lyrics": PLAIN,
        "synced_lyrics": SYNCED,
    }
    values.update(overrides)
    return LyricsRecord(**values)


def _not_found() -> LyricsRecord:
    return _found(
        fetch_status="not_found",
        plain_lyrics=None,
        synced_lyrics=None,
        detail="HTTP 404 from LRCLIB",
    )


class _Result:
    def __init__(self, row: Any) -> None:
        self._row = row

    def fetchone(self) -> Any:
        return self._row


class _Session:
    """The one read the routes make: the track's own signature."""

    def __init__(self, row: Any) -> None:
        self.row = row
        self.statements: list[Any] = []

    async def execute(self, statement: Any, *args: Any, **kwargs: Any) -> _Result:
        self.statements.append(statement)
        return _Result(self.row)


class _Service:
    """A stand-in pane service that records what the routes asked it for."""

    def __init__(self, record: LyricsRecord | None) -> None:
        self.record = record
        self.pane_calls: list[tuple[int, str | None, str | None]] = []
        self.fetch_calls: list[tuple[int, LrclibLookup]] = []
        self.translate_calls: list[tuple[int, str, str | None]] = []
        self.fail_translation: str | None = None

    async def pane(
        self,
        session: Any,
        track_id: int,
        mode: str | None = None,
        lang: str | None = None,
    ) -> Any:
        self.pane_calls.append((track_id, mode, lang))
        return build_pane(track_id, mode, self.record)

    async def fetch(
        self,
        session: Any,
        track_id: int,
        lookup: LrclibLookup,
        *,
        mode: str | None = None,
        lang: str | None = None,
    ) -> tuple[LyricPayload, Any]:
        self.fetch_calls.append((track_id, lookup))
        payload = LyricPayload(
            status="found",
            provider_id="3396226",
            plain_lyrics=PLAIN,
            synced_lyrics=SYNCED,
        )
        self.record = _found()
        return payload, build_pane(track_id, mode, self.record)

    async def translate(
        self, session: Any, track_id: int, lang: str, mode: str | None = None
    ) -> TranslationOutcome:
        self.translate_calls.append((track_id, lang, mode))
        if self.fail_translation is not None:
            return TranslationOutcome(ok=False, lang=lang, reason=self.fail_translation)
        return TranslationOutcome(
            ok=True, lang=lang, line_count=2, provider="llm:test-model"
        )


def _client(
    record: LyricsRecord | None,
    *,
    row: Any = FIXTURE_ROW,
    db_available: bool = True,
) -> tuple[TestClient, _Service, _Session]:
    app = FastAPI()
    app.state.db_available = db_available
    app.include_router(router)
    session = _Session(row)
    service = _Service(record)
    app.dependency_overrides[get_db] = lambda: session
    app.dependency_overrides[get_pane_service] = lambda: service
    return TestClient(app), service, session


# ---------------------------------------------------------------------------
# Reading the pane
# ---------------------------------------------------------------------------


class TestTheFixtureTrackRenders:
    """The acceptance clause: lyrics render for a fixture track in the cache."""

    def test_the_cached_lyric_reaches_the_page_with_its_provenance(self) -> None:
        client, service, _ = _client(_found())

        response = client.get(f"/track/{TRACK_ID}/lyrics")

        assert response.status_code == 200
        body = response.text
        assert "Is this the real life?" in body
        assert "Is this just fantasy?" in body
        assert 'data-lyrics-status="found"' in body
        assert 'data-lyrics-line-count="2"' in body
        assert 'data-lyrics-provider="lrclib"' in body
        assert 'data-lyrics-fetched-at="2026-09-29 09:30 UTC"' in body
        assert "record 3396226" in body
        assert "Bohemian Rhapsody — Queen" in body

    def test_synced_lines_carry_the_second_they_start_at(self) -> None:
        client, _, _ = _client(_found())

        body = client.get(f"/track/{TRACK_ID}/lyrics").text

        assert 'data-lyrics-mode="synced"' in body
        assert 'data-lyrics-second="12.00"' in body
        assert 'data-lyrics-second="17.12"' in body
        assert "[00:12.00]" in body
        assert "lyrics-degraded" not in body, "nothing degraded here"

    def test_reading_the_pane_never_calls_the_provider(self) -> None:
        """A page view is a cache read: the fetch is the reader's decision."""
        client, service, _ = _client(_found())

        for path in (
            f"/track/{TRACK_ID}/lyrics",
            f"/track/{TRACK_ID}/lyrics/pane",
        ):
            assert client.get(path).status_code == 200

        assert len(service.pane_calls) == 2
        assert service.fetch_calls == []
        assert service.translate_calls == []

    def test_the_fragment_is_the_card_alone(self) -> None:
        """The track page loads this into its own card, so it is not a page."""
        client, _, _ = _client(_found())

        body = client.get(f"/track/{TRACK_ID}/lyrics/pane").text

        assert 'data-lyrics-pane="1"' in body
        assert "Is this the real life?" in body
        assert "<html" not in body

    def test_the_mode_link_keeps_the_reader_in_plain_mode(self) -> None:
        client, service, _ = _client(_found())

        body = client.get(f"/track/{TRACK_ID}/lyrics?mode=plain").text

        assert service.pane_calls[-1] == (TRACK_ID, "plain", None)
        assert 'data-lyrics-requested-mode="plain"' in body
        assert 'data-lyrics-mode-link="plain"' in body

    def test_a_garbage_mode_is_normalized_rather_than_500ing(self) -> None:
        client, _, _ = _client(_found())

        response = client.get(f"/track/{TRACK_ID}/lyrics?mode=lyrics")

        assert response.status_code == 200
        assert 'data-lyrics-mode="synced"' in response.text


class TestTheStatedEmptyStates:
    """Empty is an answer the page states — never a 500, never a blank card."""

    def test_a_missing_lyric_is_a_stated_empty_state(self) -> None:
        client, _, _ = _client(_not_found())

        response = client.get(f"/track/{TRACK_ID}/lyrics")

        assert response.status_code == 200
        body = response.text
        assert EMPTY_NOT_FOUND_TITLE in body
        assert 'data-lyrics-empty="1"' in body
        assert "not a failure of this pane" in body
        assert "Traceback" not in body

    def test_a_track_nothing_has_fetched_yet_says_so_and_offers_the_fetch(self) -> None:
        client, _, _ = _client(None)

        body = client.get(f"/track/{TRACK_ID}/lyrics").text

        assert EMPTY_NOT_CACHED_TITLE in body
        assert 'data-lyrics-status="not_cached"' in body
        assert f'action="/track/{TRACK_ID}/lyrics/fetch?mode=synced"' in body
        assert "Fetch lyrics from LRCLIB" in body

    def test_a_rate_limited_answer_prints_the_retry_after(self) -> None:
        record = _found(
            fetch_status="rate_limited",
            plain_lyrics=None,
            synced_lyrics=None,
            retry_after_seconds=3600,
        )
        client, _, _ = _client(record)

        body = client.get(f"/track/{TRACK_ID}/lyrics").text

        assert "LRCLIB asked us to wait" in body
        assert "3600 seconds" in body

    def test_sync_mode_degrades_to_plain_and_says_why(self) -> None:
        client, _, _ = _client(_found(synced_lyrics=None))

        body = client.get(f"/track/{TRACK_ID}/lyrics?mode=synced").text

        assert 'data-lyrics-requested-mode="synced"' in body
        assert 'data-lyrics-mode="plain"' in body
        assert 'data-lyrics-degraded="1"' in body
        assert "No timed (synced) lyric exists for this track" in body
        assert "data-lyrics-second" not in body, "plain lines are not timed"

    def test_a_track_the_catalogue_does_not_have_is_a_404_page(self) -> None:
        client, _, _ = _client(_found(), row=None)

        response = client.get("/track/999999/lyrics")

        assert response.status_code == 404
        assert "No track with id 999999" in response.text

    def test_an_unreadable_database_is_stated_not_a_500(self) -> None:
        client, service, _ = _client(_found(), db_available=False)

        response = client.get(f"/track/{TRACK_ID}/lyrics")

        assert response.status_code == 200
        assert "could not be read" in response.text
        assert service.pane_calls == [], "nothing is read from an offline database"


# ---------------------------------------------------------------------------
# The two actions
# ---------------------------------------------------------------------------


class TestFetching:
    """One press, one provider call, cached and redirected."""

    def test_the_press_asks_with_the_exact_signature(self) -> None:
        client, service, _ = _client(None)

        response = client.post(
            f"/track/{TRACK_ID}/lyrics/fetch", follow_redirects=False
        )

        assert response.status_code == 303
        assert response.headers["location"] == f"/track/{TRACK_ID}/lyrics?fetched=found"
        assert len(service.fetch_calls) == 1
        track_id, lookup = service.fetch_calls[0]
        assert track_id == TRACK_ID
        assert lookup.artist_name == "Queen"
        assert lookup.track_name == "Bohemian Rhapsody"
        assert lookup.album_name == "A Night at the Opera"
        assert lookup.duration_seconds == 354, (
            "milliseconds become the signature's seconds"
        )
        assert lookup.has_signature

    def test_a_track_with_no_duration_is_asked_for_by_name(self) -> None:
        row = SimpleNamespace(
            track_id=TRACK_ID,
            track_name="Bohemian Rhapsody",
            artist_name="Queen",
            album_name=None,
            duration_ms=None,
        )
        client, service, _ = _client(None, row=row)

        client.post(f"/track/{TRACK_ID}/lyrics/fetch", follow_redirects=False)

        lookup = service.fetch_calls[0][1]
        assert not lookup.has_signature
        assert lookup.duration_seconds is None

    def test_the_redirect_keeps_the_mode_that_was_showing(self) -> None:
        client, service, _ = _client(None)

        response = client.post(
            f"/track/{TRACK_ID}/lyrics/fetch?mode=plain", follow_redirects=False
        )

        assert response.headers["location"] == (
            f"/track/{TRACK_ID}/lyrics?mode=plain&fetched=found"
        )
        assert service.fetch_calls, "the press reached the provider path"

    def test_a_track_the_catalogue_does_not_have_is_never_sent_to_the_provider(
        self,
    ) -> None:
        client, service, _ = _client(None, row=None)

        response = client.post("/track/999999/lyrics/fetch", follow_redirects=False)

        assert response.status_code == 303
        assert service.fetch_calls == [], "there is no signature to ask with"


class TestTranslating:
    """The LLM pass says what it did — including when it refused."""

    def test_a_stored_translation_is_announced_with_its_model_and_language(
        self,
    ) -> None:
        client, service, _ = _client(_found())

        response = client.post(f"/track/{TRACK_ID}/lyrics/translate?lang=de")

        assert response.status_code == 200
        assert 'data-lyrics-translated="de"' in response.text
        assert "llm:test-model" in response.text
        assert service.translate_calls == [(TRACK_ID, "de", "synced")]

    def test_a_refused_translation_is_stated_rather_than_hidden(self) -> None:
        client, service, _ = _client(_found())
        service.fail_translation = "The model returned 1 line(s) for 2 lyric line(s)."

        body = client.post(f"/track/{TRACK_ID}/lyrics/translate?lang=de").text

        assert 'data-lyrics-translate-refused="1"' in body
        assert "1 line(s) for 2 lyric line(s)" in body

    def test_a_press_with_no_language_says_what_is_missing(self) -> None:
        client, service, _ = _client(_found())

        response = client.post(f"/track/{TRACK_ID}/lyrics/translate")

        assert response.status_code == 400
        assert 'data-lyrics-translate-error="1"' in response.text
        assert service.translate_calls == []


# ---------------------------------------------------------------------------
# The surfaces exist, and the track page links to the fragment
# ---------------------------------------------------------------------------


def _route_paths(app: Any) -> set[str]:
    """Every path the app serves, through the included routers.

    This FastAPI wraps each ``include_router`` call in a ``_IncludedRouter``
    whose own ``path`` is empty, so the instance's ``.routes`` is not the list a
    reader expects; the walk goes into ``original_router`` for those.
    """
    paths: set[str] = set()
    stack: list[Any] = list(getattr(app, "routes", []))
    while stack:
        route = stack.pop()
        path = getattr(route, "path", None)
        if path:
            paths.add(path)
        for nested in (
            getattr(route, "original_router", None),
            getattr(route, "routes", None),
        ):
            if nested is not None:
                stack.extend(getattr(nested, "routes", []) or [])
    return paths


def test_the_four_routes_are_registered_on_the_real_app() -> None:
    from spotify_ai.api.main import create_app

    paths = _route_paths(create_app())

    assert {
        "/track/{track_id}/lyrics",
        "/track/{track_id}/lyrics/pane",
        "/track/{track_id}/lyrics/fetch",
        "/track/{track_id}/lyrics/translate",
    } <= paths


def test_the_track_page_links_to_the_fragment_and_the_page() -> None:
    track_template = (TEMPLATES / "track.html").read_text(encoding="utf-8")

    assert 'hx-get="/track/{{ track_id }}/lyrics/pane"' in track_template
    assert 'href="/track/{{ track_id }}/lyrics"' in track_template


def test_the_pane_template_offers_both_modes_and_the_actions() -> None:
    template = (TEMPLATES / "partials" / "_lyrics_pane.html").read_text(
        encoding="utf-8"
    )

    assert 'data-lyrics-mode-link="{{ value }}"' in template
    assert 'data-lyrics-fetch="1"' in template
    assert 'data-lyrics-translate="1"' in template
    assert "LRCLIB" in template
