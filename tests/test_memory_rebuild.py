"""F-7 — the semantic index is reconstructible from the source tables alone.

The item's acceptance criterion, verbatim: *Deleting the index database and
re-running the job restores ≥ 95 % of a recorded retrieval fixture's hits; the
job is idempotent; it reports rows in/out.*

Three things are proven here, and each of them on a different kind of evidence:

1. **the rules** (offline) — one per source table, deterministic, bounded, and
   gated: a quiet month, an acknowledgement, a faint signal and an implicit play
   are all *not* memories.  A rule that leaked one of them would be a rule that
   invents a memory, which is the failure this item exists to prevent.
2. **the fixture** (offline) — the recorded corpus is exactly what the rules
   derive from the recorded sources, so the recording cannot rot silently into a
   hand-written list.
3. **delete and rebuild** (live, in the fixture's own schema, rolled back) — the
   job builds the index, the index is deleted *entirely*, the job runs again,
   and the recorded questions recall what the recording says they recalled.  The
   run is then repeated a third time to show it writes nothing.

The live half never touches ``public``: ``create_scratch_index`` copies the
tables the job and the store use into a schema of the fixture's own, the search
path is pointed at it, and the transaction is rolled back.  That is what makes
"delete the whole index" a thing this suite may do at all.
"""

import asyncio
import json
from collections import Counter
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from spotify_ai.ai.memory.provenance import MEMORY_SIGNAL
from spotify_ai.ai.memory.rebuild import (
    LISTENING_MIN_MONTHLY_PLAYS,
    LISTENING_RULE,
    REBUILD_SOURCES,
    SOURCE_CHAT,
    SOURCE_FEEDBACK,
    SOURCE_LISTENING,
    ChatTurn,
    FeedbackSignal,
    LLMTurnExtractor,
    ListeningMonth,
    MemoryRebuilder,
    RebuildReport,
    chat_turn_candidates,
    clear_index,
    dedupe_key,
    feedback_candidate,
    listening_month_candidate,
    pair_turns,
    rebuild_job,
    source_for_key,
    summarise_play_months,
)
from spotify_ai.ai.memory.rebuild_eval import (
    RESTORE_BAR,
    RecordedEmbedder,
    RecordedVectorMissing,
    create_scratch_index,
    fixture_rebuilder,
    index_rows,
    load_fixture,
    restore_report,
    seed_sources,
)
from spotify_ai.ai.memory.store import MemoryStore
from spotify_ai.ai.memory.write_back import FEEDBACK_EXPLICIT_SIGNALS

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "memory_rebuild_fixture.json"

NOW = datetime(2026, 9, 29, 12, 0, tzinfo=UTC)

LIVE_SKIP = "live database unreachable"


def _fixture():
    """The recorded fixture, validated on load."""
    return load_fixture(FIXTURE_PATH)


def _live(call):
    """Run *call(session)* against the live database, then roll everything back.

    The session is bound to an outer transaction with ``create_savepoint``, which
    is what makes the store's own ``commit()`` a savepoint release: a fixture
    rebuild may create a schema and delete a whole index in there and still
    leave the shared database exactly as it found it.
    """
    from spotify_ai.db.session import async_engine

    async def run():
        engine = create_async_engine(async_engine.url, poolclass=NullPool)
        try:
            async with engine.connect() as conn:
                transaction = await conn.begin()
                try:
                    session = AsyncSession(
                        bind=conn, join_transaction_mode="create_savepoint"
                    )
                    try:
                        return await call(session)
                    finally:
                        await session.close()
                finally:
                    await transaction.rollback()
        except OperationalError as exc:
            pytest.skip(f"{LIVE_SKIP}: {exc}")
        finally:
            await engine.dispose()

    return asyncio.run(run())


@asynccontextmanager
async def _the_same_session(session):
    """Hand the store the test's session, so the test owns the transaction."""
    yield session


def _rebuilder(fixture, session, **kwargs):
    """The job, wired to the fixture: its own vectors, its own extraction."""
    store = MemoryStore(
        embed_service=RecordedEmbedder(fixture.vectors()),
        session_factory=lambda: _the_same_session(session),
    )
    return fixture_rebuilder(
        fixture,
        store=store,
        session_factory=lambda: _the_same_session(session),
        **kwargs,
    )


# ── the rules, one per source ────────────────────────────────────────────────


