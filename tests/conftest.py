"""Shared test fixtures.

The environment is pinned here, at import time, because pydantic-settings reads
environment variables before it reads ``.env``.  Without this the developer's
``.env`` leaks into the suite and every ``TestClient(create_app())`` starts the
learning scheduler for real: background threads then call Spotify, LiteLLM and
Cloud SQL while the tests run, which makes the suite slow, network-dependent and
occasionally hanging.  Tests must be deterministic and offline unless a test
opts into the ``live`` marker explicitly.
"""

import asyncio
import os

os.environ["LEARNING_SCHEDULER_ENABLED"] = "false"
# The API key middleware enforces whatever API_KEY the developer's .env carries,
# which would 401 every request the other suites make.  The security suite sets
# its own key per fixture, so pin the default to "off" here.
os.environ["API_KEY"] = ""
# NOTE: do not pin CLOUD_PROVIDER here.  The database DSN is derived from it
# (see db/session.py), so overriding it points the engines at an unconfigured
# provider and every DB-backed test fails to connect.  Tests that need a
# particular storage provider pin CLOUD_STORAGE_PROVIDER for themselves.
# The Spotify broker is authoritative when configured, so a developer .env made
# the token tests fetch a real bearer token from auth.lunaclone.me and assert
# against that instead of their fixture.  Broker behaviour has its own tests,
# which configure it explicitly.
os.environ["SPOTIFY_BROKER_URL"] = ""
# The session gate is enabled by a *pair* of variables (SESSION_SECRET +
# SESSION_PASSWORD — see api/session.py).  ``SESSION_SECRET`` is also set by
# this host's shared environment (~/.config/ai/unified.env), so pin both here:
# tests/test_session_auth.py configures them per fixture, and no other suite
# should inherit either one from the developer's shell.
os.environ["SESSION_SECRET"] = ""
os.environ["SESSION_PASSWORD"] = ""

import pytest  # noqa: E402  (must follow the environment pin)
from unittest.mock import AsyncMock  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402
from src.spotify_ai.services.analytics_service import AnalyticsService  # noqa: E402


# ---------------------------------------------------------------------------
# Live-database access
# ---------------------------------------------------------------------------
# ``db.session.async_engine`` is a process-wide singleton, and asyncpg binds a
# pooled connection to the event loop that opened it: using one from another
# loop raises "attached to a different loop".  A test module that owned its own
# loop would therefore leave the next module a pool it cannot use — and because
# the honest response to an unreachable database is to *skip* (the suite must
# pass on a host with no proxy), that failure mode is silent: live assertions
# quietly stop running.  One loop for the process, held here, is the single
# owner of the pool; ``dispose(close=False)`` is the escape hatch when a module
# has left it bound to a loop that is gone.

LIVE_LOOP = asyncio.new_event_loop()


def run_live(coro):
    """Run *coro* on the process-wide live-database event loop."""
    return LIVE_LOOP.run_until_complete(coro)


@pytest.fixture
def live_engine():
    """The app's async engine, or a skip when the live database is unreachable.

    The skip is deliberate (see ``AGENTS.md``: no database or no Cloud SQL proxy
    must still be a green suite); the tests that use this fixture then report
    *why* they did not run instead of passing for the wrong reason.
    """
    from spotify_ai.db.session import async_engine

    async def probe() -> None:
        async with async_engine.connect() as conn:
            await conn.execute(text("SELECT 1"))

    try:
        run_live(probe())
    except Exception as exc:
        try:
            # Drop connections bound to a loop that is no longer running.  Not
            # ``close=True``: closing them from this loop is the thing that
            # raises, and they are dead either way.
            run_live(async_engine.dispose(close=False))
            run_live(probe())
        except Exception:
            pytest.skip(f"live database unreachable: {exc!r}")
    return async_engine


@pytest.fixture
async def make_mock_session():
    """
    Fixture to create a mock database session for testing.
    """
    mock_session = AsyncMock(spec=AsyncSession)
    yield mock_session


@pytest.fixture
async def reset_analytics_state():
    """
    Fixture to reset the analytics service state before each test.
    """
    AnalyticsService._instance = None
    yield
    AnalyticsService._instance = None
