"""Tests for the vibe-vector backfill job (roadmap B-10).

These pin the four properties B-10 is accepted on, without a database and
without ever loading the ONNX embedder:

* idempotence — a re-run adds nothing for tracks that already have vectors;
* durability — a crash between batches loses at most the in-flight batch, and
  the next run resumes;
* accounting — token counts and USD cost reach ``learning_runs``;
* measurement — coverage is the counted number, and the five fixture vibe
  queries only ever return tracks whose vectors exist.
"""

import hashlib
import json
import os
import subprocess
import sys

import pytest

from spotify_ai.jobs.vibe_backfill import (
    _VIBE_SEARCH_SQL,
    DEFAULT_INPUT_USD_PER_M,
    DEFAULT_OUTPUT_USD_PER_M,
    FIXTURE_VIBE_QUERIES,
    VIBE_DIM,
    BatchEmbedding,
    VibeBackfillJob,
    _estimate_tokens,
    _vector_literal,
    fixture_vibe_query_results,
)

# ---------------------------------------------------------------------------
# Deterministic fakes
# ---------------------------------------------------------------------------


def _vec(seed_text: str) -> list[float]:
    """A deterministic 128-dim vector derived from *seed_text*."""
    digest = hashlib.sha256(seed_text.encode("utf-8")).digest()
    return [((digest[i % len(digest)] + i) % 97) / 97.0 - 0.5 for i in range(VIBE_DIM)]


class FakeEmbedder:
    """A batch embedder that never touches the network or the ONNX weights."""

    dim = VIBE_DIM

    def __init__(
        self,
        *,
        prompt_tokens_per_text: int = 12,
        completion_tokens_per_text: int = 130,
        fail_on_call: int | None = None,
        none_for: tuple[str, ...] = (),
    ) -> None:
        self.prompt_tokens_per_text = prompt_tokens_per_text
        self.completion_tokens_per_text = completion_tokens_per_text
        self.fail_on_call = fail_on_call
        self.none_for = none_for
        self.calls = 0
        self.batch_sizes: list[int] = []

    async def embed_batch(self, texts: list[str]) -> BatchEmbedding:
        self.calls += 1
        self.batch_sizes.append(len(texts))
        if self.fail_on_call is not None and self.calls == self.fail_on_call:
            raise RuntimeError("simulated embedder failure")
        vectors: list[list[float] | None] = [
            None if t in self.none_for else _vec(t) for t in texts
        ]
        return BatchEmbedding(
            vectors=vectors,
            prompt_tokens=self.prompt_tokens_per_text * len(texts),
            completion_tokens=self.completion_tokens_per_text * len(texts),
            usage_source="estimated",
        )


class _Row:
    """A stand-in for a SQLAlchemy ``Row`` (both ``_asdict`` and ``_mapping``)."""

    def __init__(self, data: dict) -> None:
        self._data = dict(data)

    def _asdict(self) -> dict:
        return dict(self._data)

    @property
    def _mapping(self) -> dict:
        return dict(self._data)


class _Result:
    def __init__(self, rows=None, mapping_row=None, rowcount: int = 0) -> None:
        self._rows = list(rows or [])
        self._mapping_row = mapping_row
        self.rowcount = rowcount

    def fetchall(self) -> list:
        return list(self._rows)

    def mappings(self) -> "_Result":
        return self

    def one(self) -> dict:
        assert self._mapping_row is not None, "no mapping row staged"
        return dict(self._mapping_row)


