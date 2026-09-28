"""C-13 · chart honesty: every chart states its source query, its period, its row
count and its coverage, and no chart interpolates or fabricates a series.

The three claims the roadmap accepts this item on, and what pins each:

1. **Each chart exposes its query and coverage.**  ``TestEveryChartStatesItsSource``
   renders every chart *partial* through the real Jinja environment and reads the
   four facts off the rendered footer: ``data-chart-query``, the period, the row
   count and a coverage sentence.  A partial that loses its footer fails here.
   ``TestThePageLevelChartsStateTheSameFacts`` does the same for the five charts
   that are inlined in a page rather than a partial (the two all-time
   leaderboards and the skip-rate bars on ``/insights``, the artist page's
   windowed track bars, the track page's feature bars) by rendering the real
   pages through a real app.

2. **The series equals the query for a fixture period.**
   ``TestTheSeriesEqualsTheQuery`` drives ``analytics.provenance.build_daily_series``
   with a fixture query of three days in a five-day window and asserts the
   invariant both ways: every row of the query is a present point with that row's
   own number, and every other day of the window is a gap.

3. **Partial coverage renders the gap rather than smoothing it.**
   ``TestGapsAreRenderedNotSmoothed`` renders the same fixture and counts the SVG:
   three unbroken runs of one day each, two gap markers at the two missing days,
   and no path that spans a gap.

The suite also holds the template's percentage format to
:func:`spotify_ai.analytics.provenance.coverage_phrase` — the sentence is written
once and rendered from one place, so a footer cannot print a number the module
would not.
"""

import re
from datetime import date, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.analytics.provenance import (
    ChartProvenance,
    Coverage,
    build_daily_series,
    coverage_phrase,
    line_segments,
)
from spotify_ai.analytics.schemas import (
    ArtistContext,
    DayOfWeekBreakdown,
    InsightsSummary,
    TopArtistResponse,
    TopTrackResponse,
    TotalStats,
    TrackContext,
    TrackFeatureSet,
)
from spotify_ai.web import pages

# ---------------------------------------------------------------------------
# rendering through the real environment
# ---------------------------------------------------------------------------


def render(template: str, **context: object) -> str:
    """Render a partial the way a route does — the app's own Jinja environment."""
    context.setdefault("db_offline", False)
    return pages._jinja_env.get_template(template).render(**context)


def attribute(html: str, name: str) -> str | None:
    """The first ``name="…"`` value in *html*, or ``None``."""
    match = re.search(rf'{name}="([^"]*)"', html)
    return match.group(1) if match else None


def count(html: str, pattern: str) -> int:
    return len(re.findall(pattern, html))


# ---------------------------------------------------------------------------
# The fixture period: five calendar days, three of them with plays
# ---------------------------------------------------------------------------

WINDOW_START = date(2026, 1, 1)
WINDOW_END = date(2026, 1, 5)

#: What a query returns for this window: two days absent (2 and 4 January).
FIXTURE_ROWS: tuple[tuple[date, int, float], ...] = (
    (date(2026, 1, 1), 5, 0.25),
    (date(2026, 1, 3), 7, 0.35),
    (date(2026, 1, 5), 2, 0.1),
)
FIXTURE_DAYS = {day for day, _, _ in FIXTURE_ROWS}
GAP_DAYS = (date(2026, 1, 2), date(2026, 1, 4))


def fixture_series(**overrides: object):
    kwargs: dict[str, object] = {
        "window_start": WINDOW_START,
        "window_end": WINDOW_END,
        "period_days": 5,
        "period_label": "5 days",
        "query": "get_daily_trend",
    }
    kwargs.update(overrides)
    return build_daily_series(list(FIXTURE_ROWS), **kwargs)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# One context per chart surface, minimal and honest
# ---------------------------------------------------------------------------

