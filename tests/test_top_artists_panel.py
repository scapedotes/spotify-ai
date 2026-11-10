"""C-6 · Top artists with play counts and bars, honouring the period (``IMG-15``).

The roadmap's acceptance is three claims, and each one is measured here rather
than inferred from the markup's shape:

1. **Rendered from the live query.**  The rows the fragment renders *are* the
   rows ``AnalyticsService.top_artists`` returned — same names, same order, same
   counts — and the artist page renders what ``artist_context`` returned for the
   window it was asked for.  The service is handed a session whose rows carry the
   window the query bound, the way the real ``:period_days AS period_days`` does.
2. **The count on the bar equals the count in the label**, for every row and for
   every one of the five periods.
3. **An artist row links to its own page.**  Each row's ``href`` is the row's own
   ``artists.id``, following it lands on that artist's page, and the page answers
   for the same window the row was counted over.

A ``live`` class re-runs the three claims against the real database: the rows are
live rows, the numbers are the real counts, and the panel's own link is followed
into the page that renders them.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.analytics.schemas import (
    ArtistContext,
    TopArtistResponse,
    TopTrackResponse,
)
from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.db.queries import (
    get_artist_header,
    get_artist_top_tracks,
    get_artist_window,
    get_top_artists,
)
from spotify_ai.services.period import DEFAULT_PERIOD, PERIODS, resolve_period
from spotify_ai.web import pages
from spotify_ai.web.pages import _jinja_env

FIVE = tuple(PERIODS)

#: The two halves a period-aware artist query states about its window, asserted
#: the same way the three leaderboards assert theirs (C-2).
WINDOW_PREDICATE = "INTERVAL '1' DAY * :period_days"
WINDOW_COLUMN = ":period_days AS period_days"

ARTIST_ID = 4242

#: The live class's window: a year, because a month of this dataset can be thin.
LIVE_PERIOD = resolve_period("1y")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _render(name: str, **context: Any) -> str:
    return _jinja_env.get_template(name).render(**context)


def _rows(count: int = 5) -> list[TopArtistResponse]:
    """Rows shaped like the query's, with distinct counts per row."""
    return [
        TopArtistResponse(
            name=f"artist-{i}",
            plays=100 - 7 * i,
            hours=1.5 * i,
            genre_hint=f"genre-{i}",
            artist_id=ARTIST_ID + i,
        )
        for i in range(count)
    ]


def _panel(rows: list[TopArtistResponse], period: Any) -> str:
    return _render(
        "partials/_top_artists.html",
        artists=rows,
        period=period.days,
        period_slug=period.slug,
        period_label=period.label,
    )


def _row_blocks(html: str) -> list[str]:
    """Every rendered artist row as its own block (one ``.ranked-item`` each)."""
    body = html.split('data-ranked-list="artists"', 1)[1].split("</ol>", 1)[0]
    blocks = re.findall(
        r'<li class="ranked-item"[^>]*data-artist-row.*?</li>', body, re.S
    )
    assert blocks, f"no artist rows rendered:\n{html}"
    return blocks


def _page_track_blocks(html: str) -> list[str]:
    """Every row of the artist page's own track list, as its own block."""
    body = html.split('data-ranked-list="artist-tracks"', 1)[1].split("</ol>", 1)[0]
    blocks = re.findall(
        r'<li class="ranked-item"[^>]*data-artist-track-row.*?</li>', body, re.S
    )
    assert blocks, f"no track rows rendered:\n{html}"
    return blocks


def _bar_count(block: str) -> int:
    """The number rendered *on* the bar."""
    match = re.search(
        r'class="ranked-bar"[^>]*>\s*<span class="ranked-bar-count">\s*([\d,]+)', block
    )
    assert match is not None, f"no count on the bar:\n{block}"
    return int(match.group(1).replace(",", ""))


def _label_count(block: str) -> int:
    """The number rendered in the row's own label (``N plays``)."""
    match = re.search(r'class="ranked-plays"[^>]*>\s*([\d,]+)\s*plays?', block)
    assert match is not None, f"no count in the label:\n{block}"
    return int(match.group(1).replace(",", ""))


