"""Tests for ``DATA_ANCHOR_DATE`` support across queries and service.

Verifies that:
- The trailing-period query functions emit ``COALESCE(:data_anchor, ...)`` and
  fall back to the **newest play in the dataset**, never to the wall clock: this
  dataset stops in the past, so a ``CURRENT_DATE`` fallback answers "the last 30
  days" with nothing (KI-006).
- ``AnalyticsService`` passes the anchor date into bind params when set, and
  omits it (falling through to the SQL default) when ``None``.
"""

import asyncio
from datetime import date
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.db.queries import (
    _ANCHOR_DATE,
    _ANCHOR_TS,
    get_daily_skip_rate,
    get_daily_trend,
    get_listening_streak,
    get_top_artists,
    get_top_tracks,
)
from sqlalchemy import TextClause
from sqlalchemy.ext.asyncio import AsyncSession


# =========================================================================
# Query-level: COALESCE(:data_anchor, <the newest play>)
# =========================================================================


class TestQueryAnchorSQL:
    """Each trailing-period query binds ``:data_anchor`` with a data fallback."""

    def _trailing_window_queries(self) -> list[TextClause]:
        """Every query whose window is relative to "now"."""
        return [
            get_top_artists(period_days=30, limit=20),
            get_top_tracks(period_days=30, limit=20),
            get_daily_trend(days=30),
            get_daily_skip_rate(days=30),
            get_listening_streak(period_days=30),
        ]

    def test_top_artists_has_data_anchor(self) -> None:
        assert f"COALESCE(:data_anchor, {_ANCHOR_TS})" in str(
            get_top_artists(period_days=30, limit=20)
        )

    def test_top_tracks_has_data_anchor(self) -> None:
        assert f"COALESCE(:data_anchor, {_ANCHOR_TS})" in str(
            get_top_tracks(period_days=30, limit=20)
        )

    def test_daily_trend_has_data_anchor(self) -> None:
        assert f"COALESCE(CAST(:data_anchor AS DATE), {_ANCHOR_DATE})" in str(
            get_daily_trend(days=30)
        )

    def test_daily_skip_rate_has_data_anchor(self) -> None:
        assert f"COALESCE(CAST(:data_anchor AS DATE), {_ANCHOR_DATE})" in str(
            get_daily_skip_rate(days=30)
        )

    @pytest.mark.parametrize("index", range(5))
    def test_no_trailing_window_anchors_on_the_wall_clock(self, index: int) -> None:
        """ "Recent" must mean recent data, not today (the dataset ends in the past)."""
        sql = str(self._trailing_window_queries()[index])
        assert "CURRENT_TIMESTAMP" not in sql
        assert "CURRENT_DATE" not in sql

    @pytest.mark.parametrize("index", range(5))
    def test_fallback_is_an_uncorrelated_subquery(self, index: int) -> None:
        """The fallback carries its own alias, so it is legal in every query."""
        sql = str(self._trailing_window_queries()[index])
        assert "SELECT MAX(" in sql
        assert "FROM listening_history anchor_play" in sql


class TestQueryBindParams:
    """bindparams default ``data_anchor`` to ``None``."""

    def test_top_artists_default(self) -> None:
        stmt = get_top_artists(period_days=7, limit=5)
        _assert_data_anchor_default(stmt)

    def test_top_tracks_default(self) -> None:
        stmt = get_top_tracks(period_days=7, limit=5)
        _assert_data_anchor_default(stmt)

    def test_daily_trend_default(self) -> None:
        stmt = get_daily_trend(days=7)
        _assert_data_anchor_default(stmt)

    def test_daily_skip_rate_default(self) -> None:
        stmt = get_daily_skip_rate(days=7)
        _assert_data_anchor_default(stmt)


def _assert_data_anchor_default(stmt: TextClause) -> None:
    """Verify that ``data_anchor`` is a bound param defaulting to ``None``."""
    bp = stmt.compile().params
    assert "data_anchor" in bp, (
        f"Expected 'data_anchor' in bind params, got {list(bp.keys())}"
    )
    assert bp["data_anchor"] is None, (
        f"Expected data_anchor default None, got {bp['data_anchor']!r}"
    )


