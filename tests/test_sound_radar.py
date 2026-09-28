"""C-9 · the recent-sound radar, with the previous period ghosted behind it.

Roadmap acceptance:

"Both series come from one query; the previous-period series is absent (not
zeroed) when there is no prior data, and the chart says so"

The three claims are pinned separately and in that order:

1. **one query** — ``AnalyticsService.recent_sound_radar`` issues exactly one
   fetch, and the statement it sends returns a row per window keyed by
   ``series``; the live half counts the statements that actually reached the
   database with a SQLAlchemy ``before_cursor_execute`` listener.
2. **absent, not zeroed** — when the earlier window mapped no track there is no
   ``previous`` row at all, so every axis's ``previous`` is ``None`` and
   ``previous_available`` is ``False``.  A ``0.0`` there would be a number the
   database never held, so the payload is asserted never to contain one.
3. **the chart says so** — the partial draws no ghost polygon in that case and
   states in words that there is no earlier period.

The axis set, its labels and the chart's hexagon geometry are pinned to each
other, so an axis cannot enter the SQL without a label, a spoke or a table row.
"""

import asyncio
import html as html_lib
import re
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from spotify_ai.analytics.cache import global_query_cache
from spotify_ai.analytics.schemas import (
    RADAR_AXIS_LABELS,
    RadarAxis,
    SoundRadar,
)
from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.db.queries import (
    RADAR_AXES,
    RADAR_CURRENT,
    RADAR_PREVIOUS,
    get_sound_radar,
)
from spotify_ai.services.period import PERIODS
from spotify_ai.web import pages
from spotify_ai.web.surfaces import surface_for

TEMPLATES = Path(pages.__file__).resolve().parent / "templates"
RADAR_TEMPLATE = "partials/_sound_radar.html"

#: The six axes the roadmap row names, in the order it names them.
ROW_AXES = (
    "danceability",
    "energy",
    "speechiness",
    "instrumentalness",
    "valence",
    "acousticness",
)

#: The dataset's first play (measured read-only: 2009-02-17 16:41:24Z).  A window
#: that ends before it is the one case where "no prior data" is a fact rather
#: than a guess, which is what the live half of this file leans on.
DATASET_START = date(2009, 2, 17)


@pytest.fixture(autouse=True)
def empty_cache():
    """The analytics cache is module-global: start every test from cold.

    Without this a payload cached by one test (keyed by window and anchor) is
    served to the next, which turns a mocked-row assertion into an assertion
    about whichever test ran first.
    """
    global_query_cache.clear()
    yield
    global_query_cache.clear()


def _axis_rows(
    current: dict[str, Any] | None,
    previous: dict[str, Any] | None,
    *,
    current_tracks: int = 3,
    previous_tracks: int = 0,
    played_tracks: int = 3,
    current_plays: int = 3,
    previous_plays: int = 0,
) -> list[dict[str, Any]]:
    """The rows ``get_sound_radar`` returns, as the typed query would."""
    rows: list[dict[str, Any]] = []
    if current is not None:
        rows.append(
            {
                "series": RADAR_CURRENT,
                "played_tracks": played_tracks,
                "mapped_tracks": current_tracks,
                "total_plays": current_plays,
                **current,
            }
        )
    if previous is not None:
        rows.append(
            {
                "series": RADAR_PREVIOUS,
                "played_tracks": previous_tracks,
                "mapped_tracks": previous_tracks,
                "total_plays": previous_plays,
                **previous,
            }
        )
    return rows


def _flat(value: float | None) -> dict[str, Any]:
    """Every axis at *value* — a payload where the two series can be compared."""
    return dict.fromkeys(RADAR_AXES, value)


def _service(
    rows: list[dict[str, Any]], anchor: date | None = None
) -> AnalyticsService:
    """A service whose one fetch returns *rows* — nothing reaches a session."""
    service = AnalyticsService(AsyncMock(spec=AsyncSession), data_anchor_date=anchor)
    service._fetch_all = AsyncMock(return_value=rows)
    service._fetch_one = AsyncMock(return_value=None)
    return service


def _radar(**overrides: Any) -> SoundRadar:
    """A complete payload for the template tests."""
    defaults: dict[str, Any] = {
        "period_days": 30,
        "period_label": "30 days",
        "axes": [
            RadarAxis(
                axis=axis,
                label=RADAR_AXIS_LABELS[axis],
                current=round(0.1 * (index + 1), 4),
                previous=round(0.05 * (index + 1), 4),
            )
            for index, axis in enumerate(RADAR_AXES)
        ],
        "current_tracks": 41,
        "current_plays": 41,
        "played_tracks": 82,
        "excluded_tracks": 41,
        "previous_tracks": 4166,
        "previous_plays": 7059,
    }
    return SoundRadar(**{**defaults, **overrides})


