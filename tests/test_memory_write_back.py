"""Roadmap F-9 — write-back from real activity, each memory carrying provenance.

What this file pins, in the item's own words:

* **"chat turns, ingest results, enrichment outcomes, feedback — each with an
  explicit worth-remembering rule"** — one class per source, driving the rule
  with data shaped like the real thing, including the cases that must *not*
  become memories (below thresholds, implicit signals, failed runs).
* **"provenance (``source``, ``observed_at``, ``confidence``)"** — the value
  object refuses an incomplete record, the store refuses a memory with no
  provenance at all, and every write is read back with the three fields.
* **"a row without provenance fails the test"** — the live test writes rows
  through the real store inside a transaction it rolls back, then asks the
  database for write-back rows missing any of the three fields.  It must get
  none: the check is a query, not a promise.
* **"extraction failures never break a chat turn (asserted)"** — a raising store
  and a raising extractor both leave the caller intact; the stream half is
  ``tests/test_sse_streaming.py::TestSSEStreamIntegration``'s
  ``test_stream_survives_a_failing_memory_write_back``.
* **"After a week of daily use a query shows ≥ 100 rows"** — the volume test
  runs the four rules over a week of plausible activity and counts what the
  store would receive (≥ 100).  The live half of that sentence — hundreds of
  rows actually sitting in the database — is what a week of the owner using the
  app proves; it is measured and reported by the campaign, not claimed here.

The store the rules write through is ``app_feedback``: its columns are already
``source`` / ``created_at`` / ``weight``, which *are* the provenance triple, so
no migration is needed for this item — and none is possible from an agent, since
the live database may not be reconfigured and a pending migration on live would
break KI-023's rebuild-parity guard.  See
``spotify_ai.ai.memory.provenance`` for the full reasoning.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from spotify_ai.ai.memory.extractor import MemoryExtractor
from spotify_ai.ai.memory.provenance import (
    CONTEXT_KIND,
    GLOBAL_SESSION_ID,
    MEMORY_SIGNAL,
    MemoryProvenance,
    MemorySource,
    ProvenanceError,
    missing_provenance,
    provenance_for,
    provenance_rows,
)
from spotify_ai.ai.memory.store import MemoryStore
from spotify_ai.ai.memory.write_back import (
    CHAT_CONFIDENCE,
    CHAT_RULE,
    ENRICHMENT_CONFIDENCE,
    ENRICHMENT_MIN_PLAYS,
    ENRICHMENT_RULE,
    FEEDBACK_EXPLICIT_SIGNALS,
    FEEDBACK_RULE,
    INGEST_CONFIDENCE,
    INGEST_MIN_NEW_PLAYS,
    INGEST_PLAY_CATEGORY,
    INGEST_RULES,
    MemoryWriteBack,
    chat_candidate,
    worth_remembering_from_enrichment,
    worth_remembering_from_feedback,
    worth_remembering_from_ingest,
)
from spotify_ai.services.feedback_service import SIGNAL_WEIGHTS

#: A fixed moment, so "observed_at is preserved" is an equality and not a range.
NOW = datetime(2026, 9, 28, 21, 15, tzinfo=UTC)


# ── doubles ──────────────────────────────────────────────────────────────────


class _Embedder:
    """A 768-dim standing vector: the store never loads a real model here."""

    async def embed_text(self, text_value: str) -> list[float]:
        return [0.01] * 768


class _RecordingStore:
    """A store that records exactly what it was handed."""

    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[dict[str, Any]] = []
        self.fail = fail
        self._next_id = 100

    async def store_memory(
        self,
        session_id: str,
        memory_type: str,
        memory_text: str,
        *,
        provenance: Any,
        sentiment_score: float | None = None,
        mood_tag: str | None = None,
    ) -> int:
        self.calls.append(
            {
                "session_id": session_id,
                "memory_type": memory_type,
                "memory_text": memory_text,
                "provenance": provenance,
                "sentiment_score": sentiment_score,
                "mood_tag": mood_tag,
            }
        )
        if self.fail:
            raise RuntimeError("the store is down")
        self._next_id += 1
        return self._next_id


class _Result:
    """The enrichment result the pipeline hands the write-back."""

    def __init__(self, vibes=None, audio=None) -> None:
        self.tracks_vibe_details = vibes or []
        self.tracks_audio_details = audio or []


# ── provenance itself ────────────────────────────────────────────────────────


class TestProvenanceRefusesAnIncompleteRecord:
    """A provenance you cannot check is not provenance."""

    def test_a_complete_record_is_accepted(self):
        provenance = MemoryProvenance(
            source=MemorySource.INGEST,
            observed_at=NOW,
            confidence=0.9,
            rule="ingest.new_likes",
            note="the liked-songs sync inserted 3 rows",
        )
        assert provenance.source is MemorySource.INGEST
        assert provenance.confidence == 0.9

    def test_a_string_source_is_normalised_or_refused(self):
        assert (
            MemoryProvenance(
                source="feedback", observed_at=NOW, confidence=0.5, rule="feedback.x"
            ).source
            is MemorySource.FEEDBACK
        )
        with pytest.raises(ProvenanceError, match="unknown memory source"):
            MemoryProvenance(
                source="guesswork", observed_at=NOW, confidence=0.5, rule="feedback.x"
            )

    def test_a_naive_observed_at_is_refused(self):
        with pytest.raises(ProvenanceError, match="timezone-aware"):
            MemoryProvenance(
                source="chat",
                observed_at=datetime(2026, 9, 28, 21, 15),  # no tzinfo
                confidence=0.7,
                rule="chat.turn_extraction",
            )

    def test_a_missing_observed_at_is_refused(self):
        with pytest.raises(ProvenanceError, match="must be a datetime"):
            MemoryProvenance(
                source="chat", observed_at="2026-09-28", confidence=0.7, rule="r"
            )

    @pytest.mark.parametrize("confidence", [-0.01, 1.01, float("nan"), float("inf")])
    def test_a_confidence_outside_the_unit_interval_is_refused(self, confidence):
        with pytest.raises(ProvenanceError, match="confidence"):
            MemoryProvenance(
                source="chat", observed_at=NOW, confidence=confidence, rule="r"
            )

    def test_a_non_numeric_confidence_is_refused(self):
        with pytest.raises(ProvenanceError, match="must be a number"):
            MemoryProvenance(
                source="chat", observed_at=NOW, confidence="high", rule="r"
            )
        with pytest.raises(ProvenanceError, match="must be a number"):
            MemoryProvenance(source="chat", observed_at=NOW, confidence=True, rule="r")

    def test_an_unnamed_rule_is_refused(self):
        with pytest.raises(ProvenanceError, match="rule must name"):
            MemoryProvenance(source="chat", observed_at=NOW, confidence=0.7, rule="  ")

    def test_the_context_restates_the_three_named_fields(self):
        provenance = MemoryProvenance(
            source=MemorySource.ENRICHMENT,
            observed_at=NOW,
            confidence=0.6,
            rule=ENRICHMENT_RULE,
            note="the most-played newly-enriched track",
            details={"track_id": 7, "plays": 120},
        )
        context = provenance.context(41, "observation", GLOBAL_SESSION_ID)
        assert context["kind"] == CONTEXT_KIND
        assert context["source"] == "enrichment"
        assert context["observed_at"] == NOW.isoformat()
        assert context["confidence"] == 0.6
        assert context["rule"] == ENRICHMENT_RULE
        assert context["memory_id"] == 41


class TestTheStoreRefusesAMemoryWithoutProvenance:
    """``store_memory(provenance=...)`` has no default, on purpose."""

    def test_provenance_is_a_required_argument(self):
        store = MemoryStore(embed_service=_Embedder())
        with pytest.raises(TypeError, match="provenance"):
            asyncio.run(store.store_memory("s1", "preference", "User likes jazz"))

    def test_a_non_provenance_object_is_refused_before_anything_is_written(self):
        store = MemoryStore(embed_service=_Embedder())
        with pytest.raises(ProvenanceError):
            asyncio.run(
                store.store_memory(
                    "s1", "preference", "User likes jazz", provenance="chat"
                )
            )
        with pytest.raises(ProvenanceError):
            asyncio.run(
                store.store_memory(
                    "s1", "preference", "User likes jazz", provenance=None
                )
            )


# ── the four rules ───────────────────────────────────────────────────────────


class TestChatTurnRule:
    """The chat turn's post-processing extractor, gated."""

    def test_a_statement_about_the_listener_is_worth_remembering(self):
        candidate = chat_candidate("preference", "User loves late-night jazz")
        assert candidate is not None
        assert candidate.source is MemorySource.CHAT
        assert candidate.rule == CHAT_RULE
        assert candidate.confidence == CHAT_CONFIDENCE

    @pytest.mark.parametrize("content", ["jazz", "ok", "thanks", "   ", "n/a", "maybe"])
    def test_fragments_and_acknowledgements_are_not(self, content):
        assert chat_candidate("observation", content) is None

    def test_an_empty_question_still_produces_a_candidate(self):
        candidate = chat_candidate("observation", "User listens at night mostly")
        assert candidate is not None and candidate.details == {"question_chars": 0}