class FakeStore:
    """An in-memory ``semantic_vibe_vectors`` + ``listening_history`` pair.

    Writes are *staged* and only become visible on ``commit`` — so a simulated
    crash between batches rolls the in-flight batch back, exactly as Postgres
    would when a connection dies before the transaction commits.
    """

    def __init__(self, tracks: list[dict] | None = None) -> None:
        self.tracks: dict[int, dict] = {}
        for track in tracks or []:
            self.tracks[int(track["id"])] = {
                "id": int(track["id"]),
                "track_name": track.get("track_name", f"Track {track['id']}"),
                "artist_name": track.get("artist_name", "Artist"),
                "play_count": int(track.get("play_count", 1)),
            }
        self.vectors: dict[int, list[float]] = {}
        self.staged: dict[int, list[float]] = {}
        self.commits = 0
        self.fail_at_commit: int | None = None

    # ── The three reads the job performs ────────────────────────────────────

    def coverage(self) -> dict:
        played = {tid for tid, t in self.tracks.items() if t["play_count"] >= 1}
        covered = played & set(self.vectors)
        return {
            "played_total": len(played),
            "played_covered": len(covered),
            "pending": len(played - covered),
        }

    def pending(self, limit: int, min_plays: int) -> list[dict]:
        rows = [
            t
            for t in self.tracks.values()
            if t["play_count"] >= min_plays and t["id"] not in self.vectors
        ]
        rows.sort(key=lambda t: (-t["play_count"], t["id"]))
        return [
            {
                "id": t["id"],
                "track_name": t["track_name"],
                "artist_name": t["artist_name"],
                "play_count": t["play_count"],
            }
            for t in rows[:limit]
        ]

    def search(self, vector: list[float], limit: int) -> list[dict]:
        query_norm = sum(v * v for v in vector) ** 0.5 or 1.0
        scored: list[tuple[float, int]] = []
        for tid, stored in self.vectors.items():
            norm = sum(v * v for v in stored) ** 0.5 or 1.0
            cosine = sum(a * b for a, b in zip(vector, stored, strict=True))
            scored.append((cosine / (query_norm * norm), tid))
        scored.sort(key=lambda pair: (-pair[0], pair[1]))
        return [
            {
                "track_id": tid,
                "track_name": self.tracks[tid]["track_name"],
                "artist_name": self.tracks[tid]["artist_name"],
                "similarity": round(score, 6),
            }
            for score, tid in scored[:limit]
        ]

    # ── The write path ──────────────────────────────────────────────────────

    def stage(self, track_id: int, vector: list[float]) -> int:
        """``INSERT … ON CONFLICT DO NOTHING`` — 1 if inserted, else 0."""
        if track_id in self.vectors or track_id in self.staged:
            return 0
        self.staged[track_id] = vector
        return 1

    def commit(self) -> None:
        self.commits += 1
        if self.fail_at_commit == self.commits:
            self.staged.clear()
            raise RuntimeError("simulated crash before commit")
        self.vectors.update(self.staged)
        self.staged.clear()


class FakeSession:
    """Dispatches the four statements the job issues onto a :class:`FakeStore`."""

    def __init__(self, store: FakeStore) -> None:
        self.store = store
        self.commits = 0

    async def execute(self, stmt, params=None) -> _Result:
        sql = str(stmt)
        bound: dict = {}
        try:
            bound.update(dict(stmt.compile().params))
        except Exception:  # noqa: BLE001 — a fake only needs best-effort binds
            bound = {}
        bound.update(params or {})
        if "played_covered" in sql:
            return _Result(mapping_row=self.store.coverage())
        if "INSERT INTO semantic_vibe_vectors" in sql:
            vector = json.loads(bound["vector"])
            return _Result(rowcount=self.store.stage(int(bound["track_id"]), vector))
        if "SELECT t.id AS track_id" in sql:
            return _Result(
                rows=[
                    _Row(row)
                    for row in self.store.search(
                        json.loads(bound["vector"]), int(bound["limit"])
                    )
                ]
            )
        if "ORDER BY COALESCE(p.play_count" in sql:
            return _Result(
                rows=[
                    _Row(row)
                    for row in self.store.pending(
                        int(bound["limit"]),
                        int(bound["min_plays"]),
                    )
                ]
            )
        raise AssertionError(f"unexpected statement: {sql[:120]}")

    async def commit(self) -> None:
        self.commits += 1
        self.store.commit()


