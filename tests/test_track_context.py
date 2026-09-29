"""C-5 · *Open context*: the track page behind a history row's third action.

Roadmap acceptance: *"Open context opens a track page showing features, play
history and related memories"*.  One class per clause, plus the two states the
page must not confuse: a track the catalogue does not have (404) and a database
that could not be read (degraded banner, not a claim that the track is missing).

The page is reached from the shared action row, so these tests also pin the
macro change that makes the third action a *track page* wherever a track id is
known — ``/track/<id>`` — and the explorer fallback where none is.
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from jinja2 import Environment, FileSystemLoader
from sqlalchemy import text

from spotify_ai.analytics.schemas import (
    PlaybackHistoryRow,
    TrackContext,
    TrackFeatureSet,
    TrackMemory,
)
from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.db.queries import get_recent_plays
from spotify_ai.web import pages
from spotify_ai.web.deep_links import TEMPLATE_GLOBALS

TEMPLATES = pages._TEMPLATES_DIR
NOW = datetime(2026, 9, 28, 12, 0, tzinfo=UTC)
TRACK_ID = 11213


def _play(play_id: int, hours: int = 1) -> PlaybackHistoryRow:
    observed = NOW - timedelta(hours=hours * play_id)
    return PlaybackHistoryRow(
        play_id=play_id,
        observed_at=observed,
        observed_at_label=f"{hours * play_id} hours ago",
        track_id=TRACK_ID,
        name="Misery's Crown",
        artist_name="Dark Tranquillity",
        genre="death metal",
        source="spotify_api_sync",
        platform="spotify",
        ms_played=254_000,
        skipped=False,
        spotify_id="6NeUmwrvmkIuTO9dh3qOwT",
        spotify_uri="spotify:track:6NeUmwrvmkIuTO9dh3qOwT",
    )


FEATURES = TrackFeatureSet(
    danceability=0.464,
    energy=0.964,
    loudness=-4.338,
    speechiness=0.0603,
    acousticness=0.000128,
    instrumentalness=0.205,
    liveness=0.324,
    valence=0.585,
    tempo=135.078,
    key="6",
    mode="1",
    time_signature="4",
)

MEMORY = TrackMemory(
    id=7,
    memory_type="observation",
    memory_text="You keep returning to this one in autumn.",
    created_at=NOW - timedelta(days=40),
    created_at_label="a month ago",
)


def _context(**overrides: Any) -> TrackContext:
    values: dict[str, Any] = {
        "track_id": TRACK_ID,
        "name": "Misery's Crown",
        "artist_name": "Dark Tranquillity",
        "genre": "death metal",
        "spotify_id": "6NeUmwrvmkIuTO9dh3qOwT",
        "spotify_uri": "spotify:track:6NeUmwrvmkIuTO9dh3qOwT",
        "duration_ms": 254_000,
        "total_plays": 38,
        "first_played_at": datetime(2017, 2, 15, 10, 11, 46, tzinfo=UTC),
        "last_played_at": NOW - timedelta(hours=7),
        "last_played_label": "7 hours ago",
        "features": FEATURES,
        "history": [_play(1), _play(2)],
        "memories": [MEMORY],
    }
    values.update(overrides)
    return TrackContext(**values)


class _StubService:
    """The pages' service, answering only the track context call."""

    def __init__(self, context: TrackContext | None) -> None:
        self.context = context
        self.asked: list[int] = []

    async def track_context(self, track_id: int, **_kwargs: Any) -> TrackContext | None:
        self.asked.append(track_id)
        return self.context


def _client(service: Any, *, db_available: bool = True) -> TestClient:
    app = FastAPI()
    app.state.db_available = db_available
    app.include_router(pages.router)
    app.dependency_overrides[pages.get_service] = lambda: service
    return TestClient(app, raise_server_exceptions=False)