#: Every chart partial in the app, with the context that renders it with data and
#: the query whose rows it draws.  This table *is* the "every chart" claim: a new
#: chart partial that is not added here is not covered, and the last test in this
#: file fails when a template in ``templates/partials`` looks like a chart and is
#: missing from the table.
CHART_CASES: tuple[tuple[str, str, dict[str, object], str, int], ...] = (
    (
        "daily-trend",
        "partials/_daily_trend.html",
        {"series": fixture_series(), "days": 5},
        "get_daily_trend",
        3,
    ),
    (
        "top-artists",
        "partials/_top_artists.html",
        {
            "artists": [
                SimpleNamespace(name="A", plays=9, hours=1.0, genre_hint=None),
                SimpleNamespace(name="B", plays=6, hours=0.5, genre_hint=None),
                SimpleNamespace(name="C", plays=3, hours=0.2, genre_hint=None),
            ],
            "period": 30,
            "period_label": "30 days",
        },
        "get_top_artists",
        3,
    ),
    (
        "top-tracks",
        "partials/_top_tracks.html",
        {
            "tracks": [
                SimpleNamespace(
                    name="T1", artist_name="A", plays=4, hours=0.4, spotify_id=None
                ),
                SimpleNamespace(
                    name="T2", artist_name="B", plays=2, hours=0.2, spotify_id=None
                ),
            ],
            "period": 30,
            "period_label": "30 days",
        },
        "get_top_tracks",
        2,
    ),
    (
        "genres",
        "partials/_genres.html",
        {
            "genres": [
                SimpleNamespace(genre="eurodance", plays=40, percentage=80.0),
                SimpleNamespace(genre="pop", plays=10, percentage=20.0),
            ],
            "period": 30,
            "period_label": "30 days",
        },
        "get_genre_distribution",
        2,
    ),
    (
        "mood-map",
        "partials/_mood_map.html",
        {
            "mood_map": SimpleNamespace(
                period_days=30,
                period_label="30 days",
                points=[
                    SimpleNamespace(
                        track_id=1,
                        name="P1",
                        artist_name="A",
                        energy=0.9,
                        valence=0.9,
                        plays=3,
                        quadrant="Happy",
                    )
                ],
                quadrants=[
                    SimpleNamespace(name="Happy", count=1, share=0.5),
                    SimpleNamespace(name="Angry", count=1, share=0.5),
                    SimpleNamespace(name="Sad", count=0, share=0.0),
                    SimpleNamespace(name="Chill", count=0, share=0.0),
                ],
                mapped_tracks=2,
                excluded_tracks=1,
                played_tracks=3,
            )
        },
        "get_mood_map",
        2,
    ),
    (
        "tempo-breakdown",
        "partials/_tempo_breakdown.html",
        {
            "tempo_breakdown": SimpleNamespace(
                period_days=30,
                period_label="30 days",
                buckets=[
                    SimpleNamespace(
                        bucket="Slow",
                        label="Slow (< 90 BPM)",
                        track_count=1,
                        play_count=2,
                        percentage=50.0,
                    ),
                    SimpleNamespace(
                        bucket="Medium",
                        label="Medium (90–120 BPM)",
                        track_count=1,
                        play_count=2,
                        percentage=50.0,
                    ),
                    SimpleNamespace(
                        bucket="Upbeat",
                        label="Upbeat (120–150 BPM)",
                        track_count=0,
                        play_count=0,
                        percentage=0.0,
                    ),
                    SimpleNamespace(
                        bucket="Fast",
                        label="Fast (> 150 BPM)",
                        track_count=0,
                        play_count=0,
                        percentage=0.0,
                    ),
                ],
                mapped_tracks=2,
                total_plays=4,
                played_tracks=3,
                excluded_tracks=1,
            )
        },
        "get_tempo_breakdown",
        2,
    ),
    (
        "listening-clock",
        "partials/_listening_clock.html",
        {
            "clock": SimpleNamespace(
                hours=[
                    SimpleNamespace(hour=h, plays=h, avg_duration_seconds=None)
                    for h in range(24)
                ],
                peak_hour=23,
                peak_plays=23,
                headline_sentence="You press play most at 23:00",
                timezone="UTC",
            )
        },
        "get_hourly_patterns",
        24,
    ),
    (
        "hourly-heatmap",
        "partials/_hourly_heatmap.html",
        {
            "patterns": [
                SimpleNamespace(hour=9, plays=4, avg_duration_seconds=None),
                SimpleNamespace(hour=17, plays=9, avg_duration_seconds=None),
                SimpleNamespace(hour=22, plays=1, avg_duration_seconds=None),
            ]
        },
        "get_hourly_patterns",
        3,
    ),
    (
        "platforms",
        "partials/_platforms.html",
        {
            "platforms": [
                SimpleNamespace(platform="android", plays=800, hours=40.0),
                SimpleNamespace(platform="ios", plays=200, hours=10.0),
            ]
        },
        "get_platform_breakdown",
        2,
    ),
    (
        "streak-calendar",
        "partials/_streak_calendar.html",
        {
            "streak_calendar": SimpleNamespace(
                window_start=date(2025, 9, 28),
                window_end=date(2026, 10, 7),
                weeks=53,
                leading_blanks=0,
                days=[
                    SimpleNamespace(
                        day=date(2025, 9, 28) + timedelta(days=i),
                        plays=i,
                        hours=float(i),
                        level=1,
                    )
                    for i in range(10)
                ],
                listened_days=6,
                current_streak_days=2,
                longest_streak_days=3,
                current_streak_start=date(2025, 10, 1),
                current_streak_end=date(2025, 10, 2),
                longest_streak_start=date(2025, 9, 28),
                longest_streak_end=date(2025, 9, 30),
                headline_sentence="You are on a 2-day streak",
                timezone="UTC",
            )
        },
        "get_streak_calendar",
        10,
    ),
    (
        "explore-chart-bar",
        "partials/_explore_chart.html",
        {
            "chart_type": "bar",
            "period": 30,
            "chart_data": [
                SimpleNamespace(
                    name="T1", artist_name="A", plays=4, hours=0.4, spotify_id=None
                )
            ],
        },
        "get_top_tracks",
        1,
    ),
    (
        "explore-chart-line",
        "partials/_explore_chart.html",
        {"chart_type": "line", "period": 5, "chart_data": fixture_series()},
        "get_daily_trend",
        3,
    ),
    (
        "explore-chart-heatmap",
        "partials/_explore_chart.html",
        {
            "chart_type": "heatmap",
            "period": 30,
            "chart_data": [
                SimpleNamespace(hour=9, plays=4, avg_duration_seconds=None),
                SimpleNamespace(hour=17, plays=9, avg_duration_seconds=None),
            ],
        },
        "get_hourly_patterns",
        2,
    ),
)

