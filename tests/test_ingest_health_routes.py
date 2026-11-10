"""G-7 · the ingest-health fragments and the double-press-safe manual run.

These tests drive the HTTP surface, not the helpers: the banner the base
template fetches on every page, the per-category table on the System Status
page, and the "sync now" button.  The database is stubbed with a session that
returns fixed ``sync_state`` rows, and the sync itself is a stand-in, so the
suite stays offline while still asserting the real wiring — including the one
the roadmap names: a second press while a run is in flight starts nothing.
"""

import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.db.models import SyncState
from spotify_ai.services import ingest_health
from spotify_ai.services.ingest_service import SOURCE_INTERVALS
from spotify_ai.web import ingest_health_routes

TEMPLATES = (
    Path(__file__).resolve().parents[1] / "src" / "spotify_ai" / "web" / "templates"
)


def _row(source: str, *, age_seconds: int, status: str = "success", error=None):
    """A ``sync_state`` row last touched *age_seconds* ago (real clock)."""
    return SyncState(
        source=source,
        last_run_at=datetime.now(UTC) - timedelta(seconds=age_seconds),
        last_status=status,
        last_error=error,
    )


class _FakeScalars:
    def __init__(self, rows) -> None:
        self._rows = rows

    def all(self):
        return list(self._rows)


class _FakeResult:
    def __init__(self, rows) -> None:
        self._rows = rows

    def scalars(self):
        return _FakeScalars(self._rows)


class FakeSession:
    """The one call the health read makes: ``execute(...).scalars().all()``."""

    def __init__(self, rows) -> None:
        self._rows = rows

    async def execute(self, statement):  # noqa: ARG002 — the rows are the answer
        return _FakeResult(self._rows)


class BlockingRunner:
    """A sync that parks inside the work until the test lets it go.

    That park is what makes the double-press deterministic: while it is held,
    a run is provably in flight.
    """

    def __init__(self) -> None:
        self.calls: list[int] = []
        self.started = threading.Event()
        self.release = threading.Event()

    def __call__(self):
        self.calls.append(1)
        self.started.set()
        self.release.wait(5)
        return {"status": "success", "ran": []}


def _counting_runner(calls: list[int]):
    def runner():
        calls.append(1)
        return {"status": "success", "ran": []}

    return runner


