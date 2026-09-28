"""Tests for hybrid memory retrieval — Postgres FTS + pgvector, RRF, rerank (F-5).

Two halves, matching the isolation rules of ``tests/test_migrations.py``:

* **offline** — the fusion, the rerank and the two guards (language/weights) are
  pure and are asserted without a database;
* **live** — the two lanes run their real Postgres operators (``<=>``,
  ``to_tsvector``/``websearch_to_tsquery``) against the Cloud SQL database inside
  a **rolled-back transaction**, and every test skips when the proxy is down
  rather than pretending the lane works.

The numbers behind the constants live in the module's comments and in
``tests/test_memory_recall_fixture.py``, which scores the whole thing.
"""

import asyncio
import contextlib
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from spotify_ai.ai.memory.recall_eval import RecallFixture, RecallMemory, seed_memories
from spotify_ai.ai.memory.retrieval import (
    HYBRID_LANES,
    RERANK_W_COVERAGE,
    RERANK_W_RECENCY,
    RRF_K,
    HybridRetriever,
    hit_at_k,
    reciprocal_rank_fusion,
    rerank,
    tokens,
)

DIM = 768
_SESSION = "f5-retrieval-test"

#: One event loop for the whole module.  ``async_engine`` is module-level and
#: pools connections bound to the loop that opened them, so a per-test
#: ``asyncio.run()`` either fails with ``attached to a different loop`` or forces
#: a fresh TLS+auth handshake through the Cloud SQL proxy for every test.  One
#: loop keeps the pool usable and the live tests fast.
_LOOP = asyncio.new_event_loop()


def _run(coro):
    """Run *coro* on the module's single event loop (see :data:`_LOOP`)."""
    return _LOOP.run_until_complete(coro)


def _onehot(index: int) -> list[float]:
    """A 768-dim unit vector in one direction — orthogonal to every other."""
    vector = [0.0] * DIM
    vector[index] = 1.0
    return vector


def _candidate(
    memory_id: int,
    text: str,
    rrf: float,
    *,
    age_days: float = 0.0,
    now: datetime | None = None,
) -> dict:
    """A fused candidate as :func:`rerank` sees one."""
    now = now or datetime(2026, 9, 28, tzinfo=UTC)
    return {
        "id": memory_id,
        "memory_text": text,
        "rrf_score": rrf,
        "created_at": str(now - timedelta(days=age_days)),
    }


class TestTokens:
    """The tokenizer behind the coverage term and the lexical tsquery."""

    def test_drops_stopwords(self):
        assert tokens("What do I like about the music?") == ["like", "music"]

    def test_keeps_content_words_in_order(self):
        assert tokens("Fjord Bloom, the band") == ["fjord", "bloom", "band"]

    def test_drops_single_characters(self):
        # One character matches too much to be evidence: "a I 7 ?" carries none.
        assert tokens("a I 7 ?") == []
        assert tokens("x 12") == ["12"]

    def test_empty_text(self):
        assert tokens("") == []


class TestReciprocalRankFusion:
    """Rank fusion: agreement across lanes is worth more than one first place."""

    def test_single_lane_scores_the_formula(self):
        assert reciprocal_rank_fusion([[7]]) == {7: pytest.approx(1 / (RRF_K + 1))}

    def test_agreement_beats_one_first_place(self):
        # id 1 is second in one lane and absent from the other; id 2 is first in
        # one lane only.  The fused order must follow the agreement, not the head.
        fused = reciprocal_rank_fusion([[1], [2, 1]])
        assert fused[1] > fused[2]

    def test_lane_weights_scale_a_lane(self):
        fused = reciprocal_rank_fusion([[1], [2]], weights=[1.0, 0.5])
        assert fused[1] == pytest.approx(1 / (RRF_K + 1))
        assert fused[2] == pytest.approx(0.5 / (RRF_K + 1))

    def test_weight_count_must_match_the_rankings(self):
        with pytest.raises(ValueError, match="lane weights"):
            reciprocal_rank_fusion([[1], [2]], weights=[1.0])

    def test_no_lanes_fuses_to_nothing(self):
        assert reciprocal_rank_fusion([]) == {}