CASES = [
    pytest.param(template, context, query, rows, id=name)
    for name, template, context, query, rows in CHART_CASES
]

#: Every chart partial, by file.  The coverage table above must name each one.
CHART_PARTIALS = (
    "_daily_trend.html",
    "_explore_chart.html",
    "_genres.html",
    "_hourly_heatmap.html",
    "_listening_clock.html",
    "_mood_map.html",
    "_platforms.html",
    "_streak_calendar.html",
    "_tempo_breakdown.html",
    "_top_artists.html",
    "_top_tracks.html",
)

PARTIALS_DIR = pages._TEMPLATES_DIR / "partials"


# ---------------------------------------------------------------------------
# 1. Each chart exposes its query and coverage
# ---------------------------------------------------------------------------


class TestEveryChartStatesItsSource:
    """The footer is on the chart, not in a comment: query, period, rows, coverage."""

    @pytest.mark.parametrize("template, context, query, rows", CASES)
    def test_the_footer_states_the_query_the_period_and_the_row_count(
        self, template: str, context: dict, query: str, rows: int
    ) -> None:
        html = render(template, **context)
        assert html.count('data-testid="chart-provenance"') == 1, template
        assert attribute(html, "data-chart-query") == query, template
        assert attribute(html, "data-chart-rows") == str(rows), template
        # A windowed chart states its days; a lifetime one (the clock, the hourly
        # heatmap) states its label instead.  Neither may state nothing.
        assert attribute(html, "data-chart-period-days") not in (None, "") or attribute(
            html, "data-chart-period-label"
        ) not in (None, ""), template

    @pytest.mark.parametrize("template, context, query, rows", CASES)
    def test_the_footer_states_a_coverage(
        self, template: str, context: dict, query: str, rows: int
    ) -> None:
        """Either a fraction with its denominator, or a sentence saying why not."""
        html = render(template, **context)
        coverage = re.search(
            r'data-testid="chart-coverage">(.*?)</span>', html, re.DOTALL
        )
        assert coverage is not None, template
        text = " ".join(coverage.group(1).split())
        assert text, template
        stated = attribute(html, "data-chart-covered")
        if stated is not None:
            assert "% of " in text, (template, text)
            assert attribute(html, "data-chart-total") is not None, template
        else:
            assert "every" in text or "all" in text, (template, text)

    @pytest.mark.parametrize("template, context, query, rows", CASES)
    def test_no_chart_claims_to_interpolate(
        self, template: str, context: dict, query: str, rows: int
    ) -> None:
        html = render(template, **context)
        assert attribute(html, "data-chart-interpolated") == "false", template

    def test_every_chart_partial_is_in_this_table(self) -> None:
        """A chart partial that is not rendered here would be an untested claim.

        The check is deliberately narrow — the partials whose markup is a series
        (an ``<svg>`` or a bar list) rather than rows of text.  Adding a chart
        means adding it to ``CHART_CASES``; this test is what says so.
        """
        chart_markers = re.compile(r"chart_provenance\(")
        found = {
            path.name
            for path in PARTIALS_DIR.glob("*.html")
            if chart_markers.search(path.read_text())
        }
        assert found == set(CHART_PARTIALS)

    def test_no_chart_partial_can_quietly_opt_into_interpolation(self) -> None:
        """``interpolated=true`` is not passed anywhere in the tree."""
        offenders = [
            path.name
            for path in PARTIALS_DIR.glob("*.html")
            if re.search(r"interpolated\s*=\s*(true|True)", path.read_text())
        ]
        assert offenders == []