def _wait_for(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


@pytest.fixture(autouse=True)
def isolated_gate():
    """Each test gets its own gate; the route reads it off the module."""
    ingest_health.manual_sync_gate = ingest_health.ManualSyncGate()
    yield
    ingest_health.manual_sync_gate = ingest_health.ManualSyncGate()


@pytest.fixture
def make_client():
    def build(rows, runner=None) -> TestClient:
        app = FastAPI()
        app.state.db_available = True
        app.include_router(ingest_health_routes.router)
        app.dependency_overrides[ingest_health_routes.get_db] = lambda: FakeSession(
            rows
        )
        if runner is not None:
            app.dependency_overrides[ingest_health_routes.get_sync_runner] = lambda: (
                runner
            )
        return TestClient(app)

    return build


# ── The banner ──────────────────────────────────────────────────────────────


def test_banner_names_the_stale_categories_and_why(make_client):
    client = make_client(
        [
            _row("recently_played", age_seconds=60),
            _row("playlists", age_seconds=30, status="error", error="Spotify 429"),
        ]
    )
    response = client.get("/ingest-health/banner")
    assert response.status_code == 200
    assert 'data-testid="ingest-stale-banner"' in response.text
    assert "Playlists (last run failed)" in response.text
    # A fresh category is not named: the mark says what is wrong, not what is not.
    assert "Recently played" not in response.text


def test_banner_is_empty_when_the_rail_is_current(make_client):
    rows = [_row(source, age_seconds=10) for source in SOURCE_INTERVALS]
    response = make_client(rows).get("/ingest-health/banner")
    assert response.status_code == 200
    assert response.text.strip() == ""


def test_banner_shows_nothing_when_the_database_is_offline(make_client):
    client = make_client([_row("playlists", age_seconds=30, status="error")])
    client.app.state.db_available = False
    response = client.get("/ingest-health/banner")
    assert response.status_code == 200
    assert response.text.strip() == ""


def test_banner_marks_only_the_categories_the_page_uses(make_client):
    """A stale ``playlists`` must not warn over a page that shows no playlists."""
    client = make_client(
        [
            _row("recently_played", age_seconds=10),
            _row("liked_songs", age_seconds=10),
            _row("artist_genres", age_seconds=SOURCE_INTERVALS["artist_genres"] + 600),
            _row("playlists", age_seconds=30, status="error"),
        ]
    )
    response = client.get(
        "/ingest-health/banner", headers={"hx-current-url": "http://testserver/"}
    )
    assert 'data-surface="dashboard"' in response.text
    assert "Artist genres" in response.text
    assert "Playlists" not in response.text


def test_banner_widens_to_every_stale_category_on_an_unmapped_page(make_client):
    client = make_client(
        [
            _row("recently_played", age_seconds=10),
            _row("liked_songs", age_seconds=10),
            _row("artist_genres", age_seconds=SOURCE_INTERVALS["artist_genres"] + 600),
            _row("playlists", age_seconds=30, status="error"),
        ]
    )
    response = client.get(
        "/ingest-health/banner",
        headers={"hx-current-url": "http://testserver/system-status"},
    )
    assert 'data-surface="all"' in response.text
    assert "Artist genres" in response.text
    assert "Playlists" in response.text


@pytest.mark.parametrize(
    ("reference", "surface"),
    [
        ("http://testserver/", "dashboard"),
        ("http://testserver/dashboard", "dashboard"),
        ("http://testserver/insights?period=year", "insights"),
        ("https://app.example/explore/", "explore"),
        ("http://testserver/system-status", None),
        ("", None),
        (None, None),
    ],
)
def test_a_url_is_mapped_to_its_surface_or_left_unmapped(reference, surface):
    assert ingest_health_routes.surface_for(reference) == surface


# ── The table ───────────────────────────────────────────────────────────────


def test_table_states_last_success_and_interval_for_every_category(make_client):
    body = (
        make_client([_row("recently_played", age_seconds=60)])
        .get("/ingest-health/table")
        .text
    )
    for source in SOURCE_INTERVALS:
        assert f'data-ingest-source="{source}"' in body
    assert "last success " in body
    assert "every 15 min" in body  # recently_played
    assert "every 24 h" in body  # top_items
    assert 'data-testid="ingest-fresh-recently_played"' in body
    # A category with no row is marked stale, and says which kind of stale.
    assert 'data-testid="ingest-stale-liked_songs"' in body
    assert "never synced" in body


def test_table_marks_a_stale_category_with_its_reason(make_client):
    overdue = SOURCE_INTERVALS["top_items"] + 3600
    body = (
        make_client([_row("top_items", age_seconds=overdue)])
        .get("/ingest-health/table")
        .text
    )
    assert 'data-testid="ingest-stale-top_items"' in body
    assert 'data-testid="ingest-reason-top_items"' in body
    assert "overdue" in body
    assert 'data-stale="true"' in body


def test_table_shows_the_manual_run_button(make_client):
    body = make_client([]).get("/ingest-health/table").text
    assert 'data-testid="ingest-sync-now"' in body
    assert 'hx-post="/ingest-health/sync-now"' in body


# ── The manual run ──────────────────────────────────────────────────────────


def test_sync_now_starts_a_run_and_says_so(make_client):
    calls: list[int] = []
    client = make_client([], runner=_counting_runner(calls))
    response = client.post("/ingest-health/sync-now")
    assert response.status_code == 200
    assert 'data-testid="ingest-sync-started"' in response.text
    assert _wait_for(lambda: len(calls) == 1), "the run never reached the runner"


def test_double_pressing_sync_now_starts_one_run(make_client):
    """The acceptance criterion, asserted end to end.

    The first press is parked inside the run; the second press is made while
    that run is provably in flight and must start nothing of its own.
    """
    runner = BlockingRunner()
    client = make_client([], runner=runner)
    responses: list[Any] = []
    thread = threading.Thread(
        target=lambda: responses.append(client.post("/ingest-health/sync-now"))
    )
    thread.start()
    assert runner.started.wait(5), "the first press never started a run"
    assert ingest_health.manual_sync_gate.running is True

    second = client.post("/ingest-health/sync-now")

    assert len(runner.calls) == 1
    assert 'data-testid="ingest-sync-already-running"' in second.text
    runner.release.set()
    thread.join(5)
    assert len(runner.calls) == 1
    assert ingest_health.manual_sync_gate.starts == 1
    assert _wait_for(lambda: not ingest_health.manual_sync_gate.running)
    assert ingest_health.manual_sync_gate.running is False
    assert 'data-testid="ingest-sync-started"' in responses[0].text


def test_a_press_after_a_run_finishes_starts_another(make_client):
    calls: list[int] = []
    client = make_client([], runner=_counting_runner(calls))
    client.post("/ingest-health/sync-now")
    assert _wait_for(
        lambda: len(calls) == 1 and not ingest_health.manual_sync_gate.running
    )
    second = client.post("/ingest-health/sync-now")
    assert 'data-testid="ingest-sync-started"' in second.text
    assert _wait_for(lambda: len(calls) == 2)
    assert len(calls) == 2


# ── The wiring that makes the mark universal ────────────────────────────────


def test_every_page_fetches_the_banner():
    base = (TEMPLATES / "base.html").read_text()
    assert 'hx-get="/ingest-health/banner"' in base
    assert 'id="ingest-health-banner"' in base


def test_the_status_page_carries_the_ingest_table():
    status = (TEMPLATES / "system_status.html").read_text()
    assert 'id="ingest-health-panel"' in status
    assert 'hx-get="/ingest-health/table"' in status


def test_api_ingest_sync_now_completes_successfully(make_client):
    def fake_runner():
        return {"ran": ["liked_songs"], "skipped": []}

    client = make_client([], runner=fake_runner)
    resp = client.post("/api/ingest/sync-now")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "completed"
    assert data["ran"] == ["liked_songs"]
    assert "results" in data
    assert "skipped" in data


def test_api_ingest_sync_now_already_running(make_client):
    runner = BlockingRunner()
    client = make_client([], runner=runner)
    responses: list[Any] = []
    thread = threading.Thread(
        target=lambda: responses.append(client.post("/api/ingest/sync-now"))
    )
    thread.start()
    assert runner.started.wait(5), "the run never started"
    assert ingest_health.manual_sync_gate.running is True

    second = client.post("/api/ingest/sync-now")
    assert second.status_code == 200
    assert second.json()["status"] == "already_running"

    runner.release.set()
    thread.join(5)
    assert responses[0].status_code == 200
    assert responses[0].json()["status"] == "completed"
