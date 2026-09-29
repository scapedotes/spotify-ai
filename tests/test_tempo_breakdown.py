"""C-8 · Tempo breakdown: BPM buckets with counts and explicit denominator.

Roadmap acceptance:
"Bucket edges are constants in one place; bucket counts sum to the period's
feature-bearing tracks, using the same explicit denominator rule as C-3"
"""

import asyncio
import pytest
from unittest.mock import AsyncMock
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool
from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.analytics.schemas import TempoBreakdown, TempoBucketItem
from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.db.queries import (
    TEMPO_BUCKETS,
    TEMPO_EDGES,
    _TEMPO_CASE,
)
from spotify_ai.services.period import PERIODS
from spotify_ai.web import pages


class TestTempoConstantsAndBoundaries:
    """Bucket edges are defined in one place and enforce correct BPM boundaries."""

    def test_bucket_constants_defined(self) -> None:
        assert TEMPO_BUCKETS == ("Slow", "Medium", "Upbeat", "Fast")
        assert len(TEMPO_EDGES) == 4
        assert TEMPO_EDGES[0][0] == "Slow"
        assert TEMPO_EDGES[1][0] == "Medium"
        assert TEMPO_EDGES[2][0] == "Upbeat"
        assert TEMPO_EDGES[3][0] == "Fast"

    def test_sql_case_expression_aligns_with_edges(self) -> None:
        """The SQL is built *from* TEMPO_EDGES, so the two cannot drift apart."""
        from spotify_ai.db.queries import _tempo_case_expression

        assert _TEMPO_CASE == _tempo_case_expression()
        assert "tf.tempo < 90 THEN 'Slow'" in _TEMPO_CASE
        assert "tf.tempo >= 90 AND tf.tempo < 120 THEN 'Medium'" in _TEMPO_CASE
        assert "tf.tempo >= 120 AND tf.tempo < 150 THEN 'Upbeat'" in _TEMPO_CASE
        assert "ELSE 'Fast'" in _TEMPO_CASE
        # every bucket is named exactly once, and the buckets tile the line: a tempo
        # matching no branch would land in a NULL bucket and break the sum invariant
        for name, _label, _low, _high in TEMPO_EDGES:
            assert _TEMPO_CASE.count(f"'{name}'") == 1
        assert _TEMPO_CASE.count("WHEN") == len(TEMPO_EDGES) - 1

    def test_a_gap_between_edges_is_refused(self, monkeypatch) -> None:
        import spotify_ai.db.queries as queries

        monkeypatch.setattr(
            queries,
            "TEMPO_EDGES",
            (
                ("Slow", "Slow (< 90 BPM)", None, 90),
                ("Fast", "Fast (> 150 BPM)", 150, None),
            ),
        )
        with pytest.raises(ValueError, match="gap"):
            queries._tempo_case_expression()

    def test_non_final_unbounded_bucket_is_refused(self, monkeypatch) -> None:
        import spotify_ai.db.queries as queries

        monkeypatch.setattr(
            queries,
            "TEMPO_EDGES",
            (
                ("Slow", "Slow (< 90 BPM)", None, 90),
                ("Fast", "Fast (> 150 BPM)", 150, None),
                ("Extra", "Extra", 200, None),
            ),
        )
        with pytest.raises(ValueError, match="not last"):
            queries._tempo_case_expression()

    def test_first_bucket_must_be_unbounded_below(self, monkeypatch) -> None:
        import spotify_ai.db.queries as queries

        monkeypatch.setattr(
            queries,
            "TEMPO_EDGES",
            (
                ("Fast", "Fast (> 150 BPM)", 150, None),
                ("Slow", "Slow (< 90 BPM)", None, 90),
            ),
        )
        with pytest.raises(ValueError, match="unbounded below"):
            queries._tempo_case_expression()


class TestTempoBreakdownComputation:
    """Bucket counts sum strictly to mapped_tracks, with explicit denominator."""

    @pytest.mark.asyncio
    async def test_computation_structure_and_invariants(self) -> None:
        service = AnalyticsService(AsyncMock(spec=AsyncSession))

        # Mock fetch_all and fetch_one
        mock_rows = [
            {
                "bucket": "Upbeat",
                "track_count": 50,
                "play_count": 120,
                "mapped_tracks": 100,
                "total_plays": 250,
            },
            {
                "bucket": "Medium",
                "track_count": 30,
                "play_count": 80,
                "mapped_tracks": 100,
                "total_plays": 250,
            },
            {
                "bucket": "Fast",
                "track_count": 15,
                "play_count": 40,
                "mapped_tracks": 100,
                "total_plays": 250,
            },
            {
                "bucket": "Slow",
                "track_count": 5,
                "play_count": 10,
                "mapped_tracks": 100,
                "total_plays": 250,
            },
        ]
        mock_ex = {"played_tracks": 110, "excluded_tracks": 10}

        service._fetch_all = AsyncMock(return_value=mock_rows)
        service._fetch_one = AsyncMock(return_value=mock_ex)

        result = await service.tempo_breakdown(period_days=30)

        assert isinstance(result, TempoBreakdown)
        assert result.period_days == 30
        assert result.mapped_tracks == 100
        assert result.played_tracks == 110
        assert result.excluded_tracks == 10
        assert result.played_tracks == result.mapped_tracks + result.excluded_tracks

        # Sum of bucket track counts == mapped_tracks
        total_bucketed_tracks = sum(b.track_count for b in result.buckets)
        assert total_bucketed_tracks == result.mapped_tracks

        # Check percentages
        bucket_by_name = {b.bucket: b for b in result.buckets}
        assert bucket_by_name["Upbeat"].percentage == 50.0
        assert bucket_by_name["Medium"].percentage == 30.0
        assert bucket_by_name["Fast"].percentage == 15.0
        assert bucket_by_name["Slow"].percentage == 5.0


