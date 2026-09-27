"""Tests for the ``DATA_ANCHOR_DATE`` derivation (roadmap A-7, KI-006).

When the variable is unset, ``Settings`` *derives* the anchor — the newest play
in the database, the same value the queries' own
``(SELECT MAX(anchor_play.ts) FROM listening_history)`` fallback computes — so
no environment variable can rot and A-3's ``data_anchor_date`` fact is never
"unset" on a populated environment.  What is pinned here:

* An explicit ``DATA_ANCHOR_DATE`` always wins over the derivation.
* An unset anchor on a populated database derives the newest play's date.
* An unreachable or empty database degrades to ``None`` — ``Settings()``
  construction never raises, and the queries' SQL fallback stays in force.
* The derivation uses the same DSN shape ``db.session`` builds for the active
  provider (aws RDS fields, and the provider-agnostic ``get_db_config`` path),
  so the value it reads is the environment's own database.
* ``scripts/env_check.py`` (A-3) reports the derived value, not a raw
  ``Settings`` field that could print "unset".
"""

import importlib.util
import sys
from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import sqlalchemy

from spotify_ai.config.settings import (
    Settings,
    derived_data_anchor_date,
    _settings_sync_dsn,
)

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "env_check.py"
_spec = importlib.util.spec_from_file_location("env_check_a7", SCRIPT)
assert _spec is not None and _spec.loader is not None, f"cannot load {SCRIPT}"
env_check = importlib.util.module_from_spec(_spec)
sys.modules["env_check_a7"] = env_check
_spec.loader.exec_module(env_check)


def _settings_without_env_file(**overrides: Any) -> Settings:
    """A Settings that reads no ``.env`` — the test's environment is the truth."""
    return Settings(_env_file=None, **overrides)


# =========================================================================
# The derivation function itself
# =========================================================================


class TestDerivedDataAnchorDate:
    """``derived_data_anchor_date`` reads the newest play, never the clock."""

    def test_returns_the_newest_play_as_a_date(self) -> None:
        engine = _FakeEngine(_FakeConnection(anchor="2026-09-26"))
        with patch.object(sqlalchemy, "create_engine", return_value=engine):
            assert derived_data_anchor_date("postgresql://x") == date(2026, 9, 26)

    def test_the_pinned_sql_is_the_queries_own_anchor_fallback(self) -> None:
        """The value comes from MAX(ts) over listening_history — KI-006's fix."""
        conn = _FakeConnection(anchor="2013-07-04")
        with patch.object(sqlalchemy, "create_engine", return_value=_FakeEngine(conn)):
            derived_data_anchor_date("postgresql://x")
        sql = conn.statements[0]
        assert "MAX(anchor_play.ts)" in sql
        assert "FROM listening_history" in sql
        assert "CURRENT_DATE" not in sql and "CURRENT_TIMESTAMP" not in sql

    def test_an_empty_database_yields_none(self) -> None:
        engine = _FakeEngine(_FakeConnection(anchor=None))
        with patch.object(sqlalchemy, "create_engine", return_value=engine):
            assert derived_data_anchor_date("postgresql://x") is None

    def test_an_unreachable_database_yields_none(self) -> None:
        with patch.object(
            sqlalchemy, "create_engine", side_effect=RuntimeError("no route to host")
        ):
            assert derived_data_anchor_date("postgresql://x") is None

    def test_a_failing_query_yields_none(self) -> None:
        engine = _FakeEngine(_FakeConnection(anchor=RuntimeError("boom")))
        with patch.object(sqlalchemy, "create_engine", return_value=engine):
            assert derived_data_anchor_date("postgresql://x") is None

    def test_a_text_date_is_parsed(self) -> None:
        engine = _FakeEngine(_FakeConnection(anchor="2026-09-26"))
        conn = engine.conn
        conn.raw_is_date = False
        with patch.object(sqlalchemy, "create_engine", return_value=engine):
            assert derived_data_anchor_date("postgresql://x") == date(2026, 9, 26)

    def test_the_engine_is_disposed_even_when_the_query_fails(self) -> None:
        engine = _FakeEngine(_FakeConnection(anchor=RuntimeError("boom")))
        with patch.object(sqlalchemy, "create_engine", return_value=engine):
            derived_data_anchor_date("postgresql://x")
        assert engine.disposed is True


# =========================================================================
# Settings-level: the validator wires the derivation in
# =========================================================================