class TestIngestRule:
    """One sync's result — grounded on the fields ``run_due`` actually returns."""

    def _run(self, **summaries):
        return {"ran": sorted(summaries), "results": summaries}

    def test_new_likes_follows_and_memberships_each_produce_one_memory(self):
        candidates = worth_remembering_from_ingest(
            self._run(
                liked_songs={"status": "success", "inserted": 3, "skipped": 2},
                followed_artists={"status": "success", "fetched": 40, "added": 2},
                playlists={"status": "success", "memberships_added": 5},
            )
        )
        rules = {candidate.rule for candidate in candidates}
        assert rules == {rule for _, rule, _ in INGEST_RULES.values()}
        assert all(
            candidate.confidence == INGEST_CONFIDENCE for candidate in candidates
        )
        likes = next(c for c in candidates if c.rule == "ingest.new_likes")
        assert "3 tracks" in likes.memory_text and "Liked Songs" in likes.memory_text
        follows = next(c for c in candidates if c.rule == "ingest.new_follows")
        assert "2 tracks" in follows.memory_text

    def test_a_run_that_brought_nothing_produces_nothing(self):
        assert (
            worth_remembering_from_ingest(
                self._run(liked_songs={"status": "success", "inserted": 0})
            )
            == []
        )

    def test_a_failed_source_is_not_remembered(self):
        assert (
            worth_remembering_from_ingest(
                self._run(
                    liked_songs={"status": "error", "inserted": 9, "error": "403"}
                )
            )
            == []
        )

    def test_the_rulebook_names_sources_the_ingest_service_runs(self):
        """A rename in the service must fail here, not silently stop writes."""
        from spotify_ai.services.ingest_service import SOURCE_INTERVALS

        sources = set(SOURCE_INTERVALS)
        assert set(INGEST_RULES) <= sources
        assert INGEST_PLAY_CATEGORY in sources

    def test_the_rulebook_count_keys_are_the_ones_the_summaries_carry(self):
        """The count keys, checked against the summaries' own field names.

        ``sync_liked_songs`` returns ``inserted``, ``sync_followed_artists``
        ``added``, ``sync_playlists`` ``memberships_added`` and
        ``sync_recently_played`` ``inserted`` — the four keys below.
        """
        assert {key for key, _, _ in INGEST_RULES.values()} == {
            "inserted",
            "added",
            "memberships_added",
        }
        assert INGEST_RULES["liked_songs"][0] == "inserted"
        assert INGEST_RULES["followed_artists"][0] == "added"
        assert INGEST_RULES["playlists"][0] == "memberships_added"

    def test_artist_genres_and_top_items_are_not_remembered(self):
        """They re-derive what is already known; the rulebook does not list them."""
        candidates = worth_remembering_from_ingest(
            self._run(
                artist_genres={"status": "success", "artists_updated": 40},
                top_items={"status": "success", "artists_updated": 40},
            )
        )
        assert candidates == []

    def test_a_small_play_delta_is_not_a_change_in_listening(self):
        below = self._run(
            recently_played={"status": "success", "inserted": INGEST_MIN_NEW_PLAYS - 1}
        )
        at_bar = self._run(
            recently_played={"status": "success", "inserted": INGEST_MIN_NEW_PLAYS}
        )
        assert worth_remembering_from_ingest(below) == []
        (candidate,) = worth_remembering_from_ingest(at_bar)
        assert candidate.rule == "ingest.play_volume"
        assert str(INGEST_MIN_NEW_PLAYS) in candidate.memory_text

    def test_a_malformed_result_is_not_a_crash(self):
        assert worth_remembering_from_ingest({}) == []
        assert worth_remembering_from_ingest({"results": "nonsense"}) == []
        assert (
            worth_remembering_from_ingest({"results": {"liked_songs": "nonsense"}})
            == []
        )