def _render(payload: SoundRadar | None, *, db_offline: bool = False) -> str:
    template = pages.templates.env.get_template(RADAR_TEMPLATE)
    return template.render(sound_radar=payload, db_offline=db_offline)


def _polygons(html: str, class_name: str) -> list[str]:
    """Every ``<polygon class="...*class_name*..."`` element in *html*."""
    return re.findall(
        rf'<polygon class="[^"]*{class_name}[^"]*"[^>]*points="([^"]*)"', html
    )


def _points(points: str) -> list[tuple[float, float]]:
    return [
        (float(x), float(y))
        for x, y in (pair.split(",") for pair in points.split() if pair.strip())
    ]


# ---------------------------------------------------------------------------
# (a) the axis set, one place, pinned to its labels, its SQL and its geometry
# ---------------------------------------------------------------------------


class TestTheAxisSetIsPinned:
    def test_the_axes_are_the_six_the_row_names(self) -> None:
        assert RADAR_AXES == ROW_AXES
        assert RADAR_CURRENT != RADAR_PREVIOUS

    def test_every_axis_has_a_label_and_every_label_an_axis(self) -> None:
        assert tuple(RADAR_AXIS_LABELS) == RADAR_AXES
        assert all(RADAR_AXIS_LABELS[axis] for axis in RADAR_AXES)

    def test_the_sql_averages_exactly_the_axes(self) -> None:
        """Six means, one per axis — and no COALESCE turning a NULL into a zero."""
        sql = str(get_sound_radar(period_days=30))
        assert sql.count("AVG(") == len(RADAR_AXES)
        assert "COALESCE(AVG" not in sql
        for axis in RADAR_AXES:
            assert f"AVG(tf.{axis})" in sql
            assert f"tf.{axis} IS NOT NULL" in sql

    def test_the_sql_names_both_windows_from_one_anchor(self) -> None:
        sql = str(get_sound_radar(period_days=30))
        # the previous window ends where the current one starts: one period back
        assert "INTERVAL '1' DAY * :period_days" in sql
        assert "INTERVAL '1' DAY * (2 * :period_days)" in sql
        for series in (RADAR_CURRENT, RADAR_PREVIOUS):
            assert f"'{series}'" in sql
        compiled = get_sound_radar(period_days=90).compile()
        assert compiled.params["period_days"] == 90
        assert compiled.params["data_anchor"] is None

    def test_the_chart_geometry_covers_the_axes_in_draw_order(self) -> None:
        """The template's hexagon table and ``RADAR_AXES`` cannot drift apart."""
        source = (TEMPLATES / RADAR_TEMPLATE).read_text(encoding="utf-8")
        table = re.search(r"\{% set geometry = \{(.*?)\} %\}", source, re.S)
        assert table is not None, "the partial must declare its geometry table"
        keys = re.findall(r'"([a-z]+)":', table.group(1))
        assert tuple(keys) == RADAR_AXES

    def test_every_registered_surface_message_is_the_partials_own(self) -> None:
        """The empty state the sweep renders is the one the registry names."""
        surface = surface_for("sound-radar")
        assert surface.template == RADAR_TEMPLATE
        html = _render(None)
        assert surface.empty_message in html


# ---------------------------------------------------------------------------
# (b) one query, and the ghost is absent rather than zeroed
# ---------------------------------------------------------------------------