class TestSettingsDerivesTheAnchor:
    """The validator runs for every ``Settings()`` — including db.session's."""

    def test_an_explicit_date_always_wins(self) -> None:
        s = _settings_without_env_file(data_anchor_date="2030-01-01")
        assert s.data_anchor_date == date(2030, 1, 1)

    def test_unset_on_a_populated_database_derives_the_newest_play(self) -> None:
        engine = _FakeEngine(_FakeConnection(anchor="2026-09-26"))
        with patch.object(sqlalchemy, "create_engine", return_value=engine):
            s = _settings_without_env_file()
        assert s.data_anchor_date == date(2026, 9, 26)

    def test_unset_on_an_unreachable_database_stays_none_without_raising(
        self,
    ) -> None:
        with patch.object(
            sqlalchemy, "create_engine", side_effect=RuntimeError("no route to host")
        ):
            s = _settings_without_env_file()
        assert s.data_anchor_date is None

    def test_unset_on_an_empty_database_stays_none(self) -> None:
        engine = _FakeEngine(_FakeConnection(anchor=None))
        with patch.object(sqlalchemy, "create_engine", return_value=engine):
            s = _settings_without_env_file()
        assert s.data_anchor_date is None

    def test_the_derivation_is_the_same_value_the_sql_fallback_computes(
        self,
    ) -> None:
        """Settings-side and query-side anchors agree by construction.

        The queries' fallback is ``(SELECT MAX(anchor_play.ts) FROM
        listening_history)`` (``db/queries.py``), pinned by
        ``tests/test_date_anchor.py``; the settings side derives from the same
        expression, so binding the derived value cannot change any answer.
        """
        from spotify_ai.db.queries import get_top_artists

        sql = str(get_top_artists(period_days=30, limit=20))
        assert "(SELECT MAX(anchor_play.ts) FROM listening_history anchor_play)" in sql

        engine = _FakeEngine(_FakeConnection(anchor="2026-09-26"))
        conn = engine.conn
        with patch.object(sqlalchemy, "create_engine", return_value=engine):
            _settings_without_env_file()
        assert "MAX(anchor_play.ts)" in conn.statements[0]

    def test_the_dsn_matches_db_sessions_shape_for_the_active_provider(
        self,
    ) -> None:
        """aws reads the RDS_* fields; google reads GCP_* via get_db_config."""
        aws = _settings_without_env_file(
            cloud_provider="aws",
            rds_host="h",
            rds_port=5432,
            rds_db="d",
            rds_user="u",
            rds_password="p",
        )
        assert _settings_sync_dsn(aws).startswith("postgresql://u:p@h:5432/d")

        google = _settings_without_env_file(
            cloud_provider="google",
            gcp_host="g",
            gcp_port=5432,
            gcp_db="d",
            gcp_user="u",
            gcp_password="p",
        )
        assert _settings_sync_dsn(google).startswith("postgresql://u:p@g:5432/d")


# =========================================================================
# A-3: the parity script reports the derived value, not "unset"
# =========================================================================


class TestEnvCheckReportsTheDerivedValue:
    """``scripts/env_check.py --local`` prints a date, never "unset", for the
    anchor fact on a populated environment."""

    def test_the_fact_is_read_from_settings_after_the_validator_ran(self) -> None:
        engine = _FakeEngine(_FakeConnection(anchor="2026-09-26"))
        with patch.object(sqlalchemy, "create_engine", return_value=engine):
            facts = env_check._settings_facts()
        anchor = next(f for f in facts if f["name"] == "data_anchor_date")
        assert anchor["value"] == date(2026, 9, 26)

    def test_rendering_shows_the_date_not_unset(self) -> None:
        facts = {"data_anchor_date": {"value": date(2026, 9, 26)}}
        lines = env_check.fact_lines(facts, tolerance_plays=5, label="local")
        assert "2026-09-26" in "\n".join(lines)
        assert "unset" not in "\n".join(lines)


# =========================================================================
# Fakes — the connection records its SQL, the engine records its disposal
# =========================================================================


class _Scalar:
    def __init__(self, value: Any) -> None:
        self._value = value

    def scalar(self) -> Any:
        return self._value


class _FakeConnection:
    """Answers the derivation probe with a scripted value (or an exception)."""

    def __init__(self, anchor: Any) -> None:
        self.anchor = anchor
        self.statements: list[str] = []
        self.raw_is_date = True

    def execute(self, statement: Any, params: Any = None) -> _Scalar:
        self.statements.append(str(statement))
        anchor = self.anchor
        if isinstance(anchor, BaseException):
            raise anchor
        if self.raw_is_date and anchor is not None:
            return _Scalar(date.fromisoformat(anchor))
        return _Scalar(anchor)

    def __enter__(self) -> "_FakeConnection":
        return self

    def __exit__(self, *exc: Any) -> None:
        return None


class _FakeEngine:
    def __init__(self, conn: _FakeConnection) -> None:
        self.conn = conn
        self.disposed = False

    def connect(self) -> _FakeConnection:
        return self.conn

    def dispose(self) -> None:
        self.disposed = True


if __name__ == "__main__":
    pytest.main([__file__])