class TestEnrichmentRule:
    """The run's own per-track detail lists, ranked by what the owner plays."""

    def test_the_most_played_newly_enriched_track_is_remembered(self):
        result = _Result(
            vibes=[
                {"track_id": 7, "track_name": "Quiet Song", "artist_name": "Band"},
                {"track_id": 8, "track_name": "Loud Song", "artist_name": "Other"},
            ]
        )
        (candidate,) = worth_remembering_from_enrichment(result, {7: 3, 8: 120})
        assert candidate.rule == ENRICHMENT_RULE
        assert candidate.confidence == ENRICHMENT_CONFIDENCE
        assert "Loud Song by Other" in candidate.memory_text
        assert candidate.details == {"track_id": 8, "plays": 120}

    def test_a_track_the_owner_does_not_play_is_not_remembered(self):
        result = _Result(vibes=[{"track_id": 7, "track_name": "Quiet Song"}])
        assert (
            worth_remembering_from_enrichment(result, {7: ENRICHMENT_MIN_PLAYS - 1})
            == []
        )

    def test_a_run_that_looked_nothing_up_produces_nothing(self):
        assert worth_remembering_from_enrichment(_Result(), {7: 500}) == []

    def test_tracks_the_run_did_not_touch_are_not_candidates(self):
        assert worth_remembering_from_enrichment(_Result(audio=[]), {7: 500}) == []


