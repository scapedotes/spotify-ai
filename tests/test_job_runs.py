"""G-6 · the job ledger read back, and the page that shows it.

The acceptance criteria this file measures, verbatim from the roadmap row:

* "The page shows the last ten runs from a real table" — the two tables are
  ``learning_runs`` and ``enrichment_jobs``, and the rows here are real ORM
  instances: the reader goes through the columns the jobs write, not through a
  shape invented for the test.
* "an errored run is visible without reading logs" — the failed row's own
  ``error`` text is in the response body.

The database is a fake session handed to the page's ``get_db`` dependency, so
the suite stays offline; the live-database half of the evidence is a separate
probe, not a test that needs the cloud.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from hypothesis import given
from hypothesis import strategies as st

from spotify_ai.db.models import EnrichmentJob, LearningRun
from spotify_ai.services import job_runs
from spotify_ai.services.job_runs import (
    VERDICT_FAILED,
    VERDICT_OK,
    VERDICT_PARTIAL,
    VERDICT_UNKNOWN,
    JobRun,
    add_deltas,
    history,
    read_runs,
)

NOW = datetime(2026, 9, 28, 12, 0, tzinfo=UTC)


# ── the fake database ───────────────────────────────────────────────────────


class _Scalars:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def all(self) -> list[Any]:
        return list(self._rows)

    def __iter__(self) -> Any:
        return iter(self._rows)


class _Result:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def scalars(self) -> _Scalars:
        return _Scalars(self._rows)


class FakeSession:
    """Answers the two reads by looking at which table the statement names."""

    def __init__(
        self,
        learning: list[LearningRun] | None = None,
        enrichment: list[EnrichmentJob] | None = None,
        boom: Exception | None = None,
    ) -> None:
        self.learning = learning or []
        self.enrichment = enrichment or []
        self.boom = boom
        self.statements: list[str] = []

    async def execute(self, statement: Any) -> _Result:
        rendered = str(statement)
        self.statements.append(rendered)
        if self.boom is not None:
            raise self.boom
        if "enrichment_jobs" in rendered:
            return _Result(self.enrichment)
        return _Result(self.learning)

    async def rollback(self) -> None:
        return None


def _learning(
    *,
    kind: str = "learning.ingest",
    status: str = "success",
    started: datetime | None = NOW,
    duration_seconds: float | None = 12.5,
    processed: int = 3,
    created: int = 1,
    cost_usd: float | None = None,
    error: str | None = None,
    details: dict[str, Any] | None = None,
    row_id: int = 1,
) -> LearningRun:
    """A ``learning_runs`` row as the jobs write it."""
    payload: dict[str, Any] = dict(details or {})
    if duration_seconds is not None:
        payload.setdefault("duration_seconds", duration_seconds)
    if cost_usd is not None:
        payload.setdefault("cost_usd", cost_usd)
    finished = (
        started + timedelta(seconds=duration_seconds)
        if started is not None and duration_seconds is not None
        else started
    )
    return LearningRun(
        id=row_id,
        kind=kind,
        status=status,
        started_at=started,
        finished_at=finished,
        items_processed=processed,
        items_created=created,
        details=payload,
        error=error,
    )


def _pass(
    *,
    mode: str = "all",
    status: str = "completed",
    started: datetime | None = NOW,
    rows_in: int | None = 40,
    rows_out: int | None = 12,
    cost_usd: float | None = 0.0123,
    duration_seconds: float | None = 61.0,
    verdict: str | None = "ok",
    errors: int = 0,
    error: str | None = None,
    payload_extra: dict[str, Any] | None = None,
    job_id: str = "9d2a4f6e-0000-4000-8000-000000000001",
) -> EnrichmentJob:
    """An ``enrichment_jobs`` row as G-6's pass ledger writes it."""
    payload: dict[str, Any] = {
        "rows_in": rows_in,
        "rows_out": rows_out,
        "cost_usd": cost_usd,
        "cost_source": "telemetry-delta",
        "duration_seconds": duration_seconds,
        "errors": errors,
        "mode": mode,
    }
    if verdict is not None:
        payload["verdict"] = verdict
    payload.update(payload_extra or {})
    return EnrichmentJob(
        job_id=job_id,
        status=status,
        mode=mode,
        limit_tracks=100,
        started_at=started,
        completed_at=(
            started + timedelta(seconds=duration_seconds)
            if started is not None and duration_seconds is not None
            else started
        ),
        result=payload,
        error=error,
        created_at=started,
    )


