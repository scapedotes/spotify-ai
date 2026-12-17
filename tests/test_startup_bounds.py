"""J-4 · the startup path must not be able to hang the app.

Two measured failure modes, both reproduced before the fixes:

1. the database probe had **no timeout**, and uvicorn binds its socket only after
   the lifespan yields — so a wedged pool (KI-022's documented "neither accepted
   nor refused") meant the app never served at all.  Observed: a second instance
   sat in startup for nine minutes without binding.
2. the learning loop ran **every** job on its first tick, because ``last_run`` is
   per-process state and is therefore ``None`` at boot.  Ingest would start
   fetching the whole Spotify library the moment the process came up, competing
   with startup and with any sibling instance for the same account; requests
   during a sync returned 500s.
"""

from __future__ import annotations

import asyncio
import time

import pytest

from spotify_ai.api import main as api_main
from spotify_ai.services.learning_scheduler import (
    STARTUP_GRACE_SECONDS,
    LearningScheduler,
)


class _WedgedEngine:
    """An engine whose pool answers neither yes nor no — it just never returns."""

    def __init__(self) -> None:
        self.disposed = 0

    async def dispose(self) -> None:
        self.disposed += 1

    def connect(self) -> _WedgedConnection:
        return _WedgedConnection()


class _WedgedConnection:
    async def __aenter__(self) -> "_WedgedConnection":
        await asyncio.sleep(3600)  # the wedge: no error, no answer
        return self

    async def __aexit__(self, *exc: object) -> bool:
        return False

    async def execute(self, *_args: object) -> None:  # pragma: no cover
        return None


class TestTheDatabaseProbeIsBounded:
    def test_a_wedged_pool_degrades_instead_of_hanging(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from fastapi.testclient import TestClient

        wedged = _WedgedEngine()
        monkeypatch.setattr(api_main, "async_engine", wedged)
        monkeypatch.setattr(api_main, "STARTUP_DB_PROBE_TIMEOUT", 0.25)

        started = time.monotonic()
        with TestClient(api_main.create_app()) as client:
            elapsed = time.monotonic() - started
            # The app is *serving* — that is the whole point.  A wedged database
            # must not stop the port from binding; the honest answer is a degraded
            # status, not a hang, so 503 is a pass and a timeout is the failure.
            response = client.get("/health")
            assert response.status_code in (200, 503), response.status_code
            assert client.app.state.db_available is False

        assert elapsed < 10, f"startup took {elapsed:.1f}s with a wedged pool"
        # Disposed once before the probe (the "drop the pool first" rule) and once
        # at shutdown, which the lifespan's tail also owns.
        assert wedged.disposed >= 1

    def test_the_bound_is_a_stated_constant(self) -> None:
        assert api_main.STARTUP_DB_PROBE_TIMEOUT == 10.0


class TestTheFirstTickWaitsOutTheGrace:
    def test_no_job_runs_before_the_grace_and_all_run_after(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def check() -> None:
            scheduler = LearningScheduler(startup_grace_seconds=0.3)
            # The suite pins the scheduler off by default; this test is about the
            # loop's timing, so it enables the loop explicitly.
            scheduler._enabled = True
            ran: list[float] = []

            async def record(name: str) -> dict[str, object]:
                ran.append(time.monotonic())
                return {"job": name}

            monkeypatch.setattr(scheduler, "run_job", record)
            started = time.monotonic()
            await scheduler.start()
            try:
                await asyncio.sleep(0.1)
                assert ran == [], "a job ran before the app had a chance to serve"
                await asyncio.sleep(0.5)
                assert ran, (
                    "the jobs must still run — the grace delays, it does not cancel"
                )
                assert min(ran) - started >= 0.3
            finally:
                await scheduler.stop()

        asyncio.run(check())

    def test_zero_grace_runs_the_first_tick_immediately(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def check() -> None:
            scheduler = LearningScheduler(startup_grace_seconds=0)
            scheduler._enabled = True
            ran: list[str] = []

            async def record(name: str) -> dict[str, object]:
                ran.append(name)
                return {"job": name}

            monkeypatch.setattr(scheduler, "run_job", record)
            await scheduler.start()
            try:
                await asyncio.sleep(0.05)
                assert ran, "grace=0 must not delay anything (the tests' path)"
            finally:
                await scheduler.stop()

        asyncio.run(check())

    def test_the_default_grace_is_stated_in_one_place(self) -> None:
        assert STARTUP_GRACE_SECONDS == 20.0
        assert LearningScheduler()._grace == STARTUP_GRACE_SECONDS
