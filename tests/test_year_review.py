"""C-12 · Year in review — the year maths, the page, the two exports, the routes.

C-12's acceptance line is three claims, and this module measures each one where
it can fail:

1. *"Any year renders with real top items and no placeholder."* —
   :class:`TestThePayloadIsTheYearsOwnRows` drives the service through a session
   whose statements are answered per query, so every number in the payload is
   traced back to a row that named the year; :class:`TestTheRenderedPage` renders
   the real template and asserts the rows, links and picker are in the response.
2. *"The export is a real file whose bytes are asserted non-empty."* —
   :class:`TestTheSvgExport` and :class:`TestThePdfExport` render both artefacts
   and check their bytes: the SVG parses as XML and every element it draws lies
   inside its own canvas; the PDF starts ``%PDF-``, ends ``%%EOF`` and its
   cross-reference table is walked — every offset in it must point at a real
   ``N 0 obj``.  Both are deterministic, which is what makes their ``ETag`` true.
3. *"Years with no data show an honest empty state."* —
   :class:`TestTheEmptyState` and the empty-year cases below: a year with no
   plays draws the sentence and **no** bars, no zeroed leaderboard and no
   "0 plays" row, and the page and both files say the same thing.

Live coverage — the same three claims against the campaign's real database, and
the cross-check that the picker's number for a year equals the review's own — is
in ``tests/test_year_review_live.py``.
"""

import asyncio
import re
import xml.etree.ElementTree as ET
from datetime import date
from typing import Any, cast
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.analytics import year_review as yr
from spotify_ai.analytics.cache import global_query_cache
from spotify_ai.analytics.schemas import (
    GenreDistribution,
    TopArtistResponse,
    TopTrackResponse,
    YearInReview,
    YearReviewMonth,
    YearReviewYear,
)
from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.web import pages
from spotify_ai.web.year_review_export import (
    PAGE_HEIGHT,
    PAGE_WIDTH,
    VIEW_HEIGHT,
    VIEW_WIDTH,
    export_etag,
    export_filename,
    export_media_type,
    render_year_export,
    render_year_pdf,
    render_year_svg,
    unavailable_review,
)

# ---------------------------------------------------------------------------
# Fixtures: one real year (2024's actual numbers), one empty year, one unread
# ---------------------------------------------------------------------------

#: The year the fixtures describe, with the numbers the campaign's database
#: really holds for it (measured 2026-09-28): 25,113 plays, 664.7 hours over 308
#: days, Key Glock on top with 266 plays.  Every test that says "real" means
#: these.
REAL_YEAR = 2024
REAL_PLAYS = 25113
REAL_HOURS = 664.7
REAL_DAYS = 308
REAL_ARTIST = "Key Glock"
REAL_ARTIST_PLAYS = 266


def _months(year: int, plays: list[int], hours: list[float]) -> list[YearReviewMonth]:
    peak = max(plays) or 1
    return [
        YearReviewMonth(
            month=index + 1,
            label=yr.MONTH_LABELS[index],
            plays=count,
            hours=hour,
            share=yr.bar_share(count, peak),
        )
        for index, (count, hour) in enumerate(zip(plays, hours, strict=True))
    ]


#: 2024's real monthly plays, in order.
REAL_MONTH_PLAYS = [
    1814,
    1781,
    1875,
    2999,
    1827,
    1586,
    1966,
    2082,
    2271,
    1397,
    3395,
    2119,
]


def real_review() -> YearInReview:
    """The payload the service builds for 2024, from 2024's own rows."""
    return YearInReview(
        year=REAL_YEAR,
        window_label="1 Jan – 31 Dec 2024",
        timezone="Europe/Stockholm",
        promised=True,
        has_data=True,
        empty_message="",
        headline_sentence=(
            "2024 held 25,113 plays and 664.7 hours across 308 days. "
            "Key Glock led the year with 266 plays."
        ),
        total_plays=REAL_PLAYS,
        total_hours=REAL_HOURS,
        active_days=REAL_DAYS,
        unique_artists=3680,
        unique_tracks=10191,
        skipped_plays=15145,
        skip_rate=0.6031,
        months=_months(
            REAL_YEAR,
            REAL_MONTH_PLAYS,
            [53.2, 62.1, 69.8, 62.2, 41.9, 38.7, 41.7, 56.5, 66.1, 39.8, 85.8, 46.8],
        ),
        top_artists=[
            TopArtistResponse(
                name=REAL_ARTIST,
                plays=REAL_ARTIST_PLAYS,
                hours=7.39,
                genre_hint="gangsta rap, hip hop",
                artist_id=16444,
            ),
            TopArtistResponse(
                name="Unknown Artist - Knowone",
                plays=241,
                hours=11.27,
                artist_id=11418,
            ),
            TopArtistResponse(
                name="Denzel Curry", plays=223, hours=5.51, artist_id=12669
            ),
        ],
        top_tracks=[
            TopTrackResponse(
                name="Da Art of Storytellin' (Pt. 2)",
                artist_name="Outkast",
                plays=31,
                hours=0.97,
                track_id=42877,
                spotify_id="2vjgepbkQg5jH8ujrKEOin",
                spotify_uri="spotify:track:2vjgepbkQg5jH8ujrKEOin",
            ),
            TopTrackResponse(
                name="Da Art of Storytellin' (Pt. 1)",
                artist_name="Outkast",
                plays=31,
                hours=1.3,
                track_id=5866,
                spotify_id="1KQymTxNJfWk6vCD5ywKW2",
                spotify_uri="spotify:track:1KQymTxNJfWk6vCD5ywKW2",
            ),
        ],
        top_genres=[
            GenreDistribution(genre="hip hop", plays=2275, percentage=9.1),
            GenreDistribution(genre="trap", plays=2096, percentage=8.3),
            GenreDistribution(genre="southern hip hop", plays=1785, percentage=7.1),
        ],
        years=_picker((2009, 2026)),
        first_year=yr.FIRST_REVIEW_YEAR,
        last_year=yr.PROMISED_LAST_YEAR,
    )