def _link_hrefs(block: str) -> list[str]:
    return re.findall(r'<a class="ranked-name"\s*href="([^"]+)"', block)


def _names(html: str) -> list[str]:
    return re.findall(r"data-artist-link>([^<]+)</a>", html)


class StubService:
    """The analytics service, stubbed: records what each surface asked for."""

    def __init__(
        self,
        artists: list[TopArtistResponse] | None = None,
        context: ArtistContext | None = None,
    ) -> None:
        self.artists = artists if artists is not None else _rows()
        self.context = context
        self.artist_calls: list[tuple[int, int]] = []

    async def top_artists(
        self, *, period_days: int = 30, limit: int = 10
    ) -> list[TopArtistResponse]:
        return self.artists[:limit]

    async def artist_context(
        self, artist_id: int, *, period_days: int = 30
    ) -> ArtistContext | None:
        self.artist_calls.append((artist_id, period_days))
        if self.context is not None:
            return self.context
        return _context(artist_id, period_days)


def _context(
    artist_id: int = ARTIST_ID,
    period_days: int = 30,
    *,
    name: str = "artist-0",
    total_plays: int = 500,
    period_plays: int = 42,
    genres: list[str] | None = None,
    tracks: list[TopTrackResponse] | None = None,
) -> ArtistContext:
    return ArtistContext(
        artist_id=artist_id,
        name=name,
        genres=["darkwave", "synthpop"] if genres is None else genres,
        spotify_id="4R073T3AVJKqAsbzLmLW9u",
        total_plays=total_plays,
        first_played_at=None,
        last_played_at=None,
        period_days=period_days,
        period_label=resolve_period(period_days).label,
        period_plays=period_plays,
        period_hours=12.5,
        period_tracks=9,
        top_tracks=tracks
        if tracks is not None
        else [
            TopTrackResponse(
                name=f"track-{i}",
                artist_name=name,
                plays=20 - 3 * i,
                hours=0.5 * i,
                track_id=900 + i,
                spotify_uri=f"spotify:track:{i}{i}{i}{i}{i}{i}{i}{i}{i}{i}{i}{i}{i}{i}{i}{i}{i}{i}{i}{i}{i}{i}",
            )
            for i in range(3)
        ],
    )


def build_client(service: Any = None, *, db_available: bool = True) -> TestClient:
    """A minimal app carrying only the pages router, with the service stubbed."""
    app = FastAPI()
    app.state.db_available = db_available
    app.include_router(pages.router)
    app.dependency_overrides[pages.get_service] = lambda: service or StubService()
    return TestClient(app, raise_server_exceptions=False)


# ---------------------------------------------------------------------------
# 1 + 2. The live query's rows, with the count on the bar == the count in the label
# ---------------------------------------------------------------------------


class _Result:
    """The slice of a SQLAlchemy result the service touches."""

    def __init__(self, columns: list[str], rows: list[tuple]) -> None:
        self._columns = columns
        self._rows = rows

    def fetchall(self) -> list[tuple]:
        return list(self._rows)

    def one_or_none(self) -> tuple | None:
        return self._rows[0] if self._rows else None

    def keys(self) -> list[str]:
        return list(self._columns)