class TestRerank:
    """The rerank adjusts the fusion; it never overrules it."""

    def test_relevance_beats_freshness(self):
        # The measured F-5 regression: a memory both lanes rank first, four
        # months old, must not be demoted below a fresh memory the lanes ranked
        # lower.  Freshness is a tie-breaker, not a relevance signal.
        old_hit = _candidate(
            1, "The user feels nostalgic about pop punk", 0.18, age_days=120
        )
        fresh_noise = _candidate(
            2, "The user keeps the volume low in the house", 0.10, age_days=0
        )
        ranked = rerank([fresh_noise, old_hit], "What music makes me nostalgic?")
        assert [row["id"] for row in ranked] == [1, 2]

    def test_coverage_lifts_a_near_tie(self):
        exact = _candidate(1, "The user follows a band called Fjord Bloom", 0.0833)
        vague = _candidate(2, "The user plays a lot of music", 0.0909)
        ranked = rerank([vague, exact], "Which band called Fjord Bloom do I follow?")
        assert [row["id"] for row in ranked] == [1, 2]

    def test_recency_falls_with_age(self):
        fresh = _candidate(1, "The user runs in the mornings", 0.09, age_days=0)
        stale = _candidate(2, "The user runs in the mornings", 0.09, age_days=90)
        ranked = rerank([stale, fresh], "Do I run?")
        assert [row["id"] for row in ranked] == [1, 2]

    def test_unknown_created_at_is_neutral(self):
        row = _candidate(1, "The user runs in the mornings", 0.09)
        row["created_at"] = None
        ranked = rerank([row], "Do I run?")
        assert ranked[0]["recency"] == pytest.approx(0.5)

    def test_the_adjustment_is_bounded(self):
        # Whatever the signals say, the rerank can move a candidate by at most
        # the sum of its weights — that is the property that makes it safe.
        rows = [
            _candidate(1, "The user follows Fjord Bloom", 0.18, age_days=0),
            _candidate(2, "unrelated", 0.05, age_days=400),
            _candidate(3, "The user follows Fjord Bloom and Bloom and Fjord", 0.09),
        ]
        ceiling = 1.0 + RERANK_W_COVERAGE + RERANK_W_RECENCY
        for row in rerank(rows, "Fjord Bloom"):
            assert row["score"] <= row["fusion"] * ceiling

    def test_sets_every_reported_field(self):
        row = _candidate(1, "The user runs", 0.09)
        ranked = rerank([row], "Do I run?")
        assert set(ranked[0]) >= {"score", "fusion", "coverage", "recency", "rrf_score"}

    def test_ties_break_by_id_so_the_order_is_total(self):
        first = _candidate(5, "The user runs", 0.09)
        second = _candidate(3, "The user runs", 0.09)
        ranked = rerank([first, second], "Do I run?")
        assert [row["id"] for row in ranked] == [3, 5]

    def test_no_candidates(self):
        assert rerank([], "anything") == []


class TestHitAtK:
    """The metric the fixture's bar is expressed in."""

    def test_counts_hits_and_total(self):
        hits, total = hit_at_k([["a", "b"], ["x", "y"], ["c"]], ["a", "y", "z"], k=1)
        assert (hits, total) == (1, 3)

    def test_finds_a_hit_below_k(self):
        hits, _ = hit_at_k([["x", "y", "wanted"]], ["wanted"], k=3)
        assert hits == 1

    def test_a_hit_outside_k_is_a_miss(self):
        hits, _ = hit_at_k([["x", "y", "z", "wanted"]], ["wanted"], k=3)
        assert hits == 0


