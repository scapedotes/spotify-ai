"""C-7 · Listening clock: hour-of-day histogram with the peak bar highlighted,
plus the 'you press play most at HH:00' sentence.

Roadmap acceptance:
"The peak is computed, not hardcoded; the sentence's hour equals the tallest bar
(asserted); timezone is explicit and configurable."
"""

import re
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.analytics.schemas import HourlyPattern, ListeningClock
from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.web import pages


# ---------------------------------------------------------------------------
# Unit tests: peak computation, sentence match, timezone shifts
# ---------------------------------------------------------------------------


class TestListeningClockComputation:
    """The peak is computed dynamically from hourly patterns and matches the headline."""

    @pytest.mark.asyncio
    async def test_peak_is_computed_dynamically_from_patterns(self) -> None:
        """The peak hour is the argmax of plays, not a hardcoded constant."""
        service = AnalyticsService(AsyncMock(spec=AsyncSession))

        # Construct patterns where 04:00 is peak
        patterns_04 = [
            HourlyPattern(hour=h, plays=(100 if h == 4 else 10)) for h in range(24)
        ]
        service.hourly_patterns = AsyncMock(return_value=patterns_04)
        clock_04 = await service.listening_clock(tz="UTC")

        assert clock_04.peak_hour == 4
        assert clock_04.peak_plays == 100
        assert clock_04.headline_sentence == "You press play most at 04:00"

        # Construct patterns where 22:00 is peak
        patterns_22 = [
            HourlyPattern(hour=h, plays=(500 if h == 22 else 50)) for h in range(24)
        ]
        service.hourly_patterns = AsyncMock(return_value=patterns_22)
        clock_22 = await service.listening_clock(tz="UTC")

        assert clock_22.peak_hour == 22
        assert clock_22.peak_plays == 500
        assert clock_22.headline_sentence == "You press play most at 22:00"

    @pytest.mark.asyncio
    async def test_sentence_hour_equals_tallest_bar(self) -> None:
        """The headline sentence's hour must strictly equal the tallest bar's hour."""
        service = AnalyticsService(AsyncMock(spec=AsyncSession))
        patterns = [
            HourlyPattern(hour=h, plays=(300 if h == 14 else 20)) for h in range(24)
        ]
        service.hourly_patterns = AsyncMock(return_value=patterns)
        clock = await service.listening_clock(tz="UTC")

        tallest = max(clock.hours, key=lambda p: p.plays)
        match = re.search(r"(\d{2}):00", clock.headline_sentence)
        assert match is not None
        sentence_hour = int(match.group(1))

        assert sentence_hour == clock.peak_hour
        assert sentence_hour == tallest.hour
        assert tallest.plays == clock.peak_plays

    @pytest.mark.asyncio
    async def test_timezone_is_explicit_and_configurable(self) -> None:
        """Configuring a timezone shifts the UTC hour bins by the appropriate offset."""
        service = AnalyticsService(AsyncMock(spec=AsyncSession))
        # Pin the reference date to summer so Europe/Stockholm is deterministically
        # UTC+2 regardless of when the suite runs.
        import datetime as _dt

        service._data_anchor_date = _dt.date(2026, 7, 1)
        # UTC peak is at 15:00
        patterns = [
            HourlyPattern(hour=h, plays=(800 if h == 15 else 10)) for h in range(24)
        ]
        service.hourly_patterns = AsyncMock(return_value=patterns)

        # In UTC
        clock_utc = await service.listening_clock(tz="UTC")
        assert clock_utc.timezone == "UTC"
        assert clock_utc.peak_hour == 15
        assert clock_utc.headline_sentence == "You press play most at 15:00"

        # In Europe/Stockholm (+2 during CEST / summer daylight saving)
        clock_sth = await service.listening_clock(tz="Europe/Stockholm")
        assert clock_sth.timezone == "Europe/Stockholm"
        # UTC 15:00 + 2 hours = 17:00 local time
        assert clock_sth.peak_hour == 17
        assert clock_sth.headline_sentence == "You press play most at 17:00"

        # Verify the tallest bar in hours list is also at index 17
        tallest_sth = max(clock_sth.hours, key=lambda p: p.plays)
        assert tallest_sth.hour == 17
        assert tallest_sth.plays == 800

    @pytest.mark.asyncio
    async def test_invalid_timezone_falls_back_to_utc(self) -> None:
        """An invalid timezone string does not raise; it falls back to UTC."""
        service = AnalyticsService(AsyncMock(spec=AsyncSession))
        patterns = [
            HourlyPattern(hour=h, plays=(200 if h == 8 else 10)) for h in range(24)
        ]
        service.hourly_patterns = AsyncMock(return_value=patterns)

        clock = await service.listening_clock(tz="Invalid/Nonexistent_Timezone")
        assert clock.timezone == "UTC"
        assert clock.peak_hour == 8
        assert clock.headline_sentence == "You press play most at 08:00"