# ---------------------------------------------------------------------------
# 2. The series equals the query for a fixture period
# ---------------------------------------------------------------------------


class TestTheSeriesEqualsTheQuery:
    """Every row of the fixture query is a present point; nothing else is."""

    def test_the_present_days_are_exactly_the_query_rows(self) -> None:
        series = fixture_series()
        assert {p.day for p in series.points if p.present} == FIXTURE_DAYS
        assert series.present_days == len(FIXTURE_ROWS)
        assert series.provenance.rows == len(FIXTURE_ROWS)

    def test_every_present_point_carries_its_own_row_and_no_others(self) -> None:
        series = fixture_series()
        by_day = {p.day: p for p in series.points}
        for day, plays, hours in FIXTURE_ROWS:
            assert by_day[day].present is True
            assert by_day[day].plays == plays
            assert by_day[day].hours == hours
        # The missing days carry no value at all — not a zero standing in for one.
        for day in GAP_DAYS:
            assert by_day[day].present is False
            assert by_day[day].plays == 0
            assert by_day[day].hours == 0.0

    def test_the_window_is_one_point_per_calendar_day(self) -> None:
        series = fixture_series()
        assert series.window_start == WINDOW_START
        assert series.window_end == WINDOW_END
        assert series.window_days == 5
        assert [p.day for p in series.points] == [
            WINDOW_START + timedelta(days=i) for i in range(5)
        ]
        assert [p.index for p in series.points] == [0, 1, 2, 3, 4]

    def test_the_coverage_is_the_present_days_over_the_window(self) -> None:
        series = fixture_series()
        coverage = series.provenance.coverage
        assert coverage is not None
        assert (coverage.covered, coverage.total) == (3, 5)
        assert coverage.excluded == 2
        assert coverage.is_partial is True
        assert coverage.phrase == coverage_phrase(
            3, 5, unit="days in the window", subject="plays"
        )

    def test_a_row_outside_the_stated_window_widens_it_rather_than_vanishing(
        self,
    ) -> None:
        """Dropping a row the query returned is the bug; the window follows it."""
        series = build_daily_series(
            [(date(2026, 1, 9), 4, 0.1)],
            window_start=date(2026, 1, 1),
            window_end=date(2026, 1, 5),
            period_days=5,
        )
        assert series.window_end == date(2026, 1, 9)
        assert {p.day for p in series.points if p.present} == {date(2026, 1, 9)}

    def test_an_empty_query_is_an_empty_window_not_a_fabricated_one(self) -> None:
        series = build_daily_series(
            [],
            window_start=WINDOW_START,
            window_end=WINDOW_END,
            period_days=5,
        )
        assert series.has_data is False
        assert series.present_days == 0
        assert series.total_plays == 0
        assert series.peak is None
        assert series.segments == ()
        assert len(series.gap_days) == 5

    def test_the_rendered_chart_states_the_querys_row_count(self) -> None:
        html = render("partials/_daily_trend.html", series=fixture_series(), days=5)
        assert attribute(html, "data-chart-query") == "get_daily_trend"
        assert attribute(html, "data-chart-rows") == "3"
        assert attribute(html, "data-chart-covered") == "3"
        assert attribute(html, "data-chart-total") == "5"

    def test_the_rendered_points_are_the_query_rows(self) -> None:
        html = render("partials/_daily_trend.html", series=fixture_series(), days=5)
        rendered_days = set(
            re.findall(r'class="trend-dot" data-day="([^"]+)"', html, re.DOTALL)
        )
        assert rendered_days == {day.isoformat() for day in FIXTURE_DAYS}
        rendered_plays = re.findall(
            r'class="trend-dot" data-day="([^"]+)" data-present="true"\s+data-plays="(\d+)"',
            html,
            re.DOTALL,
        )
        assert dict(rendered_plays) == {
            "2026-01-01": "5",
            "2026-01-03": "7",
            "2026-01-05": "2",
        }


