"""The F-5 recall fixture: a question → memory corpus, and its scorer.

The roadmap's acceptance criterion for **F-5** is a number, not a sentence: *a
fixture set of (question → memory that must be recalled) scores ≥ 90 % hit@3, and
the test prints the score; a regression below the bar fails the suite*.  This
module is that fixture's harness, in ``src/`` rather than in ``tests/`` because
the roadmap points three later items at it — **F-7** ("a recorded retrieval
fixture"), **F-10** ("a retired memory stops being recalled, asserted via the
F-5 fixture") and the retrieval half of **F-6** — and none of them should have to
import a test module to score a change.

How it measures, and why the number is trustworthy:

* the corpus is **seeded into the real ``conversation_memory`` table** and read
  back through the **real lanes** — pgvector's ``<=>`` and Postgres' ``@@`` /
  ``ts_rank_cd``.  Nothing about the retrieval is simulated.
* the seed runs on the **caller's connection**, so the caller's transaction is
  the isolation: the test opens one, seeds, evaluates and rolls back, and the
  owner's data is untouched (the same isolation ``tests/test_migrations.py``
  uses for its scratch schema).
* the fixture **commits real embeddings** (bge-base-en-v1.5, packed as base64
  float32 — see :func:`spotify_ai.ai.embedding.pack_vector`) instead of calling
  the embedder at test time.  The score therefore measures *retrieval* — the
  lanes, the fusion, the rerank — and not whether a 130 MB model happened to be
  downloadable, which also keeps the suite offline and deterministic.
* each memory's ``age_days`` is relative to "now", so the recency term is
  exercised without the fixture ageing.

The same corpus is scored through three modes, and the report prints all three:
``hybrid`` (both lanes fused and reranked — what the item ships), ``vector``
(what ``recall_memories`` does alone) and ``lexical`` (FTS alone).  Scoring the
single lanes as well is what makes the result checkable instead of asserted: a
fusion that loses to one of its inputs is not worth its complexity.  Measured on
this fixture, the hybrid and the vector lane both reach 32/33 hit@3 and the
lexical lane 29/33 — so the fusion ties its best input at 3 and adds the name
lookup the vector lane cannot do.
"""

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import text

from spotify_ai.ai.embedding import unpack_vector
from spotify_ai.ai.memory.retrieval import (
    DEFAULT_TOP_K,
    HybridRetriever,
    hit_at_k,
)

#: Where the fixture lives, relative to the repository root.
DEFAULT_FIXTURE_PATH = "tests/fixtures/memory_recall_fixture.json"

#: The roadmap's bar for the shipped mode.  One constant, so the test, a future
#: CI job and a human running the harness all fail on the same number.
HIT_AT_3_BAR = 0.90

#: The shipped mode, and the two single-lane baselines it has to beat.
MODE_LANES: dict[str, tuple[str, ...]] = {
    "hybrid": ("vector", "lexical"),
    "vector": ("vector",),
    "lexical": ("lexical",),
}

#: The mode the roadmap's bar applies to.
SHIPPED_MODE = "hybrid"

#: The k values the report prints.
REPORT_KS: tuple[int, ...] = (1, 3)


@dataclass(frozen=True)
class RecallMemory:
    """One memory in the fixture corpus."""

    key: str
    memory_type: str
    memory_text: str
    age_days: float
    vector: list[float]
    sentiment_score: float | None = None
    mood_tag: str | None = None


@dataclass(frozen=True)
class RecallCase:
    """One question and the memory key it must recall."""

    question: str
    expect: str
    vector: list[float] = field(default_factory=list)


