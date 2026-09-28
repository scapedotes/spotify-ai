"""KI-022 — the database connect attempt is bounded, so a *hanging* host fails
honestly instead of hanging forever.

The defect (``docs/known-issues.md``, KI-022): with the database host blackholed
(packets dropped, connection neither refused nor answered) the app never
answers — no page, no error, no timeout.  A refused host already degrades
honestly; a hanging one did not, because nothing bounded the *connect* attempt.

These tests reuse the I-14 failure drill's blackhole address and subprocess
probe (``scripts/failure_drills.py``) rather than inventing a second one, so the
hanging case is exercised against the very address the drill proved hangs, and
through the very probe that proved the honest path for a refused host.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import time
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, relative: str) -> Any:
    """Load a repo script by path — the same helper ``test_failure_drills`` uses.

    Reuses the already-loaded module when another test module got there first,
    so the drill is not executed twice in one process.
    """
    existing = sys.modules.get(name)
    if existing is not None and hasattr(existing, "BLACKHOLE_HOST"):
        return existing
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    assert spec is not None and spec.loader is not None, f"cannot load {relative}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


drills = _load("failure_drills", "scripts/failure_drills.py")

#: The drill's own RFC 5737 blackhole address — reused, not redefined (KI-022).
BLACKHOLE_HOST: str = drills.BLACKHOLE_HOST

#: A probe budget generous enough for a bounded connect to fail and the app to
#: boot, yet short enough that a regression (an unbounded connect) fails the test
#: rather than hanging the suite.  Deliberately *not* routed through the drill's
#: FAILURE_DRILL_HANG_TIMEOUT env var: that value is owned by test_failure_drills.
PROBE_BUDGET_S = 60


class TestTheBoundReachesTheEngine:
    """A refactor must not be able to silently drop the connect bound."""

    def test_the_async_engine_is_built_with_the_connect_bound(
        self, monkeypatch: Any
    ) -> None:
        from spotify_ai.db import session as session_module

        captured: dict[str, Any] = {}

        def fake_create_async_engine(dsn: str, **kwargs: Any) -> str:
            captured["dsn"] = dsn
            captured.update(kwargs)
            return "engine"

        monkeypatch.setattr(
            session_module, "create_async_engine", fake_create_async_engine
        )
        monkeypatch.setattr(session_module._settings, "db_connect_timeout_seconds", 7)

        session_module._build_async_engine()

        assert captured["dsn"].startswith("postgresql+asyncpg://"), captured["dsn"]
        # asyncpg names the connect bound ``timeout`` (float seconds).
        assert captured["connect_args"] == {"timeout": 7.0}, captured.get(
            "connect_args"
        )

    def test_the_sync_engine_is_built_with_the_connect_bound(
        self, monkeypatch: Any
    ) -> None:
        from spotify_ai.db import session as session_module

        captured: dict[str, Any] = {}

        def fake_create_engine(dsn: str, **kwargs: Any) -> str:
            captured["dsn"] = dsn
            captured.update(kwargs)
            return "engine"

        monkeypatch.setattr(session_module, "create_engine", fake_create_engine)
        monkeypatch.setattr(session_module._settings, "db_connect_timeout_seconds", 7)

        session_module._build_sync_engine()

        assert captured["dsn"].startswith("postgresql://"), captured["dsn"]
        # psycopg2/libpq names the connect bound ``connect_timeout`` (int seconds).
        assert captured["connect_args"] == {"connect_timeout": 7}, captured.get(
            "connect_args"
        )

    def test_both_engines_share_one_definition(self) -> None:
        from spotify_ai.db import session as session_module

        assert session_module._connect_args("postgresql+asyncpg://u:p@h/db") == {
            "timeout": 5.0
        }
        assert session_module._connect_args("postgresql://u:p@h/db") == {
            "connect_timeout": 5
        }

    def test_the_default_is_small_and_configurable(self) -> None:
        from spotify_ai.config.settings import Settings

        assert Settings().db_connect_timeout_seconds <= 10
        assert Settings(db_connect_timeout_seconds=3).db_connect_timeout_seconds == 3


class TestTheBoundFiresOnABlackholedHost:
    """The bound must make the *driver* give up, not merely exist as a parameter."""

    def test_the_async_connect_attempt_gives_up_on_a_blackhole(self) -> None:
        from sqlalchemy import text
        from sqlalchemy.ext.asyncio import create_async_engine

        from spotify_ai.db import session as session_module

        dsn = f"postgresql+asyncpg://u:p@{BLACKHOLE_HOST}:5432/db"
        engine = create_async_engine(
            dsn,
            connect_args=session_module._connect_args(dsn),
            pool_pre_ping=True,
        )

        async def attempt() -> None:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))

        started = time.monotonic()
        try:
            with pytest.raises(Exception):
                asyncio.run(attempt())
        finally:
            asyncio.run(engine.dispose())
        elapsed = time.monotonic() - started
        # It gave up by the bound (5 s default), rather than blocking until the
        # pytest ceiling killed the run.
        assert elapsed < 15, f"the async connect was not bounded ({elapsed:.1f}s)"

    def test_the_sync_connect_attempt_gives_up_on_a_blackhole(self) -> None:
        from sqlalchemy import create_engine, text

        from spotify_ai.db import session as session_module

        dsn = f"postgresql://u:p@{BLACKHOLE_HOST}:5432/db"
        engine = create_engine(
            dsn,
            connect_args=session_module._connect_args(dsn),
            pool_pre_ping=True,
        )

        started = time.monotonic()
        try:
            with pytest.raises(Exception):
                with engine.connect() as conn:
                    conn.execute(text("SELECT 1"))
        finally:
            engine.dispose()
        elapsed = time.monotonic() - started
        assert elapsed < 15, f"the sync connect was not bounded ({elapsed:.1f}s)"


def _degraded_rows(result: dict[str, Any]) -> dict[str, Any]:
    """The page rows from a drill probe, excluding the key-gated endpoint's skip."""
    return {
        path: row
        for path, row in result.items()
        if isinstance(row, dict) and "skipped" not in row
    }


class TestTheHangingHostReachesTheHonestPath:
    """End to end: a blackholed host must answer with the degraded page."""

    def test_a_blackholed_host_is_not_a_hang_but_an_honest_degradation(self) -> None:
        result = drills._probe(
            {
                "APP_ENV": "development",
                "GCP_HOST": BLACKHOLE_HOST,
                # Two seconds so the probe stays inside its budget; the *default*
                # is exercised by the settings test above.
                "DB_CONNECT_TIMEOUT_SECONDS": "2",
            },
            drills._DB_DRILL_CODE,
            timeout=PROBE_BUDGET_S,
        )
        assert "timeout" not in result, (
            f"the app never answered with a hanging database: {result}"
        )
        rows = _degraded_rows(result)
        assert rows, result
        for path, row in rows.items():
            assert row.get("admits_degradation") is True, (path, row)
            assert row.get("has_traceback") is False, (path, row)
            assert row.get("leaks_credentials") is False, (path, row)

    def test_a_refused_host_still_degrades_honestly(self) -> None:
        """The bound must not have replaced the refused case's honest path."""
        result = drills._probe(
            {"APP_ENV": "development", "GCP_HOST": "127.0.0.1", "GCP_PORT": "1"},
            drills._DB_DRILL_CODE,
            timeout=PROBE_BUDGET_S,
        )
        assert "timeout" not in result, result
        rows = _degraded_rows(result)
        assert rows, result
        for path, row in rows.items():
            assert row.get("admits_degradation") is True, (path, row)
            assert row.get("has_traceback") is False, (path, row)
