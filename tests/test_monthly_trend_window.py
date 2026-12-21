"""The monthly trend card is the page's window, not the archive.

The card read the whole history while every sibling card on /insights honoured
``?period=``, so a seven-day page drew three month-buckets under a seven-day
label: two windows on one screen, one of them unlabelled.  These tests pin the
links in that chain: the SQL carries the cutoff, and the service passes the
window through.
"""

from __future__ import annotations

import pytest

from spotify_ai.db.queries import get_monthly_trend


class TestTheQueryCarriesTheWindow:
    def test_without_a_window_it_reads_every_month(self) -> None:
        sql = str(get_monthly_trend())
        assert "WHERE" not in sql
        assert "listening_history" in sql

    def test_with_a_window_it_cuts_at_the_horizon(self) -> None:
        statement = get_monthly_trend(90)
        sql = str(statement)
        # Anchored on the newest play, not on NOW() (KI-006): a wall-clock window
        # answers "no plays" for a dataset that stopped months ago, while the KPI
        # row on the same page reports that window's plays.  The anchor is the
        # uncorrelated ``anchor_play`` subquery (possibly date-cast).
        assert "anchor_play" in sql
        assert "NOW()" not in sql
        assert statement.compile().params["days"] == 90


class TestTheServiceForwardsIt:
    @pytest.mark.asyncio
    async def test_the_service_asks_for_the_window(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from spotify_ai.analytics import service as service_module

        seen: list[int | None] = []

        def _fake_query(days: int | None = None) -> object:
            seen.append(days)
            return object()

        monkeypatch.setattr(service_module, "get_monthly_trend", _fake_query)

        instance = service_module.AnalyticsService.__new__(
            service_module.AnalyticsService
        )
        instance._cache_key = lambda *a, **k: "test-key"  # type: ignore[method-assign]
        instance._fetch_all = _never  # type: ignore[method-assign]

        await instance.monthly_trend(period_days=7)
        assert seen == [7]


async def _never(*args: object, **kwargs: object) -> list[object]:
    return []