def _render(call: str, **context: Any) -> str:
    """Render *call* through the app's Jinja loader, macro imported with context.

    The action row builds both of its Spotify addresses through
    ``web/deep_links.py``'s ``spotify_link``, which ``web/pages.py`` registers on
    the app's environment (E-10).  This bare environment gets the same dict, so
    it renders exactly what the app renders — ``tests/test_action_row.py`` pins
    the same pair.
    """
    env = Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=True)
    env.globals.update(TEMPLATE_GLOBALS)
    template = env.from_string(
        "{% from '_macros.html' import track_actions with context %}" + call
    )
    return template.render(**context)


def _context_href(html: str) -> str:
    tag = re.search(r'<a\b[^>]*data-track-action="context"[^>]*>', html)
    assert tag is not None, html
    href = re.search(r'href="([^"]*)"', tag.group(0))
    assert href is not None, tag.group(0)
    return href.group(1)


# ---------------------------------------------------------------------------
# 1. Open context opens the track page
# ---------------------------------------------------------------------------


class TestTheContextActionOpensTheTrackPage:
    """B-6's macro: our own view of the track, by id where there is one."""

    TRACK = {"name": "Roof Garden", "artist_name": "DJ Roxx"}

    def test_a_track_with_an_id_opens_its_context_page(self) -> None:
        html = _render(
            "{{ track_actions(track) }}", track={**self.TRACK, "track_id": 7}
        )
        assert _context_href(html) == "/track/7"

    def test_a_track_without_an_id_keeps_the_explorer_fallback(self) -> None:
        html = _render("{{ track_actions(track) }}", track=self.TRACK)
        # ``&amp;`` is the attribute's own escaping, not a different URL.
        assert _context_href(html) == (
            "/explore?track=Roof%20Garden&amp;artist=DJ%20Roxx"
        )

    def test_an_explicit_context_url_beats_both(self) -> None:
        html = _render(
            "{{ track_actions(track, context_url='/history') }}",
            track={**self.TRACK, "track_id": 7},
        )
        assert _context_href(html) == "/history"

    def test_a_null_id_is_not_a_page(self) -> None:
        """``track_id = None`` is not an id — the fallback, not ``/track/None``."""
        html = _render(
            "{{ track_actions(track) }}", track={**self.TRACK, "track_id": None}
        )
        assert "/track/" not in _context_href(html)

    def test_every_history_row_opens_its_track(self) -> None:
        page = _client(_StubService(_context())).get(f"/track/{TRACK_ID}").text
        hrefs = re.findall(r'data-track-action="context" href="([^"]*)"', page)
        # Two history rows, plus the page's own action row (which goes back to
        # the history it came from).
        assert hrefs.count(f"/track/{TRACK_ID}") == 2
        assert "/history" in hrefs


# ---------------------------------------------------------------------------
# 2. The page shows features, play history and related memories
# ---------------------------------------------------------------------------


class TestTheTrackPage:
    def _body(self, context: TrackContext | None = None) -> str:
        service = _StubService(context if context is not None else _context())
        return _client(service).get(f"/track/{TRACK_ID}").text

    def test_it_shows_the_tracks_identity(self) -> None:
        body = self._body()
        # Jinja escapes the apostrophe; the name is the query's, not a fixture's.
        assert "Misery&#39;s Crown" in body
        assert "Dark Tranquillity" in body
        assert "death metal" in body
        assert "data-track-total-plays>38<" in body

    def test_it_shows_the_relative_time_of_the_last_play(self) -> None:
        body = self._body()
        assert "7 hours ago" in body
        assert "2017-02-15" in body  # the first play, as a date

    def test_it_shows_the_features_the_repository_holds(self) -> None:
        body = self._body()
        assert "data-track-features" in body
        for label in (
            "Danceability",
            "Energy",
            "Valence",
            "Speechiness",
            "Acousticness",
            "Instrumentalness",
            "Liveness",
            "Tempo",
            "Loudness",
        ):
            assert label in body, label
        assert "0.96" in body  # energy
        assert "135 BPM" in body
        assert "-4.3 dB" in body

    def test_a_bar_is_proportional_to_the_feature_value(self) -> None:
        """0.96 renders a 96% bar — the value is not decoration."""
        body = self._body()
        assert "width: 96.4%" in body
        assert "width: 58.5%" in body

    def test_it_shows_the_tracks_play_history(self) -> None:
        body = self._body()
        assert body.count("data-history-row") == 2
        assert body.count("data-track-actions") == 3  # two rows + the page itself
        assert "This track has no plays in your history." not in body

    def test_it_shows_the_memories_that_name_the_track(self) -> None:
        body = self._body()
        assert "data-track-memories" in body
        assert "You keep returning to this one in autumn." in body
        assert "observation" in body
        assert "a month ago" in body

    def test_the_memory_match_says_what_it_is(self) -> None:
        """A text match is labelled as one rather than presented as a fact."""
        body = self._body()
        assert "Matched because the memory names this track or its artist" in body