class TestRetrieverGuards:
    """The two inputs that reach a SQL string are validated."""

    def test_language_must_be_a_bare_regconfig(self):
        with pytest.raises(ValueError, match="regconfig"):
            HybridRetriever(lexical_language="english'); DROP TABLE x --")

    def test_unknown_lane_weight_is_rejected(self):
        with pytest.raises(ValueError, match="unknown lanes"):
            HybridRetriever(lane_weights={"vector": 1.0, "vectors": 2.0})

    def test_shipped_lanes_are_the_two_postgres_ones(self):
        assert HYBRID_LANES == ("vector", "lexical")


# ── live: the lanes against the real database ───────────────────────────────


@pytest.fixture
def live_engine():
    """The live async engine, skipping the test if the proxy/database is down."""
    from spotify_ai.db.session import async_engine

    async def probe() -> None:
        async with async_engine.connect() as conn:
            await conn.execute(text("SELECT 1"))

    try:
        _run(probe())
    except Exception as exc:  # noqa: BLE001 — any failure means "unreachable"
        pytest.skip(f"live database unreachable: {exc}")
    return async_engine


@contextlib.asynccontextmanager
async def _transaction(engine):
    """A connection with an open transaction that is always rolled back."""
    conn = await engine.connect()
    trans = await conn.begin()
    try:
        yield conn
    finally:
        await trans.rollback()
        await conn.close()


def _fixture(*entries: tuple[str, str, list[float]]) -> RecallFixture:
    """A throwaway corpus of ``(key, text, vector)`` rows."""
    return RecallFixture(
        session_id=_SESSION,
        embedder="test",
        dim=DIM,
        memories=[
            RecallMemory(
                key=key,
                memory_type="observation",
                memory_text=text,
                age_days=1.0,
                vector=vector,
            )
            for key, text, vector in entries
        ],
        cases=[],
    )


