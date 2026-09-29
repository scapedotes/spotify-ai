"""Tests for the insight analyses and their routes.

The aggregation maths is pure, so it is tested directly; the SQL-backed helpers
run against a stub session returning canned rows, and the routes against a
patched service so no database is required.
"""

from datetime import UTC, datetime
from typing import Any
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.api.insight_routes import router
from spotify_ai.services.insight_service import (
    InsightService,
    _dominant,
    _share,
    summarise_sessions,
)


class _Row(dict):
    """A mapping row that also supports attribute-free ``[]`` access."""


class _Mappings:
    def __init__(self, rows: list[_Row]) -> None:
        self._rows = rows

    def all(self) -> list[_Row]:
        return self._rows


class _Result:
    def __init__(self, rows: list[_Row]) -> None:
        self._rows = rows

    def mappings(self) -> _Mappings:
        return _Mappings(self._rows)


class _StubSession:
    """Sync session handing out queued row sets in call order."""

    def __init__(self, results: list[list[_Row]]) -> None:
        self._results = list(results)

    def execute(self, *_args: Any, **_kwargs: Any) -> _Result:
        return _Result(self._results.pop(0))


def _session(started: datetime, minutes: float, tracks: int) -> dict[str, Any]:
    return {
        "started_at": started,
        "ended_at": started,
        "tracks": tracks,
        "minutes": minutes,
    }


class TestShares:
    """Share and dominance helpers used by the mood journey."""

    def test_share_guards_zero_total(self) -> None:
        assert _share(5, 0) == 0.0
        assert _share(None, 10) == 0.0
        assert _share(3, 12) == 0.25

    def test_dominant_picks_the_largest_quadrant(self) -> None:
        assert (
            _dominant({"happy": 0.1, "calm": 0.0, "intense": 0.7, "melancholy": 0.2})
            == "intense"
        )

    def test_dominant_is_none_without_plays(self) -> None:
        assert (
            _dominant({"happy": 0.0, "calm": 0.0, "intense": 0.0, "melancholy": 0.0})
            is None
        )


class TestSummariseSessions:
    """Session aggregates over canned session rows."""

    def test_empty_input(self) -> None:
        summary = summarise_sessions([])
        assert summary["sessions"] == 0
        assert summary["longest"] is None
        assert summary["busiest_hour"] is None

    def test_averages_longest_and_busiest_hour(self) -> None:
        rows = [
            _session(datetime(2026, 1, 1, 9, 0, tzinfo=UTC), 30.0, 10),
            _session(datetime(2026, 1, 1, 9, 30, tzinfo=UTC), 60.0, 20),
            _session(datetime(2026, 1, 2, 21, 0, tzinfo=UTC), 120.0, 40),
        ]
        summary = summarise_sessions(rows, gap_minutes=45)
        assert summary["sessions"] == 3
        assert summary["avg_minutes"] == 70.0
        assert summary["avg_tracks"] == pytest.approx(23.3, abs=0.1)
        assert summary["total_hours"] == pytest.approx(3.5, abs=0.1)
        assert summary["longest"]["tracks"] == 40
        assert summary["longest"]["minutes"] == 120.0
        assert summary["busiest_hour"] == 9
        assert summary["by_hour"] == {"9": 2, "21": 1}
        assert summary["gap_minutes"] == 45


class TestMoodJourney:
    """Month-by-month shares come straight from the counted plays."""

    def test_shares_and_dominant_per_month(self) -> None:
        stub = _StubSession(
            [
                [
                    _Row(
                        month=datetime(2026, 5, 1, tzinfo=UTC),
                        plays=100,
                        happy=40,
                        calm=10,
                        intense=40,
                        melancholy=10,
                    ),
                    _Row(
                        month=datetime(2026, 6, 1, tzinfo=UTC),
                        plays=50,
                        happy=5,
                        calm=5,
                        intense=35,
                        melancholy=5,
                    ),
                ]
            ]
        )
        journey = InsightService.mood_journey(stub, months=18)
        assert [item["month"] for item in journey] == ["2026-05-01", "2026-06-01"]
        assert journey[0]["happy"] == 0.4
        assert journey[0]["dominant"] == "happy"  # ties break on the fixed order
        assert journey[1]["dominant"] == "intense"
        assert journey[1]["plays"] == 50


