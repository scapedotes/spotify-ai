"""F-7's recorded retrieval fixture — the harness the acceptance test drives.

The item's criterion is: *deleting the index and re-running the job restores
≥ 95 % of a recorded retrieval fixture's hits*.  This module is that fixture's
machinery, kept in ``src/`` rather than in ``tests/`` for the same reason F-5's
is: the fixture is evidence about the product, not about a test.

What is recorded, and why each part is recorded rather than re-derived at test
time:

* **the raw activity** — the fixture's own ``listening_history`` rows, stored
  chat turns and explicit signals.  Authored by hand, and it is the only input
  the rebuild is allowed to read.
* **what the LLM extracted from each stored turn** (``extracted``) — an
  extraction is an LLM call; recording it is what makes the fixture offline and
  deterministic.  The live default is the same prompt and the same parse
  (:func:`spotify_ai.ai.memory.extractor.extract_facts`), so what is pinned is
  the *input*, not a second rulebook.
* **the corpus the index held** (``memories``) — keyed by the dedupe key the
  rebuild derives, with the text and the real ``bge-base-en-v1.5`` vector the
  embedder produced for it.  This is F-5's pattern: the suite must not need a
  130 MB model download, and the rebuild is the subject, not the embedder.
* **the retrieval run** (``cases`` + per-case ``recorded``) — each question with
  the vector it was asked with, the memory it is about, and whether the original
  index recalled it at k = 1 and k = 3.  The test compares the rebuilt index
  against that recording; it never recomputes the recording, which is what makes
  "restores" a measurement.

The gate is :data:`RESTORE_BAR`, the roadmap's 95 %, on the recorded k = 3 hits.

**Where the fixture lives.**  Deleting an index means deleting *all* of it, and
an item that proved that by deleting the owner's memories would be a worse bug
than the one it fixes.  So this harness gives the fixture its own schema —
:func:`create_scratch_index`, a copy of the seven tables the job and the store
touch, with the session's search path pointed at it.  The acceptance test then
deletes the whole index in there and rebuilds it.  Nothing in ``public`` is
read, written or deleted by a rebuild under this harness, and every statement
runs inside a transaction the caller rolls back.
"""

import json
import math
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import text

from spotify_ai.ai.embedding import unpack_vector
from spotify_ai.ai.memory.provenance import MEMORY_SIGNAL
from spotify_ai.ai.memory.rebuild import (
    ChatTurn,
    FeedbackSignal,
    MemoryRebuilder,
    TurnExtractor,
    derive_candidates,
    pair_turns,
    summarise_play_months,
)
from spotify_ai.ai.memory.retrieval import HybridRetriever
from spotify_ai.ai.memory.write_back import Candidate

__all__ = [
    "DEFAULT_FIXTURE_PATH",
    "RESTORE_BAR",
    "SCRATCH_TABLES",
    "CaseResult",
    "IndexedMemory",
    "RebuildCase",
    "RebuildFixture",
    "RebuildMemory",
    "RecordedEmbedder",
    "RecordedVectorMissing",
    "RestoreReport",
    "create_scratch_index",
    "drop_scratch_index",
    "fixture_extractor",
    "fixture_rebuilder",
    "index_rows",
    "load_fixture",
    "restore_report",
    "scratch_schema_name",
    "seed_sources",
]

#: The fixture, relative to the repository root.
DEFAULT_FIXTURE_PATH = Path("tests/fixtures/memory_rebuild_fixture.json")

#: The roadmap's bar: ≥ 95 % of the recorded hits must come back.
RESTORE_BAR = 0.95

#: The tables a fixture rebuild touches: the three sources, the two the fixture
#: has to join through, the chat-session parent, and the index itself.
SCRATCH_TABLES: tuple[str, ...] = (
    "artists",
    "tracks",
    "chat_sessions",
    "chat_messages",
    "listening_history",
    "app_feedback",
    "conversation_memory",
)

#: The tables whose ``id`` comes from a sequence — each gets its own in the
#: scratch schema, because a sequence advance is *not* rolled back and must not
#: touch a sequence ``public`` shares.
_SEQUENCED_TABLES: tuple[str, ...] = (
    "artists",
    "tracks",
    "chat_messages",
    "listening_history",
    "app_feedback",
    "conversation_memory",
)


