"""G-6 · every enrichment pass records rows in/out, cost, duration and a verdict.

The write half of the item, and the half the register's KI-010 asked for: the
empty ``enrichment_jobs`` table becomes the enrichment pass ledger, written by
:meth:`EnrichmentPipeline.run_all` — the one door the CLI, ``POST /api/enrich``,
the in-process timer and the learning loop all come through.

Nothing here touches the network or the database: the sessions are fakes that
record what was written to them, and every producer the pipeline would build is
injected (KI-024 — an un-stubbed pass reaches a real LLM producer and can hang
the suite).
"""

import asyncio
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from hypothesis import given
from hypothesis import strategies as st

from spotify_ai.enrichment.pass_ledger import (
    COST_SOURCE,
    VERDICT_FAILED,
    VERDICT_OK,
    VERDICT_PARTIAL,
    PassLedger,
    counts_from_result,
    verdict_for,
)
from spotify_ai.enrichment.pipeline import EnrichmentPipeline, EnrichmentResult

NOW = datetime(2026, 9, 28, 12, 0, tzinfo=UTC)


# ── fakes ───────────────────────────────────────────────────────────────────


class FakeSession:
    """A session that remembers what a pass wrote to it.

    ``execute`` answers with empty results (a pass that finds no work), unless
    *boom* is set — which is how a pass that dies mid-flight is staged.
    """

    def __init__(self, existing: Any = None, boom: Exception | None = None) -> None:
        self.added: list[Any] = []
        self.commits = 0
        self.rollbacks = 0
        self._existing = existing
        self.boom = boom

    async def execute(self, statement: Any) -> Any:
        if self.boom is not None:
            raise self.boom
        result = MagicMock()
        result.fetchall.return_value = []
        result.scalars.return_value = MagicMock(all=MagicMock(return_value=[]))
        return result

    async def get(self, model: Any, key: Any) -> Any:  # noqa: ARG002 — key unused
        return self._existing

    def add(self, row: Any) -> None:
        self.added.append(row)

    async def commit(self) -> None:
        self.commits += 1

    async def rollback(self) -> None:
        self.rollbacks += 1


def _producers() -> dict[str, Any]:
    """No-op producers for every pass ``mode="all"`` enables (KI-024)."""
    vibe = MagicMock()
    vibe.enrich_track = AsyncMock(return_value=[0.1] * 12)
    scraper = MagicMock()
    scraper.run_all = AsyncMock(
        return_value=MagicMock(references_stored=0, errors=0, details=[])
    )
    stats = MagicMock()
    stats.backfill = AsyncMock(return_value=0)
    audio = MagicMock()
    audio.enrich_track = AsyncMock(return_value=None)
    lyrics = MagicMock()
    lyrics.enrich_track = AsyncMock(return_value=None)
    cultural = MagicMock()
    cultural.enrich_track = AsyncMock(return_value=None)
    return {
        "lyrics_service": lyrics,
        "cultural_service": cultural,
        "vibe_vector_service": vibe,
        "track_stats_service": stats,
        "scraper_service": scraper,
        "audio_feature_service": audio,
    }


def _pipeline(**overrides: Any) -> EnrichmentPipeline:
    return EnrichmentPipeline(**{**_producers(), **overrides})


def run(coro: Any) -> Any:
    """Run one coroutine in a fresh loop (the suite's convention)."""
    return asyncio.run(coro)


# ── the verdict and the counts ──────────────────────────────────────────────


class TestTheVerdict:
    @pytest.mark.parametrize(
        ("error", "errors", "rows_out", "expected"),
        [
            (None, 0, 0, VERDICT_OK),  # nothing to do is not a failure
            (None, 0, 12, VERDICT_OK),
            (None, 3, 12, VERDICT_PARTIAL),
            (None, 3, 0, VERDICT_FAILED),
            ("RuntimeError: gone", 0, 0, VERDICT_FAILED),
            ("RuntimeError: gone", 4, 9, VERDICT_FAILED),  # a raised pass is failed
        ],
    )
    def test_the_mapping(
        self, error: str | None, errors: int, rows_out: int, expected: str
    ) -> None:
        assert verdict_for(error=error, errors=errors, rows_out=rows_out) == expected