# ── reading the two tables ──────────────────────────────────────────────────


class TestTheLedgerReadsBothTables:
    def test_learning_runs_rows_come_back_with_their_columns(self) -> None:
        rows = asyncio_run(
            read_runs(
                FakeSession(
                    learning=[
                        _learning(
                            kind="vibe.backfill",
                            processed=120,
                            created=118,
                            cost_usd=0.42,
                            duration_seconds=95.0,
                        )
                    ]
                )
            )
        )
        assert len(rows) == 1
        run = rows[0]
        assert run.source == job_runs.SOURCE_LEARNING
        assert run.job == "vibe.backfill"
        assert run.rows_in == 120 and run.rows_out == 118
        assert run.cost_usd == 0.42
        assert run.duration_seconds == 95.0
        assert run.verdict == VERDICT_OK

    def test_enrichment_pass_rows_come_back_with_their_accounting(self) -> None:
        rows = asyncio_run(read_runs(FakeSession(enrichment=[_pass(mode="vibe")])))
        assert len(rows) == 1
        run = rows[0]
        assert run.source == job_runs.SOURCE_ENRICHMENT
        assert run.job == "enrich.vibe"
        assert run.label == "Enrichment pass (vibe)"
        assert run.rows_in == 40 and run.rows_out == 12
        assert run.cost_usd == 0.0123
        assert run.duration_seconds == 61.0
        assert run.verdict == VERDICT_OK

    def test_both_tables_are_read_and_ordered_newest_first(self) -> None:
        rows = asyncio_run(
            read_runs(
                FakeSession(
                    learning=[_learning(started=NOW - timedelta(hours=3), row_id=7)],
                    enrichment=[_pass(started=NOW)],
                )
            )
        )
        assert [run.source for run in rows] == [
            job_runs.SOURCE_ENRICHMENT,
            job_runs.SOURCE_LEARNING,
        ]

    def test_the_page_says_which_table_each_run_came_from(self) -> None:
        assert job_runs.SOURCE_LEARNING == "learning_runs"
        assert job_runs.SOURCE_ENRICHMENT == "enrichment_jobs"


# ── the verdict vocabulary ──────────────────────────────────────────────────


class TestVerdicts:
    @pytest.mark.parametrize(
        ("status", "expected"),
        [
            ("success", VERDICT_OK),
            ("partial", VERDICT_PARTIAL),
            ("error", VERDICT_FAILED),
            ("failed", VERDICT_FAILED),
            ("running", "running"),
        ],
    )
    def test_learning_statuses_translate(self, status: str, expected: str) -> None:
        run = job_runs._from_learning(_learning(status=status))
        assert run.verdict == expected

    @pytest.mark.parametrize(
        ("status", "expected"),
        [
            ("completed", VERDICT_OK),
            ("partial", VERDICT_PARTIAL),
            ("failed", VERDICT_FAILED),
            ("running", "running"),
            ("pending", "pending"),
        ],
    )
    def test_enrichment_statuses_translate(self, status: str, expected: str) -> None:
        run = job_runs._from_enrichment(_pass(status=status, verdict=None))
        assert run.verdict == expected

    def test_a_ledger_verdict_beats_the_translated_status(self) -> None:
        """The pass's own word is the better source: it is the ledger's."""
        run = job_runs._from_enrichment(_pass(status="completed", verdict="partial"))
        assert run.verdict == VERDICT_PARTIAL

    def test_an_unknown_status_is_unknown_not_healthy(self) -> None:
        run = job_runs._from_enrichment(_pass(status="banana", verdict=None))
        assert run.verdict == VERDICT_UNKNOWN
        assert run.verdict_text == "unknown"

    def test_a_failed_row_keeps_its_error_text(self) -> None:
        run = job_runs._from_learning(
            _learning(status="error", error="psycopg: connection reset")
        )
        assert run.verdict == VERDICT_FAILED
        assert run.failed is True
        assert run.error == "psycopg: connection reset"
        assert "connection reset" in run.detail