class TestBothSeriesComeFromOneQuery:
    def test_one_fetch_answers_both_series(self) -> None:
        service = _service(
            _axis_rows(_flat(0.5), _flat(0.25), previous_tracks=9, previous_plays=11)
        )
        radar = asyncio.run(service.recent_sound_radar(period_days=30))

        assert service._fetch_all.await_count == 1
        assert service._fetch_one.await_count == 0
        assert len(radar.axes) == len(RADAR_AXES)
        assert radar.previous_tracks == 9

    def test_the_window_is_read_off_the_query_not_the_caller(self) -> None:
        service = _service(_axis_rows(_flat(0.5), None))
        radar = asyncio.run(service.recent_sound_radar(period_days=90))
        assert radar.period_days == 90
        assert radar.period_label == "90 days"

    def test_the_previous_series_is_absent_not_zeroed(self) -> None:
        """The acceptance, at the payload: no ghost row, no ghost value, no zero."""
        service = _service(_axis_rows(_flat(0.42), None, played_tracks=82))
        radar = asyncio.run(service.recent_sound_radar(period_days=30))

        assert [a.previous for a in radar.axes] == [None] * len(RADAR_AXES)
        assert 0.0 not in [a.previous for a in radar.axes]
        assert radar.previous_tracks == 0
        assert radar.previous_plays == 0
        assert radar.previous_available is False
        # the series that does exist is untouched by the missing one
        assert [a.current for a in radar.axes] == [0.42] * len(RADAR_AXES)

    def test_a_present_previous_series_is_carried_through(self) -> None:
        service = _service(
            _axis_rows(
                _flat(0.6),
                _flat(0.2),
                current_tracks=344,
                previous_tracks=4166,
                played_tracks=389,
                current_plays=423,
                previous_plays=7059,
            )
        )
        radar = asyncio.run(service.recent_sound_radar(period_days=90))

        assert [a.previous for a in radar.axes] == [0.2] * len(RADAR_AXES)
        assert radar.previous_available is True
        assert radar.current_tracks == 344
        assert radar.previous_tracks == 4166
        assert radar.excluded_tracks == 389 - 344

    def test_a_zero_track_previous_window_is_no_series_at_all(self) -> None:
        """A ``previous`` row whose window mapped nothing is the absent case too.

        The query returns a row per window it has *plays* for; a window whose
        plays all lack features maps zero tracks, and a mean over zero tracks is
        not a shape.  It must read as absent, never as six zeros.
        """
        service = _service(
            _axis_rows(
                _flat(0.5),
                _flat(None),
                previous_tracks=0,
                previous_plays=12,
            )
        )
        radar = asyncio.run(service.recent_sound_radar(period_days=30))
        assert [a.previous for a in radar.axes] == [None] * len(RADAR_AXES)
        assert radar.previous_available is False

    def test_a_period_with_no_shape_has_no_axes(self) -> None:
        service = _service(
            _axis_rows(_flat(None), _flat(0.3), current_tracks=0, played_tracks=7)
        )
        radar = asyncio.run(service.recent_sound_radar(period_days=30))

        assert radar.axes == []
        assert radar.previous_available is False
        assert radar.played_tracks == 7
        assert radar.excluded_tracks == 7

    def test_no_rows_at_all_is_an_empty_payload_not_an_error(self) -> None:
        service = _service([])
        radar = asyncio.run(service.recent_sound_radar(period_days=30))
        assert radar.axes == []
        assert radar.current_tracks == 0
        assert radar.previous_available is False

    def test_the_cache_serves_the_second_call(self) -> None:
        service = _service(_axis_rows(_flat(0.5), None))
        first = asyncio.run(service.recent_sound_radar(period_days=7))
        second = asyncio.run(service.recent_sound_radar(period_days=7))
        assert service._fetch_all.await_count == 1
        assert first is second


# ---------------------------------------------------------------------------
# (c) the chart: the ghost, and the sentence when there is none
# ---------------------------------------------------------------------------