# ── errors ───────────────────────────────────────────────────────────────────


class RecordedVectorMissing(LookupError):
    """The rebuild derived a text the recording has no vector for.

    Deliberately fatal: a rebuild that produced an *unexpected* memory must fail
    the measurement rather than be embedded into a vector nobody recorded.
    """


# ── the fixture's own schema ─────────────────────────────────────────────────


def scratch_schema_name(token: Any = None) -> str:
    """A schema name no sibling process can collide with."""
    return f"f7_fixture_{token if token is not None else os.getpid()}"


async def create_scratch_index(session: Any, *, schema: str | None = None) -> str:
    """Give the fixture its own copy of the tables, and point the search path at it.

    ``CREATE TABLE … (LIKE public.<table> INCLUDING ALL)`` copies the columns,
    defaults, NOT NULL and CHECK constraints, indexes (``conversation_memory``'s
    HNSW index and ``listening_history``'s uniqueness included) and comments, so
    the DDL the job runs against is the deployed one.  The sequence defaults are
    re-pointed at sequences inside the scratch schema.

    The caller runs this inside a transaction it rolls back; nothing in
    ``public`` is created, altered, written or deleted.

    Returns:
        The schema name, now first on this session's ``search_path``.
    """
    name = schema or scratch_schema_name()
    if not name.replace("_", "").isalnum() or name[0].isdigit():
        raise ValueError(f"unsafe schema name: {name!r}")

    await session.execute(text(f"DROP SCHEMA IF EXISTS {name} CASCADE"))
    await session.execute(text(f"CREATE SCHEMA {name}"))
    for table in SCRATCH_TABLES:
        await session.execute(
            text(f"CREATE TABLE {name}.{table} (LIKE public.{table} INCLUDING ALL)")
        )
    for table in _SEQUENCED_TABLES:
        await session.execute(text(f"CREATE SEQUENCE {name}.{table}_id_seq"))
        await session.execute(
            text(
                f"ALTER TABLE {name}.{table} ALTER COLUMN id "
                f"SET DEFAULT nextval('{name}.{table}_id_seq')"
            )
        )
    await session.execute(text(f"SET LOCAL search_path = {name}, public"))
    return name


async def drop_scratch_index(session: Any, schema: str) -> None:
    """Drop the fixture's schema — only needed if the caller has committed it."""
    await session.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))


# ── the fixture ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class RebuildMemory:
    """One recorded memory: its dedupe key, its source, its text, its vector."""

    key: str
    source: str
    rule: str
    memory_type: str
    text: str
    vector: list[float]

    @classmethod
    def from_json(cls, raw: Mapping[str, Any]) -> "RebuildMemory":
        return cls(
            key=str(raw["key"]),
            source=str(raw["source"]),
            rule=str(raw.get("rule") or ""),
            memory_type=str(raw.get("memory_type") or ""),
            text=str(raw["text"]),
            vector=unpack_vector(raw["vector_b64"]) if raw.get("vector_b64") else [],
        )


@dataclass(frozen=True)
class RebuildCase:
    """One recorded retrieval: the question, the memory it is about, and what
    the original index *did* recall when the recording was taken."""

    question: str
    expect: str | None
    vector: list[float]
    recorded_at_1: bool = False
    recorded_at_3: bool = False

    @classmethod
    def from_json(cls, raw: Mapping[str, Any]) -> "RebuildCase":
        recorded = dict(raw.get("recorded") or {})
        return cls(
            question=str(raw["question"]),
            expect=str(raw["expect"]) if raw.get("expect") else None,
            vector=unpack_vector(raw["vector_b64"]) if raw.get("vector_b64") else [],
            recorded_at_1=bool(recorded.get("hit_at_1")),
            recorded_at_3=bool(recorded.get("hit_at_3")),
        )