class TestTheThreeAbsences:
    """No features, no plays, no memories: three different sentences."""

    def _body(self, **overrides: Any) -> str:
        return (
            _client(_StubService(_context(**overrides))).get(f"/track/{TRACK_ID}").text
        )

    def test_a_track_with_no_features_says_so_and_shows_no_numbers(self) -> None:
        body = self._body(features=None)
        assert "data-track-features-missing" in body
        assert "No audio features yet" in body
        assert "width: 96.4%" not in body

    def test_a_track_with_no_plays_says_so(self) -> None:
        body = self._body(history=[])
        assert "This track has no plays in your history." in body
        assert "data-history-row" not in body

    def test_a_track_nothing_remembers_says_so(self) -> None:
        body = self._body(memories=[])
        assert "data-track-memories-missing" in body
        assert "Nothing remembered about this track" in body
        assert "Matched because" not in body


class TestTheTwoNotFounds:
    """A missing track is a 404; an unreadable database is not."""

    def test_an_unknown_track_is_a_404(self) -> None:
        service = _StubService(None)
        response = _client(service).get("/track/999999")
        assert response.status_code == 404
        assert "No such track" in response.text
        assert service.asked == [999999]

    def test_an_offline_database_renders_the_degraded_banner_not_a_404(self) -> None:
        service = _StubService(None)
        response = _client(service, db_available=False).get(f"/track/{TRACK_ID}")
        assert response.status_code == 200
        assert "Database unavailable" in response.text
        assert service.asked == []  # the query was not attempted at all

    def test_a_non_numeric_id_is_refused(self) -> None:
        assert (
            _client(_StubService(_context())).get("/track/not-a-number").status_code
            == 422
        )


class TestTheTrackPageActionRow:
    """The page uses the one macro (B-6), not a private copy of the row."""

    def test_it_carries_the_shared_row(self) -> None:
        body = _client(_StubService(_context())).get(f"/track/{TRACK_ID}").text
        assert "data-track-actions" in body
        assert "Open on Spotify" in body
        assert "Back to the history" in body
        assert "Add to queue" not in body  # A-11's scope is still not granted

    def test_the_spotify_action_is_the_official_track_url(self) -> None:
        body = _client(_StubService(_context())).get(f"/track/{TRACK_ID}").text
        assert "https://open.spotify.com/track/6NeUmwrvmkIuTO9dh3qOwT" in body

    def test_no_template_draws_its_own_row_markup(self) -> None:
        owners = [
            path.name
            for path in TEMPLATES.rglob("*.html")
            if 'class="ui-track-actions"' in path.read_text(encoding="utf-8")
        ]
        assert owners == ["_macros.html"], owners