class TestWhereTheFailureReasonActuallyLives:
    """Measured on the live ledger: 11 of 12 errored rows use ``details``.

    ``SELECT count(*) FROM learning_runs WHERE status='error'`` → 12, and
    ``… AND (error IS NOT NULL AND error <> '')`` → 0, while
    ``… AND details ? 'error'`` → 11.  A reader that trusts the column alone
    reports "no error text was recorded" for failures whose reason the job wrote
    down — the log-read this page exists to spare.
    """

    def test_the_reason_is_read_out_of_the_details_when_the_column_is_empty(
        self,
    ) -> None:
        run = job_runs._from_learning(
            _learning(
                kind="ingest.playlists",
                status="error",
                error=None,
                details={
                    "error": 'Spotify 429 on /me/playlists: {"status":429,'
                    '"reason":"QUOTA_EXCEEDED"}'
                },
            )
        )
        assert run.verdict == VERDICT_FAILED
        assert "QUOTA_EXCEEDED" in run.error
        assert "QUOTA_EXCEEDED" in run.detail

    def test_the_column_wins_when_both_are_there(self) -> None:
        run = job_runs._from_learning(
            _learning(
                status="error", error="from the column", details={"error": "older"}
            )
        )
        assert run.error == "from the column"

    def test_an_empty_string_is_not_an_error_text(self) -> None:
        run = job_runs._from_learning(
            _learning(status="error", error="", details={"error": "   "})
        )
        assert run.error is None

    def test_a_run_with_no_reason_anywhere_says_exactly_that_on_the_page(self) -> None:
        session = FakeSession(
            learning=[_learning(kind="ingest.recent", status="error", error=None)]
        )
        body = _client(session).get("/jobs").text
        assert "no error text was recorded" in body


# ── nothing is invented ─────────────────────────────────────────────────────


class TestUnknownFiguresAreNotZero:
    def test_a_row_with_no_measured_duration_has_no_duration(self) -> None:
        """The pre-G-6 scheduler stamped ``started_at == finished_at``."""
        row = _learning(duration_seconds=None)
        run = job_runs._from_learning(row)
        assert run.duration_seconds is None
        assert run.duration_text == "—"

    def test_a_duration_in_the_details_wins_over_the_timestamps(self) -> None:
        run = job_runs._from_learning(_learning(duration_seconds=71.5))
        assert run.duration_seconds == 71.5

    def test_a_row_without_a_cost_shows_no_cost(self) -> None:
        run = job_runs._from_learning(_learning(cost_usd=None))
        assert run.cost_usd is None
        assert run.cost_text == "—"

    def test_a_cost_of_zero_is_a_measured_zero(self) -> None:
        run = job_runs._from_learning(_learning(cost_usd=0.0))
        assert run.cost_usd == 0.0
        assert run.cost_text == "$0.0000"

    def test_an_undated_row_says_so(self) -> None:
        run = job_runs._from_enrichment(_pass(started=None))
        assert run.started_text == "—"
        assert run.when() == "undated"

    def test_when_is_relative_to_the_instant_it_is_given(self) -> None:
        run = job_runs._from_learning(_learning(started=NOW - timedelta(days=1)))
        assert run.when(now=NOW) == "a day ago"
        assert run.started_text == "2026-09-27 12:00 UTC"

    def test_the_window_total_is_none_when_no_row_recorded_a_cost(self) -> None:
        runs = [_learning(cost_usd=None, row_id=1)]
        assert history(_runs(runs)).total_cost_usd is None

    def test_the_window_total_sums_the_costs_that_exist(self) -> None:
        runs = [_learning(cost_usd=0.25, row_id=1), _learning(cost_usd=0.75, row_id=2)]
        assert history(_runs(runs)).total_cost_usd == 1.0


# ── deltas ──────────────────────────────────────────────────────────────────


def _runs(rows: list[LearningRun] | list[EnrichmentJob]) -> list[JobRun]:
    """Normalize model rows the way :func:`read_runs` does."""
    out: list[JobRun] = []
    for row in rows:
        if isinstance(row, EnrichmentJob):
            out.append(job_runs._from_enrichment(row))
        else:
            out.append(job_runs._from_learning(row))
    out.sort(key=job_runs._newest_first)
    return out