# ---------------------------------------------------------------------------
# Template rendering tests
# ---------------------------------------------------------------------------


class TestListeningClockRendering:
    """HTML rendering of _listening_clock.html."""

    def test_rendering_highlights_the_peak_bar_and_displays_sentence(self) -> None:
        clock = ListeningClock(
            hours=[
                HourlyPattern(hour=h, plays=(1500 if h == 17 else 50))
                for h in range(24)
            ],
            peak_hour=17,
            peak_plays=1500,
            headline_sentence="You press play most at 17:00",
            timezone="UTC",
        )

        template = pages.templates.get_template("partials/_listening_clock.html")
        html = template.render({"clock": clock})

        assert 'id="listening-clock"' in html
        assert 'data-peak-hour="17"' in html
        assert 'data-peak-plays="1500"' in html
        assert 'data-timezone="UTC"' in html
        assert "You press play most at 17:00" in html
        assert "(UTC)" in html
        assert "1,500" in html

        # Check for peak bar highlight
        assert 'data-hour="17"' in html
        assert 'data-is-peak="true"' in html
        assert "listening-clock-peak" in html

        # Other bars are not marked peak
        assert 'data-hour="16"' in html
        assert 'data-is-peak="false"' in html

    def test_rendering_empty_state_when_no_data(self) -> None:
        template = pages.templates.get_template("partials/_listening_clock.html")
        html = template.render({"clock": None})
        assert "No listening clock data available." in html


# ---------------------------------------------------------------------------
# Web route integration
# ---------------------------------------------------------------------------


class TestListeningClockWebSurfaces:
    """Surfaces / and /insights provide the listening clock."""

    def _client(self, clock: ListeningClock | None = None) -> TestClient:
        app = FastAPI()
        app.state.db_available = True
        app.state.session_settings = object()
        app.include_router(pages.router)

        mock_service = MagicMock()
        mock_service.dashboard_summary = AsyncMock(
            return_value=pages._empty_dashboard()
        )
        mock_service.insights_summary = AsyncMock(return_value=pages._empty_insights())
        mock_service.stats_home = AsyncMock(return_value=None)
        mock_service.mood_map = AsyncMock(return_value=None)
        mock_service.listening_clock = AsyncMock(return_value=clock)

        mock_db = MagicMock()
        app.dependency_overrides[pages.get_service] = lambda: mock_service
        app.dependency_overrides[pages.get_db] = lambda: mock_db
        return TestClient(app)

    def test_dashboard_renders_listening_clock(self) -> None:
        clock = ListeningClock(
            hours=[
                HourlyPattern(hour=h, plays=(1000 if h == 18 else 20))
                for h in range(24)
            ],
            peak_hour=18,
            peak_plays=1000,
            headline_sentence="You press play most at 18:00",
            timezone="UTC",
        )
        client = self._client(clock)
        # Query with onboarding dismissed cookie or mock to avoid 303 redirect
        resp = client.get("/dashboard")
        assert resp.status_code == 200
        assert "Listening Clock" in resp.text
        assert "You press play most at 18:00" in resp.text
        assert 'data-peak-hour="18"' in resp.text

    def test_insights_renders_listening_clock(self) -> None:
        clock = ListeningClock(
            hours=[
                HourlyPattern(hour=h, plays=(2500 if h == 20 else 40))
                for h in range(24)
            ],
            peak_hour=20,
            peak_plays=2500,
            headline_sentence="You press play most at 20:00",
            timezone="UTC",
        )
        client = self._client(clock)
        resp = client.get("/insights")
        assert resp.status_code == 200
        assert "Listening Clock" in resp.text
        assert "You press play most at 20:00" in resp.text
        assert 'data-peak-hour="20"' in resp.text

    def test_degraded_mode_renders_gracefully(self) -> None:
        app = FastAPI()
        app.state.db_available = False
        app.include_router(pages.router)
        client = TestClient(app)

        resp = client.get("/insights")
        assert resp.status_code == 200
        assert "Database unavailable" in resp.text


# ---------------------------------------------------------------------------
# Live database integration
# ---------------------------------------------------------------------------


@pytest.mark.live
class TestListeningClockLiveDatabase:
    """Verifies against real Cloud SQL hourly_patterns data."""

    @pytest.mark.asyncio
    async def test_live_data_calculates_peak_hour_consistently(self) -> None:
        from spotify_ai.db.session import async_session_factory

        async with async_session_factory() as session:
            try:
                service = AnalyticsService(session)
                clock = await service.listening_clock(tz="UTC")
            except Exception as exc:
                pytest.skip(f"Live database unreachable: {exc}")

            assert len(clock.hours) == 24
            tallest = max(clock.hours, key=lambda p: p.plays)
            assert clock.peak_hour == tallest.hour
            assert clock.peak_plays == tallest.plays
            assert (
                clock.headline_sentence
                == f"You press play most at {tallest.hour:02d}:00"
            )
            assert clock.peak_plays > 0