class TestFeedbackRule:
    """Deliberate signals become memories; implicit ones stay taste evidence."""

    @pytest.mark.parametrize(
        "signal,magnitude,phrase",
        [
            ("like", 1.0, "You like Song by Band."),
            ("dislike", -1.0, "You dislike Song by Band."),
            ("save", 1.5, "You saved Song by Band to your library."),
            ("unsave", -1.0, "You removed Song by Band from your library."),
        ],
    )
    def test_an_explicit_signal_becomes_a_statement(self, signal, magnitude, phrase):
        candidate = worth_remembering_from_feedback(
            signal, magnitude, track_name="Song", artist_name="Band", track_id=7
        )
        assert candidate is not None
        assert candidate.rule == FEEDBACK_RULE
        assert candidate.memory_text == phrase
        assert 0.0 < candidate.confidence <= 1.0

    @pytest.mark.parametrize(
        "signal", ["play", "skip", "repeat", "queue_add", "remove", "mood"]
    )
    def test_an_implicit_signal_is_not_a_memory(self, signal):
        assert (
            worth_remembering_from_feedback(
                signal, 1.0, track_name="Song", artist_name="Band", track_id=7
            )
            is None
        )

    def test_a_faint_signal_is_not_a_statement(self):
        assert (
            worth_remembering_from_feedback(
                "like", 0.1, track_name="Song", artist_name="Band"
            )
            is None
        )

    def test_a_signal_with_no_track_is_not_a_statement(self):
        assert worth_remembering_from_feedback("like", 1.0) is None
        assert worth_remembering_from_feedback("like", 1.0, track_name="") is None

    def test_save_is_the_most_confident_explicit_signal(self):
        save = worth_remembering_from_feedback(
            "save", SIGNAL_WEIGHTS["save"], track_name="Song"
        )
        like = worth_remembering_from_feedback(
            "like", SIGNAL_WEIGHTS["like"], track_name="Song"
        )
        assert save is not None and like is not None
        assert save.confidence == 1.0
        assert save.confidence > like.confidence


# ── the writer ───────────────────────────────────────────────────────────────


