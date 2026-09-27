"""Shared test fixtures.

The environment is pinned here, at import time, because pydantic-settings reads
environment variables before it reads ``.env``.  Without this the developer's
``.env`` leaks into the suite and every ``TestClient(create_app())`` starts the
learning scheduler for real: background threads then call Spotify, LiteLLM and
Cloud SQL while the tests run, which makes the suite slow, network-dependent and
occasionally hanging.  Tests must be deterministic and offline unless a test
opts into the ``live`` marker explicitly.
"""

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
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402
from src.spotify_ai.services.analytics_service import AnalyticsService  # noqa: E402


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