# ---------------------------------------------------------------------------
# 3. Partial coverage renders the gap rather than smoothing it
# ---------------------------------------------------------------------------


class TestGapsAreRenderedNotSmoothed:
    """The line breaks at a gap; the gap gets its own marker at its own day."""

    def test_the_line_is_one_run_per_stretch_of_present_days(self) -> None:
        segments = line_segments(fixture_series().points)
        assert [len(segment) for segment in segments] == [1, 1, 1]

    def test_no_line_spans_a_gap_in_the_rendered_svg(self) -> None:
        html = render("partials/_daily_trend.html", series=fixture_series(), days=5)
        assert count(html, r'class="trend-line"') == 3
        assert set(re.findall(r'class="trend-line" data-segment="(\d+)"', html)) == {
            "0",
            "1",
            "2",
        }
        # Every unbroken run is a single day here, so no path may hold two points.
        assert set(
            re.findall(r'class="trend-line" data-segment="\d+" data-days="(\d+)"', html)
        ) == {"1"}

    def test_the_gaps_are_marked_where_they_are(self) -> None:
        html = render("partials/_daily_trend.html", series=fixture_series(), days=5)
        assert count(html, 'data-present="false"') == 2
        assert set(re.findall(r'data-gap-day="([^"]+)"', html)) == {
            day.isoformat() for day in GAP_DAYS
        }
        # The chart says how many days it had no row for, in words.
        assert "of 5 days have no plays" in html

    def test_an_unbroken_period_draws_one_line(self) -> None:
        series = build_daily_series(
            [(WINDOW_START + timedelta(days=i), i + 1, 0.1) for i in range(5)],
            window_start=WINDOW_START,
            window_end=WINDOW_END,
            period_days=5,
        )
        html = render("partials/_daily_trend.html", series=series, days=5)
        assert count(html, r'class="trend-line"') == 1
        assert count(html, 'data-present="false"') == 0
        assert "days have no plays" not in html

    def test_the_explore_line_chart_breaks_the_same_way(self) -> None:
        html = render(
            "partials/_explore_chart.html",
            chart_type="line",
            period=5,
            chart_data=fixture_series(),
        )
        assert count(html, r'class="trend-line"') == 3
        assert count(html, 'data-present="false"') == 2
        assert attribute(html, "data-chart-rows") == "3"

    def test_a_gap_day_sits_at_its_calendar_position(self) -> None:
        """2 January is drawn one slot along, where 2 January is — not next to the 1st."""
        html = render("partials/_daily_trend.html", series=fixture_series(), days=5)
        first = float(
            re.search(
                r'class="trend-dot" data-day="2026-01-01".*?cx="([\d.]+)"',
                html,
                re.DOTALL,
            ).group(1)
        )
        third = float(
            re.search(
                r'class="trend-dot" data-day="2026-01-03".*?cx="([\d.]+)"',
                html,
                re.DOTALL,
            ).group(1)
        )
        gap_band = re.search(
            r'data-gap-day="2026-01-02".*?x="([\d.]+)"\s+y="[\d.]+"\s+width="([\d.]+)"',
            html,
            re.DOTALL,
        )
        assert gap_band is not None
        gap_centre = float(gap_band.group(1)) + float(gap_band.group(2)) / 2
        # The gap occupies its own calendar slot: 1 Jan, 2 Jan, 3 Jan are evenly
        # spaced, so the band sits exactly where a dot for the 2nd would be.
        assert first < gap_centre < third
        assert abs(gap_centre - (first + third) / 2) < 0.5
        assert abs((third - gap_centre) - (gap_centre - first)) < 0.5


# ---------------------------------------------------------------------------
# 4. One sentence, one format
# ---------------------------------------------------------------------------