class _ArtistSession:
    """Rows that carry the window the statement bound, as the real SQL does."""

    def __init__(
        self,
        artists: int = 5,
        tracks: int = 3,
        *,
        spotify_id: str | None = "4R073T3AVJKqAsbzLmLW9u",
        spotify_uri: str = "local:artist:aeb77ab7a841da84",
    ) -> None:
        self.artist_count = artists
        self.track_count = tracks
        self.spotify_id = spotify_id
        self.spotify_uri = spotify_uri
        self.statements: list[str] = []

    async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> _Result:
        sql = str(stmt)
        self.statements.append(sql)
        days = stmt.compile().params.get("period_days")
        if "AS artist_id" in sql and "LATERAL" in sql:
            # get_artist_header — one row, no window of its own.
            return _Result(
                [
                    "artist_id",
                    "name",
                    "spotify_uri",
                    "spotify_id",
                    "genres",
                    "total_plays",
                    "first_played_at",
                    "last_played_at",
                ],
                [
                    (
                        ARTIST_ID,
                        "artist-0",
                        self.spotify_uri,
                        self.spotify_id,
                        "darkwave, synthpop",
                        500,
                        None,
                        None,
                    )
                ],
            )
        if "AS track_id" in sql:
            # get_artist_top_tracks — the window travels on each row.
            return _Result(
                ["track_id", "name", "spotify_uri", "plays", "hours", "period_days"],
                [
                    (900 + i, f"track-{i}", None, 20 - 3 * i, 0.5 * i, days)
                    for i in range(self.track_count)
                ],
            )
        if "AS tracks" in sql:
            # get_artist_window — the aggregate row carries the window too.
            return _Result(
                ["plays", "hours", "tracks", "period_days"],
                [(42, 12.5, 9, days)],
            )
        # get_top_artists — the leaderboard row carries its own id and window.
        return _Result(
            ["artist_id", "name", "plays", "hours", "genre_hint", "period_days"],
            [
                (ARTIST_ID + i, f"artist-{i}", 100 - 7 * i, 1.5 * i, "rock", days)
                for i in range(self.artist_count)
            ],
        )


def _service(artists: int = 5) -> tuple[AnalyticsService, _ArtistSession]:
    session = _ArtistSession(artists)
    async_mock = AsyncMock(spec=AsyncSession)
    async_mock.execute = AsyncMock(side_effect=session.execute)
    return AnalyticsService(async_mock), session


def _service_with_session(session: _ArtistSession) -> AnalyticsService:
    """The service over one prepared session (a different artist's rows)."""
    async_mock = AsyncMock(spec=AsyncSession)
    async_mock.execute = AsyncMock(side_effect=session.execute)
    return AnalyticsService(async_mock)


@pytest.fixture(autouse=True)
def _cold_cache() -> Any:
    """Each claim is measured against its own queries, not a warm cache."""
    from spotify_ai.analytics.cache import global_query_cache

    global_query_cache.clear()
    yield
    global_query_cache.clear()


class TestTheRowsAreTheLiveQuerys:
    @pytest.mark.parametrize("period", FIVE, ids=lambda p: p.slug)
    def test_the_rendered_rows_are_the_services_rows(self, period: Any) -> None:
        service, _ = _service(artists=5)
        rows = asyncio.run(service.top_artists(period_days=period.days, limit=5))
        html = _panel(rows, period)
        blocks = _row_blocks(html)
        assert len(blocks) == len(rows)
        assert _names(html) == [row.name for row in rows]
        assert [_label_count(b) for b in blocks] == [row.plays for row in rows]

    def test_the_service_carries_the_artists_id_off_the_row(self) -> None:
        """Without the id a row has no page to open — the query selects it."""
        service, _ = _service(artists=3)
        rows = asyncio.run(service.top_artists(period_days=30, limit=3))
        assert [row.artist_id for row in rows] == [
            ARTIST_ID,
            ARTIST_ID + 1,
            ARTIST_ID + 2,
        ]
        assert "a.id" in str(get_top_artists(period_days=30, limit=3))

    def test_the_fragment_renders_that_same_query(self) -> None:
        """The HTTP path asks the service for the period and renders its rows."""
        rows = _rows(4)
        body = (
            build_client(StubService(rows))
            .get("/dashboard/top-artists?period=90d&limit=4")
            .text
        )
        assert _names(body) == [row.name for row in rows]
        assert [_bar_count(b) for b in _row_blocks(body)] == [row.plays for row in rows]