class CoverageStubSession:
    """A session that answers the coverage query with fixed counts."""

    def __init__(self, row: dict) -> None:
        self._row = row

    async def execute(self, stmt, params=None) -> _Result:
        return _Result(mapping_row=self._row)

    async def commit(self) -> None:
        return None


def _tracks(count: int, *, start: int = 1) -> list[dict]:
    return [
        {
            "id": start + i,
            "track_name": f"Track {start + i}",
            "artist_name": "Artist",
            "play_count": count - i,
        }
        for i in range(count)
    ]


def _job(store: FakeStore, embedder=None, **kwargs) -> VibeBackfillJob:
    kwargs.setdefault("batch_size", 2)
    kwargs.setdefault("limit", 100)
    kwargs.setdefault("min_plays", 1)
    kwargs.setdefault("recorder", lambda _result: None)
    return VibeBackfillJob(embedder=embedder, **kwargs)


# ---------------------------------------------------------------------------
# Coverage is measured, not assumed
# ---------------------------------------------------------------------------


class TestCoverageIsMeasured:
    """KI-009: the number must be counted from the database."""

    def test_the_measured_today_numbers_are_reported_without_assumption(self) -> None:
        import asyncio

        session = CoverageStubSession(
            {"played_total": 54068, "played_covered": 408, "pending": 53660}
        )
        stats = asyncio.run(VibeBackfillJob(min_plays=1).measure_coverage(session))

        assert stats.played_total == 54068
        assert stats.played_covered == 408
        assert stats.pending == 53660
        assert stats.coverage_pct == pytest.approx(0.7546, abs=1e-3)
        assert stats.meets_target is False
        assert stats.as_dict()["coverage_pct"] == pytest.approx(0.7546, abs=1e-3)

    def test_the_acceptance_bar_is_95_percent_of_played_tracks(self) -> None:
        import asyncio

        session = CoverageStubSession(
            {"played_total": 100000, "played_covered": 95000, "pending": 5000}
        )
        stats = asyncio.run(VibeBackfillJob(min_plays=1).measure_coverage(session))

        assert stats.coverage_pct == pytest.approx(95.0)
        assert stats.meets_target is True

    def test_an_empty_history_is_zero_coverage_not_a_division_error(self) -> None:
        import asyncio

        session = CoverageStubSession(
            {"played_total": 0, "played_covered": 0, "pending": 0}
        )
        stats = asyncio.run(VibeBackfillJob(min_plays=1).measure_coverage(session))

        assert stats.coverage_pct == 0.0
        assert stats.meets_target is False


# ---------------------------------------------------------------------------
# Idempotence
# ---------------------------------------------------------------------------


class TestIdempotence:
    def test_a_rerun_adds_nothing_for_tracks_that_already_have_vectors(self) -> None:
        import asyncio

        store = FakeStore(_tracks(5))
        session = FakeSession(store)
        job = _job(store, FakeEmbedder())

        first = asyncio.run(job.run(session))
        second = asyncio.run(job.run(session))

        assert first["items_created"] == 5
        assert first["candidates"] == 5
        assert second["items_created"] == 0
        assert second["candidates"] == 0
        assert second["batches"] == 0
        assert len(store.vectors) == 5
        # The re-run must not have written a thing: coverage is unchanged.
        assert second["coverage_before"] == second["coverage_after"]

    def test_the_work_list_excludes_tracks_that_already_have_a_vector(self) -> None:
        import asyncio

        store = FakeStore(_tracks(5))
        store.vectors[3] = _vec("already embedded")
        session = FakeSession(store)
        job = _job(store, FakeEmbedder())

        result = asyncio.run(job.run(session))

        assert result["candidates"] == 4
        assert result["items_created"] == 4
        assert store.vectors[3] == _vec("already embedded")


# ---------------------------------------------------------------------------
# Durability: a crash mid-run loses at most one batch
# ---------------------------------------------------------------------------