def _picker(data_years: tuple[int, ...]) -> list[YearReviewYear]:
    """The picker rows for *data_years*, newest first, as the service builds them."""
    present = set(data_years)
    return [
        YearReviewYear(
            year=year,
            plays=REAL_PLAYS if year == REAL_YEAR else (1000 if year in present else 0),
            hours=REAL_HOURS if year == REAL_YEAR else 0.0,
            active_days=REAL_DAYS if year == REAL_YEAR else 0,
            has_data=year in present,
            promised=yr.is_promised(year),
        )
        for year in yr.offered_years(data_years)
    ]


def empty_review(year: int = 2015) -> YearInReview:
    """A promised year the database holds nothing for — an honest empty state."""
    return YearInReview(
        year=year,
        window_label=yr.window_label(year),
        timezone="UTC",
        promised=True,
        has_data=False,
        empty_message=yr.empty_sentence(year),
        headline_sentence=yr.empty_sentence(year),
        years=_picker(()),
        first_year=yr.FIRST_REVIEW_YEAR,
        last_year=yr.PROMISED_LAST_YEAR,
    )


# ---------------------------------------------------------------------------
# 1. The year maths, without a database
# ---------------------------------------------------------------------------


class TestTheYearWindow:
    """C-12 says 2009–2026; the module is the one place that says so."""

    def test_the_promised_range_is_the_roadmap_s_own(self) -> None:
        """The roadmap's row is "for any year 2009–2026" — pinned, not implied."""
        assert (yr.FIRST_REVIEW_YEAR, yr.PROMISED_LAST_YEAR) == (2009, 2026)
        assert yr.year_range_label() == "2009–2026"

    @pytest.mark.parametrize(
        "year", range(yr.FIRST_REVIEW_YEAR, yr.PROMISED_LAST_YEAR + 1)
    )
    def test_every_promised_year_is_a_whole_calendar_year(self, year: int) -> None:
        start, end = yr.year_bounds(year)
        assert (start, end) == (date(year, 1, 1), date(year + 1, 1, 1))
        # 2009–2026 holds four leap years (2012, 2016, 2020, 2024) — and a window
        # that is neither 365 nor 366 days is not a calendar year at all.
        assert (end - start).days in (365, 366)

    @pytest.mark.parametrize("year", [2012, 2016, 2020, 2024])
    def test_leap_years_are_366_days(self, year: int) -> None:
        assert (yr.year_bounds(year)[1] - yr.year_bounds(year)[0]).days == 366

    @pytest.mark.parametrize("year", [2009, 2015, 2023, 2026])
    def test_ordinary_years_are_365_days(self, year: int) -> None:
        assert (yr.year_bounds(year)[1] - yr.year_bounds(year)[0]).days == 365

    def test_is_promised_bounds_the_range_on_both_sides(self) -> None:
        assert yr.is_promised(2009) and yr.is_promised(2026)
        assert not yr.is_promised(2008) and not yr.is_promised(2027)

    def test_the_window_label_names_the_first_and_last_day(self) -> None:
        assert yr.window_label(2024) == "1 Jan – 31 Dec 2024"
        assert yr.window_label(2009) == "1 Jan – 31 Dec 2009"


class TestTheOfferedYears:
    """The picker offers the promise first, and the data does not shrink it."""

    def test_with_data_the_newest_year_is_the_default(self) -> None:
        assert yr.requested_year(None, [2016, 2024, 2026]) == 2026
        assert yr.default_year([2016, 2024, 2026]) == 2026

    def test_without_any_data_the_default_is_still_offered(self) -> None:
        assert yr.default_year([]) == yr.PROMISED_LAST_YEAR
        assert yr.requested_year(None, []) == yr.PROMISED_LAST_YEAR

    def test_an_explicit_year_is_taken_as_given(self) -> None:
        """Even for a year the data has nothing for: the page answers honestly."""
        assert yr.requested_year(1999, [2024]) == 1999
        assert yr.requested_year(2027, [2024]) == 2027

    def test_the_offer_covers_the_promise_and_the_data(self) -> None:
        offered = yr.offered_years([2024, 2026])
        assert offered == tuple(range(2026, 2008, -1))
        assert list(offered) == sorted(offered, reverse=True)
        assert set(offered) >= set(
            range(yr.FIRST_REVIEW_YEAR, yr.PROMISED_LAST_YEAR + 1)
        )

    def test_the_offer_grows_when_the_data_does(self) -> None:
        """A dataset that reaches past the promise does not get hidden."""
        offered = yr.offered_years([2027])
        assert offered[0] == 2027
        assert 2026 in offered

    def test_the_offer_is_the_promise_when_there_is_no_data(self) -> None:
        assert yr.offered_years([]) == tuple(range(2026, 2008, -1))