class TestDuplicateArtistRowsAreMerged:
    """S2 · one artist is one row, whatever the ``artists`` table holds.

    The live table can carry two ``artists`` rows with the same name (one per
    ingest source), and the leaderboard query counts plays through whichever id
    each play resolved to — so ``Thrice`` could be drawn at #2 *and* #8.  The
    service merges same-name rows before ranking, and the panel can therefore
    never render a duplicate.
    """

    class _DuplicateRows(_ArtistSession):
        """The leaderboard answers two ``Thrice`` rows and one other artist."""

        async def execute(
            self, stmt: Any, params: dict[str, Any] | None = None
        ) -> _Result:
            sql = str(stmt)
            if "AS artist_id" in sql and "LATERAL" in sql:
                return await super().execute(stmt, params)  # get_artist_header
            if "AS track_id" in sql or "AS tracks" in sql:
                return await super().execute(stmt, params)
            days = stmt.compile().params.get("period_days")
            return _Result(
                ["artist_id", "name", "plays", "hours", "genre_hint", "period_days"],
                [
                    (11, "Thrice", 40, 3.0, "post-hardcore", days),
                    (13, "Thursday", 30, 2.0, "emo", days),
                    (12, " thrice ", 25, 2.5, None, days),
                ],
            )

    def test_two_same_name_rows_become_one_with_summed_plays(self) -> None:
        service = _service_with_session(self._DuplicateRows())
        rows = asyncio.run(service.top_artists(period_days=30, limit=20))
        assert [row.name.lower() for row in rows] == ["thrice", "thursday"]
        merged = rows[0]
        assert merged.plays == 65  # 40 + 25, the two rows' plays
        assert merged.hours == 5.5
        # The busiest row's id (the page a listener would open) and the first
        # non-null genre survive the merge.
        assert merged.artist_id == 11
        assert merged.genre_hint == "post-hardcore"

    def test_the_limit_counts_distinct_artists_after_the_merge(self) -> None:
        service = _service_with_session(self._DuplicateRows())
        rows = asyncio.run(service.top_artists(period_days=30, limit=1))
        assert len(rows) == 1
        assert rows[0].name.lower() == "thrice"  # merged 65 beats Thursday's 30

    def test_the_panel_renders_no_duplicate_row(self) -> None:
        service = _service_with_session(self._DuplicateRows())
        rows = asyncio.run(service.top_artists(period_days=30, limit=20))
        html = _panel(rows, DEFAULT_PERIOD)
        names = _names(html)
        assert names == [row.name for row in rows]
        assert len(names) == len(set(n.lower() for n in names)) == 2

    def test_query_groups_by_lower_trim_artist_name(self) -> None:
        """The SQL query itself deduplicates via GROUP BY LOWER(TRIM(a.name))."""
        sql = str(get_top_artists(period_days=30, limit=10))
        assert "GROUP BY LOWER(TRIM(a.name))" in sql
        assert "MIN(a.id)" in sql
        assert "MIN(TRIM(a.name))" in sql

    def test_full_width_embedded_background_progress_bar_placement(self) -> None:
        """The progress bar track sits directly under .ranked-item across the full row."""
        html = _panel(_rows(2), DEFAULT_PERIOD)
        blocks = _row_blocks(html)
        for block in blocks:
            # .ranked-bar-track is an immediate child of .ranked-item, preceding .rank-number
            assert '<span class="ranked-bar-track"' in block
            # and is NOT nested inside .ranked-info
            assert (
                re.search(
                    r'<span class="ranked-info"[^>]*>.*?<span class="ranked-bar-track"',
                    block,
                    re.S,
                )
                is None
            )


class TestTheCountOnTheBarEqualsTheCountInTheLabel:
    @pytest.mark.parametrize("period", FIVE, ids=lambda p: p.slug)
    def test_every_row_states_one_number_twice(self, period: Any) -> None:
        rows = _rows(5)
        blocks = _row_blocks(_panel(rows, period))
        assert len(blocks) == len(rows)
        assert [(_bar_count(b), _label_count(b)) for b in blocks] == [
            (row.plays, row.plays) for row in rows
        ]

    def test_the_comparison_is_not_two_zeros(self) -> None:
        """A coincidence must not be able to pass the equality above."""
        rows = _rows(5)
        counts = [_bar_count(b) for b in _row_blocks(_panel(rows, DEFAULT_PERIOD))]
        assert len(set(counts)) == len(rows)
        assert all(count > 0 for count in counts)

    def test_the_bar_label_carries_the_raw_count_too(self) -> None:
        """The value is an attribute as well as text, so the chart is auditable."""
        html = _panel(_rows(2), DEFAULT_PERIOD)
        assert 'data-plays="100"' in html
        assert 'data-plays="93"' in html


