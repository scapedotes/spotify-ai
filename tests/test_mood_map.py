"""C-3 · the mood map, measured.

The roadmap's rule is the subject of this suite: the quadrant counts are the
period's **feature-bearing** tracks — tracks that were played in the window *and*
carry usable audio features — with the feature-less remainder stated as an
excluded figure rather than dropped.  This file pins the claims C-3 is accepted
on:

1. the window is named in the SQL and travels on the row, for each of the five
   periods, and no aggregate reads the wall clock (the ``_trailing_window()``
   discipline ``tests/test_date_anchor.py`` guards);
2. the plotted points are exactly the query's rows — no sampling, no private
   slice — and the four quadrant counts are the SQL's own, so
   ``sum(quadrant counts) == mapped_tracks == len(points)``;
3. a track with a feature row but no usable energy/valence, or no feature row at
   all, has **no** mood: it is counted in the excluded figure and never folded
   into a quadrant;
4. the four names are the roadmap's — Happy / Angry / Sad / Chill — and the axes
   are energy × valence.

The row-count claim runs through :class:`AnalyticsService`: the service is handed
a session whose rows carry the window its SQL bound and the quadrant counts its
SQL computed, and the HTML the template produces is counted.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.db.queries import (
    MOOD_QUADRANTS,
    get_mood_map,
    get_mood_map_excluded,
)
from spotify_ai.services.period import PERIODS, resolve_period
from spotify_ai.web.pages import _jinja_env

FIVE = tuple(PERIODS)

WINDOW_PREDICATE = "INTERVAL '1' DAY * :period_days"
WINDOW_COLUMN = ":period_days AS period_days"


# ---------------------------------------------------------------------------
# The quadrant rule, re-derived here as an independent check on the SQL
# ---------------------------------------------------------------------------


def quadrant_of(energy: float, valence: float) -> str:
    """The documented cut: 0.5 on both axes, low valence + high energy is Angry."""
    if valence >= 0.5 and energy >= 0.5:
        return "Happy"
    if valence < 0.5 and energy >= 0.5:
        return "Angry"
    if valence < 0.5 and energy < 0.5:
        return "Sad"
    return "Chill"


#: Five tracks, each landing in a distinct place including the two boundaries.
FEATURES: list[dict[str, Any]] = [
    {
        "id": 1,
        "name": "Top Right",
        "artist": "A",
        "energy": 0.9,
        "valence": 0.9,
        "plays": 5,
    },
    {
        "id": 2,
        "name": "Top Left",
        "artist": "B",
        "energy": 0.9,
        "valence": 0.1,
        "plays": 4,
    },
    {
        "id": 3,
        "name": "Bottom Left",
        "artist": "C",
        "energy": 0.1,
        "valence": 0.1,
        "plays": 3,
    },
    {
        "id": 4,
        "name": "Bottom Right",
        "artist": "D",
        "energy": 0.1,
        "valence": 0.9,
        "plays": 2,
    },
    # Exactly on the cut: both >= 0.5, so Happy — the boundary belongs to one quadrant.
    {
        "id": 5,
        "name": "On The Cut",
        "artist": "E",
        "energy": 0.5,
        "valence": 0.5,
        "plays": 1,
    },
]


class _Result:
    """The slice of a SQLAlchemy result ``AnalyticsService._fetch*`` touches."""

    def __init__(self, columns: list[str], rows: list[tuple]) -> None:
        self._columns = columns
        self._rows = rows

    def fetchall(self) -> list[tuple]:
        return list(self._rows)

    def one_or_none(self) -> tuple | None:
        return self._rows[0] if self._rows else None

    def keys(self) -> list[str]:
        return list(self._columns)


class _MoodSession:
    """Answers the two mood statements the way the live SQL answers them.

    The quadrant counts and the ``mapped_tracks`` total are computed here from
    the *same* point list the query would return, so the fake cannot accidentally
    make the service's sum match a different number than its rows.
    """

    def __init__(self, features: list[dict[str, Any]], excluded: int) -> None:
        self.features = features
        self.excluded = excluded
        self.statements: list[str] = []

    async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> _Result:
        sql = str(stmt)
        self.statements.append(sql)
        days = stmt.compile().params["period_days"]

        if "quadrant_count" in sql:
            quadrants = {name: 0 for name in MOOD_QUADRANTS}
            for f in self.features:
                quadrants[quadrant_of(f["energy"], f["valence"])] += 1
            rows = [
                (
                    f["id"],
                    f["name"],
                    f["artist"],
                    f["energy"],
                    f["valence"],
                    f["plays"],
                    quadrant_of(f["energy"], f["valence"]),
                    quadrants[quadrant_of(f["energy"], f["valence"])],
                    len(self.features),
                    days,
                )
                for f in self.features
            ]
            rows.sort(key=lambda r: (-r[5], r[1]))
            return _Result(
                [
                    "track_id",
                    "name",
                    "artist_name",
                    "energy",
                    "valence",
                    "plays",
                    "quadrant",
                    "quadrant_count",
                    "mapped_tracks",
                    "period_days",
                ],
                rows,
            )

        if "excluded_tracks" in sql:
            return _Result(
                ["played_tracks", "excluded_tracks", "period_days"],
                [(len(self.features) + self.excluded, self.excluded, days)],
            )

        raise AssertionError(f"unexpected statement: {sql[:80]}")

    def reset(self) -> None:
        self.statements.clear()


def _service(
    features: list[dict[str, Any]] | None = None, excluded: int = 0
) -> tuple[AnalyticsService, _MoodSession]:
    rows = _MoodSession(list(features if features is not None else FEATURES), excluded)
    session = AsyncMock(spec=AsyncSession)
    session.execute = AsyncMock(side_effect=rows.execute)
    return AnalyticsService(session), rows


def _render(name: str, **context: Any) -> str:
    return _jinja_env.get_template(name).render(**context)


@pytest.fixture(autouse=True)
def _cold_cache() -> Any:
    """Each claim is measured against its own queries, not a warm cache."""
    from spotify_ai.analytics.cache import global_query_cache

    global_query_cache.clear()
    yield
    global_query_cache.clear()


# ---------------------------------------------------------------------------
# 1. The window is named in the SQL, for every period; nothing reads the clock
# ---------------------------------------------------------------------------


class TestEveryPeriodNamesItsWindow:
    @pytest.mark.parametrize("period", FIVE, ids=lambda p: p.slug)
    def test_the_where_clause_names_the_window(self, period: Any) -> None:
        for stmt in (
            get_mood_map(period_days=period.days),
            get_mood_map_excluded(period_days=period.days),
        ):
            assert WINDOW_PREDICATE in str(stmt)

    @pytest.mark.parametrize("period", FIVE, ids=lambda p: p.slug)
    def test_the_row_carries_the_window(self, period: Any) -> None:
        for factory in (get_mood_map, get_mood_map_excluded):
            stmt = factory(period_days=period.days)
            assert WINDOW_COLUMN in str(stmt)
            assert stmt.compile().params["period_days"] == period.days

    def test_five_periods_are_five_windows(self) -> None:
        bound = {
            get_mood_map(period_days=p.days).compile().params["period_days"]
            for p in FIVE
        }
        assert bound == {p.days for p in FIVE}

    @pytest.mark.parametrize("period", FIVE, ids=lambda p: p.slug)
    def test_no_mood_query_reads_the_wall_clock(self, period: Any) -> None:
        """The dataset stops in the past: a NOW() window would answer nothing."""
        for factory in (get_mood_map, get_mood_map_excluded):
            sql = str(factory(period_days=period.days))
            assert "NOW()" not in sql
            assert "CURRENT_DATE" not in sql
            assert "CURRENT_TIMESTAMP" not in sql
            assert "LOCALTIMESTAMP" not in sql

    def test_the_window_is_read_off_the_query_not_the_caller(self) -> None:
        """A "7d" heading can never sit over a 30-day cloud (the stats_home shape)."""
        service, _ = _service()
        mood = asyncio.run(service.mood_map(period_days=7))
        assert mood.period_days == 7
        assert mood.period_label == resolve_period(7).label


# ---------------------------------------------------------------------------
# 2. Plotted points == query rows; quadrant counts are the SQL's own
# ---------------------------------------------------------------------------


class TestPointsEqualQueryRows:
    @pytest.mark.parametrize("period", FIVE, ids=lambda p: p.slug)
    def test_one_point_per_returned_row(self, period: Any) -> None:
        service, rows = _service()
        mood = asyncio.run(service.mood_map(period_days=period.days))
        assert len(mood.points) == len(rows.features)

    @pytest.mark.parametrize("period", FIVE, ids=lambda p: p.slug)
    def test_quadrants_sum_to_the_plotted_points(self, period: Any) -> None:
        service, _ = _service()
        mood = asyncio.run(service.mood_map(period_days=period.days))
        assert sum(q.count for q in mood.quadrants) == len(mood.points)
        assert mood.mapped_tracks == len(mood.points)

    @pytest.mark.parametrize("period", FIVE, ids=lambda p: p.slug)
    def test_each_quadrant_count_matches_its_own_points(self, period: Any) -> None:
        service, _ = _service()
        mood = asyncio.run(service.mood_map(period_days=period.days))
        for q in mood.quadrants:
            assert q.count == sum(1 for p in mood.points if p.quadrant == q.name)

    @pytest.mark.parametrize("period", FIVE, ids=lambda p: p.slug)
    def test_the_template_draws_one_circle_per_point(self, period: Any) -> None:
        service, _ = _service()
        mood = asyncio.run(service.mood_map(period_days=period.days))
        html = _render("partials/_mood_map.html", mood_map=mood)
        assert html.count('class="mood-point"') == len(mood.points)
        for q in mood.quadrants:
            group = html.split(f"mood-points-{q.name.lower()}", 1)[1].split("</g>", 1)[
                0
            ]
            assert group.count('class="mood-point"') == q.count
        # The block states the count it plotted, and the window it plotted over.
        assert f'data-mapped-tracks="{len(mood.points)}"' in html
        assert f'data-period-days="{period.days}"' in html

    def test_the_point_count_is_the_query_row_count_for_the_live_sql(self) -> None:
        """The claim is about the SQL too: it selects one row per mapped track.

        One row per track is enforced by the ``GROUP BY`` on the track and its
        feature columns — a track played N times still contributes one point.
        """
        sql = str(get_mood_map(period_days=30))
        assert "GROUP BY lh.track_id" in sql.replace("\n", " ").replace("  ", " ")
        assert "COUNT(*) OVER ()" in sql  # mapped_tracks, computed in SQL
        assert "COUNT(*) OVER (PARTITION BY quadrant)" in sql


# ---------------------------------------------------------------------------
# 3. A track the map cannot place has no mood
# ---------------------------------------------------------------------------


class TestNoFeaturesMeansNoMood:
    def test_excluded_tracks_are_not_counted_as_a_mood(self) -> None:
        """Five feature-bearing tracks, two played tracks with no features."""
        service, _ = _service(excluded=2)
        mood = asyncio.run(service.mood_map(period_days=30))
        assert len(mood.points) == len(FEATURES)
        assert mood.mapped_tracks == len(FEATURES)
        assert mood.excluded_tracks == 2
        assert mood.played_tracks == len(FEATURES) + 2
        # The two feature-less tracks are nowhere in the quadrant counts.
        assert sum(q.count for q in mood.quadrants) == mood.mapped_tracks
        assert mood.played_tracks == mood.mapped_tracks + mood.excluded_tracks

    def test_the_page_states_the_excluded_figure_rather_than_dropping_it(self) -> None:
        service, _ = _service(excluded=2)
        mood = asyncio.run(service.mood_map(period_days=30))
        html = _render("partials/_mood_map.html", mood_map=mood)
        assert (
            f"{mood.excluded_tracks} of {mood.played_tracks} played tracks have no"
            in html
        )
        assert 'data-excluded-tracks="2"' in html

    def test_an_excluded_track_is_not_plotted_and_not_named(self) -> None:
        """A feature-less track has no point and cannot appear in the list."""
        service, _ = _service(excluded=1)
        mood = asyncio.run(service.mood_map(period_days=30))
        html = _render("partials/_mood_map.html", mood_map=mood)
        assert "Ghost With No Features" not in html  # only feature rows are rows
        assert len(mood.points) == len(FEATURES)

    def test_a_null_axis_pair_cannot_fall_through_into_a_quadrant(self) -> None:
        """A feature row missing energy/valence is excluded, not defaulted.

        A bare CASE would send a NULL pair to its ELSE branch (here Chill) and
        silently count a track with no mood as a mood.  The query therefore filters
        both columns NOT NULL and the excluded query counts the incomplete row.
        """
        sql = str(get_mood_map(period_days=30))
        assert "tf.energy IS NOT NULL" in sql
        assert "tf.valence IS NOT NULL" in sql
        excluded_sql = str(get_mood_map_excluded(period_days=30))
        assert "tf.energy IS NULL" in excluded_sql
        assert "tf.valence IS NULL" in excluded_sql
        assert "tf.track_id IS NULL" in excluded_sql

    def test_both_queries_agree_on_the_denominator(self) -> None:
        """mapped_tracks (map) + excluded_tracks (excluded) == played_tracks."""
        service, _ = _service(excluded=3)
        mood = asyncio.run(service.mood_map(period_days=90))
        assert mood.mapped_tracks + mood.excluded_tracks == mood.played_tracks


# ---------------------------------------------------------------------------
# 4. The names are the roadmap's, and the axes are energy × valence
# ---------------------------------------------------------------------------


class TestTheNamesAndTheAxes:
    def test_the_four_names_in_display_order(self) -> None:
        assert MOOD_QUADRANTS == ("Happy", "Angry", "Sad", "Chill")
        service, _ = _service()
        mood = asyncio.run(service.mood_map(period_days=30))
        assert [q.name for q in mood.quadrants] == list(MOOD_QUADRANTS)
        assert {p.quadrant for p in mood.points} <= set(MOOD_QUADRANTS)

    def test_the_boundary_belongs_to_exactly_one_quadrant(self) -> None:
        """0.5/0.5 is Happy; moving either axis across the cut moves the name."""
        assert quadrant_of(0.5, 0.5) == "Happy"
        assert quadrant_of(0.5, 0.499) == "Angry"
        assert quadrant_of(0.499, 0.499) == "Sad"
        assert quadrant_of(0.499, 0.5) == "Chill"
        service, _ = _service()
        mood = asyncio.run(service.mood_map(period_days=30))
        on_cut = next(p for p in mood.points if p.name == "On The Cut")
        assert on_cut.quadrant == "Happy"

    def test_the_plot_places_valence_on_x_and_energy_on_y(self) -> None:
        service, _ = _service()
        mood = asyncio.run(service.mood_map(period_days=30))
        html = _render("partials/_mood_map.html", mood_map=mood)
        point = next(p for p in mood.points if p.name == "Top Right")
        cx = f'cx="{point.valence * 100:.2f}"'
        cy = f'cy="{(1 - point.energy) * 100:.2f}"'
        assert cx in html and cy in html

    def test_the_share_is_the_count_over_the_mapped_total(self) -> None:
        service, _ = _service(features=FEATURES[:4])  # one per quadrant
        mood = asyncio.run(service.mood_map(period_days=30))
        for q in mood.quadrants:
            assert q.count == 1
            assert q.share == pytest.approx(0.25)

    def test_an_empty_period_is_zero_not_an_error(self) -> None:
        service, _ = _service(features=[], excluded=0)
        mood = asyncio.run(service.mood_map(period_days=30))
        assert mood.points == []
        assert mood.mapped_tracks == 0
        assert [q.count for q in mood.quadrants] == [0, 0, 0, 0]
        assert [q.share for q in mood.quadrants] == [0.0, 0.0, 0.0, 0.0]
        html = _render("partials/_mood_map.html", mood_map=mood)
        assert 'data-mapped-tracks="0"' in html


# ---------------------------------------------------------------------------
# 5. The block states what it cannot show, and the page carries it
# ---------------------------------------------------------------------------


class TestThePageContract:
    def test_no_payload_states_its_empty_state(self) -> None:
        """A payload that never arrived renders a *stated* empty block.

        C-3 pinned "renders nothing" here, on the grounds that the page's own
        degraded banner carries the failure.  B-4 removes that exception: a
        region that vanishes is a blank the owner cannot tell apart from a
        rendering bug, so the block now stays and says why it has nothing —
        still without inventing a single number (no ``data-mapped-tracks``).
        """
        html = _render("partials/_mood_map.html", mood_map=None)
        assert 'id="mood-map"' in html
        assert "data-mapped-tracks" not in html
        assert 'data-surface-state="empty"' in html
        assert "ui-surface-state-message" in html

    def test_undefined_payload_states_its_empty_state(self) -> None:
        html = _render("partials/_mood_map.html")
        assert 'id="mood-map"' in html
        assert "data-mapped-tracks" not in html
        assert 'data-surface-state="empty"' in html

    def test_an_unreachable_database_states_the_error_instead(self) -> None:
        """The two non-data states are different answers, and the block says so."""
        html = _render("partials/_mood_map.html", mood_map=None, db_offline=True)
        assert 'data-surface-state="error"' in html
        assert "database" in html
        assert "data-mapped-tracks" not in html

    def test_the_insights_template_includes_the_block(self) -> None:
        from types import SimpleNamespace

        from spotify_ai.analytics.schemas import InsightsSummary, TotalStats

        service, _ = _service()
        mood = asyncio.run(service.mood_map(period_days=30))
        data = InsightsSummary(
            total_stats=TotalStats(
                total_plays=0,
                total_hours=0.0,
                timespan_years=0.0,
                unique_artists=0,
                unique_tracks=0,
                avg_daily_plays=0.0,
            ),
            monthly_trend=[],
            day_of_week=[],
            platform_breakdown=[],
            overall_skip_rate=None,
            top_artists_all_time=[],
            top_tracks_all_time=[],
        )
        html = _render(
            "insights.html",
            data=data,
            mood_map=mood,
            db_offline=False,
            period=30,
            period_slug="30d",
            period_label="30 days",
            request=SimpleNamespace(
                url=SimpleNamespace(path="/insights"),
                query_params={"period": "30d"},
                cookies={},
                app=SimpleNamespace(
                    state=SimpleNamespace(queue_playback_enabled=False)
                ),
            ),
        )
        assert 'id="mood-map"' in html
        assert html.count('class="mood-point"') == len(mood.points)
        assert "Angry" in html and "Happy" in html and "Sad" in html and "Chill" in html


# ---------------------------------------------------------------------------
# 6. The live database: the counts are real, for all five periods
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def live_engine() -> Any:
    """The real database, or a skip when it is unreachable."""
    from spotify_ai.db.session import sync_engine

    try:
        with sync_engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 — any failure means "unreachable"
        pytest.skip(f"live database unreachable: {exc}")
    return sync_engine


@pytest.mark.live
class TestTheLiveDatabase:
    """One real result set per period, and the three invariants on each."""

    def _run(self, engine: Any, stmt: Any, period_days: int) -> list:
        """Execute the real SQL; the COALESCE falls back to the recorded anchor."""
        with engine.connect() as conn:
            return list(conn.execute(stmt, {"period_days": period_days}).mappings())

    @pytest.mark.parametrize("period", FIVE, ids=lambda p: p.slug)
    def test_counts_sum_to_the_plotted_rows(
        self, live_engine: Any, period: Any
    ) -> None:
        rows = self._run(
            live_engine, get_mood_map(period_days=period.days), period.days
        )
        excluded = self._run(
            live_engine, get_mood_map_excluded(period_days=period.days), period.days
        )[0]
        counts: dict[str, int] = {}
        for r in rows:
            counts[r["quadrant"]] = int(r["quadrant_count"])
        mapped = int(rows[0]["mapped_tracks"]) if rows else 0

        assert len(rows) == mapped
        assert sum(counts.values()) == mapped
        assert set(counts) <= set(MOOD_QUADRANTS)
        assert int(excluded["played_tracks"]) == mapped + int(
            excluded["excluded_tracks"]
        )
        # Evidence line: the real figures for this period.
        ordered = {name: counts.get(name, 0) for name in MOOD_QUADRANTS}
        print(
            f"period={period.slug} days={period.days} points={len(rows)} "
            f"quadrants={ordered} "
            f"excluded={int(excluded['excluded_tracks'])} "
            f"played={int(excluded['played_tracks'])}"
        )

    def test_the_all_time_row_count_is_non_trivial(self, live_engine: Any) -> None:
        """79,560 feature rows should make a cloud, not a dot."""
        rows = self._run(live_engine, get_mood_map(period_days=3650), 3650)
        assert len(rows) > 10_000