@dataclass(frozen=True)
class RecallFixture:
    """The corpus, the cases, and how their vectors were produced."""

    session_id: str
    embedder: str
    dim: int
    memories: list[RecallMemory]
    cases: list[RecallCase]
    notes: str = ""

    @classmethod
    def load(cls, path: str | Path) -> "RecallFixture":
        """Read the fixture from *path*.

        Raises:
            ValueError: If a case expects a key the corpus does not define, if a
                vector's length disagrees with ``dim``, or if a case carries no
                query vector — a fixture typo must be a loud failure, not a
                silently unbeatable case.
        """
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        dim = int(raw["dim"])
        fixture = cls(
            session_id=raw["session_id"],
            embedder=raw["embedder"],
            dim=dim,
            memories=[
                RecallMemory(
                    key=entry["key"],
                    memory_type=entry["memory_type"],
                    memory_text=entry["memory_text"],
                    age_days=float(entry["age_days"]),
                    vector=_vector(entry, dim),
                    sentiment_score=entry.get("sentiment_score"),
                    mood_tag=entry.get("mood_tag"),
                )
                for entry in raw["memories"]
            ],
            cases=[
                RecallCase(
                    question=entry["question"],
                    expect=entry["expect"],
                    vector=_vector(entry, dim),
                )
                for entry in raw["cases"]
            ],
            notes=raw.get("notes", ""),
        )
        fixture.validate()
        return fixture

    def validate(self) -> None:
        """Assert the fixture is internally consistent.

        Raises:
            ValueError: On a duplicate key, an unknown expected key, a missing
                query vector, or an empty corpus.
        """
        if not self.memories:
            raise ValueError("recall fixture has no memories")
        keys = [memory.key for memory in self.memories]
        if len(set(keys)) != len(keys):
            raise ValueError("recall fixture has duplicate memory keys")
        for memory in self.memories:
            if not memory.vector:
                raise ValueError(f"memory {memory.key!r} carries no vector")
        known = set(keys)
        for case in self.cases:
            if case.expect not in known:
                raise ValueError(
                    f"case {case.question!r} expects unknown memory {case.expect!r}"
                )
            if not case.vector:
                raise ValueError(f"case {case.question!r} carries no vector")


def _vector(entry: dict[str, Any], dim: int) -> list[float]:
    """Decode and length-check one packed vector."""
    packed = entry.get("vector_b64")
    if not packed:
        return []
    vector = unpack_vector(packed)
    if len(vector) != dim:
        raise ValueError(
            f"vector for {entry.get('key') or entry.get('question')!r} has "
            f"{len(vector)} dims, fixture says {dim}"
        )
    return vector


async def seed_memories(
    session: Any,
    fixture: RecallFixture,
    *,
    now: datetime | None = None,
) -> dict[str, int]:
    """Insert the fixture corpus into ``conversation_memory``.

    Runs on *session* (the caller's connection or session) so the caller's
    transaction is the isolation — nothing here commits.  Ids come back from
    ``RETURNING`` rather than being pinned in the fixture: the score depends on
    the text, the vector and the ranks, never on which integers a row received.

    The fixture's session id is the fixture's own, so any row carrying it is a
    previous seeding's and is cleared first: that makes seeding idempotent, so an
    evaluation can be run more than once in one transaction (a tuning sweep does
    exactly that).  It deletes at most the fixture's own corpus, never the
    owner's memories, and never outside the caller's transaction.

    Returns:
        ``{memory key: row id}``.
    """
    now = now or datetime.now(UTC)
    await session.execute(
        text("DELETE FROM conversation_memory WHERE session_id = :sid"),
        {"sid": fixture.session_id},
    )
    ids: dict[str, int] = {}
    for memory in fixture.memories:
        result = await session.execute(
            text(
                """
                INSERT INTO conversation_memory
                    (session_id, memory_type, memory_text, memory_vector,
                     created_at, sentiment_score, mood_tag)
                VALUES (:sid, :mtype, :text, :vec, :created, :score, :mood)
                RETURNING id
                """
            ),
            {
                "sid": fixture.session_id,
                "mtype": memory.memory_type,
                "text": memory.memory_text,
                "vec": str(memory.vector),
                "created": now - timedelta(days=memory.age_days),
                "score": memory.sentiment_score,
                "mood": memory.mood_tag,
            },
        )
        ids[memory.key] = int(result.scalar_one())
    return ids