@given(
    errors=st.integers(min_value=0, max_value=50),
    rows_out=st.integers(min_value=0, max_value=500),
    raised=st.booleans(),
)
def test_property_every_pass_earns_exactly_one_verdict(
    errors: int, rows_out: int, raised: bool
) -> None:
    """Any combination of failures and writes maps to one of the three words.

    And the two laws that matter: a pass that raised is never ``ok``, and a pass
    with no errors is never ``failed``.
    """
    error = "boom" if raised else None
    verdict = verdict_for(error=error, errors=errors, rows_out=rows_out)
    assert verdict in (VERDICT_OK, VERDICT_PARTIAL, VERDICT_FAILED)
    if raised:
        assert verdict == VERDICT_FAILED
    if errors == 0 and not raised:
        assert verdict == VERDICT_OK


class TestTheCounts:
    def test_rows_in_is_every_work_list_the_pass_reports(self) -> None:
        counts = counts_from_result(
            EnrichmentResult(
                tracks_processed=10,
                vibe_tracks_seen=4,
                audio_tracks_seen=2,
            )
        )
        assert counts.rows_in == 16

    def test_rows_out_is_every_row_the_pass_wrote(self) -> None:
        counts = counts_from_result(
            EnrichmentResult(
                lyrics_enriched=3,
                cultural_enriched=2,
                vibe_enriched=5,
                audio_enriched=1,
                tracks_stats_updated=7,
                scraper_references_stored=4,
            )
        )
        assert counts.rows_out == 22
        assert counts.breakdown["scraper_references_stored"] == 4

    def test_a_missing_attribute_counts_as_zero_rather_than_raising(self) -> None:
        counts = counts_from_result(object())
        assert counts.rows_in == 0 and counts.rows_out == 0


# ── the row ─────────────────────────────────────────────────────────────────


class TestThePassLedgerWritesItsRow:
    def test_one_pass_writes_one_enrichment_jobs_row_with_the_accounting(self) -> None:
        from spotify_ai.db.models import EnrichmentJob

        clock = iter([NOW, NOW])
        readings = iter([1.0, 1.25])
        elapsed = iter([0.0, 5.0])
        ledger = PassLedger(
            mode="all",
            limit=100,
            clock=lambda: next(clock),
            timer=lambda: next(elapsed),
            cost_meter=lambda: next(readings),
        )
        session = FakeSession()
        result = EnrichmentResult(
            tracks_processed=40, lyrics_enriched=9, vibe_enriched=3
        )

        assert run(ledger.record(session, result=result)) is True

        assert len(session.added) == 1
        row = session.added[0]
        assert isinstance(row, EnrichmentJob)
        assert row.status == "completed"
        assert row.mode == "all" and row.limit_tracks == 100
        assert row.result["rows_in"] == 40
        assert row.result["rows_out"] == 12
        assert row.result["cost_usd"] == 0.25
        assert row.result["cost_source"] == COST_SOURCE
        assert row.result["duration_seconds"] == 5.0
        assert row.result["verdict"] == VERDICT_OK
        assert row.error is None
        assert row.started_at == NOW and row.completed_at is not None
        assert session.commits == 1

    def test_a_pass_the_route_created_updates_that_row_instead_of_a_second_one(
        self,
    ) -> None:
        existing = MagicMock()
        session = FakeSession(existing=existing)
        ledger = PassLedger(mode="vibe", limit=25, job_id="job-1")

        assert run(ledger.record(session, result=EnrichmentResult())) is True

        assert session.added == [], "the row the caller polled must be the row written"
        assert existing.status == "completed"
        assert existing.result["rows_in"] == 0
        assert "job_id" not in existing.result

    def test_a_partial_pass_is_stored_as_partial(self) -> None:
        session = FakeSession()
        ledger = PassLedger(mode="all", limit=10)
        run(
            ledger.record(
                session,
                result=EnrichmentResult(
                    tracks_processed=5, errors=2, lyrics_enriched=5
                ),
            )
        )
        assert session.added[0].status == "partial"
        assert session.added[0].result["verdict"] == VERDICT_PARTIAL

    def test_a_failed_pass_records_its_error_and_a_failed_verdict(self) -> None:
        session = FakeSession()
        ledger = PassLedger(mode="all", limit=10)

        assert (
            run(ledger.failed(session, RuntimeError("the rail returned 503"))) is True
        )

        row = session.added[0]
        assert row.status == "failed"
        assert row.result["verdict"] == VERDICT_FAILED
        assert "RuntimeError: the rail returned 503" in row.error
        assert session.rollbacks == 1, "a failed statement leaves the session unusable"

    def test_a_ledger_that_cannot_be_written_says_so_without_raising(self) -> None:
        class Broken(FakeSession):
            def add(self, row: Any) -> None:
                raise RuntimeError("the database went away")

        ledger = PassLedger(mode="all", limit=10)
        assert run(ledger.record(Broken(), result=EnrichmentResult())) is False

    def test_the_cost_meter_default_is_the_process_telemetry(self) -> None:
        """The default reads the app's own LLM meter, which is what it names."""
        import spotify_ai.enrichment.pass_ledger as pass_ledger

        sentinel = 3.5
        with patch.object(pass_ledger, "llm_cost_usd", lambda: sentinel):
            ledger = PassLedger(mode="all", limit=1)
            assert ledger.cost_usd == 0.0  # no movement yet
            ledger._cost_before = 1.0  # noqa: SLF001 — the delta is the whole point
            assert ledger.cost_usd == 2.5