@dataclass(frozen=True)
class RebuildFixture:
    """The recorded rebuild fixture: sources, extraction, corpus, retrieval run."""

    session_id: str
    chat_sessions: list[str]
    embedder: str
    dim: int
    notes: str
    tracks: list[dict[str, Any]]
    listening: list[dict[str, Any]]
    chat_messages: list[dict[str, Any]]
    feedback: list[dict[str, Any]]
    extracted: dict[str, list[dict[str, Any]]]
    memories: list[RebuildMemory]
    cases: list[RebuildCase]
    recorded: dict[str, Any] = field(default_factory=dict)

    # ── the corpus ──────────────────────────────────────────────────────────

    @property
    def corpus(self) -> dict[str, str]:
        """``dedupe key → memory text``: what the recorded index held."""
        return {memory.key: memory.text for memory in self.memories}

    @property
    def memory_vectors(self) -> dict[str, list[float]]:
        """``memory text → the real vector recorded for it``."""
        return {memory.text: memory.vector for memory in self.memories}

    @property
    def case_vectors(self) -> dict[str, list[float]]:
        """``question → the real vector it was asked with``."""
        return {case.question: case.vector for case in self.cases}

    @property
    def scope(self) -> list[str]:
        """Every session id the fixture's memories can live under."""
        return [self.session_id, *self.chat_sessions]

    def vectors(self) -> dict[str, list[float]]:
        """Both sides of the fixture's real vectors, for :class:`RecordedEmbedder`."""
        return {**self.memory_vectors, **self.case_vectors}

    # ── the source rows, as the job's own value objects ─────────────────────

    def track_index(self) -> dict[int, dict[str, Any]]:
        """``track_id → the fixture's track row`` — the join the SQL does."""
        return {int(row["id"]): row for row in self.tracks}

    def play_months(self):
        """The play log grouped by month, without a database.

        The artist names come from the fixture's own track rows, exactly as the
        job's SQL gets them from ``tracks``/``artists``: the summariser and the
        query must agree on who the month's most-played artist was.
        """
        tracks = self.track_index()
        rows = [
            {
                **row,
                "artist_name": tracks.get(int(row["track_id"]), {}).get("artist_name"),
            }
            for row in self.listening
        ]
        return summarise_play_months(rows)

    def chat_turns(self) -> list[ChatTurn]:
        """The stored turns, paired the way the job pairs them."""
        return pair_turns(self.chat_messages)

    def feedback_signals(self) -> list[FeedbackSignal]:
        """The fixture's explicit signals, with their track names, in read order."""
        tracks = self.track_index()
        return [
            FeedbackSignal(
                row_id=int(row["id"]),
                signal=str(row["signal"]),
                weight=float(row["weight"]),
                created_at=_as_datetime(row["created_at"]),
                track_id=int(row["track_id"]) if row.get("track_id") else None,
                track_name=tracks.get(int(row["track_id"]), {}).get("name")
                if row.get("track_id")
                else None,
                artist_name=tracks.get(int(row["track_id"]), {}).get("artist_name")
                if row.get("track_id")
                else None,
            )
            for row in sorted(
                self.feedback, key=lambda row: (row["created_at"], row["id"])
            )
        ]

    async def derived_candidates(self) -> list[Candidate]:
        """The candidates the fixture's sources must derive — offline.

        The builder and the consistency half of the test both use this, so the
        recorded corpus cannot be a hand-written list that the rules no longer
        produce.
        """
        return await derive_candidates(
            self.play_months(),
            self.chat_turns(),
            self.feedback_signals(),
            extractor=fixture_extractor(self),
            table_session_id=self.session_id,
        )

    def validate(self) -> list[str]:
        """Structural problems with the fixture; empty when it is coherent."""
        problems: list[str] = []
        if not self.session_id:
            problems.append("session_id is empty")
        if not self.chat_sessions:
            problems.append("chat_sessions is empty — the chat source would be empty")
        if self.dim and any(
            len(memory.vector) not in (0, self.dim) for memory in self.memories
        ):
            problems.append("a recorded memory vector has the wrong dimension")
        keys = self.corpus
        if len(keys) != len(self.memories):
            problems.append("two recorded memories share a dedupe key")
        for memory in self.memories:
            if not memory.vector:
                problems.append(f"memory {memory.key!r} has no recorded vector")
                break
            if not all(math.isfinite(value) for value in memory.vector):
                problems.append(f"memory {memory.key!r} has a non-finite vector")
                break
        for case in self.cases:
            if case.expect and case.expect not in keys:
                problems.append(
                    f"case {case.question!r} expects {case.expect!r}, "
                    "which is not in the recorded corpus"
                )
            if not case.vector:
                problems.append(f"case {case.question!r} has no recorded vector")
                break
            if not all(math.isfinite(value) for value in case.vector):
                problems.append(f"case {case.question!r} has a non-finite vector")
                break
        for message_id, facts in self.extracted.items():
            for fact in facts:
                if not fact.get("type") or not fact.get("content"):
                    problems.append(
                        f"extraction for message {message_id} is incomplete"
                    )
        return problems