class TestTheListeningRule:
    """``listening_history`` → one memory per month that was actually listened to."""

    def test_a_month_at_the_bar_becomes_a_memory(self):
        candidate = listening_month_candidate(
            ListeningMonth(
                month=datetime(2026, 6, 1, tzinfo=UTC),
                plays=12,
                tracks=4,
                last_played=datetime(2026, 6, 28, 15, 58, tzinfo=UTC),
                artist="Bonobo",
            )
        )
        assert candidate is not None
        assert candidate.memory_text == (
            "In June 2026 you logged 12 plays across 4 tracks, most often Bonobo."
        )
        assert candidate.rule == LISTENING_RULE
        assert candidate.details["dedupe_key"] == "rebuild.listening_month:2026-06"
        # The observation time is the last play, not the moment of the rebuild.
        assert candidate.observed_at == datetime(2026, 6, 28, 15, 58, tzinfo=UTC)

    def test_a_quiet_month_is_not_a_memory(self):
        quiet = ListeningMonth(
            month=datetime(2026, 9, 1, tzinfo=UTC),
            plays=LISTENING_MIN_MONTHLY_PLAYS - 1,
            tracks=1,
            last_played=datetime(2026, 9, 17, tzinfo=UTC),
            artist="Nas",
        )
        assert listening_month_candidate(quiet) is None

    def test_the_same_source_row_always_yields_the_same_candidate(self):
        month = ListeningMonth(
            month=datetime(2026, 7, 1, tzinfo=UTC),
            plays=11,
            tracks=4,
            last_played=datetime(2026, 7, 29, tzinfo=UTC),
            artist="Thelonious Monk",
        )
        first = listening_month_candidate(month)
        second = listening_month_candidate(month)
        assert dedupe_key(first) == dedupe_key(second)
        assert first == second

    def test_the_summariser_groups_the_play_log_the_way_the_query_does(self):
        rows = [
            {"ts": "2026-06-04T21:12:00+00:00", "track_id": 1, "artist_name": "A"},
            {"ts": "2026-06-05T22:41:00+00:00", "track_id": 1, "artist_name": "A"},
            {"ts": "2026-06-07T20:03:00+00:00", "track_id": 2, "artist_name": "B"},
            {"ts": "2026-07-02T23:14:00+00:00", "track_id": 1, "artist_name": "A"},
        ]
        months = summarise_play_months(rows)
        assert [
            (m.month.date().isoformat(), m.plays, m.tracks, m.artist) for m in months
        ] == [
            ("2026-06-01", 3, 2, "A"),
            ("2026-07-01", 1, 1, "A"),
        ]
        assert months[0].last_played == datetime(2026, 6, 7, 20, 3, tzinfo=UTC)


class TestTheChatRule:
    """``chat_messages`` → F-9's extraction, re-run over each stored turn."""

    def _turn(self, facts):
        turn = ChatTurn(
            session_id="session-a",
            message_id=42,
            question="What should I listen to?",
            answer="Late-night jazz, given your library.",
            observed_at=NOW,
        )
        return turn, chat_turn_candidates(turn, facts)

    def test_one_fact_becomes_one_keyed_memory(self):
        _turn_row, candidates = self._turn(
            [
                {"type": "preference", "content": "User likes late-night jazz."},
                {"type": "sentimental", "content": "User finds lo-fi relaxing."},
            ]
        )
        assert [dedupe_key(c) for c in candidates] == [
            "chat.turn_extraction:session-a:42:0",
            "chat.turn_extraction:session-a:42:1",
        ]
        assert candidates[0].memory_text == "User likes late-night jazz."
        assert candidates[0].observed_at == NOW

    def test_an_acknowledgement_is_not_a_memory(self):
        _turn_row, candidates = self._turn(
            [
                {"type": "preference", "content": "User likes late-night jazz."},
                {"type": "observation", "content": "nice"},
            ]
        )
        assert len(candidates) == 1
        # The refused fact leaves no gap: the next one keeps its place.
        assert dedupe_key(candidates[0]).endswith(":0")

    def test_turns_pair_a_question_with_the_answer_that_followed_it(self):
        rows = [
            {
                "id": 1,
                "session_id": "s",
                "role": "user",
                "content": "q1",
                "created_at": "2026-08-01T10:00:00+00:00",
            },
            {
                "id": 2,
                "session_id": "s",
                "role": "assistant",
                "content": "a1",
                "created_at": "2026-08-01T10:00:05+00:00",
            },
            {
                "id": 3,
                "session_id": "s",
                "role": "user",
                "content": "q2 — never answered",
                "created_at": "2026-08-01T10:05:00+00:00",
            },
        ]
        turns = pair_turns(rows)
        assert len(turns) == 1, "an unanswered turn has nothing to extract from"
        assert (turns[0].message_id, turns[0].question, turns[0].answer) == (
            2,
            "q1",
            "a1",
        )