class TestTheWriteBackCarriesProvenanceAndNeverBreaksItsCaller:
    """One method writes; everything else about it is error handling."""

    def test_a_candidate_is_written_with_its_provenance(self):
        store = _RecordingStore()
        write_back = MemoryWriteBack(store)
        candidate = worth_remembering_from_feedback(
            "like", 1.0, track_name="Song", artist_name="Band", track_id=7
        )
        assert candidate is not None

        memory_id = asyncio.run(write_back.remember(candidate, at=NOW))

        assert memory_id == 101
        (call,) = store.calls
        provenance = call["provenance"]
        assert isinstance(provenance, MemoryProvenance)
        assert provenance.source is MemorySource.FEEDBACK
        assert provenance.observed_at == NOW
        assert provenance.confidence == candidate.confidence
        assert provenance.rule == FEEDBACK_RULE
        assert call["session_id"] == GLOBAL_SESSION_ID

    def test_a_chat_turn_is_filed_under_its_session(self):
        store = _RecordingStore()
        write_back = MemoryWriteBack(store)
        memory_id = asyncio.run(
            write_back.from_chat_turn(
                "session-42", "preference", "User loves late-night jazz", at=NOW
            )
        )
        assert memory_id is not None
        assert store.calls[0]["session_id"] == "session-42"
        assert store.calls[0]["provenance"].source is MemorySource.CHAT

    def test_a_turn_the_rule_refuses_writes_nothing(self):
        store = _RecordingStore()
        write_back = MemoryWriteBack(store)
        assert (
            asyncio.run(write_back.from_chat_turn("s1", "observation", "ok", at=NOW))
            is None
        )
        assert store.calls == []

    def test_a_failing_store_returns_none_instead_of_raising(self):
        write_back = MemoryWriteBack(_RecordingStore(fail=True))
        candidate = worth_remembering_from_feedback(
            "like", 1.0, track_name="Song", artist_name="Band"
        )
        assert candidate is not None
        assert asyncio.run(write_back.remember(candidate, at=NOW)) is None

    def test_a_failing_ingest_write_back_leaves_the_result_alone(self):
        result = {
            "results": {"liked_songs": {"status": "success", "inserted": 3}},
        }
        write_back = MemoryWriteBack(_RecordingStore(fail=True))
        assert asyncio.run(write_back.from_ingest_result(result, at=NOW)) == []

    def test_a_failing_play_lookup_produces_no_memory_and_no_error(self):
        async def boom(track_ids):
            raise RuntimeError("listening_history is busy")

        write_back = MemoryWriteBack(_RecordingStore(), plays_lookup=boom)
        result = _Result(vibes=[{"track_id": 7, "track_name": "Song"}])
        assert asyncio.run(write_back.from_enrichment_result(result, at=NOW)) == []

    def test_a_failing_feedback_read_produces_no_memory_and_no_error(self):
        async def boom(limit):
            raise RuntimeError("app_feedback is busy")

        write_back = MemoryWriteBack(_RecordingStore(), feedback_reader=boom)
        assert asyncio.run(write_back.from_recent_feedback(at=NOW)) == []

    def test_feedback_is_remembered_once_and_the_cursor_advances(self):
        store = _RecordingStore()

        class _Cursor:
            def __init__(self):
                self.written: list[datetime] = []
                self.value = NOW - timedelta(days=1)

            async def read_cursor(self):
                return self.value

            async def write_cursor(self, at):
                self.written.append(at)
                self.value = at

        cursor = _Cursor()
        rows = [
            {
                "signal": "like",
                "weight": 1.0,
                "track_name": "Song",
                "artist_name": "Band",
                "track_id": 7,
                "created_at": NOW - timedelta(hours=2),
            },
            {
                # Implicit: read, skipped, and it does not stop the cursor.
                "signal": "play",
                "weight": 0.25,
                "track_name": "Song",
                "artist_name": "Band",
                "track_id": 7,
                "created_at": NOW - timedelta(hours=1),
            },
        ]

        async def reader(limit):
            assert limit == 50
            return rows

        write_back = MemoryWriteBack(store, feedback_reader=reader, cursor_store=cursor)
        written = asyncio.run(write_back.from_recent_feedback(at=NOW))

        assert len(written) == 1
        assert len(store.calls) == 1
        assert store.calls[0]["provenance"].observed_at == NOW - timedelta(hours=2)
        assert cursor.written == [NOW - timedelta(hours=1)]

    def test_an_empty_feedback_read_does_not_move_the_cursor(self):
        class _Cursor:
            def __init__(self):
                self.written: list[datetime] = []

            async def read_cursor(self):
                return NOW

            async def write_cursor(self, at):
                self.written.append(at)

        cursor = _Cursor()

        async def reader(limit):
            return []

        write_back = MemoryWriteBack(
            _RecordingStore(), feedback_reader=reader, cursor_store=cursor
        )
        assert asyncio.run(write_back.from_recent_feedback(at=NOW)) == []
        assert cursor.written == []