class TestDurability:
    def test_a_crash_between_batches_loses_at_most_the_in_flight_batch(self) -> None:
        import asyncio

        store = FakeStore(_tracks(5))
        store.fail_at_commit = 2  # batch 1 lands, batch 2 dies before commit
        session = FakeSession(store)
        job = _job(store, FakeEmbedder())

        first = asyncio.run(job.run(session))

        assert first["status"] == "error"
        assert first["batches"] == 1
        assert first["items_created"] == 2
        assert len(store.vectors) == 2  # only the committed batch survived

    def test_the_next_run_resumes_the_uncommitted_batch(self) -> None:
        import asyncio

        store = FakeStore(_tracks(5))
        store.fail_at_commit = 2
        session = FakeSession(store)
        job = _job(store, FakeEmbedder())
        asyncio.run(job.run(session))

        store.fail_at_commit = None
        second = asyncio.run(job.run(session))

        assert second["status"] == "success"
        assert second["candidates"] == 3  # the two committed tracks are gone
        assert second["items_created"] == 3
        assert len(store.vectors) == 5
        assert second["coverage_after"]["played_covered"] == 5

    def test_vectors_are_committed_once_per_batch(self) -> None:
        import asyncio

        store = FakeStore(_tracks(5))
        session = FakeSession(store)
        job = _job(store, FakeEmbedder(), batch_size=2)

        asyncio.run(job.run(session))

        # Batches of 2, 2, 1 → three commits, no more and no fewer.
        assert session.commits == 3

    def test_a_failing_embedder_batch_is_skipped_and_reported(self) -> None:
        import asyncio

        store = FakeStore(_tracks(5))
        session = FakeSession(store)
        job = _job(store, FakeEmbedder(fail_on_call=2), batch_size=2)

        result = asyncio.run(job.run(session))

        assert result["status"] == "partial"
        assert result["errors"] == 2
        assert result["items_created"] == 3  # batches 1 and 3 landed
        assert len(store.vectors) == 3

    def test_a_none_vector_is_skipped_rather_than_written(self) -> None:
        import asyncio

        store = FakeStore(_tracks(2))
        session = FakeSession(store)
        texts = ["Track: Track 1 by Artist", "Track: Track 2 by Artist"]
        embedder = FakeEmbedder(none_for=(texts[0],))
        job = _job(store, embedder)

        result = asyncio.run(job.run(session))

        assert result["status"] == "partial"
        assert result["errors"] == 1
        assert len(store.vectors) == 1


# ---------------------------------------------------------------------------
# Accounting: tokens and cost reach the run record
# ---------------------------------------------------------------------------