class TestTheFeedbackRule:
    """``app_feedback`` → F-9's explicit-signal rule, keyed by the signal's row."""

    def test_an_explicit_signal_becomes_a_memory(self):
        candidate = feedback_candidate(
            FeedbackSignal(
                row_id=8811,
                signal="save",
                weight=1.5,
                created_at=NOW,
                track_id=7,
                track_name="Round Midnight",
                artist_name="Thelonious Monk",
            )
        )
        assert candidate is not None
        assert candidate.memory_text == (
            "You saved Round Midnight by Thelonious Monk to your library."
        )
        assert dedupe_key(candidate) == "feedback.explicit_signal:8811"

    def test_a_faint_signal_and_an_implicit_one_are_not_memories(self):
        faint = feedback_candidate(
            FeedbackSignal(
                row_id=2,
                signal="like",
                weight=0.25,
                created_at=NOW,
                track_name="Teardrop",
                artist_name="Massive Attack",
            )
        )
        implicit = feedback_candidate(
            FeedbackSignal(
                row_id=3,
                signal="play",
                weight=0.25,
                created_at=NOW,
                track_name="Kerala",
                artist_name="Bonobo",
            )
        )
        assert faint is None
        assert implicit is None


# ── the report ───────────────────────────────────────────────────────────────


class TestTheReport:
    """The item asks the job to report rows in and rows out — so it does."""

    def test_the_report_states_rows_in_and_rows_out(self):
        report = RebuildReport(
            rows_in={
                SOURCE_LISTENING: 3,
                SOURCE_CHAT: 7,
                SOURCE_FEEDBACK: 4,
            },
            candidates=10,
            written=10,
            turns=3,
            plays=33,
        )
        text_output = report.format_report()
        assert "rows in: 14 read" in text_output
        assert "listening_history 3 months (33 plays)" in text_output
        assert "chat_messages 7 rows (3 turns)" in text_output
        assert "feedback 4 signals" in text_output
        assert "rows out: 10 written" in text_output

    def test_the_report_carries_the_job_result_shape(self):
        report = RebuildReport(rows_in={SOURCE_CHAT: 7}, candidates=1, written=1)
        result = report.as_job_result()
        assert result["status"] == "success"
        assert result["job"] == "memory-rebuild"
        assert result["rows_out"] == 1
        assert result["rows_in"] == {SOURCE_CHAT: 7}
        assert result["items_processed"] == 1

    def test_a_failed_write_makes_the_job_result_an_error(self):
        report = RebuildReport(failed=1, errors=["chat.turn_extraction: write failed"])
        assert report.status == "error"
        assert "error: chat.turn_extraction: write failed" in report.format_report()

    def test_a_dry_run_says_so(self):
        report = RebuildReport(candidates=4, written=4, dry_run=True)
        assert "dry run: nothing was written" in report.format_report()
        assert report.as_job_result()["dry_run"] is True


class TestTheJobEntryPoint:
    """``rebuild_job`` prints the report and returns the result the CLI reads."""

    def test_the_job_reports_what_it_wrote(self, capsys):
        report = RebuildReport(
            rows_in={SOURCE_LISTENING: 3, SOURCE_CHAT: 7, SOURCE_FEEDBACK: 4},
            candidates=10,
            written=10,
        )

        class _Stub:
            async def run(self, **kwargs):
                return report

        result = asyncio.run(rebuild_job(rebuilder=_Stub()))
        printed = capsys.readouterr().out
        assert "rows in: 14 read" in printed
        assert "rows out: 10 written" in printed
        assert result["rows_out"] == 10

    def test_the_scheduler_dispatches_memory_rebuild(self, monkeypatch):
        """``spotify-ai job memory-rebuild`` runs one job and stops (P0-4)."""
        from spotify_ai.ai.memory import rebuild as rebuild_module
        from spotify_ai.services.learning_scheduler import LearningScheduler

        calls = []

        async def fake_job(**kwargs):
            calls.append(kwargs)
            return {"status": "success", "job": "memory-rebuild", "rows_out": 0}

        monkeypatch.setattr(rebuild_module, "rebuild_job", fake_job)
        result = asyncio.run(LearningScheduler().run_job("memory-rebuild"))

        assert calls == [{}]
        assert result["job"] == "memory-rebuild"

    def test_the_cli_accepts_the_job_name(self):
        from spotify_ai.cli.main import build_parser

        args = build_parser().parse_args(["job", "memory-rebuild"])
        assert (args.command, args.name) == ("job", "memory-rebuild")