class TestProportionalBars:
    """C-2's rule, shared by the page and both exports."""

    def test_a_bar_is_the_value_over_the_peak(self) -> None:
        assert yr.bar_share(50, 100) == 0.5
        assert yr.bar_share(100, 100) == 1.0
        assert yr.bar_share(1, 100) == 0.01

    def test_no_peak_is_no_bar(self) -> None:
        assert yr.bar_share(0, 0) == 0.0
        assert yr.bar_share(5, 0) == 0.0

    @pytest.mark.parametrize(
        ("value", "peak"), [(0, 7), (3, 7), (7, 7), (9, 7), (0, 0)]
    )
    def test_a_share_never_leaves_the_unit_interval(
        self, value: int, peak: int
    ) -> None:
        share = yr.bar_share(value, peak)
        assert 0.0 <= share <= (1.0 if peak else 0.0)


class TestTheMonths:
    """Twelve months, always — the quiet ones are part of the year."""

    def test_a_year_with_no_rows_still_has_twelve_months(self) -> None:
        months = yr.months(2024, {})
        assert len(months) == 12
        assert [m.label for m in months] == list(yr.MONTH_LABELS)
        assert all(m.plays == 0 and m.hours == 0 and m.share == 0 for m in months)

    def test_the_share_is_against_the_years_own_busiest_month(self) -> None:
        months = yr.months(2024, {1: (100, 5.0), 11: (400, 20.0)})
        january, november = months[0], months[10]
        assert (january.plays, january.hours) == (100, 5.0)
        assert january.share == 0.25
        assert november.share == 1.0
        assert months[5].plays == 0 and months[5].share == 0.0

    def test_the_months_are_numbered_from_one(self) -> None:
        assert [m.month for m in yr.months(2009, {})] == list(range(1, 13))


class TestTheSentences:
    """The words are built from the numbers, and an empty year says so."""

    def test_the_headline_carries_the_real_numbers(self) -> None:
        sentence = yr.headline_sentence(
            year=REAL_YEAR,
            plays=REAL_PLAYS,
            hours=REAL_HOURS,
            active_days=REAL_DAYS,
            top_artist=REAL_ARTIST,
            top_artist_plays=REAL_ARTIST_PLAYS,
        )
        assert "2024" in sentence
        assert "25,113" in sentence
        assert "664.7" in sentence
        assert "308" in sentence
        assert f"{REAL_ARTIST} led the year with 266 plays" in sentence

    def test_the_headline_omits_the_leader_when_there_is_none(self) -> None:
        sentence = yr.headline_sentence(
            year=2009, plays=161, hours=2.9, active_days=52, top_artist=None
        )
        assert "161" in sentence and "2009" in sentence
        assert "led the year" not in sentence

    def test_an_empty_year_never_borrows_a_sentence(self) -> None:
        sentence = yr.headline_sentence(
            year=2015, plays=0, hours=0.0, active_days=0, top_artist=None
        )
        assert sentence == yr.empty_sentence(2015)
        assert "plays" not in sentence or "No listening" in sentence

    def test_the_empty_sentence_names_the_year_and_the_range(self) -> None:
        inside = yr.empty_sentence(2015)
        outside = yr.empty_sentence(1999)
        assert "2015" in inside and "no listening" in inside.lower()
        assert "1999" in outside and yr.year_range_label() in outside
        assert inside != outside
        assert "placeholder" not in inside.lower()


# ---------------------------------------------------------------------------
# 2. The service: every number traced to a row that named the year
# ---------------------------------------------------------------------------


#: The statements the year queries are recognised by, and the rows each one
#: answers with.  Dispatching on the SQL is deliberate: it is what proves the
#: service asked the *year's* questions rather than re-using a trailing window.
_INDEX_SQL_MARK = "EXTRACT(YEAR FROM"
_MONTH_SQL_MARK = "EXTRACT(MONTH FROM"
_TOTALS_SQL_MARK = "COUNT(DISTINCT t.artist_id)"
_ARTISTS_SQL_MARK = "AS genre_hint"
_TRACKS_SQL_MARK = "AS artist_name"
_GENRES_SQL_MARK = "CROSS JOIN LATERAL"


