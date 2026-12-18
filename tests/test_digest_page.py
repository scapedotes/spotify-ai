"""G-4 · the ``/digest`` page — the owner reads the digest in the app.

The acceptance criterion has two halves and this file is the second one: the
same ``learning_runs`` row the job writes is the page's data source, so what is
rendered is what was produced and delivered.  The suite drives the HTTP surface
with a stubbed session (no database), which is how the other page suites in this
repo work, and pins the two honest empty states as well:

* the database is unreachable → the degraded banner, not a 500;
* no digest has been recorded yet → "No digest yet" with the command that
  produces one, rather than a page of zeroes.
"""

from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.db.session import get_db
from spotify_ai.jobs.weekly_digest import DIGEST_KIND
from spotify_ai.web import pages

STARTED = datetime(2026, 9, 28, 7, 0, 0, tzinfo=UTC)

DELIVERED: dict[str, Any] = {
    "kind": DIGEST_KIND,
    "status": "success",
    "window": {
        "start": "2026-09-20T20:32:46+00:00",
        "end": "2026-09-27T20:32:46+00:00",
        "days": 7,
    },
    "plays": 66,
    "hours": 4.0844,
    "top_artists": [
        {"name": "My Chemical Romance", "plays": 22, "hours": 1.1884},
        {"name": "Frayser Boy", "plays": 5, "hours": 0.305},
    ],
    "discovery": {
        "track": "How I Came Up",
        "artist": "Frayser Boy",
        "first_played": "2026-09-25T10:25:27+00:00",
        "plays": 3,
    },
    "memory": {
        "id": 1,
        "memory_type": "observation",
        "memory_text": "User has 271,563 total plays",
        "saved_at": "2026-09-26T09:40:26+00:00",
        "last_recalled_at": None,
        "mood_tag": "happy",
    },
    "cost": {
        "week_usd": 0.0142,
        "month_usd": 0.31,
        "runs": 12,
        "costed_runs": 4,
        "errored_runs": 1,
        "line": "background work cost $0.0142 this week across 12 run(s)",
    },
    "delivery": {
        "channel": "telegram",
        "status": "delivered",
        "receipt": "telegram:42",
        "detail": None,
        "attempted_at": "2026-09-28T07:00:00+00:00",
        "verified": True,
    },
    "needs_owner": [],
    "duration_seconds": 5.5,
}

UNDELIVERED: dict[str, Any] = {
    **DELIVERED,
    "status": "partial",
    "delivery": {
        "channel": "none",
        "status": "unconfigured",
        "receipt": None,
        "detail": "roadmap decision 3 is open",
        "attempted_at": "2026-09-28T07:00:00+00:00",
        "verified": False,
    },
    "needs_owner": ["roadmap decision 3 is open — Email, Telegram or in-app only?"],
}


class FakeSession:
    """Answers the one read the page makes, and records what was asked."""

    def __init__(self, row: tuple[Any, str, dict[str, Any]] | None) -> None:
        self._row = row
        self.queries: list[str] = []

    async def execute(self, stmt: Any) -> Any:
        self.queries.append(str(stmt))

        class _Result:
            def __init__(self, rows: list[Any]) -> None:
                self._rows = rows

            def first(self) -> Any:
                return self._rows[0] if self._rows else None

            def scalar_one_or_none(self) -> Any:
                return None

        return _Result([self._row] if self._row is not None else [])

    async def rollback(self) -> None:
        return None


def _client(session: FakeSession | None, *, db_available: bool = True) -> TestClient:
    app = FastAPI()
    app.state.db_available = db_available
    app.include_router(pages.router)
    if session is not None:
        app.dependency_overrides[get_db] = lambda: session
    return TestClient(app)


def _get(client: TestClient, path: str = "/digest") -> str:
    response = client.get(path)
    assert response.status_code == 200, f"GET {path} -> {response.status_code}"
    return response.text