class TestTheChatExtractionIsF9s:
    """A rebuild re-runs the extractor, so it must *be* the extractor's call."""

    def test_the_default_extractor_uses_the_extractors_own_prompt(self):
        from spotify_ai.ai.memory.extractor import _EXTRACT_SYSTEM_PROMPT

        seen: list[tuple] = []

        class _LLM:
            async def invoke(self, system, messages, **kwargs):
                seen.append((system, messages, kwargs))
                return json.dumps(
                    [{"type": "preference", "content": "User likes late-night jazz."}]
                )

        turn = ChatTurn(
            session_id="s",
            message_id=1,
            question="What do I like?",
            answer="Jazz, mostly.",
            observed_at=NOW,
        )
        facts = asyncio.run(LLMTurnExtractor(llm=_LLM())(turn))

        assert facts == [
            {"type": "preference", "content": "User likes late-night jazz."}
        ]
        (system, messages, kwargs) = seen[0]
        assert system == _EXTRACT_SYSTEM_PROMPT
        assert "What do I like?" in messages[0]["content"]
        assert "Jazz, mostly." in messages[0]["content"]
        assert kwargs["temperature"] == 0.1

    def test_a_turn_the_model_cannot_read_yields_nothing(self):
        class _LLM:
            async def invoke(self, *args, **kwargs):
                return "not json at all"

        turn = ChatTurn(
            session_id="s", message_id=1, question="q", answer="a", observed_at=NOW
        )
        assert asyncio.run(LLMTurnExtractor(llm=_LLM())(turn)) == []


# ── the fixture ──────────────────────────────────────────────────────────────


class TestTheRecordedFixture:
    """The recording is coherent, and it is what the rules still derive."""

    def test_the_recorded_corpus_is_what_the_rules_derive(self):
        fixture = _fixture()
        derived = {
            dedupe_key(candidate): candidate.memory_text
            for candidate in asyncio.run(fixture.derived_candidates())
        }
        assert derived == fixture.corpus
        assert len(fixture.corpus) == fixture.recorded["corpus"]

    def test_the_corpus_covers_all_three_sources(self):
        fixture = _fixture()
        counted = Counter(source_for_key(key) for key in fixture.corpus)
        assert counted == {
            SOURCE_LISTENING: fixture.recorded["ruled"][SOURCE_LISTENING],
            SOURCE_CHAT: fixture.recorded["ruled"][SOURCE_CHAT],
            SOURCE_FEEDBACK: fixture.recorded["ruled"][SOURCE_FEEDBACK],
        }
        assert set(counted) == set(REBUILD_SOURCES)
        assert all(count > 0 for count in counted.values())

    def test_the_corpus_holds_only_what_the_gates_admit(self):
        fixture = _fixture()
        keys = set(fixture.corpus)

        # The quiet month (3 plays) is below the bar.
        assert "rebuild.listening_month:2026-09" not in keys
        # The acknowledgement the extraction returned is not stored.
        chat_b = [key for key in keys if ":f7-fixture-chat-b:" in key]
        assert len(chat_b) == 1
        # The faint like (0.25) and the implicit play are not memories.
        assert "feedback.explicit_signal:9000004" not in keys
        assert "feedback.explicit_signal:9000005" not in keys
        # Every recorded answer is a corpus memory, and the fixture validates.
        assert fixture.validate() == []
        assert all(case.expect in keys for case in fixture.cases)

    def test_every_read_source_is_represented_in_the_recording(self):
        fixture = _fixture()
        assert fixture.recorded["ruled"] == {
            SOURCE_LISTENING: 3,
            SOURCE_CHAT: 4,
            SOURCE_FEEDBACK: 3,
        }
        # Four signals are *read* (the faint like is refused by the gate, not by
        # the query), and the implicit 'play' is never read at all.
        rows = fixture.feedback_signals()
        assert len(rows) == len(fixture.feedback) == 5
        explicit = [row for row in rows if row.signal in FEEDBACK_EXPLICIT_SIGNALS]
        assert len(explicit) == 4, "the job's read: the implicit 'play' is filtered out"

    def test_the_fixture_replays_the_extraction_it_recorded(self):
        fixture = _fixture()
        fixture.extracted["9000002"] = [
            {"type": "preference", "content": "User hoards vinyl."}
        ]
        derived = {
            dedupe_key(candidate): candidate.memory_text
            for candidate in asyncio.run(fixture.derived_candidates())
        }
        assert derived["chat.turn_extraction:f7-fixture-chat-a:9000002:0"] == (
            "User hoards vinyl."
        )