# ── the pipeline records every pass ─────────────────────────────────────────


class TestThePipelineRecordsThePass:
    def test_a_pass_that_found_nothing_is_recorded_ok(self) -> None:
        session = FakeSession()
        result = run(_pipeline().run_all(session=session, mode="all", limit=10))

        assert result.tracks_processed == 0 and result.errors == 0
        assert len(session.added) == 1
        row = session.added[0]
        assert row.status == "completed"
        assert row.result["verdict"] == VERDICT_OK
        assert row.result["rows_in"] == 0
        assert row.result["mode"] == "all"

    def test_a_pass_that_died_records_a_failed_row_and_still_raises(self) -> None:
        session = FakeSession(boom=RuntimeError("connection closed mid-pass"))

        with pytest.raises(RuntimeError, match="connection closed mid-pass"):
            run(_pipeline().run_all(session=session, mode="all", limit=10))

        assert len(session.added) == 1
        row = session.added[0]
        assert row.status == "failed"
        assert row.result["verdict"] == VERDICT_FAILED
        assert "connection closed mid-pass" in row.error

    def test_the_mode_and_the_limit_are_recorded_so_the_row_explains_itself(
        self,
    ) -> None:
        session = FakeSession()
        run(_pipeline().run_all(session=session, mode="vibe", limit=7))
        assert session.added[0].mode == "vibe"
        assert session.added[0].limit_tracks == 7

    def test_a_run_the_caller_owns_updates_the_row_the_caller_is_polling(self) -> None:
        existing = MagicMock()
        session = FakeSession(existing=existing)
        run(_pipeline().run_all(session=session, mode="all", limit=10, job_id="job-7"))

        assert session.added == []
        assert existing.status == "completed"

    def test_the_ledger_never_changes_what_run_all_returns(self) -> None:
        session = FakeSession()
        session.add = MagicMock(side_effect=RuntimeError("ledger write failed"))
        result = run(_pipeline().run_all(session=session, mode="lyrics", limit=5))
        assert isinstance(result, EnrichmentResult)

    def test_the_pipeline_counts_the_audio_work_list(self) -> None:
        """The third work list: without it a pass's rows-in was silently short."""

        class AudioSession(FakeSession):
            async def execute(self, statement: Any) -> Any:
                result = MagicMock()
                if "track_features" in str(statement):
                    row = MagicMock()
                    row._asdict.return_value = {
                        "id": 1,
                        "track_name": "A",
                        "artist_name": "B",
                        "spotify_uri": None,
                    }
                    result.fetchall.return_value = [row]
                else:
                    result.fetchall.return_value = []
                return result

        session = AudioSession()
        audio = MagicMock()
        audio.enrich_track = AsyncMock(return_value=None)
        result = run(
            _pipeline(audio_feature_service=audio).run_all(
                session=session, mode="audio", limit=5
            )
        )
        assert result.audio_tracks_seen == 1
        assert session.added[0].result["rows_in"] == 1


# ── the loop does not record the same pass twice ────────────────────────────