class TestTheCoverageSentence:
    """The footer's percentage is the module's, to the character."""

    def test_the_macro_renders_the_modules_phrase(self) -> None:
        series = fixture_series()
        coverage = series.provenance.coverage
        assert coverage is not None
        html = render(
            "partials/_mood_map.html", mood_map=_mood_map(mapped=99, played=100)
        )
        rendered = re.search(
            r'data-testid="chart-coverage">(.*?)</span>', html, re.DOTALL
        ).group(1)
        expected = coverage_phrase(
            99, 100, unit="played tracks", subject="audio features"
        )
        assert " ".join(rendered.split()) == expected
        # …and it is the same shape for the series' own coverage.
        assert coverage.phrase == coverage_phrase(
            3, 5, unit="days in the window", subject="plays"
        )

    @pytest.mark.parametrize(
        "covered, total, expected",
        (
            (99, 100, "99.00 % of 100 plays have features"),
            (347, 349, "99.43 % of 349 played tracks have audio features"),
            (0, 105, "0.00 % of 105 played tracks have audio features"),
            (105, 105, "100.00 % of 105 played tracks have audio features"),
            (0, 0, "0.00 % of 0 plays have features"),
        ),
    )
    def test_the_phrase_always_states_its_denominator(
        self, covered: int, total: int, expected: str
    ) -> None:
        unit = "plays" if total in (100, 0) else "played tracks"
        subject = "features" if total in (100, 0) else "audio features"
        assert coverage_phrase(covered, total, unit=unit, subject=subject) == expected

    def test_full_coverage_is_still_stated(self) -> None:
        coverage = Coverage(
            covered=7, total=7, unit="played tracks", subject="audio features"
        )
        assert coverage.is_partial is False
        assert coverage.excluded == 0
        assert coverage.phrase == "100.00 % of 7 played tracks have audio features"

    def test_a_leaderboard_with_no_denominator_says_so_in_words(self) -> None:
        provenance = ChartProvenance(query="get_top_artists", rows=10, period_days=30)
        assert provenance.coverage is None
        assert provenance.coverage_phrase is None
        assert provenance.is_honest is True


def _mood_map(mapped: int = 2, played: int = 3) -> SimpleNamespace:
    """A mood-map payload with the two numbers the footer's coverage needs."""
    return SimpleNamespace(
        period_days=30,
        period_label="30 days",
        points=[],
        quadrants=[],
        mapped_tracks=mapped,
        excluded_tracks=played - mapped,
        played_tracks=played,
    )


class TestPartialCoverageIsStatedNotDropped:
    """A chart that cannot place every row names the remainder on the chart."""

    def test_the_mood_map_states_its_feature_coverage(self) -> None:
        html = render(
            "partials/_mood_map.html", mood_map=_mood_map(mapped=99, played=100)
        )
        assert 'data-chart-covered="99"' in html
        assert 'data-chart-total="100"' in html
        assert "99.00 % of 100 played tracks have audio features" in html
        # The excluded row is stated in the body too, never folded into a quadrant.
        assert "1 of 100 played tracks have" in html

    def test_the_tempo_breakdown_states_its_feature_coverage(self) -> None:
        tempo = SimpleNamespace(
            period_days=30,
            period_label="30 days",
            buckets=[
                SimpleNamespace(
                    bucket="Slow",
                    label="Slow (< 90 BPM)",
                    track_count=2,
                    play_count=4,
                    percentage=100.0,
                )
            ],
            mapped_tracks=2,
            total_plays=4,
            played_tracks=3,
            excluded_tracks=1,
        )
        html = render("partials/_tempo_breakdown.html", tempo_breakdown=tempo)
        assert 'data-chart-covered="2"' in html
        assert 'data-chart-total="3"' in html
        assert "66.67 % of 3 played tracks have tempo features" in html

    def test_a_partial_coverage_is_not_silently_rounded_up(self) -> None:
        series = fixture_series()
        coverage = series.provenance.coverage
        assert coverage is not None
        assert coverage.percent < 100.0
        html = render("partials/_daily_trend.html", series=series, days=5)
        assert "100.00 %" not in html


# ---------------------------------------------------------------------------
# Live: the same three claims against the real dataset
# ---------------------------------------------------------------------------