class TestAccounting:
    def test_tokens_and_cost_are_logged_for_every_run(self) -> None:
        import asyncio

        recorded: list[dict] = []
        store = FakeStore(_tracks(4))
        session = FakeSession(store)
        job = _job(
            store,
            FakeEmbedder(prompt_tokens_per_text=12, completion_tokens_per_text=130),
            recorder=recorded.append,
        )

        result = asyncio.run(job.run(session))

        assert len(recorded) == 1
        logged = recorded[0]
        assert logged["prompt_tokens"] == 12 * 4
        assert logged["completion_tokens"] == 130 * 4
        assert logged["total_tokens"] == (12 + 130) * 4
        expected = (12 * 4) / 1_000_000 * DEFAULT_INPUT_USD_PER_M + (
            130 * 4
        ) / 1_000_000 * DEFAULT_OUTPUT_USD_PER_M
        assert logged["cost_usd"] == pytest.approx(expected, abs=1e-6)
        assert logged["usage_source"] == "estimated"
        assert result["cost_usd"] == logged["cost_usd"]

    def test_the_ledger_record_carries_the_scheduler_counters(self) -> None:
        import asyncio

        recorded: list[dict] = []
        store = FakeStore(_tracks(3))
        session = FakeSession(store)
        job = _job(store, FakeEmbedder(), recorder=recorded.append)

        asyncio.run(job.run(session))

        assert recorded[0]["items_processed"] == 3
        assert recorded[0]["items_created"] == 3
        assert recorded[0]["status"] == "success"
        assert recorded[0]["coverage_before"]["played_covered"] == 0
        assert recorded[0]["coverage_after"]["played_covered"] == 3

    def test_the_default_recorder_writes_a_vibe_backfill_learning_run(self) -> None:
        """The ledger ``kind`` is ``vibe.backfill`` and carries the cost."""
        import asyncio
        from unittest.mock import patch

        written: list[object] = []

        class _Session:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def add(self, row):
                written.append(row)

            def commit(self):
                return None

        store = FakeStore(_tracks(2))
        session = FakeSession(store)
        job = VibeBackfillJob(
            embedder=FakeEmbedder(), batch_size=2, limit=100, min_plays=1
        )
        with patch("spotify_ai.db.session.sync_session_factory", lambda: _Session()):
            asyncio.run(job.run(session))

        assert len(written) == 1
        row = written[0]
        assert row.kind == "vibe.backfill"
        assert row.status == "success"
        assert row.items_created == 2
        assert row.details["cost_usd"] >= 0.0
        assert "prompt_tokens" in row.details

    def test_a_broken_ledger_never_fails_the_run(self) -> None:
        import asyncio
        from unittest.mock import patch

        store = FakeStore(_tracks(2))
        session = FakeSession(store)
        job = VibeBackfillJob(
            embedder=FakeEmbedder(), batch_size=2, limit=100, min_plays=1
        )

        def _boom():
            raise RuntimeError("ledger unavailable")

        with patch("spotify_ai.db.session.sync_session_factory", _boom):
            result = asyncio.run(job.run(session))

        assert result["status"] == "success"
        assert len(store.vectors) == 2


# ---------------------------------------------------------------------------
# The five fixture vibe queries
# ---------------------------------------------------------------------------


class TestFixtureVibeQueries:
    def test_there_are_exactly_five_fixture_queries(self) -> None:
        assert len(FIXTURE_VIBE_QUERIES) == 5
        assert all(isinstance(q, str) and q for q in FIXTURE_VIBE_QUERIES)

    def test_the_search_joins_the_vector_table_inner_not_left(self) -> None:
        """An inner join is what makes an un-embedded track impossible."""
        sql = str(_VIBE_SEARCH_SQL)
        assert "FROM semantic_vibe_vectors svv" in sql
        assert "LEFT JOIN semantic_vibe_vectors" not in sql
        assert "semantic_vibe_vector <=>" in sql

    def test_every_fixture_query_returns_only_tracks_that_have_vectors(self) -> None:
        import asyncio

        store = FakeStore(_tracks(5))
        # Tracks 1, 3 and 5 are embedded; 2 and 4 are not.
        for tid in (1, 3, 5):
            store.vectors[tid] = _vec(f"seeded vector {tid}")
        session = FakeSession(store)

        results = asyncio.run(
            fixture_vibe_query_results(session, FakeEmbedder(), limit=5)
        )

        assert set(results) == set(FIXTURE_VIBE_QUERIES)
        vector_ids = set(store.vectors)
        for query, ids in results.items():
            assert ids, f"{query!r} returned nothing"
            assert set(ids) <= vector_ids, f"{query!r} returned an un-embedded track"

    def test_an_un_embedded_track_never_appears_even_when_king_of_the_queue(
        self,
    ) -> None:
        """Track 2 has the most plays and no vector; it must still be absent."""
        import asyncio

        store = FakeStore(
            [
                {"id": 1, "track_name": "A", "artist_name": "X", "play_count": 1},
                {"id": 2, "track_name": "B", "artist_name": "X", "play_count": 999},
                {"id": 3, "track_name": "C", "artist_name": "X", "play_count": 2},
            ]
        )
        store.vectors[1] = _vec("one")
        store.vectors[3] = _vec("three")
        session = FakeSession(store)

        results = asyncio.run(
            fixture_vibe_query_results(session, FakeEmbedder(), limit=3)
        )

        assert all(2 not in ids for ids in results.values())