class TestTheExtractorWritesBackTheChatHalf:
    """``MemoryExtractor`` is the chat source, and it goes through the write-back."""

    def test_extracted_facts_are_written_with_chat_provenance(self):
        import json

        from unittest.mock import AsyncMock, MagicMock

        llm = MagicMock()
        llm.invoke = AsyncMock(
            return_value=json.dumps(
                [
                    {"type": "preference", "content": "User loves late-night jazz"},
                    {"type": "observation", "content": "ok"},
                ]
            )
        )
        store = _RecordingStore()
        extractor = MemoryExtractor(llm=llm, memory_store=store)

        stored = asyncio.run(
            extractor.extract("session-9", "what do I like?", "you like jazz")
        )

        assert stored == [
            {"type": "preference", "content": "User loves late-night jazz"}
        ]
        (call,) = store.calls
        assert call["provenance"].source is MemorySource.CHAT
        assert call["provenance"].rule == CHAT_RULE
        assert call["session_id"] == "session-9"
        # The sentiment scorer still runs on what is kept.
        assert call["sentiment_score"] is not None
        assert call["mood_tag"]

    def test_a_raising_write_back_does_not_escape_extract(self):
        """The extractor swallows it: a failed memory is not a failed turn."""
        import json

        from unittest.mock import AsyncMock, MagicMock

        class _Exploding:
            async def from_chat_turn(self, *args, **kwargs):
                raise RuntimeError("the write-back is broken")

        llm = MagicMock()
        llm.invoke = AsyncMock(
            return_value=json.dumps(
                [{"type": "preference", "content": "User loves late-night jazz"}]
            )
        )
        extractor = MemoryExtractor(
            llm=llm, memory_store=_RecordingStore(), write_back=_Exploding()
        )
        assert asyncio.run(extractor.extract("s1", "q", "a")) == []


# ── the scheduler's two activity jobs ───────────────────────────────────────


class TestTheSchedulerJobsHandTheirResultsToTheWriteBack:
    """The nightly ingest and enrichment jobs are where the results are known."""

    def _scheduler(self):
        from spotify_ai.services.learning_scheduler import LearningScheduler

        return LearningScheduler()

    def test_the_ingest_job_passes_the_run_result_and_the_signals(self, monkeypatch):
        calls: list[Any] = []

        class _Recorder:
            async def from_ingest_result(self, result, *, at=None):
                calls.append(("ingest", result))
                return [1]

            async def from_recent_feedback(self, *, at=None):
                calls.append(("feedback", at))
                return [1]

        monkeypatch.setattr(
            "spotify_ai.ai.memory.write_back.default_write_back", lambda: _Recorder()
        )
        run_due_result = {
            "ran": ["liked_songs"],
            "results": {"liked_songs": {"status": "success", "inserted": 3}},
        }
        result = {
            "status": "success",
            "items_processed": 1,
            "details": run_due_result,
        }

        asyncio.run(self._scheduler()._write_back_ingest(result))

        assert calls[0] == ("ingest", run_due_result)
        assert calls[1][0] == "feedback"

    def test_the_ingest_job_survives_a_broken_write_back(self, monkeypatch):
        class _Exploding:
            async def from_ingest_result(self, result, *, at=None):
                raise RuntimeError("no memory store")

            async def from_recent_feedback(self, *, at=None):
                raise RuntimeError("no memory store")

        monkeypatch.setattr(
            "spotify_ai.ai.memory.write_back.default_write_back", lambda: _Exploding()
        )
        # The job's outcome stands; the audit row it wrote is not undone.
        assert (
            asyncio.run(self._scheduler()._write_back_ingest({"details": {}})) is None
        )

    def test_the_enrichment_job_passes_the_run_result(self, monkeypatch):
        seen: list[Any] = []

        class _Recorder:
            async def from_enrichment_result(self, result, *, at=None):
                seen.append(result)
                return [1]

        monkeypatch.setattr(
            "spotify_ai.ai.memory.write_back.default_write_back", lambda: _Recorder()
        )
        result = _Result(vibes=[{"track_id": 7, "track_name": "Song"}])

        asyncio.run(self._scheduler()._write_back_enrichment(result))

        assert seen == [result]

    def test_the_enrichment_job_survives_a_broken_write_back(self, monkeypatch):
        class _Exploding:
            async def from_enrichment_result(self, result, *, at=None):
                raise RuntimeError("no memory store")

        monkeypatch.setattr(
            "spotify_ai.ai.memory.write_back.default_write_back", lambda: _Exploding()
        )
        asyncio.run(self._scheduler()._write_back_enrichment(_Result()))


# ── volume: the acceptance criterion's "week of daily use" ───────────────────