class TestTheChartSaysSo:
    def test_the_ghost_is_drawn_behind_the_period(self) -> None:
        radar = _radar()
        html = _render(radar)

        current = _polygons(html, "radar-current")
        previous = _polygons(html, "radar-previous")
        assert len(current) == 1
        assert len(previous) == 1
        assert len(_points(current[0])) == len(RADAR_AXES)
        assert len(_points(previous[0])) == len(RADAR_AXES)
        # a radar, not a copy of it: the two series are drawn differently
        assert current[0] != previous[0]
        assert f'data-previous-tracks="{radar.previous_tracks}"' in html

    def test_without_a_prior_period_no_ghost_is_drawn(self) -> None:
        radar = _radar(
            axes=[a.model_copy(update={"previous": None}) for a in _radar().axes],
            previous_tracks=0,
            previous_plays=0,
        )
        html = _render(radar)

        assert _polygons(html, "radar-previous") == []
        assert 'data-testid="sound-radar-previous"' not in html
        # four rings plus the period's own polygon, and nothing else
        assert html.count("<polygon") == 5
        assert 'data-previous-available="false"' in html
        assert 'data-previous-available="true"' not in html

    def test_the_absent_case_is_stated_in_words(self) -> None:
        radar = _radar(
            axes=[a.model_copy(update={"previous": None}) for a in _radar().axes],
            previous_tracks=0,
        )
        html = _render(radar)
        note = re.search(r'<p class="radar-ghost-note"[^>]*>(.*?)</p>', html, re.S)
        assert note is not None
        text = " ".join(note.group(1).split())
        assert "absent, not zero" in text
        assert "predecessor" not in text

    def test_the_present_case_is_stated_in_words(self) -> None:
        html = _render(_radar())
        note = re.search(r'<p class="radar-ghost-note"[^>]*>(.*?)</p>', html, re.S)
        assert note is not None
        text = " ".join(note.group(1).split())
        assert "predecessor" in text
        assert "absent, not zero" not in text

    def test_every_axis_is_drawn_and_tabled(self) -> None:
        html = _render(_radar())
        for axis in RADAR_AXES:
            assert f'data-radar-axis="{axis}"' in html
            assert f'data-radar-row="{axis}"' in html
            assert RADAR_AXIS_LABELS[axis] in html_lib.unescape(html)

    def test_the_previous_column_is_a_dash_when_there_is_no_previous(self) -> None:
        radar = _radar(
            axes=[a.model_copy(update={"previous": None}) for a in _radar().axes],
            previous_tracks=0,
        )
        html = _render(radar)
        cells = re.findall(
            r'<td class="radar-value-previous"[^>]*>(.*?)</td>', html, re.S
        )
        assert len(cells) == len(RADAR_AXES)
        assert all(cell.strip() == "—" for cell in cells), cells

    def test_the_denominator_is_stated_beside_the_means(self) -> None:
        html = _render(_radar())
        assert "41 of" in html and "82 played tracks" in html
        assert "excluded from the means" in html

    def test_a_period_with_no_shape_renders_its_empty_state(self) -> None:
        radar = _radar(axes=[], current_tracks=0, played_tracks=12)
        html = _render(radar)
        assert 'data-surface-state="empty"' in html
        assert surface_for("sound-radar").empty_message in html
        assert "12 tracks were played" in html
        assert "ui-surface-state--empty" in html

    def test_no_payload_renders_the_registered_empty_state(self) -> None:
        html = _render(None)
        assert 'data-surface="sound-radar"' in html
        assert 'data-surface-state="empty"' in html
        assert surface_for("sound-radar").empty_message in html

    def test_the_error_state_names_the_database(self) -> None:
        html = _render(None, db_offline=True)
        assert 'data-surface-state="error"' in html
        assert 'role="alert"' in html
        assert "database" in html


# ---------------------------------------------------------------------------
# (d) the page asks for it, and survives its failure
# ---------------------------------------------------------------------------


class TestTheInsightsPage:
    def _app(self, radar: Any) -> FastAPI:
        """The pages router on a minimal app whose service is stubbed.

        The summary's shape is what ``insights.html`` reads (totals and the
        all-time lists); everything else the page asks for is answered with
        ``None``, which is ``_safe``'s own fallback and renders a surface's
        empty state.
        """

        class StubService:
            async def insights_summary(self) -> Any:
                return SimpleNamespace(
                    total_stats=SimpleNamespace(
                        total_plays=100,
                        total_hours=5.0,
                        timespan_years=1.0,
                        unique_artists=10,
                        unique_tracks=20,
                        avg_daily_plays=10.0,
                    ),
                    monthly_trend=[],
                    day_of_week=[],
                    platform_breakdown=[],
                    overall_skip_rate=0.05,
                    top_artists_all_time=[],
                    top_tracks_all_time=[],
                )

            async def stats_home(self, **_: Any) -> Any:
                return None

            async def mood_map(self, **_: Any) -> Any:
                return None

            async def listening_clock(self, **_: Any) -> Any:
                return None

            async def tempo_breakdown(self, **_: Any) -> Any:
                return None

            async def recent_sound_radar(self, **_: Any) -> Any:
                if isinstance(radar, Exception):
                    raise radar
                return radar

            async def streak_calendar(self, **_: Any) -> Any:
                return None

        app = FastAPI()
        app.state.db_available = True
        app.include_router(pages.router)
        app.dependency_overrides[pages.get_service] = StubService
        return app

    def test_the_page_renders_the_radar_with_its_ghost(self) -> None:
        client = TestClient(self._app(_radar()), raise_server_exceptions=False)
        response = client.get("/insights")

        assert response.status_code == 200
        assert "Recent-sound radar" in response.text
        assert 'data-testid="sound-radar"' in response.text
        assert 'data-previous-available="true"' in response.text

    def test_a_failed_radar_query_degrades_to_the_empty_state(self) -> None:
        client = TestClient(
            self._app(RuntimeError("radar query blew up")),
            raise_server_exceptions=False,
        )
        response = client.get("/insights")

        assert response.status_code == 200
        assert 'data-testid="sound-radar"' in response.text
        assert 'data-surface-state="empty"' in response.text