def load_fixture(
    path: Path | str = DEFAULT_FIXTURE_PATH, *, validate: bool = True
) -> RebuildFixture:
    """Read the fixture from disk and (by default) refuse an incoherent one.

    ``validate=False`` is for the builder's first pass, when the derived half of
    the file — the corpus and the vectors — does not exist yet.
    """
    path = Path(path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    fixture = RebuildFixture(
        session_id=str(raw["session_id"]),
        chat_sessions=[str(sid) for sid in raw["chat_sessions"]],
        embedder=str(raw.get("embedder") or ""),
        dim=int(raw.get("dim") or 0),
        notes=str(raw.get("notes") or ""),
        tracks=list(raw["sources"]["tracks"]),
        listening=list(raw["sources"]["listening_history"]),
        chat_messages=list(raw["sources"]["chat_messages"]),
        feedback=list(raw["sources"]["feedback"]),
        extracted={
            str(message_id): list(facts)
            for message_id, facts in (raw.get("extracted") or {}).items()
        },
        memories=[RebuildMemory.from_json(item) for item in raw.get("memories") or []],
        cases=[RebuildCase.from_json(item) for item in raw.get("cases") or []],
        recorded=dict(raw.get("recorded") or {}),
    )
    problems = fixture.validate()
    if validate and problems:
        raise ValueError(
            f"incoherent rebuild fixture at {path}: " + "; ".join(problems)
        )
    return fixture


# ── the two injectables ──────────────────────────────────────────────────────


class RecordedEmbedder:
    """Returns the vector recorded for a text, and refuses an unrecorded one."""

    def __init__(self, vectors: Mapping[str, Sequence[float]]) -> None:
        self._vectors = {
            text_value: list(vector) for text_value, vector in vectors.items()
        }
        self.dim = len(next(iter(self._vectors.values()))) if self._vectors else 0
        self.model_name = "recorded:bge-base-en-v1.5"

    async def embed_text(self, text_value: str) -> list[float]:
        """The recorded vector for *text_value*.

        Raises:
            RecordedVectorMissing: if the rebuild derived a text the recording
                does not contain — an unexpected memory, not a small error.
        """
        try:
            return self._vectors[text_value]
        except KeyError as exc:
            raise RecordedVectorMissing(
                f"no recorded vector for {text_value!r} — the rebuild derived a "
                "memory the fixture never recorded"
            ) from exc


class _RecordedExtractor:
    """The recorded extraction, as a ``TurnExtractor``."""

    def __init__(self, extracted: Mapping[str, list[dict[str, Any]]]) -> None:
        self._extracted = extracted

    async def __call__(self, turn: ChatTurn) -> list[dict[str, Any]]:
        return list(self._extracted.get(str(turn.message_id), []))


def fixture_extractor(fixture: RebuildFixture) -> TurnExtractor:
    """How the fixture's stored turns are extracted — the recording, replayed."""
    return _RecordedExtractor(fixture.extracted)


def fixture_rebuilder(
    fixture: RebuildFixture,
    *,
    store: Any,
    session_factory: Any,
    write_back: Any = None,
) -> MemoryRebuilder:
    """A rebuilder wired to the fixture: its own vectors, its own extraction."""
    return MemoryRebuilder(
        store=store,
        session_factory=session_factory,
        write_back=write_back,
        extractor=fixture_extractor(fixture),
        table_session_id=fixture.session_id,
    )


# ── seeding the sources ──────────────────────────────────────────────────────


def fixture_ids(fixture: RebuildFixture) -> dict[str, list[int | str]]:
    """Every id the fixture names, by table — reported by the seed's own check."""
    return {
        "artists": sorted(
            {int(row["artist_id"]) for row in fixture.tracks if row.get("artist_id")}
        ),
        "tracks": sorted({int(row["id"]) for row in fixture.tracks}),
        "chat_sessions": list(fixture.chat_sessions),
        "chat_messages": sorted({int(row["id"]) for row in fixture.chat_messages}),
        "app_feedback": sorted({int(row["id"]) for row in fixture.feedback}),
    }


async def seed_sources(session: Any, fixture: RebuildFixture) -> dict[str, int]:
    """Insert the fixture's raw activity into the fixture's own schema.

    No memory rows: the whole point is that the index is *derived*.  Named
    ``sources`` deliberately — this seeds ``listening_history``,
    ``chat_messages`` and ``app_feedback`` (plus the ``tracks``, ``artists`` and
    ``chat_sessions`` rows the job joins through), which is the entire input a
    rebuild is allowed to read.  Call :func:`create_scratch_index` first: the
    inserts are unqualified, so the search path decides where they land.

    Returns:
        Rows inserted per table.
    """
    taken = await _taken_ids(session, fixture)
    if taken:
        raise ValueError(
            "the fixture's tables already hold its rows (seed twice?): "
            + ", ".join(sorted(taken))
        )

    artists: dict[int, str] = {}
    for row in fixture.tracks:
        artists.setdefault(int(row["artist_id"]), str(row["artist_name"]))
    for artist_id, artist_name in artists.items():
        await session.execute(
            text(
                "INSERT INTO artists (id, spotify_uri, name, genres) "
                "VALUES (:id, :uri, :name, '[]'::jsonb)"
            ),
            {
                "id": artist_id,
                "uri": f"spotify:artist:f7-{artist_id}",
                "name": artist_name,
            },
        )
    for row in fixture.tracks:
        await session.execute(
            text(
                "INSERT INTO tracks (id, spotify_uri, name, artist_id, duration_ms) "
                "VALUES (:id, :uri, :name, :artist_id, :duration_ms)"
            ),
            {
                "id": int(row["id"]),
                "uri": str(row.get("spotify_uri") or f"spotify:track:f7-{row['id']}"),
                "name": str(row["name"]),
                "artist_id": int(row["artist_id"]),
                "duration_ms": int(row.get("duration_ms") or 240_000),
            },
        )
    for session_id in fixture.chat_sessions:
        await session.execute(
            text(
                "INSERT INTO chat_sessions (session_id, title) VALUES (:sid, :title) "
                "ON CONFLICT (session_id) DO NOTHING"
            ),
            {"sid": session_id, "title": f"F-7 fixture {session_id}"},
        )
    for row in fixture.listening:
        await session.execute(
            text(
                "INSERT INTO listening_history (ts, track_id, ms_played, skipped, platform) "
                "VALUES (:ts, :track_id, :ms_played, :skipped, 'f7-fixture')"
            ),
            {
                "ts": _as_datetime(row["ts"]),
                "track_id": int(row["track_id"]),
                "ms_played": int(row["ms_played"]),
                "skipped": bool(row.get("skipped") or False),
            },
        )
    for row in fixture.chat_messages:
        await session.execute(
            text(
                "INSERT INTO chat_messages "
                "(id, session_id, role, content, created_at) "
                "VALUES (:id, :sid, :role, :content, :created_at)"
            ),
            {
                "id": int(row["id"]),
                "sid": str(row["session_id"]),
                "role": str(row["role"]),
                "content": str(row["content"]),
                "created_at": _as_datetime(row["created_at"]),
            },
        )
    for row in fixture.feedback:
        await session.execute(
            text(
                "INSERT INTO app_feedback "
                "(id, user_id, signal, track_id, weight, source, created_at) "
                "VALUES (:id, 'default', :signal, :track_id, :weight, 'f7-fixture', :created_at)"
            ),
            {
                "id": int(row["id"]),
                "signal": str(row["signal"]),
                "track_id": int(row["track_id"]),
                "weight": float(row["weight"]),
                "created_at": _as_datetime(row["created_at"]),
            },
        )

    return {
        "artists": len({int(row["artist_id"]) for row in fixture.tracks}),
        "tracks": len(fixture.tracks),
        "chat_sessions": len(fixture.chat_sessions),
        "listening_history": len(fixture.listening),
        "chat_messages": len(fixture.chat_messages),
        "feedback": len(fixture.feedback),
    }


async def _taken_ids(session: Any, fixture: RebuildFixture) -> list[str]:
    """Which fixture ids already exist in the *scratch* schema — a read, never a delete.

    A scratch schema starts empty, so a non-empty answer means the caller seeded
    twice or forgot :func:`create_scratch_index`; either way it must fail loudly.
    """
    taken: list[str] = []
    for label, ids in fixture_ids(fixture).items():
        if not ids:
            continue
        column = "session_id" if label == "chat_sessions" else "id"
        found = (
            await session.execute(
                text(f"SELECT count(*) FROM {label} WHERE {column} = ANY(:ids)"),
                {"ids": ids},
            )
        ).scalar()
        if found:
            taken.append(f"{label}:{found}")
    return taken


# ── reading back the index ───────────────────────────────────────────────────


@dataclass(frozen=True)
class IndexedMemory:
    """One memory as it now sits in the index, identified by its dedupe key."""

    key: str
    memory_id: int
    session_id: str
    rule: str
    text: str


async def index_rows(
    session: Any, session_ids: Sequence[str] | None = None
) -> list[IndexedMemory]:
    """The index, keyed by the dedupe key each memory's provenance carries.

    The join goes through the provenance rows because a dedupe key is the
    index's own statement of where it came from — the same field the rebuild's
    idempotency reads.  *session_ids* narrows the read; ``None`` reads the whole
    index, which is what a fixture rebuild under its own search path means.
    """
    scope = "AND m.session_id = ANY(:sids)" if session_ids is not None else ""
    params: dict[str, Any] = {"signal": MEMORY_SIGNAL}
    if session_ids is not None:
        params["sids"] = list(session_ids)
    result = await session.execute(
        text(
            f"""
            SELECT f.context->'details'->>'dedupe_key' AS key,
                   m.id, m.session_id,
                   f.context->>'rule' AS rule,
                   m.memory_text
            FROM conversation_memory m
            JOIN app_feedback f
              ON f.signal = :signal
             AND f.context->>'memory_id' = m.id::text
            WHERE true {scope}
            ORDER BY f.context->'details'->>'dedupe_key'
            """
        ),
        params,
    )
    return [
        IndexedMemory(
            key=str(row[0]),
            memory_id=int(row[1]),
            session_id=str(row[2]),
            rule=str(row[3] or ""),
            text=str(row[4]),
        )
        for row in result.fetchall()
    ]


# ── the measurement ──────────────────────────────────────────────────────────


@dataclass(frozen=True)
class CaseResult:
    """What one recorded question recalls now, against what it recalled then."""

    question: str
    expect: str | None
    recalled: list[str]
    recorded_at_1: bool = False
    recorded_at_3: bool = False

    @property
    def hit_at_1(self) -> bool:
        """The recorded key is what the rebuilt index ranks first."""
        return (
            bool(self.expect)
            and bool(self.recalled)
            and self.recalled[0] == self.expect
        )

    @property
    def hit_at_3(self) -> bool:
        """The recorded key is in the rebuilt index's first three."""
        return bool(self.expect) and self.expect in self.recalled


@dataclass(frozen=True)
class RestoreReport:
    """How much of the recorded retrieval run the rebuilt index restores.

    The denominator is the recording, not the corpus: the item's bar is applied
    to *the fixture's hits* — the questions the original index answered at k = 3
    — and a case the original index missed is not one this can restore.
    """

    results: list[CaseResult]
    recorded: dict[str, Any]
    bar: float = RESTORE_BAR

    @property
    def total(self) -> int:
        """Every recorded question."""
        return len(self.results)

    @property
    def recorded_hits(self) -> int:
        """Questions the original index answered at k = 3, i.e. the denominator."""
        return len([result for result in self.results if result.recorded_at_3])

    @property
    def restored(self) -> int:
        """Recorded hits the rebuilt index answers the same way again."""
        return len(
            [
                result
                for result in self.results
                if result.recorded_at_3 and result.hit_at_3
            ]
        )

    @property
    def returned_at_1(self) -> int:
        """Recorded hit@1 questions the rebuilt index still answers first."""
        return len(
            [
                result
                for result in self.results
                if result.recorded_at_1 and result.hit_at_1
            ]
        )

    @property
    def restored_rate(self) -> float:
        """``restored / recorded hits`` — the number the item's bar is applied to."""
        return self.restored / self.recorded_hits if self.recorded_hits else 0.0

    @property
    def gained(self) -> int:
        """Recorded misses the rebuilt index now answers at k = 3 (never counted)."""
        return len(
            [
                result
                for result in self.results
                if not result.recorded_at_3 and result.hit_at_3
            ]
        )

    @property
    def passed(self) -> bool:
        """Whether the restore clears :data:`RESTORE_BAR`."""
        return self.restored_rate >= self.bar

    def format_table(self) -> str:
        """The measurement, printed (the test runs with ``-s`` to show it)."""
        lines = [
            "F-7 rebuild fixture — restored hits",
            f"  recorded corpus: {self.recorded.get('corpus', '?')} memories, "
            f"{self.total} recorded questions",
            f"  the original index: hit@1 {self.recorded.get('hit_at_1', '?')}/{self.total}, "
            f"hit@3 {self.recorded.get('hit_at_3', '?')}/{self.total}",
            f"  the rebuilt index:  hit@1 "
            f"{len([r for r in self.results if r.hit_at_1])}/{self.total}, "
            f"hit@3 {len([r for r in self.results if r.hit_at_3])}/{self.total}",
            f"  restored: {self.restored}/{self.recorded_hits} recorded hits = "
            f"{self.restored_rate:.1%} (bar {self.bar:.0%})"
            + (f", plus {self.gained} gained" if self.gained else ""),
        ]
        missed = [
            result
            for result in self.results
            if result.recorded_at_3 and not result.hit_at_3
        ]
        if missed:
            lines.append("  recorded hits NOT restored:")
            for result in missed:
                lines.append(
                    f"    {result.question!r} expected {result.expect!r}, "
                    f"recalled {result.recalled}"
                )
        return "\n".join(lines)


async def restore_report(
    session: Any,
    fixture: RebuildFixture,
    *,
    top_k: int = 3,
    now: datetime | None = None,
    retriever: HybridRetriever | None = None,
    session_ids: Sequence[str] | None = None,
) -> RestoreReport:
    """Score the recorded questions against the index as it stands now.

    The question vectors are the recorded ones and the default scope is the
    fixture's own session ids, so this measures the rebuilt rows — under a
    scratch schema, the only rows there are.
    """
    retriever = retriever or HybridRetriever()
    scope = list(session_ids) if session_ids is not None else fixture.scope
    index = await index_rows(session, scope)
    by_id = {memory.memory_id: memory.key for memory in index}

    results: list[CaseResult] = []
    for case in fixture.cases:
        rows = await retriever.recall(
            session,
            session_id=fixture.session_id,
            query_text=case.question,
            query_vector=case.vector or None,
            top_k=top_k,
            session_ids=fixture.scope,
            now=now,
        )
        recalled = [by_id.get(int(row["id"]), f"<unkeyed:{row['id']}>") for row in rows]
        results.append(
            CaseResult(
                question=case.question,
                expect=case.expect,
                recalled=recalled,
                recorded_at_1=case.recorded_at_1,
                recorded_at_3=case.recorded_at_3,
            )
        )
    return RestoreReport(results=results, recorded=fixture.recorded)


def _as_datetime(value: Any) -> datetime:
    """Interpret *value* as an aware datetime (the fixture stores strings)."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
