"""C-11 · the time machine: *"this week in 2013"*, anniversaries, rediscovery.

Roadmap acceptance — *"A dated view shows what was played on/around that date
with a rediscovery list; a test drives a fixture date and asserts the window"* —
split into the classes below, one claim each:

1. :class:`TestTheWindowIsOnOrAroundTheDate` — what "on/around that date" *is*:
   the inclusive bounds, the seven-day default, and the 29 February clamp the SQL
   and Python both apply.
2. :class:`TestTheFixtureDateDrivesTheWindow` — the fixture date driven through
   the real service: **2013-06-15 ± 3 must be 12–18 June 2013**, in the model the
   page renders *and* in the parameters bound into the SQL that produced it, for
   every year the history covers.
3. :class:`TestTheDatedView` — the same fixture date through the rendered HTML:
   the year card states the window it counted and the plays it contains, and the
   rediscovery queue is beside it.
4. :class:`TestAnchoredOnTheDataNotTheClock` — the window is measured from the
   newest play in the data, never from ``CURRENT_DATE`` (KI-006): this dataset
   stops in the past, so a wall-clock anchor would answer an empty page.
5. :class:`TestTimeMachineLiveDatabase` — the same assertions against Cloud SQL,
   including that every play returned really falls inside the window its year
   row states.
"""

import asyncio
import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from spotify_ai.analytics.schemas import (
    AnniversaryYear,
    PlaybackHistoryRow,
    RediscoveryTrack,
    TimeMachine,
)
from spotify_ai.analytics.service import (
    AnalyticsService,
    _anniversary_date,
    _years_before,
    _years_between,
    anniversary_window,
    window_label,
)
from spotify_ai.analytics.telemetry import global_telemetry
from spotify_ai.db import queries
from spotify_ai.db.queries import (
    ANNIVERSARY_PLAYS_PER_YEAR,
    REDISCOVERY_LIMIT_DEFAULT,
    REDISCOVERY_YEARS_DEFAULT,
    TIME_MACHINE_WINDOW_DEFAULT,
    TIME_MACHINE_WINDOW_MAX,
    get_anniversary_plays,
    get_anniversary_windows,
    get_data_anchor,
    get_rediscovery_queue,
)
from spotify_ai.web import pages

#: A fixed instant and the data anchor it is meant for, so every relative phrase
#: in these tests is deterministic rather than racing the wall clock.
NOW = datetime(2026, 9, 28, 12, 0, tzinfo=UTC)
ANCHOR = date(2026, 9, 28)

#: The rediscovery threshold the service derives the cutoff with, named here so
#: the assertion and the query read the same number.
RECOVERY_YEARS = 5

#: The fixture date the acceptance criterion drives: 15 June 2013, ± 3 days.
FIXTURE = date(2013, 6, 15)
FIXTURE_START = date(2013, 6, 12)
FIXTURE_END = date(2013, 6, 18)

#: The columns each C-11 read projects, in order — the fixture rows below are
#: tuples in exactly this order, as the service reads them by key.
WINDOW_COLUMNS = (
    "year",
    "window_start",
    "window_end",
    "plays",
    "hours",
    "distinct_tracks",
)
PLAY_COLUMNS = (
    "anniversary_year",
    "play_id",
    "observed_at",
    "ms_played",
    "skipped",
    "source",
    "platform",
    "track_id",
    "name",
    "artist_name",
    "spotify_uri",
    "duration_ms",
    "genre",
    "year_rank",
)
REDISCOVERY_COLUMNS = (
    "track_id",
    "name",
    "artist_name",
    "genre",
    "spotify_uri",
    "last_played_at",
    "total_plays",
)

#: The three year rows the stub answers with: the fixture year, one year whose
#: window is empty, and one behind it.
YEAR_ROWS = [
    (2014, date(2014, 6, 12), date(2014, 6, 18), 0, Decimal("0"), 0),
    (2013, FIXTURE_START, FIXTURE_END, 2, Decimal("0.5"), 2),
    (2012, date(2012, 6, 12), date(2012, 6, 18), 1, Decimal("0.25"), 1),
]