class TestTheRecordedVectors:
    """The vectors in the fixture are the real embedder's output for its texts."""

    def test_the_recorder_refuses_a_text_it_never_recorded(self):
        embedder = RecordedEmbedder({"a recorded text": [0.0, 1.0]})
        assert asyncio.run(embedder.embed_text("a recorded text")) == [0.0, 1.0]
        with pytest.raises(RecordedVectorMissing):
            asyncio.run(embedder.embed_text("a text nobody recorded"))

    def test_the_real_embedder_reproduces_the_recorded_vectors(self):
        """Skip when this host's embedder is unavailable — or misbehaving.

        This is the one place the ~130 MB embedder is called.  The fixture itself
        never needs it (the vectors are committed, exactly as F-5's are), but
        something has to check that the committed vectors are still what the
        model emits for those texts, or the recording could drift from the
        product.  A model that returns a non-finite vector has not measured
        anything: on this host ``fastembed`` intermittently returns a NaN vector
        (observed with a healthy-looking cache), so that is a skip with the
        reason, not a failure of the fixture.
        """
        import math

        from spotify_ai.ai.embedding import EmbeddingService

        fixture = _fixture()
        embed = EmbeddingService()
        try:
            vector = asyncio.run(embed.embed_text(fixture.memories[0].text))
        except Exception as exc:  # noqa: BLE001 — no model, no measurement
            pytest.skip(f"embedder unavailable: {exc!r}")

        recorded = fixture.memories[0].vector
        assert len(vector) == fixture.dim == len(recorded)
        if not all(math.isfinite(value) for value in vector):
            pytest.skip("the embedder returned a non-finite vector on this host")
        assert max(abs(a - b) for a, b in zip(vector, recorded, strict=True)) < 1e-4


# ── delete the index and rebuild it, for real ───────────────────────────────