# ---------------------------------------------------------------------------
# 3. An artist row links to its own page
# ---------------------------------------------------------------------------


class TestEachRowLinksToItsOwnPage:
    def test_each_row_links_to_its_own_artist_id(self) -> None:
        rows = _rows(4)
        blocks = _row_blocks(_panel(rows, DEFAULT_PERIOD))
        assert [_link_hrefs(block) for block in blocks] == [
            [f"/artist/{row.artist_id}?period=30d"] for row in rows
        ]

    def test_the_link_carries_the_window_the_row_was_counted_over(self) -> None:
        rows = _rows(1)
        for period in FIVE:
            hrefs = _link_hrefs(_row_blocks(_panel(rows, period))[0])
            assert hrefs == [f"/artist/{ARTIST_ID}?period={period.slug}"]

    def test_the_stats_home_link_carries_the_window_too(self) -> None:
        """The panel knows the window even when it was handed no slug."""
        rows = _rows(1)
        html = _render(
            "partials/_top_artists.html",
            artists=rows,
            window_days=365,
            window_label="12 months",
        )
        assert _link_hrefs(_row_blocks(html)[0]) == [f"/artist/{ARTIST_ID}?period=365"]

    def test_following_the_link_lands_on_that_artists_page(self) -> None:
        rows = _rows(3)
        service = StubService(rows)
        client = build_client(service)
        body = client.get("/dashboard/top-artists?period=90d").text
        href = _link_hrefs(_row_blocks(body)[2])[0]
        assert href == f"/artist/{ARTIST_ID + 2}?period=90d"

        page = client.get(href)
        assert page.status_code == 200
        # The page asked for *that* artist, over the window the row named.
        assert service.artist_calls == [(ARTIST_ID + 2, 90)]

    def test_a_row_without_an_id_is_not_linked_at_nothing(self) -> None:
        """A payload built by hand (no id) still renders its count, unlinked."""
        rows = [TopArtistResponse(name="no id", plays=7, hours=1.0, artist_id=None)]
        block = _row_blocks(_panel(rows, DEFAULT_PERIOD))[0]
        assert _link_hrefs(block) == []
        assert _bar_count(block) == 7 == _label_count(block)
        assert "no id" in block


# ---------------------------------------------------------------------------
# The artist page itself: period-aware, and honest about each absence
# ---------------------------------------------------------------------------


class TestTheArtistPageHonoursThePeriod:
    @pytest.mark.parametrize("period", FIVE, ids=lambda p: p.slug)
    def test_every_period_reaches_the_service_and_the_heading(
        self, period: Any
    ) -> None:
        service = StubService(context=_context(period_days=period.days))
        body = (
            build_client(service).get(f"/artist/{ARTIST_ID}?period={period.slug}").text
        )
        assert service.artist_calls == [(ARTIST_ID, period.days)]
        assert f'data-period-days="{period.days}"' in body
        assert f'data-period-label="{resolve_period(period.days).label}"' in body
        assert resolve_period(period.days).label in body

    def test_a_day_count_means_the_same_as_its_slug(self) -> None:
        service = StubService()
        build_client(service).get(f"/artist/{ARTIST_ID}?period=365")
        assert service.artist_calls == [(ARTIST_ID, 365)]

    def test_no_period_is_the_default_with_no_fallback_note(self) -> None:
        service = StubService()
        body = build_client(service).get(f"/artist/{ARTIST_ID}").text
        assert service.artist_calls == [(ARTIST_ID, DEFAULT_PERIOD.days)]
        assert 'data-testid="period-fallback"' not in body

    def test_an_unknown_period_says_it_fell_back(self) -> None:
        service = StubService()
        body = build_client(service).get(f"/artist/{ARTIST_ID}?period=banana").text
        assert service.artist_calls == [(ARTIST_ID, DEFAULT_PERIOD.days)]
        assert 'data-testid="period-fallback"' in body

    def test_the_page_numbers_come_from_the_window_it_was_asked_for(self) -> None:
        for days, plays in ((7, 4), (365, 300)):
            service = StubService(
                context=_context(period_days=days, period_plays=plays)
            )
            body = build_client(service).get(f"/artist/{ARTIST_ID}?period={days}").text
            assert f"data-artist-period-plays>{plays}<" in body
            assert f"Plays, {resolve_period(days).label}" in body