class TestDeltas:
    def test_the_second_run_of_a_job_gets_deltas_against_the_first(self) -> None:
        runs = add_deltas(
            _runs(
                [
                    _learning(
                        kind="vibe.backfill",
                        started=NOW,
                        processed=10,
                        created=10,
                        cost_usd=0.02,
                        duration_seconds=30.0,
                        row_id=2,
                    ),
                    _learning(
                        kind="vibe.backfill",
                        started=NOW - timedelta(hours=1),
                        processed=10,
                        created=4,
                        cost_usd=0.01,
                        duration_seconds=20.0,
                        row_id=1,
                    ),
                ]
            )
        )
        newest, oldest = runs
        assert newest.rows_out_delta == 6
        assert newest.cost_delta == 0.01
        assert newest.duration_delta == 10.0
        assert newest.rows_out_delta_text == "+6"
        assert oldest.rows_out_delta is None
        assert oldest.rows_out_delta_text == "-"

    def test_a_delta_is_not_computed_across_different_jobs(self) -> None:
        runs = add_deltas(
            _runs(
                [
                    _learning(kind="learning.ingest", created=5, row_id=2),
                    _learning(
                        kind="learning.taste",
                        started=NOW - timedelta(hours=1),
                        created=9,
                        row_id=1,
                    ),
                ]
            )
        )
        assert all(run.rows_out_delta is None for run in runs)

    def test_a_missing_previous_figure_leaves_the_delta_unknown(self) -> None:
        runs = add_deltas(
            _runs(
                [
                    _learning(kind="learning.ingest", cost_usd=0.5, row_id=2),
                    _learning(
                        kind="learning.ingest",
                        started=NOW - timedelta(hours=1),
                        cost_usd=None,
                        row_id=1,
                    ),
                ]
            )
        )
        assert runs[0].cost_delta is None
        assert runs[0].cost_delta_text == "—"

    def test_duration_delta_carries_its_sign(self) -> None:
        runs = add_deltas(
            _runs(
                [
                    _learning(
                        kind="learning.ingest",
                        started=NOW,
                        duration_seconds=5.0,
                        row_id=2,
                    ),
                    _learning(
                        kind="learning.ingest",
                        started=NOW - timedelta(hours=1),
                        duration_seconds=9.0,
                        row_id=1,
                    ),
                ]
            )
        )
        assert runs[0].duration_delta_text == "-4.0 s"


@given(
    rows=st.lists(
        st.tuples(
            st.sampled_from(["learning.ingest", "learning.taste", "vibe.backfill"]),
            st.integers(min_value=0, max_value=1000),
            st.one_of(st.none(), st.floats(min_value=0, max_value=5, allow_nan=False)),
        ),
        max_size=12,
    )
)
def test_property_deltas_are_none_exactly_when_a_figure_is_missing(
    rows: list[tuple[str, int, float | None]],
) -> None:
    """For any runs: a delta exists iff the same job's previous run has figures.

    The property is the honesty rule in the module docstring, stated as a law
    rather than as examples: adding up deltas must never invent a number.
    """
    built: list[JobRun] = []
    for index, (kind, created, cost) in enumerate(rows):
        built.append(
            job_runs._from_learning(
                _learning(
                    kind=kind,
                    started=NOW - timedelta(hours=index),
                    created=created,
                    cost_usd=cost,
                    row_id=index + 1,
                )
            )
        )
    ordered = add_deltas(sorted(built, key=job_runs._newest_first))
    for run in ordered:
        same_job = [other for other in ordered if other.job == run.job]
        older = [
            other
            for other in same_job
            if (other.started_at or NOW) < (run.started_at or NOW)
        ]
        previous = max(older, key=lambda other: other.started_at or NOW, default=None)
        if previous is None or run.cost_usd is None or previous.cost_usd is None:
            assert run.cost_delta is None
        else:
            # The delta is rounded to the precision the rows are written with,
            # so the law is "equal to the difference **at that precision**".
            assert run.cost_delta == pytest.approx(
                run.cost_usd - previous.cost_usd, abs=1e-6
            )


# ── the page ────────────────────────────────────────────────────────────────


def _client(session: FakeSession, *, db_available: bool = True) -> TestClient:
    from spotify_ai.web import pages

    app = FastAPI()
    app.state.db_available = db_available
    app.include_router(pages.router)
    app.dependency_overrides[pages.get_db] = lambda: session
    return TestClient(app)


