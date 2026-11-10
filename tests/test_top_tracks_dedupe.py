"""S2 · one recording is one row in every leaderboard, not just the dashboard's.

The dashboard's Top Tracks partial deduplicated for display, which hid the data
problem: ``AnalyticsService.top_tracks`` still answered two rows for the same
recording (the catalogue can hold one row per ingest source), so ``/insights``
drew "Glass Houses" twice and pushed a genuine eighth track off the list.

The fix belongs in the service, so these claims are measured there: the merge
sums plays and hours, keeps a playable id, re-ranks *after* merging (so ``limit``
counts distinct recordings), and leaves genuinely different recordings — same
title, different artist — alone.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.analytics.service import AnalyticsService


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

    def __iter__(self):
        return iter(self._rows)


class _TrackRows:
    """Answers the top-tracks query with duplicate catalogue rows."""

    def __init__(self, rows: list[tuple]) -> None:
        self._rows = rows

    async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> _Result:
        return _Result(
            ["name", "artist_name", "plays", "hours", "spotify_uri"], list(self._rows)
        )


def _service(session: _TrackRows) -> AnalyticsService:
    async_mock = AsyncMock(spec=AsyncSession)
    async_mock.execute = AsyncMock(side_effect=session.execute)
    return AnalyticsService(async_mock)


@pytest.fixture(autouse=True)
def _cold_cache() -> Any:
    from spotify_ai.analytics.cache import global_query_cache

    global_query_cache.clear()
    yield
    global_query_cache.clear()


DUPLICATES = [
    ("Glass Houses", "Phyllis and the Almanacs", 4, 0.20, "spotify:track:aaa"),
    ("Harbour Lights", "Phyllis and the Almanacs", 3, 0.15, "spotify:track:bbb"),
    (" glass houses ", "PHYLLIS AND THE ALMANACS", 2, 0.10, "spotify:track:ccc"),
]


def test_two_catalogue_rows_for_one_recording_become_one() -> None:
    rows = asyncio.run(_service(_TrackRows(DUPLICATES)).top_tracks(period_days=30))
    assert [r.name for r in rows] == ["Glass Houses", "Harbour Lights"]
    merged = rows[0]
    assert merged.plays == 6  # 4 + 2
    assert merged.hours == 0.3
    # The first playable id survives, so the row still opens something real.
    assert merged.spotify_id == "aaa"


def test_the_limit_counts_distinct_recordings_after_the_merge() -> None:
    rows = asyncio.run(
        _service(_TrackRows(DUPLICATES)).top_tracks(period_days=30, limit=2)
    )
    assert len(rows) == 2
    assert rows[0].name == "Glass Houses"  # merged 6 plays beats Harbour Lights' 3


def test_the_same_title_by_a_different_artist_is_a_different_recording() -> None:
    rows = asyncio.run(
        _service(
            _TrackRows(
                [
                    ("Intro", "tenant_province", 5, 0.2, "spotify:track:ddd"),
                    ("Intro", "Aurora Bellamy", 4, 0.2, "spotify:track:eee"),
                ]
            )
        ).top_tracks(period_days=30)
    )
    assert [(r.name, r.artist_name) for r in rows] == [
        ("Intro", "tenant_province"),
        ("Intro", "Aurora Bellamy"),
    ]


def test_the_merged_ranking_is_ordered_by_plays() -> None:
    rows = asyncio.run(_service(_TrackRows(DUPLICATES)).top_tracks(period_days=30))
    assert [r.plays for r in rows] == sorted((r.plays for r in rows), reverse=True)