class TestTheLearningLoop:
    def test_the_enrich_pass_is_recorded_once_by_the_ledger_not_by_the_loop(
        self,
    ) -> None:
        """One pass, one row: the pipeline writes it, the loop must not."""
        from spotify_ai.services.cost_guardrails import CostGuardrails
        from spotify_ai.services.learning_scheduler import LearningScheduler

        recorded: list[tuple] = []
        stub = MagicMock()
        stub.run_all = AsyncMock(return_value=EnrichmentResult(tracks_processed=3))

        with (
            patch.object(
                CostGuardrails,
                "guard",
                lambda self, job, db=None, moment=None: {
                    "allowed": True,
                    "brake": "open",
                    "reason": "",
                    "spent_usd": 0.0,
                },
            ),
            patch(
                "spotify_ai.enrichment.pipeline.EnrichmentPipeline",
                MagicMock(return_value=stub),
            ),
            patch("spotify_ai.db.session.async_session_factory", _ctx),
            patch.object(
                LearningScheduler,
                "_record_run",
                staticmethod(lambda *a, **k: recorded.append(a)),
            ),
        ):
            result = run(LearningScheduler().run_job("enrich"))

        assert result["status"] == "success"
        assert recorded == [], "the pass already wrote its own row"
        assert result["rows_in"] == 3, "the loop still reports what the pass did"
        assert result["items_processed"] == 3

    def test_another_job_still_records_its_row(self) -> None:
        from spotify_ai.services.learning_scheduler import LearningScheduler

        recorded: list[tuple] = []
        scheduler = LearningScheduler()
        with patch.object(
            LearningScheduler,
            "_record_run",
            staticmethod(lambda *a, **k: recorded.append((a, k))),
        ):
            run(
                scheduler._run_recorded(  # noqa: SLF001 — the loop's own seam
                    "taste", AsyncMock(return_value={"status": "success"})
                )
            )
        assert len(recorded) == 1
        args, kwargs = recorded[0]
        assert args[0] == "learning.taste"
        assert kwargs["started_at"] is not None and kwargs["finished_at"] is not None


class _AsyncSessionDouble(FakeSession):
    """The same fake, usable as ``async with async_session_factory() as s``."""

    async def __aenter__(self) -> Any:
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None


def _ctx() -> Any:
    """An async-context-manager session for the loop's and route's ``async with``."""
    return _AsyncSessionDouble()


# ── the route hands its row to the pass ─────────────────────────────────────


class TestTheRoute:
    def test_the_async_endpoint_lets_the_pass_write_the_row_it_created(self) -> None:
        from spotify_ai.api import enrich_routes

        job = MagicMock()
        job.status = "pending"
        session = _ctx()
        session.get = AsyncMock(return_value=job)
        pipeline = MagicMock()
        pipeline.run_all = AsyncMock(return_value=EnrichmentResult())

        with (
            patch.object(enrich_routes, "async_session_factory", lambda: session),
            patch.object(
                enrich_routes, "EnrichmentPipeline", MagicMock(return_value=pipeline)
            ),
        ):
            run(enrich_routes._run_enrichment("job-42", mode="all", limit=3))  # noqa: SLF001

        pipeline.run_all.assert_awaited_once()
        assert pipeline.run_all.await_args.kwargs["job_id"] == "job-42"
        assert job.status == "running"

    def test_a_row_left_running_by_a_lost_ledger_write_is_repaired(self) -> None:
        from spotify_ai.api import enrich_routes

        job = MagicMock()
        job.status = "running"
        session = _ctx()
        session.get = AsyncMock(return_value=job)
        pipeline = MagicMock()
        pipeline.run_all = AsyncMock(side_effect=RuntimeError("dead"))

        with (
            patch.object(enrich_routes, "async_session_factory", lambda: session),
            patch.object(
                enrich_routes, "EnrichmentPipeline", MagicMock(return_value=pipeline)
            ),
        ):
            run(enrich_routes._run_enrichment("job-9"))  # noqa: SLF001

        assert job.status == "failed"
        assert "dead" in job.error

    def test_a_row_the_ledger_already_recorded_keeps_the_ledgers_message(self) -> None:
        """The route must not overwrite the failure the pass itself recorded."""
        from spotify_ai.api import enrich_routes

        job = MagicMock()
        job.status = "pending"
        session = _ctx()
        session.get = AsyncMock(return_value=job)

        async def _fail(**kwargs: Any) -> Any:
            # What the real pipeline does before it re-raises: the ledger writes
            # the row the caller is polling.
            job.status = "failed"
            job.error = "RuntimeError: recorded by the ledger"
            raise RuntimeError("dead")

        pipeline = MagicMock()
        pipeline.run_all = AsyncMock(side_effect=_fail)

        with (
            patch.object(enrich_routes, "async_session_factory", lambda: session),
            patch.object(
                enrich_routes, "EnrichmentPipeline", MagicMock(return_value=pipeline)
            ),
        ):
            run(enrich_routes._run_enrichment("job-9"))  # noqa: SLF001

        assert job.status == "failed"
        assert job.error == "RuntimeError: recorded by the ledger"