class TestLanesLive:
    """The lanes' SQL, against Cloud SQL, inside a rolled-back transaction."""

    def test_lexical_lane_stems_in_postgres(self, live_engine):
        # "run" must match "runs"/"running": only Postgres' english stemmer does
        # that, so this is what proves the lane is the FTS lane and not a LIKE.
        fixture = _fixture(
            (
                "m_run",
                "The user runs five kilometres three mornings a week.",
                _onehot(0),
            ),
            ("m_bed", "The user stops playing music at 23:30.", _onehot(1)),
        )

        async def run() -> list[str]:
            retriever = HybridRetriever()
            async with _transaction(live_engine) as conn:
                ids = await seed_memories(conn, fixture)
                by_id = {v: k for k, v in ids.items()}
                rows = await retriever.recall(
                    conn,
                    session_id=_SESSION,
                    query_text="How often do I run?",
                    query_vector=None,
                    session_ids=[_SESSION],
                    lanes=("lexical",),
                )
                return [by_id[row["id"]] for row in rows]

        assert _run(run()) == ["m_run"]

    def test_lexical_lane_survives_quotes_and_stopwords(self, live_engine):
        fixture = _fixture(
            ("m_vinyl", "The user collects vinyl records.", _onehot(0)),
        )
        queries = ['What about "vinyl" — and (records)?', "what do I do?", "   "]

        async def run() -> list[list[str]]:
            retriever = HybridRetriever()
            async with _transaction(live_engine) as conn:
                ids = await seed_memories(conn, fixture)
                by_id = {v: k for k, v in ids.items()}
                out = []
                for query in queries:
                    rows = await retriever.recall(
                        conn,
                        session_id=_SESSION,
                        query_text=query,
                        query_vector=None,
                        session_ids=[_SESSION],
                        lanes=("lexical",),
                    )
                    out.append([by_id[row["id"]] for row in rows])
                return out

        punctuated, stopwords_only, blank = _run(run())
        assert punctuated == ["m_vinyl"]
        assert stopwords_only == []
        assert blank == []

    def test_vector_lane_orders_by_cosine_similarity(self, live_engine):
        fixture = _fixture(
            ("m_x", "The user likes heavy bass.", _onehot(0)),
            ("m_y", "The user sings in the shower.", _onehot(1)),
            ("m_z", "The user studies Latin jazz percussion.", _onehot(2)),
        )

        async def run() -> list[tuple[str, float]]:
            retriever = HybridRetriever()
            async with _transaction(live_engine) as conn:
                ids = await seed_memories(conn, fixture)
                by_id = {v: k for k, v in ids.items()}
                rows = await retriever.recall(
                    conn,
                    session_id=_SESSION,
                    query_text="anything at all",
                    query_vector=_onehot(2),
                    session_ids=[_SESSION],
                    lanes=("vector",),
                )
                return [(by_id[row["id"]], row["similarity"]) for row in rows]

        ranked = _run(run())
        assert ranked[0][0] == "m_z"
        assert ranked[0][1] == pytest.approx(1.0, abs=1e-5)
        assert ranked[1][1] == pytest.approx(0.0, abs=1e-5)

    def test_hybrid_lets_the_lexical_lane_rescue_a_name(self, live_engine):
        # The vector lane is blind to the proper noun (an orthogonal vector) and
        # ranks the other memory first; the lexical lane is the only thing that
        # knows the name.  Asserted on the fused evidence rather than only on the
        # final order: the rerank is allowed to reorder adjacent ranks, so the
        # claim worth pinning is that the *fusion* puts the name first.
        fixture = _fixture(
            ("m_band", "The user follows a band called Fjord Bloom.", _onehot(0)),
            ("m_bass", "The user likes heavy bass.", _onehot(1)),
        )

        async def run() -> dict[str, dict[str, dict]]:
            retriever = HybridRetriever()
            async with _transaction(live_engine) as conn:
                ids = await seed_memories(conn, fixture)
                by_id = {v: k for k, v in ids.items()}
                out: dict[str, dict[str, dict]] = {}
                for mode, lanes in (
                    ("hybrid", ("vector", "lexical")),
                    ("vector", ("vector",)),
                ):
                    rows = await retriever.recall(
                        conn,
                        session_id=_SESSION,
                        query_text="Which band called Fjord Bloom do I follow?",
                        query_vector=_onehot(1),
                        session_ids=[_SESSION],
                        lanes=lanes,
                    )
                    out[mode] = {by_id[row["id"]]: row for row in rows}
                return out

        ranked = _run(run())
        # The vector lane alone ranked the name last of the two ...
        assert ranked["vector"]["m_band"]["vector_rank"] == 2
        assert ranked["vector"]["m_bass"]["vector_rank"] == 1
        # ... and it appears in no lexical lane there, because there is none.
        assert ranked["vector"]["m_band"]["lanes"] == ["vector"]
        # In the hybrid, the lexical lane finds it first and the fusion agrees:
        assert ranked["hybrid"]["m_band"]["lanes"] == ["vector", "lexical"]
        assert ranked["hybrid"]["m_band"]["lexical_rank"] == 1
        assert (
            ranked["hybrid"]["m_band"]["rrf_score"]
            > ranked["hybrid"]["m_bass"]["rrf_score"]
        )
        assert ranked["hybrid"]["m_band"]["similarity"] is not None

    def test_scope_excludes_every_other_session(self, live_engine):
        # Recall must never reach the owner's real memories: the scope is the
        # exact list the caller gave, and a session nobody wrote to recalls
        # nothing at all.
        fixture = _fixture(("m_vinyl", "The user collects vinyl records.", _onehot(0)))

        async def run() -> list[list[str]]:
            retriever = HybridRetriever()
            async with _transaction(live_engine) as conn:
                await seed_memories(conn, fixture)
                out = []
                for scope in ([_SESSION], ["f5-no-such-session"]):
                    rows = await retriever.recall(
                        conn,
                        session_id=scope[0],
                        query_text="What do I collect?",
                        query_vector=_onehot(0),
                        session_ids=scope,
                    )
                    out.append([row["id"] for row in rows])
                return out

        in_scope, out_of_scope = _run(run())
        assert len(in_scope) == 1
        assert out_of_scope == []
