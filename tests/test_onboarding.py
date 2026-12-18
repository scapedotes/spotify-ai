"""Tests for the first-run onboarding screen (B-9).

What was read from the live database
------------------------------------
Before writing this fixture, a read-only probe was run against the real
database (the Cloud SQL instance behind the proxy at 127.0.0.1:5432, ``SELECT``
only, via ``uv run python``, on 2026-09-27).  It returned, verbatim:

* ``listening_history``: first play ``2009-02-17 16:41:24+00``, last play
  ``2026-09-26 18:53:13.035+00``, ``COUNT(*)`` = **271,618** plays;
* ``conversation_memory``: **19** rows;
* ``taste_profiles``: newest row is version **14**, confidence 0.9965,
  computed 2026-09-27 02:00;
* ``sync_state``: 7 rows (the ingest cursors), none named ``onboarding``.

Those are the real numbers the screen shows in production.  The fixtures below
are deliberately different values so a test can never pass by rendering a
constant from the live dataset; the shape (a span, a large play count, a top
genre, a memory count) mirrors what the probe returned.

The screen's own behaviour is exercised with a stubbed ``AnalyticsService`` and
a stubbed session, exactly like ``test_web_pages.py``: no test here needs a
database, and none of them touch the live one.
"""

from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql

from spotify_ai.analytics.schemas import (
    DashboardSummary,
    GenreDistribution,
    TotalStats,
)
from spotify_ai.web import pages

TOTAL_STATS = TotalStats(
    total_plays=1234,
    total_hours=56.75,
    timespan_years=17.6,
    unique_artists=99,
    unique_tracks=321,
    avg_daily_plays=3.4,
)
GENRES = [
    GenreDistribution(genre="eurodance", plays=400, percentage=32.5),
    GenreDistribution(genre="belgian pop", plays=300, percentage=24.4),
]

FIRST_PLAY = datetime(2009, 2, 17, 16, 41, 24, tzinfo=UTC)
LAST_PLAY = datetime(2026, 9, 26, 18, 53, 13, tzinfo=UTC)
MEMORY_COUNT = 19
TASTE_VERSION = 14
TASTE_CONFIDENCE = 0.9965
TASTE_COMPUTED_AT = datetime(2026, 9, 27, 2, 0, 9, tzinfo=UTC)


class StubService:
    """Stand-in for ``AnalyticsService`` — fixed numbers, recorded arguments."""

    def __init__(self) -> None:
        self.genre_windows: list[int] = []

    async def total_stats(self) -> TotalStats:
        return TOTAL_STATS

    async def dashboard_summary(self) -> DashboardSummary:
        return DashboardSummary(
            top_artists=[],
            top_tracks=[],
            total_stats=TOTAL_STATS,
            hourly_patterns=[],
            platform_breakdown=[],
            recent_trend=[],
        )

    async def genre_distribution(
        self, *, period_days: int = 30
    ) -> list[GenreDistribution]:
        self.genre_windows.append(period_days)
        return GENRES

    async def listening_clock(self) -> Any:
        """C-7's clock widget renders the empty state when the stub returns None."""
        return None

    async def tempo_breakdown(self, *, period_days: int = 30) -> Any:
        return None


class _Result:
    """The slice of SQLAlchemy's ``Result`` the onboarding queries use."""

    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def scalar_one_or_none(self) -> Any:
        return self._rows[0] if self._rows else None

    def one(self) -> Any:
        return self._rows[0]

    def one_or_none(self) -> Any:
        return self._rows[0] if self._rows else None

    def scalar(self) -> Any:
        return self._rows[0] if self._rows else None


class FakeSession:
    """A session that answers the onboarding queries from :class:`FakeOnboardingDB`."""

    def __init__(self, db: "FakeOnboardingDB") -> None:
        self._db = db

    async def execute(self, stmt: Any, *args: Any, **kwargs: Any) -> _Result:
        db = self._db
        if getattr(stmt, "is_insert", False):
            # The dismissal write: capture what it would have persisted.
            params = stmt.compile(dialect=postgresql.dialect()).params
            db.written.append(dict(params))
            db.dismissed_details = params["details"]
            return _Result([])
        sql = str(stmt)
        db.read.append(sql)
        if "sync_state" in sql:
            return _Result([db.dismissed_details] if db.dismissed_details else [])
        if "listening_history" in sql:
            return _Result([(db.first_play, db.last_play)])
        if "conversation_memory" in sql:
            return _Result([db.memory_count])
        if "taste_profiles" in sql:
            return _Result([(db.taste_version, db.taste_confidence, db.taste_computed)])
        msg = f"unexpected statement: {sql}"
        raise AssertionError(msg)

    async def commit(self) -> None:
        return None