# ---------------------------------------------------------------------------
# (e) live: the real dataset answers the real query
# ---------------------------------------------------------------------------


async def _live_radar(
    period_days: int,
    anchor: date | None,
    *,
    count_statements: bool = False,
) -> tuple[SoundRadar, list[str]]:
    """Run the service against the live database, in this test's own engine.

    A throwaway engine with no pool, disposed here: an async engine is bound to
    the loop that opened it, so the app's module-global session factory hands a
    later test's loop a connection from an earlier one (C-8's follow-up).
    """
    from spotify_ai.db.session import async_engine

    engine = create_async_engine(async_engine.url, poolclass=NullPool)
    seen: list[str] = []

    def _capture(conn, cursor, statement, parameters, context, executemany):
        seen.append(statement)

    if count_statements:
        event.listen(engine.sync_engine, "before_cursor_execute", _capture)
    try:
        async with AsyncSession(engine) as session:
            service = AnalyticsService(session, data_anchor_date=anchor)
            radar = await service.recent_sound_radar(period_days=period_days)
    finally:
        if count_statements:
            event.remove(engine.sync_engine, "before_cursor_execute", _capture)
        await engine.dispose()
    return radar, seen


@pytest.mark.live
class TestLiveSoundRadar:
    """The two acceptance halves, measured against the real 271,650 plays."""

    def test_both_series_arrive_from_one_statement(self) -> None:
        radar, seen = asyncio.run(_live_radar(90, None, count_statements=True))
        statements = [s for s in seen if "played_tracks" in s]
        assert len(statements) == 1, f"{len(statements)} radar statements: {statements}"
        assert statements[0].count("AVG(tf.") == len(RADAR_AXES)
        assert radar.current_tracks > 0, "the live 90-day window has no mapped tracks"

    def test_the_live_90_day_window_has_a_ghost(self) -> None:
        radar, _ = asyncio.run(_live_radar(90, None))
        assert len(radar.axes) == len(RADAR_AXES)
        assert radar.previous_tracks > 0
        assert radar.previous_available is True
        assert all(
            a.previous is not None and 0.0 <= a.previous <= 1 for a in radar.axes
        )
        assert all(0.0 <= a.current <= 1 for a in radar.axes)
        # a real second series, not an echo of the first
        assert any(a.current != a.previous for a in radar.axes), radar.axes

    def test_a_window_before_the_first_play_has_no_previous_series(self) -> None:
        """No prior data is a fact here, not a guess: nothing predates 2009-02-17.

        The 30 days before *DATASET_START* - 30 days is empty, so the query must
        return no ``previous`` row and the payload must carry no ghost value.
        """
        radar, _ = asyncio.run(_live_radar(30, DATASET_START))
        assert len(radar.axes) == len(RADAR_AXES)
        assert radar.current_tracks > 0
        assert [a.previous for a in radar.axes] == [None] * len(RADAR_AXES)
        assert radar.previous_tracks == 0
        assert radar.previous_available is False

    @pytest.mark.parametrize("period", PERIODS, ids=lambda p: p.slug)
    def test_every_periods_series_are_whole_or_absent(self, period: Any) -> None:
        """Never a half ghost, and never a zero standing in for one."""
        radar, _ = asyncio.run(_live_radar(period.days, None))
        assert radar.period_days == period.days
        assert radar.period_label == period.label
        previous = [a.previous for a in radar.axes]
        if radar.previous_tracks:
            assert all(value is not None for value in previous)
            assert radar.previous_available is True
        else:
            assert previous == [None] * len(RADAR_AXES)
            assert radar.previous_available is False
        assert 0.0 not in previous, "an absent previous series must not read as 0.0"
        assert radar.excluded_tracks == max(
            radar.played_tracks - radar.current_tracks, 0
        )

    def test_the_live_payload_renders_the_chart_it_describes(self) -> None:
        """Real rows, real payload, real HTML: the chart and the data agree."""
        ghosted, _ = asyncio.run(_live_radar(90, None))
        absent, _ = asyncio.run(_live_radar(30, DATASET_START))

        with_ghost = _render(ghosted)
        without_ghost = _render(absent)

        assert len(_polygons(with_ghost, "radar-previous")) == 1
        assert _polygons(without_ghost, "radar-previous") == []
        assert "absent, not zero" in " ".join(without_ghost.split())
        assert "predecessor" in " ".join(with_ghost.split())
        assert f'data-current-tracks="{ghosted.current_tracks}"' in with_ghost