@dataclass
class RecallReport:
    """What one evaluation measured."""

    cases: int
    corpus: int
    questions: list[str] = field(default_factory=list)
    expected: list[str] = field(default_factory=list)
    #: mode → k → hits
    hits: dict[str, dict[int, int]] = field(default_factory=dict)
    #: mode → one ranked list of memory keys per case
    rankings: dict[str, list[list[str]]] = field(default_factory=dict)

    def rate(self, mode: str, k: int) -> float:
        """Hit rate of *mode* at *k* (``0.0`` when there are no cases)."""
        if not self.cases:
            return 0.0
        return self.hits.get(mode, {}).get(k, 0) / self.cases

    def misses(self, mode: str, k: int) -> list[str]:
        """The questions *mode* failed at *k*, with what it returned instead."""
        lines: list[str] = []
        for index, ranked in enumerate(self.rankings.get(mode, [])):
            expected = self.expected[index]
            if expected not in ranked[:k]:
                lines.append(
                    f"{self.questions[index]!r} expected {expected}, got "
                    f"{', '.join(ranked[:k]) or 'nothing'}"
                )
        return lines

    def format_table(self) -> str:
        """The score, printed — the roadmap asks for the number, not a claim."""
        lines = [
            f"F-5 recall fixture — {self.cases} cases over a {self.corpus}-memory "
            f"corpus (bar: {HIT_AT_3_BAR:.0%} hit@3 for {SHIPPED_MODE})"
        ]
        for k in REPORT_KS:
            cells = [
                f"{mode} {self.hits.get(mode, {}).get(k, 0)}/{self.cases} = "
                f"{self.rate(mode, k):.1%}"
                for mode in self.rankings
            ]
            lines.append(f"  hit@{k}: " + "   ".join(cells))
        for k in REPORT_KS:
            failed = self.misses(SHIPPED_MODE, k)
            if failed:
                lines.append(f"  {SHIPPED_MODE} missed at k={k}:")
                lines.extend(f"    - {line}" for line in failed)
        return "\n".join(lines)


async def evaluate(
    session: Any,
    fixture: RecallFixture,
    *,
    retriever: HybridRetriever | None = None,
    top_k: int = DEFAULT_TOP_K,
    modes: dict[str, tuple[str, ...]] | None = None,
    now: datetime | None = None,
) -> RecallReport:
    """Seed *fixture* on *session* and score every mode's recall.

    *session*'s transaction is the isolation: ``evaluate`` never commits, so the
    caller decides whether the seeded corpus survives (it should not).

    Args:
        session: An ``AsyncSession`` or ``AsyncConnection`` to the database.
        fixture: The corpus and the cases.
        retriever: Retriever override (tests).
        top_k: How many memories each case recalls; at least the largest k.
        modes: ``{mode: lanes}``; defaults to :data:`MODE_LANES`.
        now: Clock override for seeding and the recency term.

    Returns:
        A :class:`RecallReport` with the hit counts, the per-case rankings and a
        printable table.
    """
    retriever = retriever or HybridRetriever()
    modes = modes or MODE_LANES
    now = now or datetime.now(UTC)
    ids = await seed_memories(session, fixture, now=now)
    by_id = {memory_id: key for key, memory_id in ids.items()}

    report = RecallReport(
        cases=len(fixture.cases),
        corpus=len(fixture.memories),
        questions=[case.question for case in fixture.cases],
        expected=[case.expect for case in fixture.cases],
        hits={mode: dict.fromkeys(REPORT_KS, 0) for mode in modes},
        rankings={mode: [] for mode in modes},
    )

    for case in fixture.cases:
        for mode, lanes in modes.items():
            rows = await retriever.recall(
                session,
                session_id=fixture.session_id,
                query_text=case.question,
                query_vector=case.vector,
                top_k=max(top_k, max(REPORT_KS)),
                session_ids=[fixture.session_id],
                lanes=lanes,
                now=now,
            )
            report.rankings[mode].append([by_id[row["id"]] for row in rows])

    for mode, rankings in report.rankings.items():
        for k in REPORT_KS:
            hits, _total = hit_at_k(rankings, report.expected, k)
            report.hits[mode][k] = hits
    return report
