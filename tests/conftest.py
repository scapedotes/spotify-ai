
import pytest
from unittest.mock import AsyncMock
from sqlalchemy.ext.asyncio import AsyncSession
from src.spotify_ai.services.analytics_service import AnalyticsService # Corrected import path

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