class TestAWeekOfDailyUseFillsTheStore:
    """Seven nights of plausible activity, counted rather than asserted."""

    def test_seven_days_of_real_activity_clear_a_hundred_rows(self):
        store = _RecordingStore()
        write_back = MemoryWriteBack(store, plays_lookup=_fixed_plays({11: 90}))
        written = 0

        for day in range(7):
            at = NOW - timedelta(days=6 - day)
            # Three chat turns a day, two statements each.
            for turn in range(3):
                for text_value in (
                    f"User keeps coming back to the {day}-{turn} artist",
                    f"User listens late at night on day {day}",
                ):
                    if (
                        asyncio.run(
                            write_back.from_chat_turn(
                                f"s{day}-{turn}", "observation", text_value, at=at
                            )
                        )
                        is not None
                    ):
                        written += 1
            # The nightly ingest run.
            written += len(
                asyncio.run(
                    write_back.from_ingest_result(
                        {
                            "results": {
                                "liked_songs": {"status": "success", "inserted": 2},
                                "recently_played": {
                                    "status": "success",
                                    "inserted": INGEST_MIN_NEW_PLAYS,
                                },
                                "artist_genres": {
                                    "status": "success",
                                    "artists_updated": 30,
                                },
                            }
                        },
                        at=at,
                    )
                )
            )
            # The nightly enrichment pass.
            written += len(
                asyncio.run(
                    write_back.from_enrichment_result(
                        _Result(
                            vibes=[
                                {
                                    "track_id": 11,
                                    "track_name": "Song",
                                    "artist_name": "Band",
                                }
                            ]
                        ),
                        at=at,
                    )
                )
            )
            # Eight explicit signals a day.
            for signal in ("like", "save", "dislike", "unsave"):
                for track_id in (11, 12):
                    candidate = worth_remembering_from_feedback(
                        signal,
                        SIGNAL_WEIGHTS[signal],
                        track_name=f"Song {track_id}",
                        artist_name="Band",
                        track_id=track_id,
                    )
                    assert candidate is not None
                    if asyncio.run(write_back.remember(candidate, at=at)) is not None:
                        written += 1

        assert written >= 100, f"a week of use produced only {written} rows"
        print(f"\n[a week of daily use] {written} memories, one per activity")
        assert len(store.calls) == written
        assert all(call["provenance"].rule for call in store.calls)
        assert all(0.0 <= call["provenance"].confidence <= 1.0 for call in store.calls)
        assert {call["provenance"].source for call in store.calls} == set(MemorySource)


def _fixed_plays(plays: dict[int, int]):
    async def lookup(track_ids):
        return {track_id: plays.get(track_id, 0) for track_id in track_ids}

    return lookup


# ── the live database ────────────────────────────────────────────────────────

LIVE_SKIP = "live database unreachable"