#: Two plays inside the fixture window (newest first, the order the SQL hands
#: them over) and one in the year behind it.
PLAY_ROWS = [
    (
        2013,
        9001,
        datetime(2013, 6, 15, 20, 0, tzinfo=UTC),
        240_000,
        False,
        "spotify_api_sync",
        "spotify",
        501,
        "Alpha",
        "Artist A",
        "spotify:track:aaaaaaaaaaaaaaaaaaaaaa",
        240_000,
        "emo",
        1,
    ),
    (
        2013,
        9002,
        datetime(2013, 6, 12, 9, 0, tzinfo=UTC),
        180_000,
        False,
        "spotify_api_sync",
        "spotify",
        502,
        "Beta",
        "Artist B",
        "spotify:track:bbbbbbbbbbbbbbbbbbbbbb",
        180_000,
        "shoegaze",
        2,
    ),
    (
        2012,
        8001,
        datetime(2012, 6, 17, 9, 0, tzinfo=UTC),
        150_000,
        True,
        "import",
        "web",
        503,
        "Gamma",
        "Artist C",
        None,
        150_000,
        None,
        1,
    ),
]

#: The queue: the longest-abandoned track first, as the query orders it.
REDISCOVERY_ROWS = [
    (
        601,
        "Old One",
        "Artist X",
        "trip hop",
        "spotify:track:cccccccccccccccccccccc",
        datetime(2009, 2, 17, 16, 41, 24, tzinfo=UTC),
        1,
    ),
    (
        602,
        "Old Two",
        "Artist Y",
        None,
        None,
        datetime(2010, 5, 2, 10, 0, tzinfo=UTC),
        12,
    ),
]


# ---------------------------------------------------------------------------
# A session that answers C-11's three reads from fixture rows
# ---------------------------------------------------------------------------


