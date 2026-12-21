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
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.config.settings import (
    Settings,
    _derived_anchor_cached,
    derived_data_anchor_date,
    dsn_for,
    sync_dsn_for,
)
from spotify_ai.db.queries import (
    _ANCHOR_DATE,
    get_daily_skip_rate,
    get_daily_trend,
    get_genre_distribution,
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
            # C-2: the genre leaderboard used NOW(), so its window was the wall
            # clock while the card beside it was anchored on the data.
            get_genre_distribution(period_days=30),
        ]

    def test_top_artists_has_data_anchor(self) -> None:
        assert f"COALESCE(CAST(:data_anchor AS DATE), {_ANCHOR_DATE})" in str(
            get_top_artists(period_days=30, limit=20)
        )

    def test_top_tracks_has_data_anchor(self) -> None:
        assert f"COALESCE(CAST(:data_anchor AS DATE), {_ANCHOR_DATE})" in str(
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

    @pytest.mark.parametrize("index", range(6))
    def test_no_trailing_window_anchors_on_the_wall_clock(self, index: int) -> None:
        """ "Recent" must mean recent data, not today (the dataset ends in the past)."""
        sql = str(self._trailing_window_queries()[index])
        assert "CURRENT_TIMESTAMP" not in sql
        assert "CURRENT_DATE" not in sql

    @pytest.mark.parametrize("index", range(6))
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

    def test_genres_default(self) -> None:
        stmt = get_genre_distribution(period_days=7)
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


class TestEffectiveAnchorDerivation:
    """Roadmap A-7 / KI-006: ``Settings.effective_data_anchor_date``.

    "Recent" must mean the newest play the dataset holds, not the wall clock.
    The anchor is ``DATA_ANCHOR_DATE`` when it is set and derived from
    ``MAX(listening_history.ts)`` when it is not — and ``Settings()`` itself
    never opens a connection, so an offline machine, the CLI and this suite all
    still construct it.
    """

    GOOGLE: dict[str, Any] = {
        "cloud_provider": "google",
        "gcp_host": "10.0.0.2",
        "gcp_port": 5432,
        "gcp_db": "spotify",
        "gcp_user": "u",
        "gcp_password": "p",
    }

    def setup_method(self) -> None:
        """The memoised probe must not leak a value from test to test."""
        _derived_anchor_cached.cache_clear()

    def test_explicit_anchor_wins_and_never_probes(self) -> None:
        with patch("spotify_ai.config.settings.derived_data_anchor_date") as probe:
            settings = Settings(**self.GOOGLE, data_anchor_date=date(2026, 3, 31))
            assert settings.effective_data_anchor_date() == date(2026, 3, 31)
            probe.assert_not_called()

    def test_derives_the_newest_play_when_the_variable_is_unset(self) -> None:
        with patch(
            "spotify_ai.config.settings.derived_data_anchor_date",
            return_value=date(2026, 6, 30),
        ) as probe:
            settings = Settings(**self.GOOGLE)
            assert settings.effective_data_anchor_date() == date(2026, 6, 30)
            dsn = probe.call_args.args[0]
            assert dsn == "postgresql://u:p@10.0.0.2:5432/spotify"

    def test_the_probe_asks_for_the_newest_play_the_queries_fall_back_to(
        self,
    ) -> None:
        """The derivation reads the same fact the SQL fallback computes."""
        engine = MagicMock()
        conn = engine.connect.return_value.__enter__.return_value
        conn.execute.return_value.scalar.return_value = date(2026, 6, 30)
        with patch("sqlalchemy.create_engine", return_value=engine) as factory:
            value = derived_data_anchor_date("postgresql://u:p@h:5432/spotify")
        assert value == date(2026, 6, 30)
        factory.assert_called_once()
        stmt = str(conn.execute.call_args.args[0])
        assert "MAX(anchor_play.ts)" in stmt
        assert "FROM listening_history anchor_play" in stmt
        engine.dispose.assert_called_once()

    def test_a_driver_string_value_is_parsed(self) -> None:
        engine = MagicMock()
        conn = engine.connect.return_value.__enter__.return_value
        conn.execute.return_value.scalar.return_value = "2026-06-30"
        with patch("sqlalchemy.create_engine", return_value=engine):
            assert derived_data_anchor_date("postgresql://u:p@h:5432/spotify") == date(
                2026, 6, 30
            )

    def test_an_unreachable_database_yields_none_and_never_raises(self) -> None:
        with patch("sqlalchemy.create_engine", side_effect=OSError("no route to host")):
            assert derived_data_anchor_date("postgresql://u:p@h:5432/spotify") is None

    def test_an_empty_table_yields_none(self) -> None:
        engine = MagicMock()
        conn = engine.connect.return_value.__enter__.return_value
        conn.execute.return_value.scalar.return_value = None
        with patch("sqlalchemy.create_engine", return_value=engine):
            assert derived_data_anchor_date("postgresql://u:p@h:5432/spotify") is None

    def test_an_empty_dsn_yields_none_without_connecting(self) -> None:
        with patch("sqlalchemy.create_engine") as factory:
            assert derived_data_anchor_date(None) is None
            assert derived_data_anchor_date("") is None
            factory.assert_not_called()

    def test_construction_is_lazy(self) -> None:
        """Constructing ``Settings`` must not probe: tooling and tests are offline."""
        with patch(
            "sqlalchemy.create_engine",
            side_effect=AssertionError("constructed eagerly"),
        ):
            settings = Settings(**self.GOOGLE)
            assert settings.data_anchor_date is None
            assert settings.get_db_config()["host"] == "10.0.0.2"

    def test_unknown_provider_constructs_and_only_get_db_config_raises(self) -> None:
        settings = Settings(cloud_provider="nonexistent")
        assert settings.effective_data_anchor_date() is None
        with pytest.raises(ValueError):
            settings.get_db_config()

    def test_the_env_variable_sets_the_anchor(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("DATA_ANCHOR_DATE", "2026-03-31")
        settings = Settings(**self.GOOGLE)
        assert settings.effective_data_anchor_date() == date(2026, 3, 31)

    def test_the_derivation_is_memoised_per_dsn(self) -> None:
        with patch(
            "spotify_ai.config.settings.derived_data_anchor_date",
            return_value=date(2026, 6, 30),
        ) as probe:
            settings = Settings(**self.GOOGLE)
            assert settings.effective_data_anchor_date() == date(2026, 6, 30)
            assert settings.effective_data_anchor_date() == date(2026, 6, 30)
        assert probe.call_count == 1

    def test_the_bedrock_aws_provider_uses_the_rds_dsn(self) -> None:
        settings = Settings(
            cloud_provider="aws",
            rds_host="rds.example",
            rds_db="spotify",
            rds_user="u",
            rds_password="p",
        )
        assert sync_dsn_for(settings).startswith("postgresql://u:p@rds.example:")

    def test_an_unknown_provider_has_no_dsn_to_probe(self) -> None:
        assert sync_dsn_for(Settings(cloud_provider="nonexistent")) is None


class TestTheAnchorReachesTheService:
    """Every construction site passes the *effective* anchor, not the raw field."""

    def test_the_pages_dependency_passes_the_effective_anchor(self) -> None:
        from spotify_ai.web import rendering

        with patch.object(rendering, "_settings") as settings:
            settings.effective_data_anchor_date.return_value = date(2026, 3, 31)
            service = rendering.get_service(MagicMock(spec=AsyncSession))
        assert service._data_anchor_date == date(2026, 3, 31)

    def test_the_api_dependency_passes_the_effective_anchor(self) -> None:
        from spotify_ai.api import analytics_routes

        with patch.object(analytics_routes, "_settings") as settings:
            settings.effective_data_anchor_date.return_value = date(2026, 3, 31)
            service = analytics_routes._service(MagicMock(spec=AsyncSession))
        assert service._data_anchor_date == date(2026, 3, 31)

    def test_no_construction_site_still_reads_the_raw_field(self) -> None:
        """A fifth call site added later must not reintroduce KI-006."""
        root = Path(__file__).resolve().parents[1] / "src" / "spotify_ai"
        offenders = [
            str(path.relative_to(root))
            for path in root.rglob("*.py")
            if "data_anchor_date=_settings.data_anchor_date)" in path.read_text()
        ]
        assert offenders == []


class TestTheDsnHasOneDescription:
    """``config.settings.dsn_for`` is the one place a connection string is built."""

    PROVIDERS: dict[str, dict[str, Any]] = {
        "google": {
            "gcp_host": "10.0.0.2",
            "gcp_port": 5432,
            "gcp_db": "spotify",
            "gcp_user": "u",
            "gcp_password": "p",
        },
        "azure": {
            "azure_host": "az.example",
            "azure_port": 5432,
            "azure_db": "spotify",
            "azure_user": "u",
            "azure_password": "p",
        },
        "alibaba": {
            "alibaba_host": "ali.example",
            "alibaba_port": 5432,
            "alibaba_db": "spotify",
            "alibaba_user": "u",
            "alibaba_password": "p",
        },
        "oracle": {
            "oracle_host": "oci.example",
            "oracle_port": 1521,
            "oracle_db": "spotify",
            "oracle_user": "u",
            "oracle_password": "p",
            "oracle_service_name": "svc",
        },
    }

    @pytest.mark.parametrize("provider", ["google", "azure", "alibaba", "oracle"])
    def test_the_session_engines_build_exactly_what_dsn_for_builds(
        self, provider: str
    ) -> None:
        """No second copy of the DSN shapes: the engines call ``dsn_for``."""
        from spotify_ai.db import session as db_session

        settings = Settings(cloud_provider=provider, **self.PROVIDERS[provider])
        with patch.object(db_session, "_settings", settings):
            assert db_session._get_sync_dsn() == dsn_for(settings)
            assert db_session._get_async_dsn() == dsn_for(settings, async_driver=True)

    def test_the_async_driver_changes_only_the_scheme(self) -> None:
        settings = Settings(cloud_provider="google", **self.PROVIDERS["google"])
        assert dsn_for(settings).replace(
            "postgresql://", "postgresql+asyncpg://", 1
        ) == dsn_for(settings, async_driver=True)

    def test_oracle_uses_the_oracledb_drivers_and_its_service_name(self) -> None:
        settings = Settings(cloud_provider="oracle", **self.PROVIDERS["oracle"])
        assert dsn_for(settings) == "oracle+oracledb://u:p@oci.example:1521/svc"
        assert dsn_for(settings, async_driver=True) == (
            "oracle+oracledb_async://u:p@oci.example:1521/svc"
        )

    def test_the_aws_provider_reads_the_rds_fields(self) -> None:
        settings = Settings(
            cloud_provider="aws",
            rds_host="rds.example",
            rds_db="spotify",
            rds_user="u",
            rds_password="p",
        )
        assert dsn_for(settings) == "postgresql://u:p@rds.example:5432/spotify"
        assert dsn_for(settings, async_driver=True).startswith("postgresql+asyncpg://")


if __name__ == "__main__":
    import asyncio  # noqa: F401 — needed for eval in doctest-like runs