@pytest.mark.live
class TestDeletingTheIndexAndRebuildingIt:
    """The item: delete the index, re-run the job, get the hits back."""

    def test_the_recorded_hits_come_back_after_the_index_is_deleted(self):
        fixture = _fixture()
        glossary = {memory.key for memory in fixture.memories}

        async def check(session):
            await create_scratch_index(session)
            seeded = await seed_sources(session, fixture)
            rebuilder = _rebuilder(fixture, session)

            # 1. the job builds the index from the three sources alone
            first = await rebuilder.run(chat_sessions=fixture.chat_sessions)
            assert first.status == "success", first.errors
            assert first.rows_in == {
                SOURCE_LISTENING: 3,
                SOURCE_CHAT: 7,
                SOURCE_FEEDBACK: 4,
            }
            assert (first.turns, first.plays) == (3, 33)
            assert first.candidates == len(fixture.corpus) == 10
            assert first.written == 10
            assert first.already_present == 0

            built = {memory.key: memory.text for memory in await index_rows(session)}
            assert built == fixture.corpus, "the rebuild must derive the recording"

            # 2. delete the index — all of it — and nothing else
            deleted = await clear_index(session)
            assert deleted == 2 * len(fixture.corpus), (
                "10 memories plus their 10 provenance rows"
            )
            assert await index_rows(session) == []
            assert (
                await session.execute(text("SELECT count(*) FROM listening_history"))
            ).scalar() == seeded["listening_history"]
            assert (
                await session.execute(text("SELECT count(*) FROM chat_messages"))
            ).scalar() == seeded["chat_messages"]
            assert (
                await session.execute(
                    text("SELECT count(*) FROM app_feedback WHERE signal <> :signal"),
                    {"signal": MEMORY_SIGNAL},
                )
            ).scalar() == seeded["feedback"], "the raw signals are not the index"

            # 3. re-run the job: the recording comes back
            second = await rebuilder.run(chat_sessions=fixture.chat_sessions)
            assert second.written == 10
            assert second.already_present == 0
            assert {m.key: m.text for m in await index_rows(session)} == fixture.corpus

            restore = await restore_report(session, fixture, now=NOW)
            print(restore.format_table())

            # 4. and a third run is a no-op — the item's idempotency clause
            third = await rebuilder.run(chat_sessions=fixture.chat_sessions)
            assert third.written == 0
            assert third.already_present == len(fixture.corpus)
            assert third.candidates == len(fixture.corpus)
            assert {m.key for m in await index_rows(session)} == glossary

            return first, second, third, restore

        first, second, third, restore = _live(check)

        # Printed, not asserted through ``capsys``: the point of the printed
        # report is the human reading a run with ``-s``, and a captured-and-hidden
        # one would be a claim about output nobody can see.
        print(first.format_report())
        print(third.format_report())
        print(restore.format_table())

        assert first.written == second.written == len(fixture.corpus)
        assert third.written == 0
        assert restore.recorded_hits == fixture.recorded["hit_at_3"]
        assert restore.restored_rate >= RESTORE_BAR
        assert restore.passed
        assert "rows out: 10 written" in first.format_report()
        assert (
            f"restored: {restore.restored}/{restore.recorded_hits} recorded hits = "
            f"{restore.restored_rate:.1%} (bar {RESTORE_BAR:.0%})"
            in restore.format_table()
        )

    def test_the_report_of_a_rebuild_after_a_delete_states_rows_in_and_out(self):
        fixture = _fixture()

        async def check(session):
            await create_scratch_index(session)
            await seed_sources(session, fixture)
            report = await _rebuilder(fixture, session).run(
                chat_sessions=fixture.chat_sessions
            )
            return report

        report = _live(check)
        printed = report.format_report()
        assert "rows in: 14 read" in printed
        assert "rows out: 10 written" in printed
        assert report.as_job_result()["rows_out"] == 10

    def test_the_three_reads_run_against_the_deployed_schema(self):
        """The job's reads, against the real tables — read-only, writes nothing.

        The acceptance test runs the job under the fixture's own search path, so
        this is the one place the job's SQL is pointed at the deployed tables:
        the columns, the joins and the types are proven to line up with what the
        migrations say, without touching a row.
        """

        async def check(session):
            rebuilder = MemoryRebuilder(store=object())
            months = await rebuilder.play_months(session)
            signals = await rebuilder.feedback_rows(session)
            rows = await rebuilder.chat_rows(session)
            return months, signals, rows

        months, signals, rows = _live(check)

        assert months, "the play log has no month above the bar"
        assert all(month.plays >= LISTENING_MIN_MONTHLY_PLAYS for month in months)
        assert all(month.month.day == 1 for month in months)
        assert any(month.artist for month in months), "the tracks/artists join resolved"
        assert signals and all(signal.track_name for signal in signals)
        assert all(signal.signal in FEEDBACK_EXPLICIT_SIGNALS for signal in signals), (
            "the read must never return a provenance row"
        )
        assert rows and all(row["role"] in {"user", "assistant"} for row in rows)

    def test_a_scoped_delete_leaves_the_other_sessions_alone(self):
        """``clear_index`` can be aimed: the whole store is not the only scope."""
        fixture = _fixture()

        async def check(session):
            await create_scratch_index(session)
            await seed_sources(session, fixture)
            await _rebuilder(fixture, session).run(chat_sessions=fixture.chat_sessions)

            deleted = await clear_index(session, [fixture.session_id])
            remaining = {memory.key for memory in await index_rows(session)}
            return deleted, remaining

        deleted, remaining = _live(check)
        chat_keys = {key for key in _fixture().corpus if ":f7-fixture-chat-" in key}
        assert deleted == 12, "6 memories of that session, plus their provenance rows"
        assert remaining == chat_keys
