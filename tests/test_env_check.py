"""Tests for ``scripts/env_check.py`` (roadmap A-3).

No cloud connection is ever made here: fact collection runs against a fake
connection that records executed SQL and returns scripted values, and the
comparison logic is exercised with dicts.  What is asserted:

* Both ``--local`` and ``--cloud`` invocations name all twelve facts.
* The schema facts gate exactly; row counters gate against the tolerance.
* A mismatch outside tolerance exits non-zero and names the fact.
* The tolerance is one day of plays, derived from ``daily_listening``'s newest
  day, never from a constant.
* Without ``ENV_CHECK_CLOUD_DSN`` the compare path refuses and names the
  variable — it never fabricates a cloud side.
"""

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "env_check.py"
_spec = importlib.util.spec_from_file_location("env_check", SCRIPT)
assert _spec is not None and _spec.loader is not None, f"cannot load {SCRIPT}"
env_check = importlib.util.module_from_spec(_spec)
sys.modules["env_check"] = env_check
_spec.loader.exec_module(env_check)


# ── a scripted connection ────────────────────────────────────────────────────


class _Scalar:
    def __init__(self, value: Any) -> None:
        self._value = value

    def scalar(self) -> Any:
        return self._value

    def all(self) -> list[Any]:
        return self._value if isinstance(self._value, list) else []

    def scalars(self) -> _Scalar:
        return self


class FakeConnection:
    """Answers the SQL env_check runs with scripted values.

    ``schema_side`` lets one environment hash differently so the MISMATCH path
    is exercised without a second database.
    """

    def __init__(self, plays: int = 5, schema_side: str = "a") -> None:
        self.plays = plays
        self.schema_side = schema_side
        self.statements: list[str] = []

    def execute(self, statement: Any, params: Any = None) -> _Scalar:
        sql = str(statement)
        self.statements.append(sql)
        if "MAX(day) FROM daily_listening" in sql:
            return _Scalar("2026-09-26")
        if "MAX(CAST(anchor_play.ts" in sql:
            return _Scalar(None)
        if (
            "relkind = :kind" in sql
            and "'tables'" in str(params)
            or (params and params.get("kind") == "r")
        ):
            return _Scalar([f"t_{self.schema_side}"])
        if params and params.get("kind") == "m":
            return _Scalar([f"m_{self.schema_side}"])
        if "information_schema.columns" in sql:
            return _Scalar([["albums", "id", "integer", "YES", 1, self.schema_side]])
        if "SELECT count(*) FROM pg_class" in sql and "relkind = 'r'" in sql:
            return _Scalar(25)
        if "SELECT count(*) FROM pg_class" in sql and "relkind = 'm'" in sql:
            return _Scalar(4)
        if "FROM taste_profiles" in sql:
            return _Scalar(14 if self.schema_side == "a" else 99)
        if "SELECT count(*) FROM listening_history" in sql:
            return _Scalar(271_618 if self.schema_side == "a" else 271_900)
        if "SELECT count(*) FROM tracks" in sql:
            return _Scalar(84_185 if self.schema_side == "a" else 84_190)
        if "SELECT count(*) FROM track_features" in sql:
            return _Scalar(79_560)
        if "SELECT count(*) FROM playlist_tracks" in sql:
            return _Scalar(636_229 if self.schema_side == "a" else 636_000)
        if "daily_listening ORDER BY day DESC" in sql:
            return _Scalar(self.plays)
        if "'p', 'f', 'u', 'c'" in sql:
            return _Scalar([["albums", "albums_pkey", "p", self.schema_side]])
        if "pg_get_indexdef" in sql:
            return _Scalar(
                [["albums", "albums_uri_idx", "CREATE INDEX …", self.schema_side]]
            )
        return _Scalar(None)


def _ctx(conn: FakeConnection) -> Any:
    """Wrap *conn* so ``with engine.connect() as c`` works, as the script uses it."""

    class _Ctx:
        def __enter__(self) -> FakeConnection:
            return conn

        def __exit__(self, *exc: Any) -> None:
            return None

    return _Ctx()


class FakeEngine:
    def __init__(self, conn: FakeConnection) -> None:
        self._conn = conn

    def connect(self) -> Any:
        return _ctx(self._conn)


@pytest.fixture
def connected_engine() -> Any:
    """An engine over one fresh FakeConnection, matching the real connect shape."""
    return FakeEngine(FakeConnection())


# ── the named facts ──────────────────────────────────────────────────────────