# =========================================================================
# Service-level: data_anchor_date is forwarded to session.execute
# =========================================================================


class TestServiceDataAnchorForwarding:
    """AnalyticsService passes ``data_anchor_date`` to the session when set."""

    def setup_method(self) -> None:
        from spotify_ai.analytics.cache import global_query_cache

        global_query_cache.clear()
        global_query_cache.hits = 0
        global_query_cache.misses = 0

    @staticmethod
    def _mock_session() -> MagicMock:
        session = MagicMock(spec=AsyncSession)
        result_mock = MagicMock()
        result_mock.fetchall.return_value = []
        result_mock.keys.return_value = []
        session.execute = AsyncMock(return_value=result_mock)
        return session

    def test_top_artists_with_anchor(self) -> None:
        """When ``data_anchor_date`` is set, ``data_anchor`` appears in params."""
        session = self._mock_session()
        svc = AnalyticsService(session, data_anchor_date=date(2026, 3, 31))
        _ = asyncio.run(svc.top_artists(period_days=30, limit=10))
        _assert_param(session, "data_anchor", date(2026, 3, 31))

    def test_top_artists_without_anchor(self) -> None:
        """When ``data_anchor_date`` is None, ``data_anchor`` is not in params."""
        session = self._mock_session()
        svc = AnalyticsService(session, data_anchor_date=None)
        _ = asyncio.run(svc.top_artists(period_days=30, limit=10))
        _assert_no_param(session, "data_anchor")

    def test_top_tracks_with_anchor(self) -> None:
        session = self._mock_session()
        svc = AnalyticsService(session, data_anchor_date=date(2026, 3, 31))
        _ = asyncio.run(svc.top_tracks(period_days=30, limit=10))
        _assert_param(session, "data_anchor", date(2026, 3, 31))

    def test_top_tracks_without_anchor(self) -> None:
        session = self._mock_session()
        svc = AnalyticsService(session, data_anchor_date=None)
        _ = asyncio.run(svc.top_tracks(period_days=30, limit=10))
        _assert_no_param(session, "data_anchor")

    def test_daily_trend_with_anchor(self) -> None:
        session = self._mock_session()
        svc = AnalyticsService(session, data_anchor_date=date(2026, 3, 31))
        _ = asyncio.run(svc.daily_trend(days=30))
        # daily_trend calls get_daily_trend + get_daily_skip_rate; both should
        # receive the anchor.  We verify the first call.
        assert session.execute.call_count >= 1
        _assert_param(session, "data_anchor", date(2026, 3, 31), call_index=0)

    def test_daily_trend_without_anchor(self) -> None:
        session = self._mock_session()
        svc = AnalyticsService(session, data_anchor_date=None)
        _ = asyncio.run(svc.daily_trend(days=30))
        assert session.execute.call_count >= 1
        # First call (get_daily_trend) should not contain data_anchor
        _assert_no_param(session, "data_anchor", call_index=0)


def _assert_param(
    session: MagicMock,
    key: str,
    value: object,
    call_index: int = 0,
) -> None:
    """Assert that *key* = *value* in the params dict of the n-th execute call."""
    call = session.execute.call_args_list[call_index]
    # execute(stmt, params) — params is the second positional argument
    params: dict[str, Any] = call.args[1] if len(call.args) > 1 else {}
    assert params.get(key) == value, (
        f"Expected {key}={value!r} in execute params, got {params!r}"
    )


def _assert_no_param(session: MagicMock, key: str, call_index: int = 0) -> None:
    """Assert that *key* is absent (or falsy) in the params dict."""
    call = session.execute.call_args_list[call_index]
    params: dict[str, Any] = call.args[1] if len(call.args) > 1 else {}
    assert key not in params or params[key] is None, (
        f"Expected {key!r} absent from params, got {params!r}"
    )


if __name__ == "__main__":
    import asyncio  # noqa: F401 — needed for eval in doctest-like runs