@pytest.mark.live
class TestLiveChartHonesty:
    """The series a page draws is the series the query returned, on real data."""

    def test_the_daily_series_equals_the_querys_rows(self) -> None:
        import asyncio

        from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
        from sqlalchemy.pool import NullPool

        from spotify_ai.analytics.service import AnalyticsService
        from spotify_ai.config.settings import Settings
        from spotify_ai.db.session import async_engine

        async def check() -> None:
            engine = create_async_engine(async_engine.url, poolclass=NullPool)
            try:
                async with AsyncSession(engine) as session:
                    service = AnalyticsService(
                        session,
                        data_anchor_date=Settings().effective_data_anchor_date(),
                    )
                    for days in (7, 30, 365):
                        rows = await service.daily_trend(days=days)
                        series = await service.daily_trend_series(days=days)

                        # (a) the series equals the query — both directions
                        assert {p.day for p in series.points if p.present} == {
                            row.date for row in rows
                        }
                        assert series.provenance.rows == len(rows)
                        assert series.provenance.query == "get_daily_trend"

                        # (b) the row count and the coverage are the real ones
                        assert series.present_days == len(rows)
                        assert len(series.points) == series.window_days
                        assert (
                            sum(len(segment) for segment in series.segments)
                            == series.present_days
                        )
                        assert len(series.segments) >= 1
                        coverage = series.provenance.coverage
                        assert coverage is not None
                        assert coverage.covered == series.present_days
                        assert coverage.total == series.window_days
                        assert coverage.excluded == len(series.gap_days)
                        assert coverage.phrase == coverage_phrase(
                            series.present_days,
                            series.window_days,
                            unit="days in the window",
                            subject="plays",
                        )

                        # (c) the gaps are days, and every rendered number is a row's
                        for day in series.gap_days:
                            assert day not in {row.date for row in rows}
                        for point in series.points:
                            if point.present:
                                assert point.plays > 0
            finally:
                await engine.dispose()

        asyncio.run(check())

    def test_the_feature_coverage_the_charts_claim_is_the_measured_count(
        self,
    ) -> None:
        import asyncio

        from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
        from sqlalchemy.pool import NullPool

        from spotify_ai.analytics.service import AnalyticsService
        from spotify_ai.config.settings import Settings
        from spotify_ai.db.session import async_engine

        async def check() -> None:
            engine = create_async_engine(async_engine.url, poolclass=NullPool)
            try:
                async with AsyncSession(engine) as session:
                    service = AnalyticsService(
                        session,
                        data_anchor_date=Settings().effective_data_anchor_date(),
                    )
                    mood = await service.mood_map(period_days=30)
                    tempo = await service.tempo_breakdown(period_days=30)

                    # The denominator is explicit and the parts sum to it (C-3/C-8).
                    assert mood.played_tracks == (
                        mood.mapped_tracks + mood.excluded_tracks
                    )
                    assert len(mood.points) == mood.mapped_tracks
                    assert tempo.played_tracks == (
                        tempo.mapped_tracks + tempo.excluded_tracks
                    )

                    # The footer's sentence is those counts, to the character.
                    assert coverage_phrase(
                        mood.mapped_tracks,
                        mood.played_tracks,
                        unit="played tracks",
                        subject="audio features",
                    ).startswith(
                        f"{mood.mapped_tracks / mood.played_tracks * 100:.2f} %"
                    )
            finally:
                await engine.dispose()

        asyncio.run(check())


# ---------------------------------------------------------------------------
# 7. The page-level charts — "every chart" includes the ones inlined in a page
# ---------------------------------------------------------------------------

#: Charts that live in a *page* template rather than a partial.  They are what
#: makes "every chart" true: the two all-time leaderboards and the skip-rate bars
#: on ``/insights``, the artist page's windowed track bars, and the track page's
#: feature bars.  Each one is a series whose bar width is a number a query
#: returned, so each one owes the reader the same four facts.
PAGE_CHART_TEMPLATES = (
    "insights.html",
    "artist.html",
    "track.html",
)

PAGE_CHART_QUERIES = (
    "get_top_artists",
    "get_top_tracks",
    "get_day_of_week_breakdown",
    "get_artist_top_tracks",
    "get_track_audio_features",
)

_ARTISTS = tuple(
    TopArtistResponse(name=f"Artist {n}", plays=100 - n, hours=2.0, artist_id=n)
    for n in range(20)
)
_TRACKS = tuple(
    TopTrackResponse(name=f"Track {n}", artist_name="DJ Roxx", plays=50 - n, hours=1.0)
    for n in range(20)
)
#: Five of the seven days have a skip rate; the other two are statement-free and
#: render no bar at all, which is the gap this chart has always drawn honestly.
_DOW = tuple(
    DayOfWeekBreakdown(
        day_num=n,
        day_name="Sunday",
        plays=100 + n,
        hours=5.0,
        skip_rate=None if n in (2, 4) else 0.05 * n,
    )
    for n in range(7)
)