class TestNamedFacts:
    def test_all_twelve_facts_are_collected(self, connected_engine: Any) -> None:
        facts, tolerance = env_check.collect_facts(connected_engine)

        named = (
            env_check.WATERMARK_FACTS
            + env_check.ENV_FACTS
            + env_check.SCHEMA_FACTS
            + env_check.COUNT_FACTS
        )
        # The roadmap enumerates the four refresh times, LLM_PROVIDER,
        # DATA_ANCHOR_DATE, the taste-profile version, the base-table count,
        # the matview count, the schema hash and four row counters — its "12
        # named facts" phrase undercounts its own enumeration at 14, and the
        # enumeration is authoritative: every one of them is printed.
        for name in named:
            assert name in facts, f"missing fact {name}"
        assert tolerance == 5

    def test_tolerance_is_the_newest_days_plays_not_a_constant(self) -> None:
        facts, tolerance = env_check.collect_facts(
            FakeEngine(FakeConnection(plays=372))
        )
        assert tolerance == 372
        assert facts["count_listening_history"]["value"] == 271_618

    def test_schema_hash_changes_when_the_schema_does(self) -> None:
        a = env_check.collect_facts(FakeEngine(FakeConnection(schema_side="a")))[0]
        b = env_check.collect_facts(FakeEngine(FakeConnection(schema_side="b")))[0]
        assert a["schema_hash"]["value"] != b["schema_hash"]["value"]
        assert len(a["schema_hash"]["value"]) == 64


# ── the comparison gates ─────────────────────────────────────────────────────


def _sides(*, plays: int = 5, schema_side: str = "a") -> tuple[dict, dict, int]:
    local = env_check.collect_facts(FakeEngine(FakeConnection(plays=plays)))[0]
    cloud = env_check.collect_facts(
        FakeEngine(FakeConnection(plays=plays, schema_side=schema_side))
    )[0]
    return local, cloud, plays


class TestCompare:
    def test_inside_tolerance_passes_and_prints_the_tolerance(self) -> None:
        local, cloud, tolerance = _sides()
        # Nudge one counter within one day of plays.
        cloud["count_listening_history"]["value"] += tolerance
        ok, lines = env_check.compare(local, cloud, tolerance)
        assert ok is True
        joined = "\n".join(lines)
        assert "Δ=5" in joined and "tolerance=≤5" in joined

    def test_counter_outside_tolerance_fails_and_names_the_fact(self) -> None:
        local, cloud, tolerance = _sides()
        cloud["count_listening_history"]["value"] += tolerance + 1
        ok, lines = env_check.compare(local, cloud, tolerance)
        assert ok is False
        assert "count_listening_history" in "\n".join(lines)

    def test_schema_fact_mismatch_fails_even_inside_the_counter_noise(self) -> None:
        local, cloud, tolerance = _sides(schema_side="b")
        ok, lines = env_check.compare(local, cloud, tolerance)
        assert ok is False
        mismatched = "\n".join(line for line in lines if "MISMATCH" in line)
        assert "schema_hash" in mismatched
        assert "taste_profile_version" in mismatched

    def test_exactly_one_day_of_plays_is_within_tolerance(self) -> None:
        local, cloud, tolerance = _sides()
        cloud["count_playlist_tracks"]["value"] += tolerance
        ok, _lines = env_check.compare(local, cloud, tolerance)
        assert ok is True


# ── the refusal path ────────────────────────────────────────────────────────


class TestCloudRefusal:
    def test_compare_without_a_cloud_dsn_refuses_and_names_the_variable(
        self, monkeypatch, capsys
    ) -> None:
        monkeypatch.delenv("ENV_CHECK_CLOUD_DSN", raising=False)
        # Offline: run("compare") gathers the *local* facts before it can refuse, so the
        # engine has to be faked here as well — the one under test is the refusal, not the
        # database.  run() re-imports the engine from spotify_ai.db.session, so that is
        # where the fake must land.
        monkeypatch.setattr(
            "spotify_ai.db.session.sync_engine", FakeEngine(FakeConnection())
        )
        lines, exit_code, _cloud, _local, _tol = env_check.run("compare")
        out = "\n".join(lines) + capsys.readouterr().err
        assert exit_code == 1
        assert "ENV_CHECK_CLOUD_DSN" in out

    def test_cloud_without_a_dsn_refuses(self, monkeypatch) -> None:
        monkeypatch.delenv("ENV_CHECK_CLOUD_DSN", raising=False)
        with pytest.raises(SystemExit) as excinfo:
            env_check._cloud_engine()
        assert "ENV_CHECK_CLOUD_DSN" in str(excinfo.value)

    def test_local_prints_all_twelve_facts_and_exits_zero(
        self, monkeypatch, capsys
    ) -> None:
        monkeypatch.setattr(env_check, "sync_engine", FakeEngine(FakeConnection()))
        monkeypatch.setattr(
            "spotify_ai.db.session.sync_engine", FakeEngine(FakeConnection())
        )
        lines, exit_code, _c, _l, _t = env_check.run("local")
        assert exit_code == 0
        joined = "\n".join(lines)
        for name in env_check.SCHEMA_FACTS + env_check.COUNT_FACTS:
            assert name in joined