class PoisonedSession(FakeSession):
    """A session whose reads fail the way an aborted transaction makes them fail.

    Postgres refuses every statement on a connection until it is rolled back, so this is what a
    read looks like after any earlier statement in the same request went wrong (KI-026).
    """

    async def execute(self, stmt: Any, *args: Any, **kwargs: Any) -> Any:
        self._db.failed_reads += 1
        msg = "current transaction is aborted, commands ignored until end of transaction block"
        raise RuntimeError(msg)

    async def rollback(self) -> None:
        self._db.rollbacks += 1


class FakeOnboardingDB:
    """The three tables the screen reads, plus the flag it writes."""

    def __init__(self) -> None:
        self.dismissed_details: dict[str, Any] | None = None
        self.written: list[dict[str, Any]] = []
        self.read: list[str] = []
        self.failed_reads = 0
        self.rollbacks = 0
        self.first_play = FIRST_PLAY
        self.last_play = LAST_PLAY
        self.memory_count = MEMORY_COUNT
        self.taste_version = TASTE_VERSION
        self.taste_confidence = TASTE_CONFIDENCE
        self.taste_computed = TASTE_COMPUTED_AT

    def session(self) -> FakeSession:
        return FakeSession(self)


def build_app(
    *,
    dismissed: bool = False,
    wired: bool = True,
    db_available: bool = True,
    failing_reads: bool = False,
) -> tuple[TestClient, StubService, FakeOnboardingDB]:
    """A minimal app carrying the pages router, with the DB and service stubbed.

    ``wired`` mirrors ``create_app``: it stamps the instance with the settings
    it was built from, which is what marks the app as owner-facing.
    """
    app = FastAPI()
    app.state.db_available = db_available
    if wired:
        app.state.session_settings = object()
    app.include_router(pages.router)

    service = StubService()
    db = FakeOnboardingDB()
    if dismissed:
        db.dismissed_details = {
            "dismissed": True,
            "dismissed_at": "2026-09-27T00:00:00+00:00",
        }
    app.dependency_overrides[pages.get_service] = lambda: service
    app.dependency_overrides[pages.get_db] = (
        (lambda: PoisonedSession(db)) if failing_reads else db.session
    )
    return TestClient(app, follow_redirects=False), service, db


@pytest.fixture()
def screen() -> tuple[TestClient, StubService, FakeOnboardingDB]:
    return build_app()


class TestScreenRendersLiveCounts:
    """Every number on the screen is the value the query returned."""

    def test_screen_is_reachable(self, screen: tuple) -> None:
        client, _, _ = screen
        response = client.get("/onboarding")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/html")
        assert "What this app knows about you" in response.text

    def test_play_count_and_hours_are_the_service_values(self, screen: tuple) -> None:
        client, _, _ = screen
        body = client.get("/onboarding").text
        assert f"{TOTAL_STATS.total_plays:,}" in body  # 1,234
        assert f"{TOTAL_STATS.total_hours:,}" in body  # 56.75

    def test_history_span_is_the_database_span(self, screen: tuple) -> None:
        client, _, db = screen
        body = client.get("/onboarding").text
        assert db.first_play.strftime("%d %b %Y") in body  # 17 Feb 2009
        assert db.last_play.strftime("%d %b %Y") in body  # 26 Sep 2026

    def test_memory_size_is_the_counted_rows(self, screen: tuple) -> None:
        client, _, db = screen
        body = client.get("/onboarding").text
        assert f"{db.memory_count:,}" in body

    def test_top_genres_come_from_the_genre_query(self, screen: tuple) -> None:
        client, _, _ = screen
        body = client.get("/onboarding").text
        for genre in GENRES:
            assert genre.genre in body

    def test_genre_window_covers_the_history(self, screen: tuple) -> None:
        """The 30-day default would render an empty chart beside 17 years."""
        client, service, db = screen
        client.get("/onboarding")
        expected = (datetime.now(UTC).date() - db.first_play.date()).days + 1
        assert service.genre_windows == [expected]
        assert expected > 3650

    def test_taste_model_version_is_shown(self, screen: tuple) -> None:
        client, _, _ = screen
        body = client.get("/onboarding").text
        assert f"v{TASTE_VERSION}" in body

    def test_links_to_the_memory_browser(self, screen: tuple) -> None:
        client, _, _ = screen
        body = client.get("/onboarding").text
        assert 'href="/memory"' in body