class TestTempoBreakdownRendering:
    """HTML partial renders all 4 buckets, bar widths, and denominator footnote."""

    def test_rendering_buckets_and_footnote(self) -> None:
        data = TempoBreakdown(
            period_days=30,
            period_label="30 days",
            buckets=[
                TempoBucketItem(
                    bucket="Slow",
                    label="Slow (< 90 BPM)",
                    track_count=10,
                    play_count=20,
                    percentage=10.0,
                ),
                TempoBucketItem(
                    bucket="Medium",
                    label="Medium (90–120 BPM)",
                    track_count=40,
                    play_count=90,
                    percentage=40.0,
                ),
                TempoBucketItem(
                    bucket="Upbeat",
                    label="Upbeat (120–150 BPM)",
                    track_count=35,
                    play_count=80,
                    percentage=35.0,
                ),
                TempoBucketItem(
                    bucket="Fast",
                    label="Fast (> 150 BPM)",
                    track_count=15,
                    play_count=30,
                    percentage=15.0,
                ),
            ],
            mapped_tracks=100,
            total_plays=220,
            played_tracks=105,
            excluded_tracks=5,
        )

        template = pages.templates.get_template("partials/_tempo_breakdown.html")
        html = template.render(tempo_breakdown=data)

        assert 'id="tempo-breakdown"' in html
        assert 'data-mapped-tracks="100"' in html
        assert 'data-played-tracks="105"' in html
        assert 'data-excluded-tracks="5"' in html

        import html as html_lib

        unescaped_html = html_lib.unescape(html)
        for edge in TEMPO_EDGES:
            assert edge[1] in unescaped_html  # label present

        assert "100" in html  # mapped_tracks in footnote
        assert "105" in html  # played_tracks in footnote
        assert "5 tracks lack tempo data" in html

    def test_rendering_empty_state_gracefully(self) -> None:
        template = pages.templates.get_template("partials/_tempo_breakdown.html")
        html = template.render(tempo_breakdown=None)
        assert "No tempo data available" in html


class TestTempoBreakdownWebSurfaces:
    """Tempo breakdown is included on insights page and degrades gracefully."""

    def test_insights_renders_tempo_breakdown_section(self) -> None:
        app = FastAPI()
        app.state.db_available = True
        app.include_router(pages.router)

        class StubService:
            async def insights_summary(self):
                from types import SimpleNamespace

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

            async def stats_home(self, **kwargs):
                return None

            async def mood_map(self, **kwargs):
                return None

            async def listening_clock(self, **kwargs):
                return None

            async def tempo_breakdown(self, **kwargs):
                return TempoBreakdown(
                    period_days=30,
                    period_label="30 days",
                    buckets=[
                        TempoBucketItem(
                            bucket="Slow",
                            label="Slow (< 90 BPM)",
                            track_count=1,
                            play_count=2,
                            percentage=25.0,
                        ),
                        TempoBucketItem(
                            bucket="Medium",
                            label="Medium (90–120 BPM)",
                            track_count=1,
                            play_count=2,
                            percentage=25.0,
                        ),
                        TempoBucketItem(
                            bucket="Upbeat",
                            label="Upbeat (120–150 BPM)",
                            track_count=1,
                            play_count=2,
                            percentage=25.0,
                        ),
                        TempoBucketItem(
                            bucket="Fast",
                            label="Fast (> 150 BPM)",
                            track_count=1,
                            play_count=2,
                            percentage=25.0,
                        ),
                    ],
                    mapped_tracks=4,
                    total_plays=8,
                    played_tracks=4,
                    excluded_tracks=0,
                )

        app.dependency_overrides[pages.get_service] = lambda: StubService()
        client = TestClient(app)
        resp = client.get("/insights")
        assert resp.status_code == 200
        assert "Tempo Breakdown" in resp.text
        assert "tempo-breakdown" in resp.text


@pytest.mark.live
class TestLiveDatabaseTempoBreakdown:
    """Verify live database tempo breakdown invariants."""

    def test_live_data_satisfies_all_invariants(self) -> None:
        """The four buckets partition the period's plays, against the real data.

        Synchronous on purpose, the same ``asyncio.run`` pattern the neighbouring
        analytics suites use: an async engine is bound to the loop that opened it, so
        the app's module-global ``async_session_factory`` hands a later test's loop a
        connection from an earlier one and the whole file dies with "got Future
        attached to a different loop".  A throwaway engine with no pool, disposed here,
        keeps the coupling inside this single test.
        """

        async def check() -> None:
            from spotify_ai.config.settings import Settings
            from spotify_ai.db.session import async_engine

            engine = create_async_engine(async_engine.url, poolclass=NullPool)
            try:
                async with AsyncSession(engine) as session:
                    service = AnalyticsService(
                        session,
                        data_anchor_date=Settings().effective_data_anchor_date(),
                    )
                    for period in PERIODS:
                        res = await service.tempo_breakdown(period_days=period.days)
                        assert len(res.buckets) == 4
                        # Invariant 1: bucket counts sum to mapped_tracks
                        assert (
                            sum(b.track_count for b in res.buckets) == res.mapped_tracks
                        )
                        # Invariant 2: total plays matches sum of bucket plays
                        assert sum(b.play_count for b in res.buckets) == res.total_plays
                        # Invariant 3: played_tracks == mapped_tracks + excluded_tracks
                        assert (
                            res.played_tracks == res.mapped_tracks + res.excluded_tracks
                        )
                        assert res.mapped_tracks <= res.played_tracks
            finally:
                await engine.dispose()

        asyncio.run(check())