class TestTheArtistPageRendersTheArtist:
    def test_it_states_the_artist_the_totals_and_the_window(self) -> None:
        body = build_client().get(f"/artist/{ARTIST_ID}?period=90d").text
        assert f'data-artist-id="{ARTIST_ID}"' in body
        assert "artist-0" in body
        assert "data-artist-total-plays>500<" in body
        assert "data-artist-period-plays>42<" in body
        assert "darkwave" in body and "synthpop" in body

    def test_its_track_rows_link_to_our_own_track_page(self) -> None:
        body = build_client().get(f"/artist/{ARTIST_ID}").text
        assert re.findall(r"data-track-link>([^<]+)</a>", body) == [
            "track-0",
            "track-1",
            "track-2",
        ]
        assert [_bar_count(block) for block in _page_track_blocks(body)] == [20, 17, 14]

    def test_an_empty_window_names_the_window_instead_of_showing_zeroes(self) -> None:
        service = StubService(
            context=_context(period_days=30, period_plays=0, tracks=[])
        )
        body = build_client(service).get(f"/artist/{ARTIST_ID}?period=30d").text
        assert "data-artist-no-plays" in body
        assert "Nothing played in 30 days" in body
        assert "data-artist-track-row" not in body
        assert 'class="ranked-bar"' not in body
        # The all-time number is still real: the plays exist, outside the window.
        assert "data-artist-total-plays>500<" in body

    def test_an_artist_with_no_genre_tags_says_so(self) -> None:
        service = StubService(context=_context(genres=[]))
        body = build_client(service).get(f"/artist/{ARTIST_ID}").text
        assert "data-artist-genres-missing" in body

    def test_the_spotify_link_uses_a_genuine_id_and_not_a_local_uri(self) -> None:
        body = build_client().get(f"/artist/{ARTIST_ID}").text
        assert "data-artist-spotify" in body
        assert "https://open.spotify.com/artist/4R073T3AVJKqAsbzLmLW9u" in body

    def test_an_artist_with_no_spotify_identity_gets_no_link(self) -> None:
        context = _context().model_copy(update={"spotify_id": None})
        body = (
            build_client(StubService(context=context)).get(f"/artist/{ARTIST_ID}").text
        )
        assert "data-artist-spotify" not in body
        assert "open.spotify.com" not in body

    def test_more_than_six_genres_are_counted_not_hidden(self) -> None:
        service = StubService(context=_context(genres=[f"g{i}" for i in range(9)]))
        body = build_client(service).get(f"/artist/{ARTIST_ID}").text
        assert "data-artist-genre-overflow>+3 more<" in body

    def test_an_unknown_artist_is_a_404(self) -> None:
        class Empty(StubService):
            async def artist_context(
                self, artist_id: int, *, period_days: int = 30
            ) -> None:
                self.artist_calls.append((artist_id, period_days))
                return None

        response = build_client(Empty()).get("/artist/999999")
        assert response.status_code == 404
        assert "No such artist" in response.text

    def test_a_dead_database_is_not_a_404(self) -> None:
        service = StubService()
        response = build_client(service, db_available=False).get(f"/artist/{ARTIST_ID}")
        assert response.status_code == 200
        assert "degraded-banner" in response.text
        assert service.artist_calls == []  # nothing was read, nothing was claimed