class _PageChartsService:
    """Only the payloads the three page-level charts are drawn from.

    Deliberately narrow: every other method these pages call raises, ``_safe``
    catches it and the surface degrades to its empty state — so a footer found in
    the response can only belong to the chart under test.

    ``__getattr__`` is what makes "every other method" true: ``page_insights``
    reaches ``service.listening_clock`` as a *bound attribute*, before ``_safe``
    is ever entered, so a missing method would be an ``AttributeError`` on the
    route rather than a degraded surface.  A stub that answers every name keeps
    the degrade path the only one this fixture can take.
    """

    def __getattr__(self, name: str) -> Any:
        async def _degraded(*_args: object, **_kwargs: object) -> Any:
            msg = f"{name} is not part of this fixture"
            raise RuntimeError(msg)

        return _degraded

    async def insights_summary(self) -> InsightsSummary:
        return InsightsSummary(
            total_stats=TotalStats(
                total_plays=1234,
                total_hours=56.75,
                timespan_years=2.5,
                unique_artists=99,
                unique_tracks=321,
                avg_daily_plays=3.4,
            ),
            monthly_trend=[],
            day_of_week=list(_DOW),
            platform_breakdown=[],
            overall_skip_rate=0.1,
            top_artists_all_time=list(_ARTISTS),
            top_tracks_all_time=list(_TRACKS),
        )

    async def artist_context(
        self, artist_id: int, *, period_days: int = 30
    ) -> ArtistContext:
        return ArtistContext(
            artist_id=artist_id,
            name="DJ Roxx",
            total_plays=189,
            period_days=period_days,
            period_label="30 days",
            period_plays=12,
            period_hours=0.8,
            period_tracks=3,
            top_tracks=[
                TopTrackResponse(
                    name="Roof Garden",
                    artist_name="DJ Roxx",
                    plays=9,
                    hours=0.5,
                    track_id=7,
                ),
                TopTrackResponse(
                    name="Slow Burn",
                    artist_name="DJ Roxx",
                    plays=3,
                    hours=0.3,
                    track_id=8,
                ),
            ],
        )

    async def track_context(self, track_id: int) -> TrackContext:
        return TrackContext(
            track_id=track_id,
            name="Roof Garden",
            artist_name="DJ Roxx",
            total_plays=42,
            features=TrackFeatureSet(
                danceability=0.7,
                energy=0.8,
                loudness=-6.0,
                speechiness=0.05,
                acousticness=0.2,
                instrumentalness=0.0,
                liveness=0.1,
                valence=0.6,
                tempo=118.0,
                key="5",
                mode="1",
                time_signature="4",
            ),
        )


def _page_client() -> TestClient:
    """A real app carrying only the pages router, with the narrow service."""
    app = FastAPI()
    app.state.db_available = True
    app.include_router(pages.router)
    app.dependency_overrides[pages.get_service] = _PageChartsService
    return TestClient(app, raise_server_exceptions=False)


class TestThePageLevelChartsStateTheSameFacts:
    """The same four facts, read off the pages that inline a chart."""

    PAGES = (
        ("/insights", PAGE_CHART_QUERIES[:3]),
        ("/artist/1", PAGE_CHART_QUERIES[3:4]),
        ("/track/1", PAGE_CHART_QUERIES[4:]),
    )

    @pytest.mark.parametrize("path, queries", PAGES)
    def test_each_page_chart_carries_its_query_and_rows(
        self, path: str, queries: tuple[str, ...]
    ) -> None:
        html = _page_client().get(path).text
        for query in queries:
            footer = re.search(
                rf'<footer[^>]*data-chart-query="{re.escape(query)}"[^>]*>(.*?)</footer>',
                html,
                re.DOTALL,
            )
            assert footer is not None, f"{path} has no footer for {query}"
            body = footer.group(1)
            assert 'data-chart-interpolated="false"' in footer.group(0), query
            assert re.search(r'data-chart-rows="\d+"', footer.group(0)), query
            assert 'data-testid="chart-coverage"' in body, query

    def test_the_page_charts_are_exactly_the_ones_the_table_names(self) -> None:
        """A new page-level chart must join the table, or this fails."""
        found: set[str] = set()
        for name in PAGE_CHART_TEMPLATES:
            text = (pages._TEMPLATES_DIR / name).read_text()
            assert "chart_provenance" in text, f"{name} imports no chart footer"
            found.update(re.findall(r'chart_provenance\(\s*"([^"]+)"', text))
        assert found == set(PAGE_CHART_QUERIES), (
            f"page-level charts carry {sorted(found)}, the table names "
            f"{sorted(PAGE_CHART_QUERIES)}"
        )