class TestDriftSeries:
    """The drift series is read oldest-first with its peak surfaced."""

    def test_series_is_reversed_and_peak_found(self) -> None:
        stub = _StubSession(
            [
                [
                    _Row(
                        period_start=datetime(2026, 1, 1, tzinfo=UTC),
                        period_end=datetime(2026, 12, 31, tzinfo=UTC),
                        plays=900,
                        hours=60.0,
                        distinct_artists=120,
                        top_genres=["idm", "trap", "ambient", "extra"],
                        top_artists=["A", "B", "C", "D"],
                        drift_score=0.05,
                        narrative="n",
                    ),
                    _Row(
                        period_start=datetime(2025, 1, 1, tzinfo=UTC),
                        period_end=datetime(2025, 12, 31, tzinfo=UTC),
                        plays=500,
                        hours=30.0,
                        distinct_artists=80,
                        top_genres=["rap"],
                        top_artists=["E"],
                        drift_score=0.01,
                        narrative="n",
                    ),
                ]
            ]
        )
        drift = InsightService.drift_series(stub, limit=24)
        assert [item["period_start"][:4] for item in drift["series"]] == [
            "2025",
            "2026",
        ]
        assert drift["mean_drift"] == pytest.approx(0.03, abs=1e-6)
        assert drift["peak"]["period_start"].startswith("2026")
        assert drift["series"][1]["top_genres"] == ["idm", "trap", "ambient"]


class TestSessionOpeners:
    """Openers are ranked by how often they start a session."""

    def test_openers_are_mapped(self) -> None:
        stub = _StubSession(
            [
                [
                    _Row(track="On Da Flo", artist="Riff Raff", openings=2),
                    _Row(track="X", artist="Y", openings=1),
                ]
            ]
        )
        openers = InsightService.session_openers(stub, days=90)
        assert openers[0] == {
            "track": "On Da Flo",
            "artist": "Riff Raff",
            "openings": 2,
        }


class TestInsightRoutes:
    """Route contracts for the insight surfaces."""

    @pytest.fixture()
    def client(self) -> TestClient:
        app = FastAPI()
        app.state.db_available = True
        app.include_router(router)
        return TestClient(app, raise_server_exceptions=False)

    def test_mood_journey_route(self, client: TestClient) -> None:
        with patch.object(
            InsightService,
            "mood_journey",
            return_value=[{"month": "2026-05-01", "plays": 100}],
        ) as mocked:
            resp = client.get("/api/insights/mood-journey?months=6")
        assert resp.status_code == 200
        assert resp.json()["journey"][0]["month"] == "2026-05-01"
        assert mocked.call_args.kwargs["months"] == 6

    def test_sessions_route(self, client: TestClient) -> None:
        payload = {"sessions": 12, "avg_minutes": 40.0, "gap_minutes": 30}
        with patch.object(InsightService, "sessions", return_value=payload) as mocked:
            resp = client.get("/api/insights/sessions?days=30&gap_minutes=45")
        assert resp.status_code == 200
        assert resp.json()["sessions"] == 12
        assert mocked.call_args.kwargs == {"days": 30, "gap_minutes": 45}

    def test_drift_route(self, client: TestClient) -> None:
        with patch.object(
            InsightService, "drift_series", return_value={"periods": 3, "series": []}
        ):
            resp = client.get("/api/insights/drift")
        assert resp.status_code == 200
        assert resp.json()["periods"] == 3

    def test_vibe_search_route_reports_embedding_failure(
        self, client: TestClient
    ) -> None:
        async def fake_search(_db: Any, query: str, **_kwargs: Any) -> dict[str, Any]:
            return {
                "query": query,
                "status": "embedding_failed",
                "items": [],
                "detail": "rail down",
            }

        with patch.object(InsightService, "vibe_search", side_effect=fake_search):
            resp = client.get("/api/insights/vibe-search?q=rainy+night")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "embedding_failed"
        assert body["detail"] == "rail down"

    def test_vibe_search_requires_a_query(self, client: TestClient) -> None:
        assert client.get("/api/insights/vibe-search").status_code == 422