class _FakeSession(MagicMock):
    """A doubled ``AsyncSession`` whose every statement is answered by SQL marker.

    It records the parameters each statement was executed with, so a test can
    assert *which year* the service asked the database for (and in which
    timezone) rather than only what came back.

    ``spec=AsyncSession`` is what makes ``AnalyticsService``'s own
    ``isinstance`` guard accept it — the double is a session to every check the
    service makes, and a dictionary of rows to this file.
    """

    def __init__(
        self,
        *,
        years: list[tuple[int, int, float, int]],
        rows: dict[str, list[dict[str, Any]]],
        totals: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(spec=AsyncSession)
        self._years = years
        self._rows = rows
        self._totals = totals
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> Any:
        sql = str(stmt)
        # ``compile().params`` is where a year-scoped statement carries its own
        # window: the queries bind ``year``/``tz``/``limit`` into the SQL itself,
        # so the executed ``params`` (which only ever carry a data anchor) are
        # not where the year lives.
        bound = dict(stmt.compile().params) if hasattr(stmt, "compile") else {}
        bound.update(params or {})
        self.calls.append((sql, bound))
        result = MagicMock()
        if _INDEX_SQL_MARK in sql:
            keys = ["year", "plays", "hours", "active_days"]
            result.keys.return_value = keys
            result.fetchall.return_value = [tuple(row) for row in self._years]
            return result
        if _TOTALS_SQL_MARK in sql:
            keys = [
                "plays",
                "hours",
                "active_days",
                "unique_artists",
                "unique_tracks",
                "skipped_plays",
                "first_play",
                "last_play",
                "year",
            ]
            result.keys.return_value = keys
            result.one_or_none.return_value = (
                None if self._totals is None else tuple(self._totals[k] for k in keys)
            )
            return result
        for mark in (
            _MONTH_SQL_MARK,
            _ARTISTS_SQL_MARK,
            _TRACKS_SQL_MARK,
            _GENRES_SQL_MARK,
        ):
            if mark in sql:
                rows = self._rows.get(mark, [])
                result.keys.return_value = list(rows[0].keys()) if rows else []
                result.fetchall.return_value = [tuple(row.values()) for row in rows]
                return result
        msg = f"unexpected statement: {sql[:80]}"
        raise AssertionError(msg)


def _service(session: _FakeSession) -> AnalyticsService:
    """The service over the fake session.

    ``cast`` rather than a type-ignore: the fake answers the two ``execute``
    shapes the service uses, and the cast is how a duck-typed double is handed
    to a constructor that type-checks its session.
    """
    return AnalyticsService(cast(AsyncSession, session))


def _fake_year_session(**overrides: Any) -> _FakeSession:
    """The rows a real 2024 review comes from, as the database would answer."""
    years = overrides.get(
        "years",
        [
            (2026, 13410, 520.8, 183),
            (REAL_YEAR, REAL_PLAYS, REAL_HOURS, REAL_DAYS),
            (2009, 161, 2.9, 52),
        ],
    )
    rows = {
        _MONTH_SQL_MARK: [
            {"month": index + 1, "plays": plays, "hours": 1.0}
            for index, plays in enumerate(REAL_MONTH_PLAYS)
        ],
        _ARTISTS_SQL_MARK: [
            {
                "artist_id": 16444,
                "name": REAL_ARTIST,
                "plays": REAL_ARTIST_PLAYS,
                "hours": 7.39,
                "genre_hint": "gangsta rap, hip hop",
                "year": REAL_YEAR,
            }
        ],
        _TRACKS_SQL_MARK: [
            {
                "track_id": 42877,
                "name": "Da Art of Storytellin' (Pt. 2)",
                "artist_name": "Outkast",
                "spotify_uri": "spotify:track:2vjgepbkQg5jH8ujrKEOin",
                "plays": 31,
                "hours": 0.97,
                "year": REAL_YEAR,
            }
        ],
        _GENRES_SQL_MARK: [
            {"genre": "hip hop", "plays": 2275, "hours": 58.43, "year": REAL_YEAR},
            {"genre": "trap", "plays": 2096, "hours": 57.75, "year": REAL_YEAR},
        ],
    }
    rows.update(overrides.get("rows", {}))
    totals = overrides.get(
        "totals",
        {
            "plays": REAL_PLAYS,
            "hours": REAL_HOURS,
            "active_days": REAL_DAYS,
            "unique_artists": 3680,
            "unique_tracks": 10191,
            "skipped_plays": 15145,
            "first_play": None,
            "last_play": None,
            "year": REAL_YEAR,
        },
    )
    return _FakeSession(years=years, rows=rows, totals=totals)


class TestThePayloadIsTheYearsOwnRows:
    """The service's half of "real top items": the year's rows, or nothing."""

    def setup_method(self) -> None:
        global_query_cache.clear()

    def test_the_numbers_come_from_the_year_s_own_totals(self) -> None:
        session = _fake_year_session()
        review = asyncio.run(_service(session).year_in_review(REAL_YEAR))
        assert review.year == REAL_YEAR
        assert review.total_plays == REAL_PLAYS
        assert review.total_hours == REAL_HOURS
        assert review.active_days == REAL_DAYS
        assert review.unique_artists == 3680
        assert review.unique_tracks == 10191
        assert review.skipped_plays == 15145
        assert review.skip_rate == 0.6031  # 15,145 / 25,113, as measured
        assert review.has_data is True
        assert review.empty_message == ""

    def test_the_database_is_asked_for_that_year_and_the_display_timezone(self) -> None:
        session = _fake_year_session()
        asyncio.run(_service(session).year_in_review(REAL_YEAR, tz="Europe/Stockholm"))
        year_params = [
            params
            for sql, params in session.calls
            if _TOTALS_SQL_MARK in sql or _MONTH_SQL_MARK in sql
        ]
        assert year_params, "no year-scoped statement was executed"
        assert all(params["year"] == REAL_YEAR for params in year_params)
        assert all(params["tz"] == "Europe/Stockholm" for params in year_params)

    def test_the_leaderboards_are_the_year_s_rows_with_their_links(self) -> None:
        review = asyncio.run(_service(_fake_year_session()).year_in_review(REAL_YEAR))
        assert [a.name for a in review.top_artists] == [REAL_ARTIST]
        assert review.top_artists[0].artist_id == 16444
        assert review.top_tracks[0].spotify_id == "2vjgepbkQg5jH8ujrKEOin"
        assert review.top_tracks[0].track_id == 42877
        assert [g.genre for g in review.top_genres] == ["hip hop", "trap"]

    def test_the_months_are_all_twelve_and_no_placeholder(self) -> None:
        review = asyncio.run(_service(_fake_year_session()).year_in_review(REAL_YEAR))
        assert len(review.months) == 12
        assert [m.plays for m in review.months] == REAL_MONTH_PLAYS
        assert max(m.share for m in review.months) == 1.0
        assert min(m.share for m in review.months) > 0

    def test_an_empty_year_is_answered_without_reading_its_rows(self) -> None:
        """The honest empty state costs one query and fabricates nothing."""
        session = _fake_year_session()
        review = asyncio.run(_service(session).year_in_review(2015))
        assert review.year == 2015
        assert review.has_data is False
        assert review.empty_message == yr.empty_sentence(2015)
        assert review.headline_sentence == yr.empty_sentence(2015)
        assert review.months == []
        assert review.top_artists == [] and review.top_tracks == []
        assert review.top_genres == []
        assert len(session.calls) == 1, [sql[:40] for sql, _ in session.calls]
        assert _INDEX_SQL_MARK in session.calls[0][0]

    def test_a_promised_year_with_a_zero_play_row_is_empty_too(self) -> None:
        session = _fake_year_session(
            years=[(2026, 0, 0.0, 0), (REAL_YEAR, REAL_PLAYS, REAL_HOURS, REAL_DAYS)]
        )
        review = asyncio.run(_service(session).year_in_review(2026))
        assert review.year == 2026
        assert review.has_data is False
        assert review.empty_message == yr.empty_sentence(2026)
        assert "2026" in review.empty_message

    def test_a_year_outside_the_promise_is_still_answered_honestly(self) -> None:
        review = asyncio.run(_service(_fake_year_session()).year_in_review(1999))
        assert review.has_data is False
        assert review.promised is False
        assert "1999" in review.empty_message
        assert yr.year_range_label() in review.empty_message

    def test_the_picker_offers_the_promise_and_the_data(self) -> None:
        review = asyncio.run(_service(_fake_year_session()).year_in_review(None))
        assert review.year == 2026
        assert review.first_year == yr.FIRST_REVIEW_YEAR
        assert review.last_year == yr.PROMISED_LAST_YEAR
        assert len(review.years) == 18
        assert [y.year for y in review.years] == sorted(
            (y.year for y in review.years), reverse=True
        )
        assert sum(1 for y in review.years if y.has_data) == 3

    def test_the_second_read_is_served_from_the_cache(self) -> None:
        session = _fake_year_session()
        service = _service(session)
        first = asyncio.run(service.year_in_review(REAL_YEAR))
        calls_after_first = len(session.calls)
        second = asyncio.run(service.year_in_review(REAL_YEAR))
        assert second is first
        assert len(session.calls) == calls_after_first

    def test_the_limit_reaches_the_leaderboard_statements(self) -> None:
        session = _fake_year_session()
        asyncio.run(_service(session).year_in_review(REAL_YEAR, limit=3))
        limits = [
            params["limit"]
            for sql, params in session.calls
            if _ARTISTS_SQL_MARK in sql or _TRACKS_SQL_MARK in sql
        ]
        assert limits and set(limits) == {3}


# ---------------------------------------------------------------------------
# 3. The page
# ---------------------------------------------------------------------------


class _StubService:
    """The page's view of the service: one year, or a read that fails."""

    def __init__(self, review: YearInReview | None, *, raises: bool = False) -> None:
        self._review = review
        self._raises = raises
        self.asked: list[int | None] = []

    async def year_in_review(
        self, year: int | None = None, limit: int = 10
    ) -> YearInReview:
        self.asked.append(year)
        if self._raises:
            msg = "analytics database unreachable"
            raise RuntimeError(msg)
        if self._review is None:
            msg = "no payload"
            raise RuntimeError(msg)
        if year is not None and year != self._review.year:
            return empty_review(year)
        return self._review


def _client(
    review: YearInReview | None, *, raises: bool = False, db_available: bool = True
) -> TestClient:
    app = FastAPI()
    app.state.db_available = db_available
    app.include_router(pages.router)
    service = _StubService(review, raises=raises)
    app.dependency_overrides[pages.get_service] = lambda: service
    return TestClient(app, raise_server_exceptions=False)


class TestTheRenderedPage:
    """C-12's first claim, measured on the response the browser gets."""

    def test_the_year_renders_with_real_rows_and_their_links(self) -> None:
        body = _client(real_review()).get("/year-in-review?year=2024").text
        assert "2024" in body
        assert "Key Glock" in body
        # Jinja escapes the apostrophe in the track name — the page shows the
        # name, so the assertion is on what the browser renders.
        assert "Da Art of Storytellin&#39; (Pt. 2)" in body
        assert "hip hop" in body
        assert "/artist/16444" in body
        assert "/track/42877" in body
        assert "25,113" in body
        assert 'data-testid="year-review"' in body
        assert 'data-has-data="true"' in body

    def test_the_page_never_says_zero_plays_for_a_year_it_has_data_for(self) -> None:
        body = _client(real_review()).get("/year-in-review").text
        assert "0 plays" not in body
        assert "No listening" not in body

    def test_every_month_is_drawn_and_the_busiest_is_full_height(self) -> None:
        body = _client(real_review()).get("/year-in-review").text
        shares = re.findall(r'class="yr-month[^"]*"[^>]*data-share="([\d.]+)"', body)
        if not shares:
            shares = re.findall(r'data-share="([\d.]+)"', body)
        assert len(shares) == 12
        assert max(float(share) for share in shares) == 100.0
        assert all(0.0 < float(share) <= 100.0 for share in shares)

    def test_the_export_links_point_at_the_two_real_files(self) -> None:
        body = _client(real_review()).get("/year-in-review").text
        assert 'href="/year-in-review/export.svg?year=2024"' in body
        assert 'href="/year-in-review/export.pdf?year=2024"' in body
        assert body.count(" download") >= 2

    def test_the_picker_offers_every_year_and_marks_the_shown_one(self) -> None:
        body = _client(real_review()).get("/year-in-review").text
        for year in (2009, 2015, 2020, 2026):
            assert f'href="/year-in-review?year={year}"' in body
        assert re.search(r'data-year="2024"[^>]*aria-current="page"', body, re.S), (
            "the shown year is not marked in the picker"
        )
        assert re.search(
            r'href="/year-in-review\?year=2015"[^>]*data-year="2015"', body, re.S
        )

    def test_a_year_with_no_data_shows_the_honest_empty_state(self) -> None:
        body = _client(real_review()).get("/year-in-review?year=2015").text
        assert "2015" in body
        assert "No listening" in body
        assert 'data-surface-state="empty"' in body
        assert 'data-testid="year-empty-sentence"' in body
        # No leaderboard band and no month chart at all — not an empty one.
        # (The stylesheet is on the page either way, so this is the markup.)
        assert 'class="yr-band"' not in body
        assert 'class="yr-month"' not in body
        assert 'class="yr-month-bar"' not in body
        assert "data-total-plays" not in body

    def test_an_unreadable_database_renders_an_error_state_not_a_500(self) -> None:
        response = _client(None, raises=True).get("/year-in-review")
        assert response.status_code == 200
        assert 'data-surface-state="error"' in response.text
        assert "could not be read" in response.text

    def test_an_offline_app_renders_the_same_error_state_without_querying(self) -> None:
        client = _client(real_review(), db_available=False)
        body = client.get("/year-in-review").text
        assert 'data-surface-state="error"' in body

    def test_the_year_bounds_are_validated_but_the_range_is_not(self) -> None:
        client = _client(real_review())
        assert client.get("/year-in-review?year=99999").status_code == 422
        assert client.get("/year-in-review?year=0").status_code == 422
        assert client.get("/year-in-review?year=1999").status_code == 200

    def test_the_page_lives_in_the_library_tab(self) -> None:
        """The tab bar marks Library, and the switcher offers the page (C-12)."""
        body = _client(real_review()).get("/year-in-review").text
        assert 'data-tab="library"' in body
        bar = re.search(r'<nav class="tabbar".*?</nav>', body, re.S)
        assert bar is not None
        assert "is-current" in bar.group(0)
        assert re.search(
            r'<a class="tabbar-link[^"]* is-current[^"]*" href="/library"', bar.group(0)
        )


# ---------------------------------------------------------------------------
# 4. The exports: real files, asserted byte by byte
# ---------------------------------------------------------------------------


def _svg_elements(svg: str) -> list[ET.Element]:
    root = ET.fromstring(svg)  # raises if it is not well-formed XML
    return list(root.iter())


class TestTheSvgExport:
    """C-12's second claim, on the image half."""

    def test_the_bytes_are_non_empty_and_the_document_is_real(self) -> None:
        svg = render_year_svg(real_review())
        raw = svg.encode("utf-8")
        assert len(raw) > 1000
        assert raw.startswith(b"<svg")
        elements = _svg_elements(svg)
        assert elements, "an SVG with no elements draws nothing"
        assert sum(1 for e in elements if e.tag.endswith("rect")) >= 12

    def test_it_carries_the_year_s_real_items(self) -> None:
        svg = render_year_svg(real_review())
        for text in (
            "2024",
            "25,113",
            REAL_ARTIST,
            "Da Art of Storytellin' (Pt. 2)",
            "hip hop",
            "Key Glock led the year with 266 plays",
        ):
            assert text in svg

    def test_every_drawn_element_lies_inside_the_canvas(self) -> None:
        """No band can overflow the poster, which is what a fixed budget is for.

        The width check uses a deliberately pessimistic glyph advance (0.65 em,
        wider than Helvetica's own) so a line that only just fits by the
        renderer's estimate still counts as fitting here.
        """
        for review in (real_review(), empty_review(1999)):
            for element in _svg_elements(render_year_svg(review)):
                if element.tag.endswith("rect") and element.get("width"):
                    x = float(element.get("x") or 0)
                    y = float(element.get("y") or 0)
                    width = float(element.get("width") or 0)
                    height = float(element.get("height") or 0)
                    assert x >= 0 and y >= 0
                    assert x + width <= VIEW_WIDTH
                    assert y + height <= VIEW_HEIGHT
                if element.tag.endswith("text") and element.text:
                    y = float(element.get("y") or 0)
                    x = float(element.get("x") or 0)
                    size = float(element.get("font-size") or 16)
                    drawn = len(element.text) * size * 0.65
                    anchor = element.get("text-anchor")
                    if anchor == "end":
                        left, right = x - drawn, x
                    elif anchor == "middle":
                        left, right = x - drawn / 2, x + drawn / 2
                    else:
                        left, right = x, x + drawn
                    assert 0 < y <= VIEW_HEIGHT - 8, element.text
                    assert left >= 0 and right <= VIEW_WIDTH, element.text

    def test_the_empty_poster_draws_no_bars_and_no_leaderboard(self) -> None:
        svg = render_year_svg(empty_review(2015))
        assert "2015" in svg
        assert "No listening" in svg
        assert "ys-month" not in svg and "TOP ARTISTS" not in svg
        rects = [e for e in _svg_elements(svg) if e.tag.endswith("rect")]
        # Only the background rectangle.
        assert len(rects) == 1, [e.attrib for e in rects]

    def test_user_data_is_escaped_not_injected(self) -> None:
        review = real_review()
        review.top_artists[0].name = "<script>alert('x')</script> & co"
        svg = render_year_svg(review)
        assert "<script>" not in svg
        assert "&lt;script&gt;" in svg
        _svg_elements(svg)  # still well-formed

    def test_the_same_payload_is_the_same_bytes(self) -> None:
        assert render_year_svg(real_review()) == render_year_svg(real_review())

    def test_different_content_is_a_different_etag(self) -> None:
        one = render_year_svg(real_review())
        other = render_year_svg(empty_review(2015))
        assert export_etag(one.encode()) != export_etag(other.encode())
        assert export_etag(one.encode()) == export_etag(one.encode())


class TestThePdfExport:
    """C-12's second claim, on the PDF half — walked, not eyeballed."""

    def _xref_offsets(self, pdf: bytes) -> list[int]:
        """The byte offsets the cross-reference table claims, in order.

        Read through the file's own ``startxref`` pointer — so this also fails
        if that pointer does not point at the table, which is the defect a
        hand-rolled PDF is most likely to have.
        """
        text = pdf.decode("latin-1")
        pointer = re.search(r"startxref\s+(\d+)\s+%%EOF", text)
        assert pointer is not None, "no startxref pointer"
        start = int(pointer.group(1))
        assert pdf[start : start + 4] == b"xref", "startxref does not point at xref"
        offsets: list[int] = []
        for line in text[start:].splitlines()[2:]:  # skip "xref" and "0 N"
            match = re.fullmatch(r"(\d{10}) (\d{5}) ([nf]) ?", line)
            if match is None:
                break
            offsets.append(int(match.group(1)))
        return offsets

    def test_the_file_is_a_real_pdf_with_a_walkable_xref(self) -> None:
        pdf = render_year_pdf(real_review())
        assert len(pdf) > 1000
        assert pdf.startswith(b"%PDF-")
        assert pdf.rstrip().endswith(b"%%EOF")
        offsets = self._xref_offsets(pdf)
        assert offsets, "no cross-reference entries"
        assert offsets[0] == 0, "object 0 is the free entry"
        for number, offset in enumerate(offsets[1:], start=1):
            assert pdf[offset:].startswith(f"{number} 0 obj".encode()), (
                f"object {number}'s xref offset {offset} does not point at it"
            )

    def test_it_declares_one_page_and_the_fonts_it_uses(self) -> None:
        text = render_year_pdf(real_review()).decode("latin-1")
        assert text.count("/Type /Page ") == 1 or text.count("/Type /Page\n") == 1
        assert "/Type /Catalog" in text and "/Type /Pages" in text
        assert "/Subtype /Type1" in text and "/Helvetica" in text
        assert "/WinAnsiEncoding" in text
        start = text.index("stream\n") + len("stream\n")
        end = text.index("\nendstream")
        declared = re.search(r"/Length (\d+)", text)
        assert declared is not None
        assert int(declared.group(1)) == len(text[start:end].encode("latin-1"))

    def test_its_text_is_the_review_s_real_text(self) -> None:
        text = render_year_pdf(real_review()).decode("latin-1")
        for needle in ("2024", "YEAR IN REVIEW", REAL_ARTIST, "hip hop", "plays"):
            assert needle in text, needle

    def test_every_drawn_coordinate_is_on_the_page(self) -> None:
        text = render_year_pdf(real_review()).decode("latin-1")
        painted = re.findall(r"(-?\d+(?:\.\d+)?) (-?\d+(?:\.\d+)?) Td", text)
        assert painted, "nothing was positioned"
        for x, y in painted:
            assert 0 <= float(x) <= PAGE_WIDTH
            assert 0 <= float(y) <= PAGE_HEIGHT
        for x, y, width, height in re.findall(
            r"(-?\d+(?:\.\d+)?) (-?\d+(?:\.\d+)?) (-?\d+(?:\.\d+)?) (-?\d+(?:\.\d+)?) re f",
            text,
        ):
            assert 0 <= float(x) and 0 <= float(y)
            assert float(x) + float(width) <= PAGE_WIDTH
            assert float(y) + float(height) <= PAGE_HEIGHT

    def test_an_empty_year_is_still_a_real_file(self) -> None:
        pdf = render_year_pdf(empty_review(2015))
        assert len(pdf) > 1000
        assert pdf.startswith(b"%PDF-") and pdf.rstrip().endswith(b"%%EOF")
        text = pdf.decode("latin-1")
        assert "2015" in text
        assert "No listening" in text

    def test_the_same_payload_is_the_same_bytes(self) -> None:
        assert render_year_pdf(real_review()) == render_year_pdf(real_review())

    def test_the_pdf_metadata_names_the_year(self) -> None:
        """A downloads folder is where an export is found again."""
        assert export_filename(REAL_YEAR, "pdf") == "year-in-review-2024.pdf"
        assert export_filename(REAL_YEAR, "svg") == "year-in-review-2024.svg"


class TestTheExportEntryPoint:
    """One place a suffix becomes an artefact, for both routes."""

    def test_both_suffixes_render_and_name_their_media_type(self) -> None:
        for suffix, media_type in (
            ("svg", "image/svg+xml"),
            ("pdf", "application/pdf"),
        ):
            export = render_year_export(real_review(), suffix)
            assert export.media_type == media_type == export_media_type(suffix)
            assert export.filename == f"year-in-review-2024.{suffix}"
            assert len(export.content) > 1000
        assert render_year_export(real_review(), "svg").content.startswith(b"<svg")

    def test_an_unknown_suffix_is_a_programming_error(self) -> None:
        with pytest.raises(ValueError, match="unknown export suffix"):
            render_year_export(real_review(), "png")
        with pytest.raises(ValueError, match="unknown export suffix"):
            export_media_type("gif")

    def test_an_unreadable_year_still_renders_a_real_file(self) -> None:
        payload = unavailable_review(
            None, "UTC", "The listening database could not be read."
        )
        assert payload.has_data is False
        assert payload.year == yr.PROMISED_LAST_YEAR
        assert "could not be read" in payload.empty_message
        for suffix in ("svg", "pdf"):
            export = render_year_export(payload, suffix)
            assert len(export.content) > 1000
        assert payload.year == yr.PROMISED_LAST_YEAR


# ---------------------------------------------------------------------------
# 5. The routes
# ---------------------------------------------------------------------------


class TestTheExportRoutes:
    def test_the_svg_route_is_a_real_download(self) -> None:
        review = real_review()
        response = _client(review).get("/year-in-review/export.svg?year=2024")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("image/svg+xml")
        assert response.headers["content-disposition"] == (
            'attachment; filename="year-in-review-2024.svg"'
        )
        assert len(response.content) > 1000
        assert response.content.startswith(b"<svg")
        assert REAL_ARTIST in response.text
        # Byte-for-byte the file the renderer draws from this payload: a length
        # check alone would pass a served *empty* poster, which shows the wrong
        # thing entirely while being comfortably non-empty.
        assert response.content == render_year_svg(review).encode("utf-8")

    def test_the_pdf_route_is_a_real_download(self) -> None:
        review = real_review()
        response = _client(review).get("/year-in-review/export.pdf?year=2024")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("application/pdf")
        assert response.headers["content-disposition"] == (
            'attachment; filename="year-in-review-2024.pdf"'
        )
        assert response.content.startswith(b"%PDF-")
        assert len(response.content) > 1000
        assert response.content == render_year_pdf(review)

    def test_the_two_routes_cannot_disagree_about_the_year(self) -> None:
        """Same payload, both media: neither file can name another year."""
        client = _client(real_review())
        svg = client.get("/year-in-review/export.svg?year=2024").content.decode("utf-8")
        pdf = client.get("/year-in-review/export.pdf?year=2024").content
        assert "2024" in svg and "25,113" in svg
        assert b"2024" in pdf and b"25,113" in pdf

    def test_a_repeat_request_is_a_304_against_the_same_validator(self) -> None:
        client = _client(real_review())
        first = client.get("/year-in-review/export.svg?year=2024")
        assert first.status_code == 200
        etag = first.headers["etag"]
        again = client.get(
            "/year-in-review/export.svg?year=2024", headers={"If-None-Match": etag}
        )
        assert again.status_code == 304
        assert again.content == b""

    def test_the_exports_are_private_and_attached(self) -> None:
        response = _client(real_review()).get("/year-in-review/export.pdf")
        assert "private" in response.headers["cache-control"]
        assert "attachment" in response.headers["content-disposition"]

    def test_an_unreadable_database_still_answers_with_a_file(self) -> None:
        """A download that 500s is not an export: the failure is drawn instead."""
        client = _client(None, raises=True)
        svg = client.get("/year-in-review/export.svg?year=2024")
        pdf = client.get("/year-in-review/export.pdf?year=2024")
        assert svg.status_code == 200 and pdf.status_code == 200
        assert len(svg.content) > 1000 and len(pdf.content) > 1000
        assert svg.content.startswith(b"<svg")
        assert pdf.content.startswith(b"%PDF-")
        assert "could not be read" in svg.text

    def test_an_offline_app_still_answers_with_a_file(self) -> None:
        client = _client(real_review(), db_available=False)
        response = client.get("/year-in-review/export.svg")
        assert response.status_code == 200
        assert response.content.startswith(b"<svg")
        assert "could not be read" in response.text

    def test_the_year_is_validated_on_the_exports_too(self) -> None:
        client = _client(real_review())
        assert client.get("/year-in-review/export.svg?year=99999").status_code == 422
        assert client.get("/year-in-review/export.pdf?year=-1").status_code == 422

    def test_an_empty_year_exports_the_empty_state(self) -> None:
        response = _client(real_review()).get("/year-in-review/export.svg?year=2015")
        assert response.status_code == 200
        assert "2015" in response.text
        assert "No listening" in response.text