class _Result:
    """The slice of a SQLAlchemy ``Result`` the service reads."""

    def __init__(self, keys: tuple[str, ...], rows: list[tuple[Any, ...]]) -> None:
        self._keys = list(keys)
        self._rows = rows

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._rows

    def keys(self) -> list[str]:
        return self._keys

    def one_or_none(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None


class _TimeMachineSession:
    """Answers C-11's three reads from fixture rows, and records every bind.

    A statement is identified by a column *only that query* projects
    (``distinct_tracks`` for the year rows, ``anniversary_year`` for the plays,
    ``total_plays`` for the queue), so the stub cannot answer one read with
    another's rows.  Every call's bound parameters are kept, which is how a test
    shows the fixture date really reached the SQL instead of only the model built
    on top of it.
    """

    def __init__(
        self,
        *,
        years: list[tuple[Any, ...]] | None = None,
        plays: list[tuple[Any, ...]] | None = None,
        rediscovery: list[tuple[Any, ...]] | None = None,
        data_anchor: date | None = None,
    ) -> None:
        self.years = YEAR_ROWS if years is None else years
        self.plays = PLAY_ROWS if plays is None else plays
        self.rediscovery = REDISCOVERY_ROWS if rediscovery is None else rediscovery
        self.data_anchor = data_anchor
        self.calls: list[dict[str, Any]] = []

    @property
    def window_calls(self) -> list[dict[str, Any]]:
        return [call for call in self.calls if "distinct_tracks" in call["sql"]]

    @property
    def play_calls(self) -> list[dict[str, Any]]:
        return [call for call in self.calls if "anniversary_year" in call["sql"]]

    @property
    def rediscovery_calls(self) -> list[dict[str, Any]]:
        return [call for call in self.calls if "total_plays" in call["sql"]]

    @property
    def anchor_calls(self) -> list[dict[str, Any]]:
        return [call for call in self.calls if "data_anchor" in call["sql"]]

    async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> _Result:
        sql = str(stmt)
        self.calls.append({"sql": sql, **dict(stmt.compile().params)})
        if "distinct_tracks" in sql:
            return _Result(WINDOW_COLUMNS, self.years)
        if "anniversary_year" in sql:
            return _Result(PLAY_COLUMNS, self.plays)
        if "total_plays" in sql:
            return _Result(REDISCOVERY_COLUMNS, self.rediscovery)
        return _Result(("data_anchor",), [(self.data_anchor,)])


def _service(
    session: _TimeMachineSession, anchor: date | None = ANCHOR
) -> AnalyticsService:
    """The real service over the fixture session, with the data anchor pinned."""
    mock = AsyncMock(spec=AsyncSession)
    mock.execute = AsyncMock(side_effect=session.execute)
    return AnalyticsService(mock, data_anchor_date=anchor)


def _machine(
    session: _TimeMachineSession,
    *,
    on: date | None = FIXTURE,
    anchor: date | None = ANCHOR,
    **kwargs: Any,
) -> TimeMachine:
    return asyncio.run(_service(session, anchor).time_machine(on=on, now=NOW, **kwargs))


def _client(service: Any, *, db_available: bool = True) -> TestClient:
    app = FastAPI()
    app.state.db_available = db_available
    app.include_router(pages.router)
    app.dependency_overrides[pages.get_service] = lambda: service
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture(autouse=True)
def _leave_the_global_telemetry_as_it_was_found() -> Any:
    """Restore the process-wide DB counters every read here accumulates into.

    ``AnalyticsService`` records each read through ``global_telemetry`` — a
    module-level tracker, not a per-test one — and the live reads below are real
    queries over seventeen years of history, which can cross the 200 ms
    slow-query line.  ``tests/test_analytics_service.py`` asserts that counter is
    exactly ``0`` after a *mocked*, instant query, so a real read leaking into it
    fails that test whenever this file happens to run first.  A test that
    perturbs a global restores it; the alternative is an order-dependent suite.
    """
    db = global_telemetry.db
    before = (db.total_queries, db.total_duration_ms, db.slow_queries_count)
    yield
    db.total_queries, db.total_duration_ms, db.slow_queries_count = before


# ---------------------------------------------------------------------------
# 1. What "on/around that date" is
# ---------------------------------------------------------------------------


class TestTheWindowIsOnOrAroundTheDate:
    """The window itself: inclusive bounds, the default week, the leap clamp."""

    def test_the_default_window_is_the_week_around_the_date(self) -> None:
        """±3 days, so a 28 Sep anchor reads "this *week*", not "this one day"."""
        start, end = anniversary_window(ANCHOR, TIME_MACHINE_WINDOW_DEFAULT)
        assert (start, end) == (date(2026, 9, 25), date(2026, 10, 1))

    def test_the_fixture_date_has_the_window_the_acceptance_names(self) -> None:
        """The criterion's own fixture: 15 June 2013 ± 3 → 12–18 June 2013."""
        assert anniversary_window(FIXTURE, 3) == (FIXTURE_START, FIXTURE_END)

    @pytest.mark.parametrize("days", [0, 1, 7, TIME_MACHINE_WINDOW_MAX])
    def test_both_ends_are_inclusive_and_symmetric(self, days: int) -> None:
        start, end = anniversary_window(FIXTURE, days)
        assert start == FIXTURE - timedelta(days=days)
        assert end == FIXTURE + timedelta(days=days)
        assert (end - start).days == 2 * days

    def test_a_negative_window_collapses_to_the_day_itself(self) -> None:
        """A hand-edited ``window_days=-5`` is the day, not a reversed range."""
        assert anniversary_window(FIXTURE, -5) == (FIXTURE, FIXTURE)

    def test_the_window_is_stated_in_words(self) -> None:
        assert window_label(FIXTURE_START, FIXTURE_END) == "12 Jun – 18 Jun"
        # Across a month boundary both ends name their own month: "25 Sep – 1 Oct"
        # is a week, "25 – 1 Sep" is not a phrase anybody can read.
        assert window_label(date(2026, 9, 25), date(2026, 10, 1)) == "25 Sep – 1 Oct"

    def test_29_february_is_clamped_to_the_28th_in_common_years(self) -> None:
        """Every year gets a window, so no year can 500 the view."""
        assert _anniversary_date(2024, 2, 29) == date(2024, 2, 29)
        assert _anniversary_date(2023, 2, 29) == date(2023, 2, 28)
        assert anniversary_window(date(2024, 2, 29), 1) == (
            date(2024, 2, 28),
            date(2024, 3, 1),
        )

    def test_years_before_clamps_29_february_too(self) -> None:
        assert _years_before(date(2026, 9, 28), 5) == date(2021, 9, 28)
        assert _years_before(date(2024, 2, 29), 4) == date(2020, 2, 29)
        assert _years_before(date(2024, 2, 29), 3) == date(2021, 2, 28)

    @pytest.mark.parametrize(
        ("earlier", "later", "expected"),
        [
            (date(2013, 6, 15), date(2026, 9, 28), 13),
            (date(2013, 12, 1), date(2026, 9, 28), 12),
            (date(2013, 9, 28), date(2026, 9, 28), 13),
            (date(2026, 9, 28), date(2026, 9, 28), 0),
            (date(2027, 1, 1), date(2026, 9, 28), 0),
        ],
    )
    def test_whole_years_between_two_dates(
        self, earlier: date, later: date, expected: int
    ) -> None:
        assert _years_between(earlier, later) == expected


# ---------------------------------------------------------------------------
# 2. The fixture date drives the window
# ---------------------------------------------------------------------------


class TestTheFixtureDateDrivesTheWindow:
    """15 June 2013 ± 3 days, through the service and into the bound SQL."""

    def test_the_model_states_the_window_the_fixture_asks_for(self) -> None:
        machine = _machine(_TimeMachineSession())
        assert machine.anchor == FIXTURE
        assert machine.window_days == 3
        assert machine.window_start == FIXTURE_START
        assert machine.window_end == FIXTURE_END
        assert machine.window_label == "12 Jun – 18 Jun"

    def test_that_window_is_what_the_sql_was_bound_with(self) -> None:
        """The bounds are not recomputed for the model: the same month/day/days
        reach every one of the three reads, so the row the page prints and the
        row the database counted cannot disagree."""
        session = _TimeMachineSession()
        _machine(session)
        assert len(session.window_calls) == 1
        assert len(session.play_calls) == 1
        for call in session.window_calls + session.play_calls:
            assert call["on_month"] == 6
            assert call["on_day"] == 15
            assert call["window_days"] == 3
        assert session.play_calls[0]["per_year_limit"] == ANNIVERSARY_PLAYS_PER_YEAR

    def test_every_year_gets_its_own_window(self) -> None:
        machine = _machine(_TimeMachineSession())
        assert [
            (year.year, year.window_start, year.window_end) for year in machine.years
        ] == [
            (2014, date(2014, 6, 12), date(2014, 6, 18)),
            (2013, FIXTURE_START, FIXTURE_END),
            (2012, date(2012, 6, 12), date(2012, 6, 18)),
        ]

    def test_years_are_counted_back_from_the_data_anchor(self) -> None:
        """2013 is thirteen years before the newest play, not before today."""
        machine = _machine(_TimeMachineSession())
        assert machine.data_anchor == ANCHOR
        assert [year.years_ago for year in machine.years] == [12, 13, 14]

    def test_the_plays_land_under_their_own_year(self) -> None:
        machine = _machine(_TimeMachineSession())
        by_year = {year.year: year for year in machine.years}
        assert [play.play_id for play in by_year[2013].matches] == [9001, 9002]
        assert [play.name for play in by_year[2012].matches] == ["Gamma"]
        assert by_year[2014].matches == []
        assert all(
            isinstance(play, PlaybackHistoryRow) for play in by_year[2013].matches
        )

    def test_a_year_with_no_play_is_still_a_row(self) -> None:
        """``0`` is an answer — dropping the year would make the surface shorter
        than the history it walks through."""
        machine = _machine(_TimeMachineSession())
        empty = machine.years[0]
        assert (empty.year, empty.plays, empty.distinct_tracks) == (2014, 0, 0)
        assert machine.years_with_plays == 2
        assert len(machine.years) == 3

    def test_the_year_row_carries_what_the_card_prints(self) -> None:
        """The window's own count and hours, not the page's guess at them."""
        machine = _machine(_TimeMachineSession())
        fixture_year = machine.years[1]
        assert isinstance(fixture_year, AnniversaryYear)
        assert (
            fixture_year.plays,
            fixture_year.hours,
            fixture_year.distinct_tracks,
        ) == (
            2,
            0.5,
            2,
        )

    def test_an_out_of_range_window_is_clamped_not_bound(self) -> None:
        """A hand-edited ``window_days=999`` reads the widest window the page
        offers rather than asking the database for seventeen 1997-day scans."""
        session = _TimeMachineSession()
        machine = _machine(session, window_days=999)
        assert machine.window_days == TIME_MACHINE_WINDOW_MAX
        assert machine.window_start == FIXTURE - timedelta(days=TIME_MACHINE_WINDOW_MAX)
        assert session.window_calls[0]["window_days"] == TIME_MACHINE_WINDOW_MAX

    def test_the_plays_are_capped_per_year_in_the_read(self) -> None:
        """The cap is a property of the query, not a slice applied afterwards."""
        sql = str(get_anniversary_plays(6, 15, 3, ANNIVERSARY_PLAYS_PER_YEAR))
        assert "ROW_NUMBER()" in sql
        assert "PARTITION BY w.year" in sql


# ---------------------------------------------------------------------------
# 3. The dated view
# ---------------------------------------------------------------------------


class TestTheDatedView:
    """The fixture date rendered: the year card states its window and its plays.

    The service is the real one over the fixture session, so what is asserted
    here is the HTML the app serves, not a template rendered with a hand-made
    context.
    """

    #: The year card's own opening tag.  The card *contains* a ranked list, so
    #: the year is read from this tag and the card's body runs to the next card
    #: rather than to the first ``</li>`` (which closes a play row, not the card).
    YEAR_TAG = re.compile(
        r'<li class="ui-card" data-time-machine-year="(?P<year>\d{4})"(?P<attrs>[^>]*)>'
    )

    @staticmethod
    def _page(**query: str) -> str:
        client = _client(_service(_TimeMachineSession()))
        response = client.get(
            "/time-machine",
            params={"on": FIXTURE.isoformat(), "window_days": "3", **query},
        )
        assert response.status_code == 200
        return response.text

    def _cards(self, html: str) -> dict[int, tuple[str, str]]:
        """``year -> (opening-tag attributes, the card's body)``."""
        found = list(self.YEAR_TAG.finditer(html))
        cards: dict[int, tuple[str, str]] = {}
        for index, match in enumerate(found):
            end = found[index + 1].start() if index + 1 < len(found) else len(html)
            cards[int(match.group("year"))] = (
                match.group("attrs"),
                html[match.end() : end],
            )
        return cards

    def _card(self, html: str, year: int) -> tuple[str, str]:
        cards = self._cards(html)
        assert year in cards, f"no year card for {year} (saw {sorted(cards)})"
        return cards[year]

    def test_the_year_card_states_the_window_it_counted(self) -> None:
        """The acceptance criterion, read back out of the rendered HTML."""
        attrs, body = self._card(self._page(), 2013)
        assert 'data-window-start="2013-06-12"' in attrs
        assert 'data-window-end="2013-06-18"' in attrs
        assert "2013-06-12 → 2013-06-18" in body

    def test_the_card_shows_what_was_played_in_that_window(self) -> None:
        _attrs, body = self._card(self._page(), 2013)
        assert ">Alpha<" in body
        assert ">Artist A<" in body
        assert 'data-time-machine-play="9001"' in body
        assert 'data-time-machine-play="9002"' in body

    def test_a_year_with_nothing_says_so(self) -> None:
        _attrs, body = self._card(self._page(), 2014)
        assert "Nothing was played in this window in 2014." in body
        assert "data-time-machine-play" not in body

    def test_the_page_states_the_window_and_the_anchors_behind_it(self) -> None:
        html = self._page()
        assert "12 Jun – 18 Jun" in html
        # The form carries the day that was asked for, so the view is shareable
        # and the reader can see which date produced these years.
        assert 'value="2013-06-15"' in html
        # The view names how many years it walked: three, from the fixture rows.
        assert "(3 years," in html

    def test_the_rediscovery_queue_is_beside_the_dated_view(self) -> None:
        html = self._page()
        assert "Rediscovery queue" in html
        assert 'data-rediscovery-track="601"' in html
        assert 'data-years-since="17"' in html
        # Two ages, and they are not the same number on purpose: the label is
        # ``relative_time``'s rounded phrase (the shared one every surface
        # prints), the attribute is whole calendar years — the queue's threshold.
        assert "last played 18 years ago" in html
        assert "(2009-02-17)" in html

    def test_the_queue_is_the_same_when_browsing_another_year(self) -> None:
        """The queue is about *now*, not about the date on screen: browsing 2013
        must not turn "not played in 5 years" into "not played since 2008"."""
        first = self._page()
        other = self._page(on="2013-01-01")
        assert 'data-rediscovery-track="601"' in other
        assert "as of 2026-09-28" in first
        assert "as of 2026-09-28" in other

    def test_an_unreadable_date_falls_back_and_says_so(self) -> None:
        html = self._page(on="not-a-date")
        assert "could not be read" in html
        assert "Database unavailable" not in html

    def test_an_unreachable_database_degrades_instead_of_500ing(self) -> None:
        client = _client(_service(_TimeMachineSession()), db_available=False)
        response = client.get("/time-machine")
        assert response.status_code == 200
        assert "Database unavailable" in response.text
        assert "data-time-machine-year" not in response.text

    def test_a_window_beyond_the_ceiling_is_rejected(self) -> None:
        client = _client(_service(_TimeMachineSession()))
        response = client.get("/time-machine", params={"window_days": 999})
        assert response.status_code == 422


# ---------------------------------------------------------------------------
# 4. Anchored on the data, not the clock
# ---------------------------------------------------------------------------


class TestAnchoredOnTheDataNotTheClock:
    """Every C-11 read is bounded by ``listing_history``'s own extent (KI-006)."""

    @pytest.mark.parametrize(
        "statement",
        [
            get_anniversary_windows(9, 28, 3),
            get_anniversary_plays(9, 28, 3, 10),
            get_rediscovery_queue(date(2021, 9, 28), 25),
            get_data_anchor(),
        ],
        ids=["windows", "plays", "rediscovery", "anchor"],
    )
    def test_no_read_names_the_wall_clock(self, statement: Any) -> None:
        sql = str(statement)
        assert "CURRENT_DATE" not in sql
        assert "CURRENT_TIMESTAMP" not in sql
        assert "now()" not in sql

    def test_the_year_span_comes_from_the_history_itself(self) -> None:
        sql = str(get_anniversary_windows(9, 28, 3))
        assert "EXTRACT(YEAR FROM MIN(ts))" in sql
        assert "EXTRACT(YEAR FROM MAX(ts))" in sql
        assert "generate_series" in sql

    def test_the_leap_clamp_is_in_the_sql_as_well_as_the_service(self) -> None:
        """``make_date(year, 2, 29)`` would raise in a common year; the clamp is
        what lets one window exist per year."""
        sql = str(get_anniversary_windows(2, 29, 3))
        assert "make_date(year" in sql
        assert "LEAST(" in sql

    def test_both_anniversary_reads_share_one_window_definition(self) -> None:
        """The rows and the plays inside them cannot disagree about a window."""
        assert queries._ANNIVERSARY_WINDOW_CTE in str(get_anniversary_windows(6, 15, 3))
        assert queries._ANNIVERSARY_WINDOW_CTE in str(
            get_anniversary_plays(6, 15, 3, 10)
        )

    def test_the_rediscovery_cutoff_is_the_callers(self) -> None:
        """``HAVING MAX(lh.ts) <= :cutoff`` — the threshold is bound, not derived
        from a clock inside the query."""
        statement = get_rediscovery_queue(date(2021, 9, 28), 25)
        assert statement.compile().params == {
            "cutoff": date(2021, 9, 28),
            "limit": 25,
        }
        assert "HAVING MAX(lh.ts) <= CAST(:cutoff AS timestamptz)" in str(statement)

    def test_the_service_derives_the_cutoff_from_the_data_anchor(self) -> None:
        """Five years before the newest play, even when another year is on
        screen — the fixture date must not move the threshold."""
        session = _TimeMachineSession()
        machine = _machine(session, rediscovery_years=RECOVERY_YEARS)
        assert machine.rediscovery_years == RECOVERY_YEARS
        assert len(session.rediscovery_calls) == 1
        assert session.rediscovery_calls[0]["cutoff"] == date(2021, 9, 28)
        assert session.rediscovery_calls[0]["limit"] == REDISCOVERY_LIMIT_DEFAULT
        assert REDISCOVERY_YEARS_DEFAULT == RECOVERY_YEARS

    def test_a_service_without_an_anchor_reads_one_from_the_data(self) -> None:
        """No settings anchor: the newest play is read, and both the default date
        and the cutoff follow it."""
        session = _TimeMachineSession(data_anchor=ANCHOR)
        machine = _machine(session, on=None, anchor=None)
        assert len(session.anchor_calls) == 1
        assert machine.data_anchor == ANCHOR
        assert machine.anchor == ANCHOR
        assert machine.window_start == date(2026, 9, 25)
        assert session.rediscovery_calls[0]["cutoff"] == date(2021, 9, 28)

    def test_the_queue_rows_carry_their_age_and_their_count(self) -> None:
        machine = _machine(_TimeMachineSession())
        assert [track.track_id for track in machine.rediscovery] == [601, 602]
        oldest = machine.rediscovery[0]
        assert isinstance(oldest, RediscoveryTrack)
        assert oldest.years_since == 17
        # 2009-02-17 is 17 whole calendar years before 2026-09-28, and 6,432
        # days — which ``relative_time`` rounds to 18.  The queue's threshold is
        # the calendar count; the phrase beside it is the shared, rounded one.
        assert oldest.last_played_label == "18 years ago"
        assert oldest.spotify_id == "cccccccccccccccccccccc"
        assert oldest.total_plays == 1
        # A track with no URI has no id to link with — it keeps ``None`` rather
        # than a guessed one.
        assert machine.rediscovery[1].spotify_id is None
        assert machine.rediscovery[1].years_since == 16


# ---------------------------------------------------------------------------
# 5. The same claims, against the live database
# ---------------------------------------------------------------------------


@pytest.mark.live
class TestTimeMachineLiveDatabase:
    """The fixture date and the window, measured against Cloud SQL."""

    async def _machine(self, **kwargs: Any) -> TimeMachine:
        """One C-11 read, on a private engine this test owns.

        The module's ``async_engine`` *pools* connections, and each async test
        runs in its own event loop — a pooled connection awaited in the next
        test is "attached to a different loop" and the read fails with an error
        that looks like a database outage.  So each live test opens its own
        ``NullPool`` engine over the same URL and disposes it, exactly as
        ``tests/test_library_grid.py`` and ``tests/test_learning_journal.py``
        do.  The read is read-only.
        """
        from sqlalchemy.pool import NullPool

        from spotify_ai.db.session import async_engine

        engine = create_async_engine(async_engine.url, poolclass=NullPool)
        try:
            async with AsyncSession(engine) as session:
                return await AnalyticsService(session).time_machine(now=NOW, **kwargs)
        finally:
            await engine.dispose()

    @pytest.mark.asyncio
    async def test_the_fixture_window_is_the_fixture_window_live(self) -> None:
        try:
            machine = await self._machine(on=FIXTURE, window_days=3)
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"Live database unreachable: {exc}")

        assert machine.window_start == FIXTURE_START
        assert machine.window_end == FIXTURE_END
        assert machine.anchor == FIXTURE

        # Every year the history covers, newest first, no gaps.
        years = [year.year for year in machine.years]
        assert years == list(range(years[0], years[-1] - 1, -1))
        assert years[0] == machine.data_anchor.year
        # Every year's own window is the clamped anniversary of 15 June ± 3.
        for year in machine.years:
            assert year.window_start == date(year.year, 6, 12)
            assert year.window_end == date(year.year, 6, 18)
            assert year.plays >= len(year.matches)
            assert len(year.matches) <= ANNIVERSARY_PLAYS_PER_YEAR
            # The plays returned really fall inside the window the row states.
            for play in year.matches:
                assert year.window_start <= play.observed_at.date() <= year.window_end

    @pytest.mark.asyncio
    async def test_the_queue_is_a_real_queue_live(self) -> None:
        try:
            machine = await self._machine(on=FIXTURE, window_days=3)
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"Live database unreachable: {exc}")

        cutoff = _years_before(machine.data_anchor, machine.rediscovery_years)
        assert machine.rediscovery, "seventeen years of history leaves tracks behind"
        assert machine.rediscovery == sorted(
            machine.rediscovery, key=lambda track: track.last_played_at
        )
        for track in machine.rediscovery:
            assert track.last_played_at.date() <= cutoff
            assert track.years_since >= machine.rediscovery_years

    @pytest.mark.asyncio
    async def test_a_zero_width_window_is_the_day_itself_live(self) -> None:
        try:
            machine = await self._machine(on=None, window_days=0)
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"Live database unreachable: {exc}")

        assert machine.window_start == machine.anchor
        assert machine.window_end == machine.anchor
        assert machine.years_with_plays >= 1
        assert machine.years[0].window_start == machine.years[0].window_end