# ---------------------------------------------------------------------------
# Safety rails
# ---------------------------------------------------------------------------


class TestSafetyRails:
    def test_limit_zero_measures_without_touching_the_embedder(self) -> None:
        import asyncio

        class _Exploding(FakeEmbedder):
            async def embed_batch(self, texts):  # pragma: no cover - must not run
                raise AssertionError("the embedder must not be used at limit=0")

        store = FakeStore(_tracks(5))
        session = FakeSession(store)
        job = _job(store, _Exploding(), limit=0)

        result = asyncio.run(job.run(session))

        assert result["candidates"] == 0
        assert result["items_created"] == 0
        assert result["status"] == "success"
        assert result["coverage_before"]["played_total"] == 5

    def test_importing_the_job_does_not_load_the_onnx_embedder(self) -> None:
        """The whole package must be importable with neither DB nor weights."""
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        code = (
            "import sys;"
            "import spotify_ai.jobs as jobs;"
            "assert 'fastembed' not in sys.modules, 'fastembed was imported';"
            "assert 'spotify_ai.enrichment.vibe_vector_service' not in sys.modules,"
            " 'the vibe service was imported at module import';"
            "print(len(jobs.FIXTURE_VIBE_QUERIES))"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.strip().splitlines()[-1] == "5"


# ---------------------------------------------------------------------------
# Entrypoint wiring (roadmap B-10 requirement 4)
# ---------------------------------------------------------------------------


class TestEntrypointWiring:
    """``spotify-ai job vibe-backfill`` reaches the job and double-records nothing."""

    def test_the_cli_parser_accepts_the_job_name(self) -> None:
        from spotify_ai.cli.main import build_parser

        args = build_parser().parse_args(["job", "vibe-backfill"])

        assert args.command == "job"
        assert args.name == "vibe-backfill"

    def test_run_job_dispatches_to_the_backfill_and_not_the_loop_bookkeeping(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import asyncio
        from unittest.mock import patch

        from spotify_ai.services.learning_scheduler import LearningScheduler

        monkeypatch.setenv("VIBE_BACKFILL_LIMIT", "0")
        store = FakeStore(_tracks(4))
        session = FakeSession(store)

        class _Ctx:
            async def __aenter__(self):
                return session

            async def __aexit__(self, *exc):
                return False

        ledger: list[object] = []

        class _SyncCtx:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def add(self, row):
                ledger.append(row)

            def commit(self):
                return None

        recorded: list[tuple] = []
        with (
            patch(
                "spotify_ai.db.session.async_session_factory",
                lambda: _Ctx(),
            ),
            patch(
                "spotify_ai.db.session.sync_session_factory",
                lambda: _SyncCtx(),
            ),
            patch.object(
                LearningScheduler,
                "_record_run",
                staticmethod(lambda *a, **k: recorded.append(a)),
            ),
        ):
            result = asyncio.run(LearningScheduler().run_job("vibe-backfill"))

        assert result["status"] == "success"
        assert result["candidates"] == 0
        assert result["coverage_before"]["played_total"] == 4
        # The job owns its learning_runs row; the loop must not add a second.
        assert recorded == []
        assert len(ledger) == 1

    def test_the_backfill_is_not_ticked_by_the_in_process_loop(self) -> None:
        """Cloud Scheduler owns the cadence, not the in-process timer."""
        from spotify_ai.services.learning_scheduler import LearningScheduler

        assert "vibe-backfill" not in LearningScheduler().status()["jobs"]


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


class TestHelpers:
    def test_estimate_tokens_is_four_characters_each(self) -> None:
        assert _estimate_tokens("") == 1
        assert _estimate_tokens("abcd") == 1
        assert _estimate_tokens("a" * 40) == 10

    def test_the_vector_literal_is_a_pgvector_text_literal(self) -> None:
        literal = _vector_literal([0.5, -1.0])
        assert literal.startswith("[")
        assert literal.endswith("]")
        assert json.loads(literal) == [0.5, -1.0]