class TestTheOwnerCanReadIt:
    def test_a_delivered_digest_renders_every_component(self) -> None:
        html = _get(_client(FakeSession((STARTED, "success", DELIVERED))))

        assert "Weekly digest" in html
        assert "4.1" in html and "66 plays" in html
        assert "My Chemical Romance" in html and "22 plays" in html
        assert "How I Came Up" in html and "Frayser Boy" in html
        assert "User has 271,563 total plays" in html
        assert "background work cost $0.0142" in html
        assert "2026-09-20" in html and "2026-09-27" in html

    def test_a_verified_delivery_shows_its_receipt(self) -> None:
        html = _get(_client(FakeSession((STARTED, "success", DELIVERED))))

        assert "telegram" in html
        assert "telegram:42" in html
        assert "Delivered" in html
        assert "Needs the owner" not in html

    def test_an_undelivered_digest_says_so_and_names_the_open_decision(self) -> None:
        html = _get(_client(FakeSession((STARTED, "partial", UNDELIVERED))))

        assert "Not delivered" in html
        assert "unconfigured" in html
        assert "Needs the owner" in html
        assert "decision 3" in html

    def test_the_page_reads_the_digest_kind_the_job_writes(self) -> None:
        session = FakeSession((STARTED, "success", DELIVERED))
        _get(_client(session))

        assert session.queries, "the page made no query"
        query = session.queries[0]
        assert "learning_runs" in query
        assert "ORDER BY" in query and "DESC" in query, query

    def test_the_page_reads_the_artifact_not_a_recomputation(self) -> None:
        """The rendered hours are the stored ones; the page runs no aggregate."""
        html = _get(_client(FakeSession((STARTED, "success", DELIVERED))))

        assert "4.1" in html
        # A recomputation would have needed listening_history; it must not.
        session = FakeSession((STARTED, "success", DELIVERED))
        _get(_client(session))
        assert all("listening_history" not in query for query in session.queries)

    def test_the_page_falls_back_to_the_row_status(self) -> None:
        """A row whose payload lost its status still renders the ledger's."""
        payload = {key: value for key, value in DELIVERED.items() if key != "status"}
        html = _get(_client(FakeSession((STARTED, "success", payload))))

        assert "status: success" in html

    def test_the_digest_page_is_in_the_you_section(self) -> None:
        html = _get(_client(FakeSession((STARTED, "success", DELIVERED))))

        assert 'href="/digest"' in html


class TestTheHonestEmptyStates:
    def test_no_digest_yet_names_the_command_that_produces_one(self) -> None:
        html = _get(_client(FakeSession(None)))

        assert "No digest yet" in html
        assert "spotify-ai job digest" in html

    def test_an_unreachable_database_renders_the_degraded_banner(self) -> None:
        session = FakeSession((STARTED, "success", DELIVERED))
        html = _get(_client(session, db_available=False))

        assert "Database unavailable" in html
        assert not session.queries, "a degraded page must not query the database"

    def test_a_failed_read_renders_the_empty_state_not_a_500(self) -> None:
        class ExplodingSession(FakeSession):
            async def execute(self, stmt: Any) -> Any:
                raise RuntimeError("connection reset")

        html = _get(_client(ExplodingSession(None)))

        assert "No digest yet" in html

    def test_the_template_is_part_of_the_web_tree(self) -> None:
        from pathlib import Path

        template = (
            Path(__file__).resolve().parents[1]
            / "src"
            / "spotify_ai"
            / "web"
            / "templates"
            / "digest.html"
        )
        assert template.is_file()


@pytest.mark.parametrize("path", ["/digest"])
def test_the_route_declares_no_json_schema(path: str) -> None:
    """A page route, not an API endpoint — it stays out of the OpenAPI schema."""
    route = next(
        route
        for route in pages.router.routes
        if getattr(route, "path", None) == path and "GET" in route.methods
    )
    assert route.include_in_schema is False


class TestTheLiveRoundTrip:
    """The job's row, read back through the real app against the shared database.

    This is the acceptance criterion's two halves in one test: the scheduled
    job's work is *produced* (a real ``digest.weekly`` row), then the owner's
    page is asked for it through the application the owner uses.  Skipped, with
    the connection error, when the Cloud SQL proxy is not reachable.
    """

    def test_the_job_writes_it_and_the_page_reads_it(self) -> None:
        import asyncio

        from fastapi.testclient import TestClient
        from sqlalchemy.exc import OperationalError

        from spotify_ai.api.main import create_app
        from spotify_ai.jobs.weekly_digest import WeeklyDigestJob

        def _produce() -> dict[str, Any]:
            async def _run() -> dict[str, Any]:
                from sqlalchemy.ext.asyncio import (
                    async_sessionmaker,
                    create_async_engine,
                )
                from sqlalchemy.pool import NullPool

                from spotify_ai.config.settings import Settings, dsn_for

                engine = create_async_engine(
                    dsn_for(Settings(), async_driver=True), poolclass=NullPool
                )
                try:
                    factory = async_sessionmaker(engine, expire_on_commit=False)
                    async with factory() as session:
                        return await WeeklyDigestJob(
                            settings=Settings(digest_channel="none")
                        ).run(session)
                finally:
                    await engine.dispose()

            return asyncio.run(_run())

        try:
            payload = _produce()
            app = create_app()
            with TestClient(app) as client:
                response = client.get("/digest")
        except OperationalError as exc:
            pytest.skip(f"database unreachable: {exc}")
            return

        assert response.status_code == 200
        html = response.text
        assert "No digest yet" not in html, "the job's row was not read back"
        assert f"{payload['hours']:.1f}" in html
        assert f"{payload['plays']} plays" in html
        assert payload["top_artists"][0]["name"] in html
        assert "Delivered" in html or "delivery" in html.lower()