class TestTheJobsPage:
    def test_the_last_ten_runs_are_shown_from_the_two_tables(self) -> None:
        learning = [
            _learning(
                kind="learning.ingest",
                started=NOW - timedelta(minutes=index),
                row_id=index + 1,
            )
            for index in range(12)
        ]
        body = _client(FakeSession(learning=learning)).get("/jobs").text
        assert body.count('data-source="learning_runs"') == 10, (
            "the last ten, not twelve"
        )
        assert "learning_runs" in body and "enrichment_jobs" in body

    def test_an_errored_run_is_visible_without_the_logs(self) -> None:
        session = FakeSession(
            learning=[
                _learning(
                    kind="learning.taste",
                    status="error",
                    error='psycopg.errors.UndefinedTable: relation "taste_profiles"',
                )
            ]
        )
        response = _client(session).get("/jobs")
        assert response.status_code == 200
        assert "failed" in response.text
        assert "relation &#34;taste_profiles&#34;" in response.text
        assert "1 failed run in the window" in response.text

    def test_an_errored_enrichment_pass_is_visible_without_the_logs(self) -> None:
        session = FakeSession(
            enrichment=[
                _pass(
                    mode="all",
                    status="failed",
                    verdict="failed",
                    rows_out=0,
                    error="RuntimeError: the LLM rail returned 503",
                )
            ]
        )
        body = _client(session).get("/jobs").text
        assert "RuntimeError: the LLM rail returned 503" in body
        assert "failed" in body

    def test_every_job_gets_a_last_run_and_a_verdict(self) -> None:
        session = FakeSession(
            learning=[
                _learning(kind="learning.ingest", started=NOW, row_id=2),
                _learning(
                    kind="learning.taste",
                    started=NOW - timedelta(hours=2),
                    status="error",
                    error="boom",
                    row_id=1,
                ),
            ],
            enrichment=[_pass(mode="vibe", started=NOW - timedelta(hours=1))],
        )
        body = _client(session).get("/jobs").text
        assert "Last run of every job" in body
        for job in ("learning.ingest", "learning.taste", "enrich.vibe"):
            assert f'data-job="{job}"' in body, job
        assert "Jobs seen" in body and ">3<" in body

    def test_rows_in_out_cost_and_duration_are_on_the_page(self) -> None:
        session = FakeSession(
            enrichment=[
                _pass(rows_in=40, rows_out=12, cost_usd=0.0123, duration_seconds=61)
            ]
        )
        body = _client(session).get("/jobs").text
        assert "rows in 40" in body
        assert "rows out 12" in body
        assert "$0.0123" in body
        assert "1.0 min" in body

    def test_deltas_are_shown_against_the_previous_run_of_the_job(self) -> None:
        session = FakeSession(
            enrichment=[
                _pass(
                    mode="vibe",
                    started=NOW,
                    rows_out=12,
                    job_id="aaaaaaaa-0000-4000-8000-000000000002",
                ),
                _pass(
                    mode="vibe",
                    started=NOW - timedelta(hours=1),
                    rows_out=5,
                    job_id="aaaaaaaa-0000-4000-8000-000000000001",
                ),
            ]
        )
        body = _client(session).get("/jobs").text
        assert "+7 vs previous" in body

    def test_the_limit_parameter_changes_the_view_but_not_the_window(self) -> None:
        learning = [
            _learning(started=NOW - timedelta(minutes=index), row_id=index + 1)
            for index in range(20)
        ]
        body = _client(FakeSession(learning=learning)).get("/jobs?limit=3").text
        assert body.count('data-source="learning_runs"') == 3
        assert "20 run" in body or "20 runs in the window" in body

    def test_the_view_can_ask_for_more_than_ten_up_to_the_cap(self) -> None:
        client = _client(FakeSession(learning=[_learning()]))
        assert client.get("/jobs?limit=50").status_code == 200
        assert client.get("/jobs?limit=51").status_code == 422

    def test_an_empty_ledger_says_so_rather_than_showing_nothing(self) -> None:
        body = _client(FakeSession()).get("/jobs").text
        assert "No job run has been recorded yet" in body

    def test_an_unreadable_ledger_is_its_own_message(self) -> None:
        session = FakeSession(boom=RuntimeError("database is gone"))
        body = _client(session).get("/jobs").text
        assert "The job ledger could not be read" in body
        assert "No job run has been recorded yet" not in body

    def test_an_offline_database_renders_the_degraded_banner(self) -> None:
        body = _client(FakeSession(), db_available=False).get("/jobs").text
        assert "Database unavailable" in body
        assert "No job run has been recorded yet" not in body

    def test_the_page_is_reachable_from_the_shell_it_renders_in(self) -> None:
        body = _client(FakeSession(learning=[_learning()])).get("/jobs").text
        assert 'class="sidebar-link' in body
        assert 'href="/jobs"' in body


class TestTheJournalLinksHere:
    def test_the_memory_page_points_at_the_job_history(self) -> None:
        """F-11 links G-6's surface rather than restating the runs."""
        from spotify_ai.web.pages import _JOB_HISTORY_PATH

        assert _JOB_HISTORY_PATH == "/jobs"


# ── helpers ─────────────────────────────────────────────────────────────────


def asyncio_run(coro: Any) -> Any:
    """Run one coroutine in a fresh loop (the suite's convention)."""
    import asyncio

    return asyncio.run(coro)