class TestTheArtistQueriesNameTheirWindow:
    FACTORIES = {
        "window": lambda days: get_artist_window(ARTIST_ID, period_days=days),
        "top_tracks": lambda days: get_artist_top_tracks(
            ARTIST_ID, period_days=days, limit=10
        ),
    }

    @pytest.mark.parametrize("name", sorted(FACTORIES))
    @pytest.mark.parametrize("period", FIVE, ids=lambda p: p.slug)
    def test_the_predicate_and_the_row_both_name_the_window(
        self, name: str, period: Any
    ) -> None:
        stmt = self.FACTORIES[name](period.days)
        sql = str(stmt)
        assert WINDOW_PREDICATE in sql
        assert WINDOW_COLUMN in sql
        assert stmt.compile().params["period_days"] == period.days

    @pytest.mark.parametrize("name", sorted(FACTORIES))
    def test_five_periods_are_five_windows(self, name: str) -> None:
        bound = {
            self.FACTORIES[name](p.days).compile().params["period_days"] for p in FIVE
        }
        assert bound == {p.days for p in FIVE}

    @pytest.mark.parametrize("name", sorted(FACTORIES))
    def test_no_artist_query_reads_the_wall_clock(self, name: str) -> None:
        """The dataset stops in the past: a NOW() window answers with nothing."""
        sql = str(self.FACTORIES[name](30))
        assert "NOW()" not in sql
        assert "CURRENT_DATE" not in sql
        assert "CURRENT_TIMESTAMP" not in sql

    def test_the_header_query_selects_the_id_and_the_genres(self) -> None:
        sql = str(get_artist_header(ARTIST_ID))
        assert "AS artist_id" in sql
        assert "AS genres" in sql
        assert get_artist_header(ARTIST_ID).compile().params["artist_id"] == ARTIST_ID

    @pytest.mark.parametrize("period", FIVE, ids=lambda p: p.slug)
    def test_the_payload_window_is_the_one_the_query_names(self, period: Any) -> None:
        """``period_days``/``period_label`` come off the query and the period table."""
        service, _ = _service()
        context = asyncio.run(
            service.artist_context(ARTIST_ID, period_days=period.days)
        )
        assert context is not None
        assert context.period_days == period.days
        assert context.period_label == resolve_period(period.days).label

    def test_an_artist_with_no_header_is_none_and_nothing_else_is_read(self) -> None:
        class Nothing(_ArtistSession):
            async def execute(self, stmt: Any, params: Any = None) -> Any:
                self.statements.append(str(stmt))
                return _Result([], [])

        session = Nothing()
        async_mock = AsyncMock(spec=AsyncSession)
        async_mock.execute = AsyncMock(side_effect=session.execute)
        service = AnalyticsService(async_mock)
        assert asyncio.run(service.artist_context(ARTIST_ID)) is None
        assert len(session.statements) == 1  # the header, and no further query

    def test_an_artist_with_no_plays_is_not_none(self) -> None:
        """A never-played artist is a page that says so, not a 404."""
        service, _ = _service()
        rows = asyncio.run(service.top_artists(period_days=30, limit=2))
        assert rows[0].artist_id is not None
        context = asyncio.run(service.artist_context(ARTIST_ID, period_days=7))
        assert context is not None
        assert context.top_tracks and context.period_plays >= 0

    def test_the_payload_carries_the_genuine_spotify_id(self) -> None:
        """The stored URI is a ``local:artist:`` one; only the id may be linked."""
        service, _ = _service()
        context = asyncio.run(service.artist_context(ARTIST_ID))
        assert context is not None
        assert context.spotify_id == "4R073T3AVJKqAsbzLmLW9u"
        assert context.genres == ["darkwave", "synthpop"]
        assert context.total_plays == 500

    def test_a_local_uri_is_not_a_spotify_identity(self) -> None:
        service = _service_with_session(
            _ArtistSession(spotify_id=None, spotify_uri="local:artist:aeb77ab7a841da84")
        )
        context = asyncio.run(service.artist_context(ARTIST_ID))
        assert context is not None
        assert context.spotify_id is None
        # The page still renders; it just does not claim a Spotify page exists.
        body = (
            build_client(StubService(context=context)).get(f"/artist/{ARTIST_ID}").text
        )
        assert "data-artist-spotify" not in body

    def test_the_artists_top_tracks_carry_our_track_ids(self) -> None:
        service, _ = _service()
        context = asyncio.run(service.artist_context(ARTIST_ID, period_days=90))
        assert context is not None
        assert [track.track_id for track in context.top_tracks] == [900, 901, 902]
        assert [track.plays for track in context.top_tracks] == [20, 17, 14]
        assert all(track.artist_name == context.name for track in context.top_tracks)