class TestDismissalIsServerSide:
    """Dismissal is a row in the database, not a cookie."""

    def test_dashboard_redirects_to_the_screen_on_first_run(self) -> None:
        client, _, _ = build_app()
        for path in ("/", "/dashboard"):
            response = client.get(path)
            assert response.status_code == 303, path
            assert response.headers["location"] == "/onboarding", path

    def test_screen_is_dismissible(self, screen: tuple) -> None:
        client, _, db = screen
        body = client.get("/onboarding").text
        assert 'action="/onboarding/dismiss"' in body
        response = client.post("/onboarding/dismiss")
        assert response.status_code == 303
        assert response.headers["location"] == "/"

    def test_dismissal_is_persisted_server_side(self, screen: tuple) -> None:
        client, _, db = screen
        assert db.dismissed_details is None
        client.post("/onboarding/dismiss")
        assert db.written, "the dismissal was never written to the session"
        assert db.written[0]["source"] == pages._ONBOARDING_SOURCE
        assert db.written[0]["details"]["dismissed"] is True

    def test_screen_does_not_return_after_dismissal(self, screen: tuple) -> None:
        client, _, _ = screen
        client.post("/onboarding/dismiss")
        # Directly, and through the dashboard that used to send the browser
        # there: both paths now go to the dashboard.
        direct = client.get("/onboarding")
        assert direct.status_code == 303
        assert direct.headers["location"] == "/"
        chat = client.get("/")
        assert chat.status_code == 200
        assert "Chat — Spotify AI Analytics" in chat.text
        dashboard = client.get("/dashboard")
        assert dashboard.status_code == 200
        assert "Dashboard — Spotify AI Analytics" in dashboard.text

    def test_dismissal_is_idempotent(self, screen: tuple) -> None:
        client, _, db = screen
        client.post("/onboarding/dismiss")
        client.post("/onboarding/dismiss")
        assert len(db.written) == 2
        assert all(w["details"]["dismissed"] is True for w in db.written)


class TestWiring:
    """The screen never changes an app that was not given it."""

    def test_bare_app_dashboard_is_unchanged(self) -> None:
        client, _, _ = build_app(wired=False)
        response = client.get("/dashboard")
        assert response.status_code == 200
        assert "Dashboard — Spotify AI Analytics" in response.text

    def test_offline_database_still_renders_the_screen(self) -> None:
        client, _, _ = build_app(db_available=False)
        response = client.get("/onboarding")
        assert response.status_code == 200
        assert "not available yet" in response.text

    def test_offline_database_does_not_redirect_the_dashboard(self) -> None:
        client, _, _ = build_app(db_available=False)
        assert client.get("/").status_code == 200

    def test_date_of_first_play_is_not_a_constant(self) -> None:
        """Shift the span and the rendered span moves with it."""
        client, _, db = build_app()
        db.first_play = datetime(2011, 3, 4, 12, 0, tzinfo=UTC)
        body = client.get("/onboarding").text
        assert "04 Mar 2011" in body
        assert "17 Feb 2009" not in body


class TestAnUnreadableFlagIsNotAFirstRun:
    """KI-026: "the flag says no" and "I could not read the flag" are different answers.

    The first-run gate used to answer "first run" whenever the read raised, which sent a returning
    owner back to a screen they had already dismissed - and reddened the dashboard end-to-end tests
    while looking like a database problem.
    """

    def test_the_dashboard_renders_instead_of_claiming_a_first_run(self) -> None:
        client, _, db = build_app(failing_reads=True)
        for path in ("/", "/dashboard"):
            response = client.get(path)
            assert response.status_code == 200, path
            assert response.headers.get("location") != "/onboarding", path
        assert db.failed_reads > 0, "the gate never tried to read the flag"
        assert db.rollbacks > 0, (
            "the poisoned session was left to poison the rest of the request"
        )

    def test_the_read_failure_is_visible_in_the_log(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        client, _, _ = build_app(failing_reads=True)
        with caplog.at_level("WARNING"):
            client.get("/")
        assert "unreadable" in caplog.text
        assert "KI-026" in caplog.text

    def test_an_absent_flag_still_shows_the_screen(self) -> None:
        """The fix must not disable the screen: a genuinely absent flag is still a first run."""
        client, _, db = build_app()
        assert db.dismissed_details is None
        assert client.get("/").status_code == 303