# ---------------------------------------------------------------------------
# 3. The live database
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def live_session() -> Any:
    """The newest played track id, or a skip when the database is unreachable."""
    from spotify_ai.db.session import sync_engine

    stmt = text(
        """
        SELECT lh.track_id
        FROM listening_history lh
        WHERE lh.track_id IS NOT NULL
        ORDER BY lh.ts DESC, lh.id DESC
        LIMIT 1
        """
    )
    try:
        with sync_engine.connect() as conn:
            track_id = conn.execute(stmt).scalar()
    except Exception as exc:  # noqa: BLE001 — any failure means "unreachable"
        pytest.skip(f"live database unreachable: {exc}")
    return track_id


def _live_context(track_id: int) -> TrackContext | None:
    """The context page's service call, against the real database.

    A database that cannot be reached *skips* rather than fails: the shared
    Cloud SQL proxy is not always up, and a flaky connection is not a defect in
    this item.  A wrong answer from a reachable database still fails.

    The connection is a throwaway, pool-free engine (the pattern
    ``tests/test_search.py`` established for the same reason): the async engine
    is loop-bound, and this module holds more than one live test, so the
    module-global engine would hand a later test's loop a connection from this
    one.
    """
    from sqlalchemy.exc import InterfaceError, OperationalError
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.pool import NullPool

    from spotify_ai.db.session import async_engine

    async def run() -> TrackContext | None:
        engine = create_async_engine(async_engine.url, poolclass=NullPool)
        try:
            async with AsyncSession(engine) as session:
                return await AnalyticsService(session).track_context(track_id)
        finally:
            await engine.dispose()

    try:
        return asyncio.run(run())
    except (OperationalError, InterfaceError, TimeoutError, OSError) as exc:
        pytest.skip(f"live database unreachable: {exc}")


@pytest.mark.live
class TestTheLiveContext:
    def test_a_played_track_has_features_history_and_a_ring(
        self, live_session: Any
    ) -> None:
        context = _live_context(live_session)
        assert context is not None
        assert context.track_id == live_session
        assert context.total_plays >= 1
        assert context.last_played_at is not None
        assert context.first_played_at <= context.last_played_at
        assert context.last_played_label
        assert context.history, "a played track has play history"
        assert context.history[0].observed_at == context.last_played_at
        # The newest live track was played through the API sync, so it has a
        # real Spotify identity and therefore a real deep link.
        assert context.spotify_id

    def test_the_features_come_from_the_feature_table(self, live_session: Any) -> None:
        from spotify_ai.db.session import sync_engine

        context = _live_context(live_session)
        assert context is not None
        with sync_engine.connect() as conn:
            row = (
                conn.execute(
                    text(
                        "SELECT energy, valence, tempo FROM track_features "
                        "WHERE track_id = :track_id"
                    ),
                    {"track_id": live_session},
                )
                .mappings()
                .first()
            )
        if row is None:
            assert context.features is None
        else:
            assert context.features is not None
            assert context.features.tempo == pytest.approx(float(row["tempo"]))
            assert context.features.energy == pytest.approx(float(row["energy"]))

    def test_an_unknown_track_id_is_none(self, live_session: Any) -> None:
        assert _live_context(2_000_000_000) is None

    def test_the_row_the_page_renders_is_the_live_query_row(
        self, live_session: Any
    ) -> None:
        """The context page's statement is the history's, narrowed by track."""
        context = _live_context(live_session)
        assert context is not None
        from spotify_ai.db.session import sync_engine

        with sync_engine.connect() as conn:
            newest = conn.execute(
                text(
                    """
                    SELECT lh.id FROM listening_history lh
                    WHERE lh.track_id = :track_id
                    ORDER BY lh.ts DESC, lh.id DESC LIMIT 1
                    """
                ),
                {"track_id": live_session},
            ).scalar()
        assert context.history[0].play_id == newest

    def test_the_history_statement_is_the_one_the_page_uses(self) -> None:
        """One projection for both surfaces: the columns match by construction."""
        sql = str(get_recent_plays(limit=1))
        for column in (
            "AS play_id",
            "AS observed_at",
            "AS track_id",
            "AS genre",
            "AS source",
            "AS spotify_uri",
        ):
            assert column in sql, column