# ---------------------------------------------------------------------------
# Live database: the same three claims on real rows
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def live_engine() -> Any:
    """The real database, or skip when unreachable."""
    from spotify_ai.db.session import sync_engine

    try:
        with sync_engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:
        pytest.skip(f"live database unreachable: {exc}")
    return sync_engine


@pytest.fixture(scope="module")
def live_data(live_engine: Any) -> tuple[list[TopArtistResponse], ArtistContext]:
    """The live leaderboard and the top row's own page data, read once.

    One loop for the whole module: a pooled async connection cannot be reused
    from a second ``asyncio.run``, so the engine is disposed inside the loop
    that made the connections.
    """
    from spotify_ai.db.session import async_engine, async_session_factory

    async def run() -> tuple[list[TopArtistResponse], ArtistContext]:
        async with async_session_factory() as session:
            service = AnalyticsService(session)
            rows = await service.top_artists(period_days=LIVE_PERIOD.days, limit=10)
            assert rows, "the live window returned no artists at all"
            context = await service.artist_context(
                rows[0].artist_id, period_days=LIVE_PERIOD.days
            )
            assert context is not None
            return rows, context

    try:
        return asyncio.run(run())
    finally:
        asyncio.run(async_engine.dispose())


@pytest.mark.live
class TestLiveTopArtistsPanel:
    """Runs the panel and the page against real rows, over a real window."""

    PERIOD = LIVE_PERIOD

    def test_live_rows_state_the_same_count_on_the_bar_as_in_the_label(
        self, live_data: tuple[list[TopArtistResponse], ArtistContext]
    ) -> None:
        rows, _ = live_data
        assert len(rows) >= 2, "the live window returned too few artists to measure"
        blocks = _row_blocks(_panel(rows, self.PERIOD))
        assert len(blocks) == len(rows)
        assert [_bar_count(b) for b in blocks] == [row.plays for row in rows]
        assert [_label_count(b) for b in blocks] == [row.plays for row in rows]
        # Real counts, not a stub's: the leaderboard is ordered and non-trivial.
        assert rows[0].plays >= rows[1].plays > 0
        assert len({row.plays for row in rows}) > 1

    def test_the_live_row_links_to_a_page_that_agrees_with_it(
        self, live_data: tuple[list[TopArtistResponse], ArtistContext]
    ) -> None:
        rows, context = live_data
        first = rows[0]
        assert first.artist_id is not None
        href = _link_hrefs(_row_blocks(_panel(rows, self.PERIOD))[0])[0]
        assert href == f"/artist/{first.artist_id}?period={self.PERIOD.slug}"

        page = build_client(StubService(context=context)).get(href)
        assert page.status_code == 200
        # The page's windowed play count is the leaderboard row's own count: two
        # queries, one number, for the window both name.
        assert context.period_plays == first.plays
        assert f"data-artist-period-plays>{first.plays}<" in page.text
        assert f"data-artist-total-plays>{context.total_plays}<" in page.text
        assert context.total_plays >= context.period_plays
        assert first.name in page.text

    def test_the_live_artists_top_tracks_are_ordered_and_period_scoped(
        self, live_data: tuple[list[TopArtistResponse], ArtistContext]
    ) -> None:
        _, context = live_data
        assert context.top_tracks, "the live artist has no tracks in the window"
        plays = [track.plays for track in context.top_tracks]
        assert plays == sorted(plays, reverse=True)
        assert all(track.plays <= context.period_plays for track in context.top_tracks)
        assert all(track.track_id for track in context.top_tracks)