def _live(call):
    """Run *call(session)* against the live database, then roll everything back.

    A write-back is a write, so this file's live test has to be one too — but it
    must leave the shared database exactly as it found it (nine other agents are
    reading it).  The session is bound to an outer transaction with
    ``create_savepoint``, which is what makes the store's own ``commit()`` a
    savepoint release rather than a real one.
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


@pytest.mark.live
class TestAgainstTheRealDatabase:
    """The store, the provenance row and the query that proves nothing lacks one."""

    def _store(self, session):
        return MemoryStore(
            embed_service=_Embedder(),
            session_factory=lambda: _the_same_session(session),
        )

    def test_a_memory_and_its_provenance_are_written_together(self):
        async def check(session):
            store = self._store(session)
            write_back = MemoryWriteBack(store)
            candidate = worth_remembering_from_feedback(
                "like", 1.0, track_name="F-9 proof track", artist_name="F-9 proof"
            )
            assert candidate is not None

            memory_id = await write_back.remember(candidate, at=NOW)
            assert memory_id is not None, "the write-back wrote nothing"

            memory = (
                await session.execute(
                    text(
                        "SELECT session_id, memory_type, memory_text "
                        "FROM conversation_memory WHERE id = :id"
                    ),
                    {"id": memory_id},
                )
            ).one()
            assert memory[0] == GLOBAL_SESSION_ID
            assert memory[1] == "preference"
            assert "F-9 proof track" in memory[2]

            provenance = await provenance_for(session, memory_id)
            assert provenance is not None, "the memory has no provenance row"
            assert provenance["source"] == "feedback"
            assert provenance["observed_at"] == NOW
            assert provenance["confidence"] == pytest.approx(candidate.confidence)
            assert provenance["context"]["rule"] == FEEDBACK_RULE
            assert provenance["context"]["memory_id"] == memory_id
            assert provenance["context"]["observed_at"] == NOW.isoformat()
            assert provenance["note"]

            # "a row without provenance fails the test": the database is asked
            # directly, and this is the assertion that would fail.
            assert await missing_provenance(session) == []

            rows = await provenance_rows(session, limit=200)
            assert any(row["id"] == provenance["id"] for row in rows)
            assert all(row["source"] and row["observed_at"] for row in rows)

        _live(check)

    def test_recall_reaches_a_memory_written_back_outside_a_chat(self):
        """A fact from the owner's own activity answers for every session."""

        async def check(session):
            store = self._store(session)
            write_back = MemoryWriteBack(store)
            candidate = worth_remembering_from_feedback(
                "save", 1.5, track_name="F-9 recall track", artist_name="F-9 proof"
            )
            assert candidate is not None
            assert await write_back.remember(candidate, at=NOW) is not None

            rows = await store.recall_all("some-other-session", top_k=50)
            assert any("F-9 recall track" in row["memory_text"] for row in rows), (
                "a global memory was invisible to a session's recall"
            )

        _live(check)

    def test_every_row_the_query_returns_carries_provenance(self):
        async def check(session):
            store = self._store(session)
            write_back = MemoryWriteBack(store)
            written: list[int] = []
            for signal, track in (("like", "F-9 one"), ("dislike", "F-9 two")):
                candidate = worth_remembering_from_feedback(
                    signal, 1.0, track_name=track, artist_name="F-9 proof"
                )
                assert candidate is not None
                memory_id = await write_back.remember(candidate, at=NOW)
                assert memory_id is not None
                written.append(memory_id)

            rows = await provenance_rows(session, limit=200)
            mine = [row for row in rows if row["context"]["memory_id"] in written]
            assert len(mine) == 2
            for row in mine:
                assert row["source"] in {source.value for source in MemorySource}
                assert isinstance(row["observed_at"], datetime)
                assert 0.0 <= float(row["confidence"]) <= 1.0
                assert row["context"]["rule"]
            # …and the page as a whole: no row without provenance, which is the
            # same invariant `missing_provenance` inverts into a query.
            assert rows, "the write-back query returned nothing at all"
            for row in rows:
                assert row["source"]
                assert row["observed_at"] is not None
                assert row["confidence"] is not None

        _live(check)

    def test_write_back_rows_are_inert_in_the_learning_engine(self):
        """They carry no track and no signal weight, so the taste boost is 0."""

        async def check(session):
            positive = [s for s, w in SIGNAL_WEIGHTS.items() if w > 0]
            negative = [s for s, w in SIGNAL_WEIGHTS.items() if w < 0]
            boost = (
                await session.execute(
                    text(
                        """
                        SELECT COALESCE(SUM(
                            CASE WHEN signal = ANY(:positive) THEN weight
                                 WHEN signal = ANY(:negative) THEN -weight
                                 ELSE 0 END), 0)
                        FROM app_feedback
                        WHERE signal = :signal
                        """
                    ),
                    {
                        "positive": positive,
                        "negative": negative,
                        "signal": MEMORY_SIGNAL,
                    },
                )
            ).scalar()
            with_track = (
                await session.execute(
                    text(
                        "SELECT count(*) FROM app_feedback "
                        "WHERE signal = :signal AND track_id IS NOT NULL"
                    ),
                    {"signal": MEMORY_SIGNAL},
                )
            ).scalar()
            assert float(boost) == 0.0
            assert int(with_track) == 0
            assert MEMORY_SIGNAL not in SIGNAL_WEIGHTS

        _live(check)

    def test_the_feedback_batch_runs_against_the_real_schema(self):
        """The batch's SQL, the cursor's round trip, and the batch's bounds."""
        from spotify_ai.ai.memory.write_back import (
            read_feedback_cursor,
            unremembered_feedback,
            write_feedback_cursor,
        )

        async def check(session):
            cursor = await read_feedback_cursor(session)
            assert isinstance(cursor, datetime)

            moved = cursor + timedelta(minutes=1)
            await write_feedback_cursor(session, moved)
            assert (await read_feedback_cursor(session)) == moved

            # Older than anything in the table: the batch fills up to its limit.
            rows = await unremembered_feedback(
                session, datetime(1970, 1, 1, tzinfo=UTC), 5
            )
            assert len(rows) <= 5
            for row in rows:
                assert set(row) >= {
                    "id",
                    "signal",
                    "weight",
                    "created_at",
                    "track_name",
                    "track_id",
                }
                assert row["signal"] in FEEDBACK_EXPLICIT_SIGNALS
                assert row["track_id"] is not None
            stamped = [row["created_at"] for row in rows]
            assert stamped == sorted(stamped)

            # The cursor is a bound, not advice: nothing at or before it comes back.
            far = datetime.now(UTC) + timedelta(days=1)
            assert await unremembered_feedback(session, far, 5) == []

        _live(check)
