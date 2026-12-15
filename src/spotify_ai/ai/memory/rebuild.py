"""F-7 — the semantic index is reconstructible from the raw activity tables.

Principles 4 of the roadmap: *a memory store you cannot rebuild is a memory store
you cannot trust or migrate*.  The index this rebuilds is the pair the app
actually recalls from — ``conversation_memory`` (the text plus its vector) and
the provenance rows in ``app_feedback`` that say where each memory came from —
and the raw material it rebuilds from is exactly the three tables the item names:

=====================  =======================================================
``listening_history``  the play log: what was played, when, for how long
``chat_messages``      the stored chat turns (user question, assistant answer)
``app_feedback``       the explicit taste signals (like / dislike / save /
                       unsave).  ``signal = 'remember'`` rows are the
                       *provenance* of memories, not activity, and are ignored
                       as input
=====================  =======================================================

Three source rules, one per table
---------------------------------
Every rule is deterministic, bounded and pure, so it can be tested without a
database and so a rebuild cannot flood the store:

* **listening** — :data:`LISTENING_RULE`, one memory per calendar month with at
  least :data:`LISTENING_MIN_MONTHLY_PLAYS` plays (17 years of history is at
  most ~204 rows, not 271 676).  This is the table-level form of F-9's
  ``ingest.play_volume``, which fired off a sync summary's own count.
* **chat** — F-9's ``chat.turn_extraction``, reused unchanged: each stored
  (user, assistant) turn is re-read and the same post-turn extraction is
  re-run, then the same "worth remembering" gate
  (:func:`~spotify_ai.ai.memory.write_back.chat_candidate`) decides.
* **feedback** — F-9's ``feedback.explicit_signal``, reused unchanged through
  :func:`~spotify_ai.ai.memory.write_back.worth_remembering_from_feedback`.

Reuse matters more than it looks: a rebuild with its own rules would restore
*a* store, not *the* store.  The two rules that were already written are
imported; only the listening rule is new, because F-9's ingest rule consumed a
run summary that does not exist after the fact.

Idempotency, and what "the index" is
------------------------------------
Each candidate carries a **dedupe key** derived from its source row(s) alone —
``rebuild.listening_month:2025-06``, ``feedback.explicit_signal:8811``,
``chat.turn_extraction:<session>:<assistant message id>:<n>`` — and is recorded
in the provenance row's ``details.dedupe_key``.  A rebuild reads the keys that
are already there and skips them, so running the job twice writes nothing the
second time (:attr:`RebuildReport.already_present`) *and* a rebuild after a
delete re-creates exactly the same rows, because the keys come from the source
tables rather than from the index.

:func:`clear_index` is the deletion half: it removes the memories of a scope and
their provenance rows, and touches nothing else — the raw signals the rebuild
reads are never deleted.  It is scoped on purpose: an agent must not be able to
truncate the owner's store by accident, and the acceptance test proves
"delete the index and rebuild" on the fixture's own scope inside a transaction
it rolls back.  Deleting the whole store (the F-6 move: the service's own
database) is the same operation with every session id in the scope.

``rebuild_job()`` is the headless entry point (``spotify-ai job memory-rebuild``)
and reports **rows in / rows out** per source; see :meth:`RebuildReport.format_report`.

What is not claimed here: the chat rule re-runs an *LLM* extraction, so a
faithful rebuild needs the extractor's model reachable (the default is
``LLMClient``).  A recorded extraction can be injected instead — that is what the
F-7 fixture does — and a turn that was never extracted cannot be invented.
"""

import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text

from spotify_ai.ai.memory.provenance import (
    GLOBAL_SESSION_ID,
    MEMORY_SIGNAL,
    MemorySource,
)
from spotify_ai.ai.memory.write_back import (
    CHAT_RULE,
    FEEDBACK_EXPLICIT_SIGNALS,
    FEEDBACK_RULE,
    Candidate,
    chat_candidate,
    worth_remembering_from_feedback,
)

logger = logging.getLogger(__name__)

__all__ = [
    "CHAT_TURN_RULE",
    "DEDUPE_KEY_DETAIL",
    "FEEDBACK_RULE",
    "LISTENING_CONFIDENCE",
    "LISTENING_MIN_MONTHLY_PLAYS",
    "LISTENING_RULE",
    "MAX_ROWS",
    "REBUILD_SOURCES",
    "SOURCE_BY_RULE",
    "SOURCE_CHAT",
    "SOURCE_FEEDBACK",
    "SOURCE_LISTENING",
    "ChatTurn",
    "FeedbackSignal",
    "LLMTurnExtractor",
    "ListeningMonth",
    "MemoryRebuilder",
    "RebuildReport",
    "TurnExtractor",
    "chat_turn_candidates",
    "clear_index",
    "dedupe_key",
    "derive_candidates",
    "feedback_candidate",
    "listening_month_candidate",
    "pair_turns",
    "rebuild_job",
    "source_for_key",
    "summarise_play_months",
]

# ── the three sources ────────────────────────────────────────────────────────

SOURCE_LISTENING = "listening_history"
SOURCE_CHAT = "chat_messages"
SOURCE_FEEDBACK = "feedback"

#: Every table the rebuild reads, in report order.  Nothing else is an input.
REBUILD_SOURCES: tuple[str, ...] = (SOURCE_LISTENING, SOURCE_CHAT, SOURCE_FEEDBACK)

# ── the listening rule ───────────────────────────────────────────────────────

#: The rule name recorded on a month's memory.
LISTENING_RULE = "rebuild.listening_month"

#: A month with fewer plays than this is a quiet month, not a fact about the
#: listener — the same shape as F-9's ``ingest.play_volume`` bar.
LISTENING_MIN_MONTHLY_PLAYS = 10

#: Counted from our own play log, so high — but below the 0.9 F-9 gives an
#: answer that came from Spotify's own API, because this one is our arithmetic.
LISTENING_CONFIDENCE = 0.8

# ── the reused rules, named here so a report can cite them ───────────────────

#: The chat rule is F-9's, unchanged: the rebuild re-runs the same extraction.
CHAT_TURN_RULE = CHAT_RULE

#: The provenance key under which a dedupe key is stored (``context.details``).
DEDUPE_KEY_DETAIL = "dedupe_key"

#: How many source rows one run reads per table unless told otherwise.  A bound,
#: not a page: a rebuild that silently stopped early must be visible as
#: ``truncated`` in the report rather than as a short store.
MAX_ROWS = 5000


# ── the source rows ──────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ListeningMonth:
    """One calendar month of the play log, summarised."""

    month: datetime
    plays: int
    tracks: int
    last_played: datetime
    artist: str | None = None

    @property
    def key(self) -> str:
        """``rebuild.listening_month:2025-06``."""
        return f"{LISTENING_RULE}:{self.month:%Y-%m}"


@dataclass(frozen=True)
class ChatTurn:
    """One stored (question, answer) pair, identified by its answer's row id."""

    session_id: str
    message_id: int
    question: str
    answer: str
    observed_at: datetime


@dataclass(frozen=True)
class FeedbackSignal:
    """One explicit taste signal, as ``app_feedback`` holds it."""

    row_id: int
    signal: str
    weight: float
    created_at: datetime
    track_id: int | None = None
    track_name: str | None = None
    artist_name: str | None = None

    @property
    def key(self) -> str:
        """``feedback.explicit_signal:8811``."""
        return f"{FEEDBACK_RULE}:{self.row_id}"


# ── the rules ────────────────────────────────────────────────────────────────


def listening_month_candidate(
    month: ListeningMonth, *, session_id: str = GLOBAL_SESSION_ID
) -> Candidate | None:
    """The memory for one month of plays, or ``None`` when it is too quiet.

    Deterministic and pure: the text is a function of the month's counts, so a
    rebuild reproduces it exactly.
    """
    if month.plays < LISTENING_MIN_MONTHLY_PLAYS:
        return None

    played = f"{month.plays} plays across {month.tracks} tracks"
    if month.artist:
        played += f", most often {month.artist}"
    return Candidate(
        source=MemorySource.INGEST,
        memory_type="observation",
        memory_text=f"In {month.month:%B %Y} you logged {played}.",
        confidence=LISTENING_CONFIDENCE,
        rule=LISTENING_RULE,
        note=(
            f"The play log holds {month.plays} plays in "
            f"{month.month:%B %Y}; the count and the most-played artist are "
            "read from listening_history, not recalled from the index."
        ),
        details={
            "month": f"{month.month:%Y-%m}",
            "plays": month.plays,
            "tracks": month.tracks,
            "artist": month.artist,
            DEDUPE_KEY_DETAIL: month.key,
        },
        session_id=session_id,
        observed_at=month.last_played,
    )


def chat_turn_candidates(
    turn: ChatTurn,
    facts: Sequence[Mapping[str, Any]],
    *,
    session_id: str | None = None,
) -> list[Candidate]:
    """The memories one stored turn's extraction justifies, keyed per fact.

    The worth-remembering gate is F-9's ``chat_candidate`` — a rebuild that
    remembered more than the live write-back would is not a rebuild.
    """
    candidates: list[Candidate] = []
    for index, fact in enumerate(facts):
        candidate = chat_candidate(
            str(fact.get("type") or ""),
            str(fact.get("content") or ""),
            question=turn.question,
        )
        if candidate is None:
            continue
        candidates.append(
            replace(
                candidate,
                session_id=session_id or turn.session_id,
                observed_at=turn.observed_at,
                details={
                    **candidate.details,
                    "message_id": turn.message_id,
                    DEDUPE_KEY_DETAIL: (
                        f"{CHAT_TURN_RULE}:{turn.session_id}:{turn.message_id}:{index}"
                    ),
                },
            )
        )
    return candidates


def feedback_candidate(
    signal: FeedbackSignal, *, session_id: str = GLOBAL_SESSION_ID
) -> Candidate | None:
    """The memory one explicit signal justifies, keyed by the signal's row id."""
    candidate = worth_remembering_from_feedback(
        signal.signal,
        signal.weight,
        track_name=signal.track_name,
        artist_name=signal.artist_name,
        track_id=signal.track_id,
    )
    if candidate is None:
        return None
    return replace(
        candidate,
        session_id=session_id,
        observed_at=signal.created_at,
        details={
            **candidate.details,
            "feedback_id": signal.row_id,
            DEDUPE_KEY_DETAIL: signal.key,
        },
    )


def dedupe_key(candidate: Candidate) -> str | None:
    """The candidate's dedupe key, or ``None`` when it carries none."""
    value = candidate.details.get(DEDUPE_KEY_DETAIL)
    return str(value) if value else None


#: Which of the three tables a dedupe key came from, by the rule that made it.
SOURCE_BY_RULE: dict[str, str] = {
    LISTENING_RULE: SOURCE_LISTENING,
    CHAT_TURN_RULE: SOURCE_CHAT,
    FEEDBACK_RULE: SOURCE_FEEDBACK,
}


def source_for_key(key: str) -> str:
    """Which source table a dedupe key came from (``unknown`` when it is not ours)."""
    for rule, source in SOURCE_BY_RULE.items():
        if key.startswith(f"{rule}:"):
            return source
    return "unknown"


#: ``(ChatTurn) -> the facts the extraction found in it``.  Injectable because
#: the real one calls an LLM (see :class:`LLMTurnExtractor`).
TurnExtractor = Callable[[ChatTurn], Awaitable[list[dict[str, Any]]]]


async def derive_candidates(
    months: Sequence[ListeningMonth],
    turns: Sequence[ChatTurn],
    signals: Sequence[FeedbackSignal],
    *,
    extractor: TurnExtractor,
    table_session_id: str = GLOBAL_SESSION_ID,
    errors: list[str] | None = None,
) -> list[Candidate]:
    """Everything the three sources justify, in a fixed order.

    One derivation path for the job *and* for the F-7 fixture harness, so a
    rebuilt corpus and a recorded one cannot drift apart by accident.
    """
    candidates: list[Candidate] = []
    for month in months:
        candidate = listening_month_candidate(month, session_id=table_session_id)
        if candidate is not None:
            candidates.append(candidate)
    for signal in signals:
        candidate = feedback_candidate(signal, session_id=table_session_id)
        if candidate is not None:
            candidates.append(candidate)
    for turn in turns:
        try:
            facts = await extractor(turn)
        except Exception as exc:  # noqa: BLE001 — one bad turn is not a failed rebuild
            logger.exception(
                "Rebuild could not extract chat message %s", turn.message_id
            )
            if errors is not None:
                errors.append(f"chat_messages:{turn.message_id}: {type(exc).__name__}")
            continue
        candidates.extend(chat_turn_candidates(turn, facts))
    return candidates


class LLMTurnExtractor:
    """The default chat extractor: re-run F-9's extraction over a stored turn.

    The prompt, the model call and the parse are the extractor's own
    (:func:`spotify_ai.ai.memory.extractor.extract_facts`) — this only adapts
    the turn shape, so a rebuild cannot drift from what the chat path does.
    """

    def __init__(self, llm: Any = None) -> None:
        self._llm = llm

    async def __call__(self, turn: ChatTurn) -> list[dict[str, Any]]:
        """The facts this turn's (question, answer) pair yields."""
        from spotify_ai.ai.memory.extractor import extract_facts

        return await extract_facts(
            self._llm or _default_llm(), turn.question, turn.answer
        )


def _default_llm() -> Any:
    from spotify_ai.ai.client import LLMClient

    return LLMClient()


# ── the report ───────────────────────────────────────────────────────────────


@dataclass
class RebuildReport:
    """What one rebuild read, derived and wrote — rows in, rows out."""

    rows_in: dict[str, int] = field(default_factory=dict)
    candidates: int = 0
    written: int = 0
    already_present: int = 0
    failed: int = 0
    deleted: int = 0
    turns: int = 0
    plays: int = 0
    truncated: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    dry_run: bool = False

    @property
    def rows_out(self) -> int:
        """Memories this run wrote — the other half of "rows in / rows out"."""
        return self.written

    @property
    def total_in(self) -> int:
        """Source rows read across the three tables.

        Per source, "a row" is what that read returns: one summary row per
        calendar month for ``listening_history`` (the aggregate), the message
        rows for ``chat_messages``, the signal rows for ``feedback``.
        """
        return sum(self.rows_in.values())

    @property
    def status(self) -> str:
        """``error`` when a row failed to write, else ``success``."""
        return "error" if self.errors else "success"

    def as_job_result(self) -> dict[str, Any]:
        """The shape ``LearningScheduler.run_job`` and the CLI expect."""
        return {
            "status": self.status,
            "job": "memory-rebuild",
            "items_processed": self.written,
            "rows_in": dict(self.rows_in),
            "rows_out": self.rows_out,
            "candidates": self.candidates,
            "already_present": self.already_present,
            "failed": self.failed,
            "deleted": self.deleted,
            "turns": self.turns,
            "plays": self.plays,
            "truncated": list(self.truncated),
            "errors": list(self.errors),
            "dry_run": self.dry_run,
        }

    def format_report(self) -> str:
        """The rows-in/rows-out table the item asks the job to report."""
        lines = [
            "F-7 memory rebuild — rows in / rows out",
            f"  rows in: {self.total_in} read = "
            f"listening_history {self.rows_in.get(SOURCE_LISTENING, 0)} months "
            f"({self.plays} plays) · "
            f"chat_messages {self.rows_in.get(SOURCE_CHAT, 0)} rows "
            f"({self.turns} turns) · "
            f"feedback {self.rows_in.get(SOURCE_FEEDBACK, 0)} signals",
            f"  candidates: {self.candidates}",
            f"  rows out: {self.written} written"
            + (
                f", {self.already_present} already present"
                if self.already_present
                else ""
            )
            + (f", {self.failed} failed" if self.failed else ""),
        ]
        if self.deleted:
            lines.append(f"  deleted from the index first: {self.deleted} row(s)")
        if self.dry_run:
            lines.append("  dry run: nothing was written")
        if self.truncated:
            lines.append(
                "  TRUNCATED (read limit hit, the store is not complete): "
                + ", ".join(self.truncated)
            )
        for error in self.errors:
            lines.append(f"  error: {error}")
        return "\n".join(lines)


# ── the job ──────────────────────────────────────────────────────────────────

SessionFactory = Callable[[], Any]


class MemoryRebuilder:
    """Rebuild the memory index from the three activity tables alone.

    Args:
        store: The ``MemoryStore`` memories are written through.  Defaults to
            one over the live session factory and the configured embedder.
        session_factory: Where the *reads* run.  Defaults to the app's
            ``async_session_factory``.  A test passes a factory that hands back
            its own single session, so the test owns the transaction.
        write_back: The F-9 writer that pairs a candidate with its provenance.
            Defaults to one over *store*.
        extractor: How a stored chat turn is turned back into facts.  Defaults
            to :class:`LLMTurnExtractor`.
        table_session_id: The session id table-derived memories are filed under
            (``global`` in production, the same id F-9 uses).
        max_rows: Read limit per source table; a hit is reported as truncated.
    """

    def __init__(
        self,
        *,
        store: Any = None,
        session_factory: SessionFactory | None = None,
        write_back: Any = None,
        extractor: TurnExtractor | None = None,
        table_session_id: str = GLOBAL_SESSION_ID,
        max_rows: int = MAX_ROWS,
    ) -> None:
        if store is None:
            from spotify_ai.ai.memory.store import MemoryStore

            store = MemoryStore(embed_service=_default_embedder())
        self._store = store
        self._session_factory = session_factory or _default_session_factory
        if write_back is None:
            from spotify_ai.ai.memory.write_back import MemoryWriteBack

            write_back = MemoryWriteBack(store)
        self._write_back = write_back
        self._extractor = extractor or LLMTurnExtractor()
        self._table_session_id = table_session_id
        self._max_rows = int(max_rows)

    # ── the run ─────────────────────────────────────────────────────────────

    async def run(
        self,
        *,
        since: datetime | None = None,
        chat_sessions: Sequence[str] | None = None,
        dry_run: bool = False,
    ) -> RebuildReport:
        """Rebuild the index from the three tables and report rows in and out.

        Idempotent: a candidate whose dedupe key is already in the store's
        provenance is counted in ``already_present`` and not written again.

        Args:
            since: Only read activity at or after this moment.  ``None`` (the
                default) reads everything — a rebuild that silently skipped the
                past would not be one.  The limit is ``max_rows`` per table.
            chat_sessions: Restrict the chat source to these sessions, and skip
                dedupe keys outside the same scope.  ``None`` means every
                session.
            dry_run: Derive and report, write nothing.
        """
        report = RebuildReport(dry_run=dry_run)
        async with self._session_factory() as session:
            months, chat_messages, chat_turns, signals, truncated = await self._read(
                session, since, chat_sessions
            )
            report.rows_in = {
                SOURCE_LISTENING: len(months),
                SOURCE_CHAT: len(chat_messages),
                SOURCE_FEEDBACK: len(signals),
            }
            report.turns = len(chat_turns)
            report.plays = sum(month.plays for month in months)
            report.truncated = truncated

            candidates = await derive_candidates(
                months,
                chat_turns,
                signals,
                extractor=self._extractor,
                table_session_id=self._table_session_id,
                errors=report.errors,
            )

            report.candidates = len(candidates)
            existing = await self.existing_keys(
                session,
                session_ids=None
                if chat_sessions is None
                else [self._table_session_id, *chat_sessions],
            )

        for candidate in candidates:
            key = dedupe_key(candidate)
            if key and key in existing:
                report.already_present += 1
                continue
            if dry_run:
                report.written += 1
                continue
            memory_id = await self._write_back.remember(candidate)
            if memory_id is None:
                report.failed += 1
                report.errors.append(f"{candidate.rule}: write failed")
            else:
                report.written += 1
                if key:
                    existing.add(key)

        logger.info(
            "memory.rebuild rows_in=%s candidates=%d written=%d already_present=%d failed=%d",
            report.rows_in,
            report.candidates,
            report.written,
            report.already_present,
            report.failed,
        )
        return report

    async def derive_semantic_candidates(self, session: Any) -> list[Candidate]:
        """Distill Extended History, User Playlists, and Liked Songs into high-signal memories.

        Each source query runs inside a savepoint and degrades cleanly to ``[]`` on
        minimal schemas (such as F-7's 7-table scratch fixture) or empty tables.
        """
        candidates: list[Candidate] = []
        candidates.extend(
            await _consolidate_extended_history(session, self._table_session_id)
        )
        candidates.extend(await _consolidate_playlists(session, self._table_session_id))
        candidates.extend(
            await _consolidate_liked_songs(session, self._table_session_id)
        )
        return candidates

    async def run_semantic_consolidation(
        self,
        *,
        dry_run: bool = False,
        mirror_store: Any = None,
    ) -> RebuildReport:
        """Consolidate all three core listening sources into Postgres and mirror to Hindsight."""
        report = RebuildReport(dry_run=dry_run)
        candidates: list[Candidate] = []
        existing: set[str] = set()
        async with self._session_factory() as session:
            candidates = await self.derive_semantic_candidates(session)
            report.candidates = len(candidates)
            existing = await self.existing_keys(session)
            res = await session.execute(
                text("SELECT memory_text FROM conversation_memory")
            )
            existing_texts = {
                " ".join(str(row[0]).lower().split())
                for row in res.fetchall()
                if row[0]
            }

        written_payloads: list[dict[str, Any]] = []
        for candidate in candidates:
            key = dedupe_key(candidate)
            norm_text = " ".join(candidate.memory_text.lower().split())
            if (key and key in existing) or norm_text in existing_texts:
                report.already_present += 1
                continue
            if dry_run:
                report.written += 1
                continue
            memory_id = await self._write_back.remember(candidate)
            if memory_id is None:
                report.failed += 1
                report.errors.append(f"{candidate.rule}: write failed")
            else:
                report.written += 1
                if key:
                    existing.add(key)
                existing_texts.add(norm_text)
                written_payloads.append(
                    {
                        "id": memory_id,
                        "session_id": candidate.session_id,
                        "memory_type": candidate.memory_type,
                        "memory_text": candidate.memory_text,
                        "topic": candidate.rule,
                    }
                )

        if not dry_run and mirror_store is not None and written_payloads:
            mirror_fn = getattr(mirror_store, "mirror_batch", None)
            if callable(mirror_fn):
                await mirror_fn(written_payloads)

        return report

    # ── reads ───────────────────────────────────────────────────────────────

    async def _read(
        self,
        session: Any,
        since: datetime | None,
        chat_sessions: Sequence[str] | None,
    ) -> tuple[
        list[ListeningMonth],
        list[dict[str, Any]],
        list[ChatTurn],
        list[FeedbackSignal],
        list[str],
    ]:
        """Read the three tables, and say which reads hit their limit.

        Returns ``(months, chat_rows, turns, signals, truncated)``: the chat
        rows are returned as well as the turns paired from them, because the
        report counts both.
        """
        months = await self.play_months(session, since=since)
        rows = await self.chat_rows(session, since=since, chat_sessions=chat_sessions)
        turns = pair_turns(rows)
        signals = await self.feedback_rows(session, since=since)

        truncated: list[str] = []
        if len(months) >= self._max_rows:
            truncated.append(SOURCE_LISTENING)
        if len(rows) >= self._max_rows:
            truncated.append(SOURCE_CHAT)
        if len(signals) >= self._max_rows:
            truncated.append(SOURCE_FEEDBACK)
        return months, rows, turns, signals, truncated

    async def play_months(
        self, session: Any, *, since: datetime | None = None
    ) -> list[ListeningMonth]:
        """One summary row per calendar month of the play log, with its top artist."""
        window = "AND lh.ts >= :since" if since else ""
        params: dict[str, Any] = {
            "min_plays": LISTENING_MIN_MONTHLY_PLAYS,
            "limit": self._max_rows,
        }
        if since:
            params["since"] = since
        result = await session.execute(
            text(
                f"""
                WITH months AS (
                    SELECT date_trunc('month', lh.ts) AS month,
                           count(*) AS plays,
                           count(DISTINCT lh.track_id) AS tracks,
                           max(lh.ts) AS last_played
                    FROM listening_history lh
                    WHERE true {window}
                    GROUP BY 1
                    HAVING count(*) >= :min_plays
                ),
                ranked AS (
                    SELECT date_trunc('month', lh.ts) AS month,
                           ar.name AS artist,
                           count(*) AS plays,
                           row_number() OVER (
                               PARTITION BY date_trunc('month', lh.ts)
                               ORDER BY count(*) DESC, ar.name
                           ) AS rank
                    FROM listening_history lh
                    JOIN tracks t ON t.id = lh.track_id
                    LEFT JOIN artists ar ON ar.id = t.artist_id
                    WHERE ar.name IS NOT NULL {window}
                    GROUP BY 1, 2
                )
                SELECT m.month, m.plays, m.tracks, m.last_played, r.artist
                FROM months m
                LEFT JOIN ranked r ON r.month = m.month AND r.rank = 1
                ORDER BY m.month
                LIMIT :limit
                """
            ),
            params,
        )
        return [
            ListeningMonth(
                month=row[0],
                plays=int(row[1]),
                tracks=int(row[2]),
                last_played=row[3],
                artist=row[4],
            )
            for row in result.fetchall()
        ]

    async def chat_rows(
        self,
        session: Any,
        *,
        since: datetime | None = None,
        chat_sessions: Sequence[str] | None = None,
    ) -> list[dict[str, Any]]:
        """The stored turns' messages, oldest first, per session."""
        clauses = ["role IN ('user', 'assistant')"]
        params: dict[str, Any] = {"limit": self._max_rows}
        if since:
            clauses.append("created_at >= :since")
            params["since"] = since
        if chat_sessions is not None:
            clauses.append("session_id = ANY(:sessions)")
            params["sessions"] = list(chat_sessions)
        result = await session.execute(
            text(
                "SELECT id, session_id, role, content, created_at FROM chat_messages "
                "WHERE "
                + " AND ".join(clauses)
                + " ORDER BY session_id, id LIMIT :limit"
            ),
            params,
        )
        return [dict(row._mapping) for row in result.fetchall()]

    async def feedback_rows(
        self, session: Any, *, since: datetime | None = None
    ) -> list[FeedbackSignal]:
        """The explicit taste signals — every row that is *activity*, not provenance.

        ``signal = 'remember'`` rows are the index's own provenance and are
        excluded by the signal filter, which is the F-9 rulebook's own list.
        """
        window = "AND f.created_at >= :since" if since else ""
        params: dict[str, Any] = {
            "signals": sorted(FEEDBACK_EXPLICIT_SIGNALS),
            "limit": self._max_rows,
        }
        if since:
            params["since"] = since
        result = await session.execute(
            text(
                f"""
                SELECT f.id, f.signal, f.weight, f.created_at,
                       f.track_id, t.name AS track_name, ar.name AS artist_name
                FROM app_feedback f
                JOIN tracks t ON t.id = f.track_id
                LEFT JOIN artists ar ON ar.id = t.artist_id
                WHERE f.signal = ANY(:signals)
                  AND f.track_id IS NOT NULL
                  {window}
                ORDER BY f.created_at ASC, f.id ASC
                LIMIT :limit
                """
            ),
            params,
        )
        return [
            FeedbackSignal(
                row_id=int(row[0]),
                signal=str(row[1]),
                weight=float(row[2]),
                created_at=row[3],
                track_id=int(row[4]) if row[4] is not None else None,
                track_name=row[5],
                artist_name=row[6],
            )
            for row in result.fetchall()
        ]

    # ── the keys that are already there ─────────────────────────────────────

    async def existing_keys(
        self, session: Any, *, session_ids: Sequence[str] | None = None
    ) -> set[str]:
        """Dedupe keys already recorded in the store's provenance rows.

        This is what makes a second run a no-op *and* what keeps a partial
        rebuild from duplicating the memories it did not have to restore.
        """
        if session_ids is None:
            result = await session.execute(
                text(
                    """
                    SELECT context->'details'->>'dedupe_key'
                    FROM app_feedback
                    WHERE signal = :signal
                      AND context->'details'->>'dedupe_key' IS NOT NULL
                    LIMIT :limit
                    """
                ),
                {"signal": MEMORY_SIGNAL, "limit": self._max_rows},
            )
        else:
            result = await session.execute(
                text(
                    """
                    SELECT context->'details'->>'dedupe_key'
                    FROM app_feedback
                    WHERE signal = :signal
                      AND context->'details'->>'dedupe_key' IS NOT NULL
                      AND context->>'session_id' = ANY(:sids)
                    LIMIT :limit
                    """
                ),
                {
                    "signal": MEMORY_SIGNAL,
                    "sids": list(session_ids),
                    "limit": self._max_rows,
                },
            )
        return {key for (key,) in result.fetchall() if key}


# ── deletion, the other half of "delete it and rebuild" ──────────────────────


async def clear_index(session: Any, session_ids: Sequence[str] | None = None) -> int:
    """Delete the index: the memories and their provenance rows — and nothing else.

    Only derived rows go: ``signal = 'remember'`` provenance rows and the
    ``conversation_memory`` rows.  The raw activity a rebuild reads (plays, chat
    turns, explicit signals) is never touched — that is the whole point of the
    item, and it is asserted.

    Args:
        session: An ``AsyncSession`` or connection.  Nothing is committed here.
        session_ids: The scope.  ``None`` deletes the *whole* store, which is
            what "delete the index and rebuild it" means — and which is only
            safe when the connection is looking at the index you mean (the F-7
            acceptance test runs it against the fixture's own schema).  Pass a
            list to clear one scope of a store you share.

    Returns:
        How many rows were deleted (memories plus provenance rows).
    """
    where = "" if session_ids is None else " AND session_id = ANY(:sids)"
    provenance_where = (
        "" if session_ids is None else " AND context->>'session_id' = ANY(:sids)"
    )
    params: dict[str, Any] = {}
    if session_ids is not None:
        params["sids"] = list(session_ids)

    memories = await session.execute(
        text(f"DELETE FROM conversation_memory WHERE true{where}"), params
    )
    provenance = await session.execute(
        text(f"DELETE FROM app_feedback WHERE signal = :signal{provenance_where}"),
        {**params, "signal": MEMORY_SIGNAL},
    )
    deleted = int(memories.rowcount or 0) + int(provenance.rowcount or 0)
    logger.info(
        "memory.rebuild clear_index sessions=%s deleted=%d", session_ids, deleted
    )
    return deleted


def summarise_play_months(rows: Sequence[Mapping[str, Any]]) -> list[ListeningMonth]:
    """Group play rows into months, in memory — the pure half of the read.

    Used by the fixture harness and by tests: the SQL above is the production
    path, this is the same arithmetic without a database.
    """
    buckets: dict[datetime, dict[str, Any]] = {}
    artists: dict[datetime, dict[str, int]] = {}
    for row in rows:
        ts = _as_datetime(row.get("ts"))
        if ts is None:
            continue
        month = ts.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        bucket = buckets.setdefault(month, {"plays": 0, "tracks": set(), "last": ts})
        bucket["plays"] += 1
        if row.get("track_id") is not None:
            bucket["tracks"].add(int(row["track_id"]))
        bucket["last"] = max(bucket["last"], ts)
        artist = row.get("artist_name")
        if artist:
            artists.setdefault(month, {})
            artists[month][str(artist)] = artists[month].get(str(artist), 0) + 1

    out: list[ListeningMonth] = []
    for month in sorted(buckets):
        bucket = buckets[month]
        top = artists.get(month)
        best = (
            min(top.items(), key=lambda item: (-item[1], item[0]))[0] if top else None
        )
        out.append(
            ListeningMonth(
                month=month,
                plays=int(bucket["plays"]),
                tracks=len(bucket["tracks"]),
                last_played=bucket["last"],
                artist=best,
            )
        )
    return out


def pair_turns(rows: Sequence[Mapping[str, Any]]) -> list[ChatTurn]:
    """Pair each user message with the assistant message that answered it.

    The pairing is positional within a session and resets after each answer,
    which is what the stored conversation looks like: a question, its answer,
    the next question.  A turn that was never answered produces no candidate —
    there is no extraction without an answer, and inventing one is not a rebuild.
    """
    turns: list[ChatTurn] = []
    pending: dict[str, Mapping[str, Any]] = {}
    for row in rows:
        session_id = str(row.get("session_id") or "")
        role = str(row.get("role") or "")
        if role == "user":
            pending[session_id] = row
            continue
        if role != "assistant":
            continue
        question = pending.pop(session_id, None)
        if question is None:
            continue
        observed = _as_datetime(row.get("created_at")) or datetime.now(UTC)
        turns.append(
            ChatTurn(
                session_id=session_id,
                message_id=int(row.get("id") or 0),
                question=str(question.get("content") or ""),
                answer=str(row.get("content") or ""),
                observed_at=observed,
            )
        )
    return turns


# ── the headless job ─────────────────────────────────────────────────────────


async def rebuild_job(
    *,
    since: datetime | None = None,
    chat_sessions: Sequence[str] | None = None,
    rebuilder: MemoryRebuilder | None = None,
) -> dict[str, Any]:
    """Run the rebuild once and return the job result (rows in / rows out)."""
    rebuilder = rebuilder or MemoryRebuilder()
    report = await rebuilder.run(since=since, chat_sessions=chat_sessions)
    print(report.format_report())  # noqa: T201 — the job's log *is* its report
    return report.as_job_result()


# ── helpers ──────────────────────────────────────────────────────────────────


def _as_datetime(value: Any) -> datetime | None:
    """Interpret *value* as an aware datetime, or ``None``."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return None


def _default_session_factory() -> Any:
    from spotify_ai.db.session import async_session_factory

    return async_session_factory()


def _default_embedder() -> Any:
    from spotify_ai.ai.embedding import EmbeddingService

    return EmbeddingService()


# ── 3-source holistic semantic consolidators ──────────────────────────────────


async def _safe_fetchall(session: Any, sql: str) -> list[Any]:
    """Execute *sql* inside a savepoint so missing optional tables never abort."""
    try:
        async with session.begin_nested():
            res = await session.execute(text(sql))
            return list(res.fetchall())
    except Exception:  # noqa: BLE001
        return []


def _semantic_candidate(
    *,
    session_id: str,
    rule: str,
    key_suffix: str,
    memory_type: str,
    memory_text: str,
    confidence: float,
    note: str,
    now: datetime,
    details: dict[str, Any] | None = None,
) -> Candidate:
    full_details = {**(details or {}), DEDUPE_KEY_DETAIL: f"{rule}:{key_suffix}"}
    return Candidate(
        source=MemorySource.INGEST,
        memory_type=memory_type,
        memory_text=memory_text,
        confidence=confidence,
        rule=rule,
        note=note,
        details=full_details,
        session_id=session_id,
        observed_at=now,
    )


async def _consolidate_extended_history(
    session: Any, session_id: str
) -> list[Candidate]:
    """Distill Extended Listening History into core artists, eras, clock, loyalty & seasons."""
    now = datetime.now(UTC)
    out: list[Candidate] = []

    span_rows = await _safe_fetchall(
        session,
        """
        SELECT count(*) AS plays,
               count(DISTINCT lh.track_id) AS tracks,
               min(lh.ts) AS first_ts,
               max(lh.ts) AS last_ts,
               round(sum(COALESCE(lh.ms_played, 0)) / 3600000.0) AS hours
        FROM listening_history lh
        """,
    )
    if span_rows and int(span_rows[0][0] or 0) > 0:
        plays, n_tracks, first_ts, last_ts, hours = span_rows[0]
        first_y = first_ts.year if hasattr(first_ts, "year") else str(first_ts)[:4]
        last_y = last_ts.year if hasattr(last_ts, "year") else str(last_ts)[:4]
        top_artists = await _safe_fetchall(
            session,
            """
            SELECT ar.name, count(*) AS plays,
                   round(sum(COALESCE(lh.ms_played, 0)) / 3600000.0) AS hrs
            FROM listening_history lh
            JOIN tracks t ON t.id = lh.track_id
            JOIN artists ar ON ar.id = t.artist_id
            WHERE ar.name IS NOT NULL AND ar.name <> 'Unknown Artist'
            GROUP BY ar.name
            ORDER BY plays DESC
            LIMIT 8
            """,
        )
        artist_str = ", ".join(
            f"{name} ({int(p):,} plays / {int(h or 0)}h)"
            for name, p, h in top_artists[:6]
        )
        text_summary = (
            f"Extended listening history timeline spans {first_y}–{last_y} with "
            f"{int(plays):,} total plays (~{int(hours or 0):,} hours across {int(n_tracks):,} distinct tracks). "
            + (f"Core all-time anchor artists: {artist_str}." if artist_str else "")
        )
        out.append(
            _semantic_candidate(
                session_id=session_id,
                rule="semantic.history.core",
                key_suffix="all_time_pillars",
                memory_type="preference",
                memory_text=text_summary,
                confidence=0.92,
                note="Aggregated lifetime span and top anchor artists from extended listening_history.",
                now=now,
            )
        )

    # Era arcs by 3-year blocks / distinct active years
    era_rows = await _safe_fetchall(
        session,
        """
        WITH yr_art AS (
            SELECT extract(year FROM lh.ts)::int AS yr,
                   ar.name AS artist,
                   count(*) AS plays,
                   row_number() OVER (
                       PARTITION BY extract(year FROM lh.ts)::int
                       ORDER BY count(*) DESC, ar.name
                   ) AS rn
            FROM listening_history lh
            JOIN tracks t ON t.id = lh.track_id
            JOIN artists ar ON ar.id = t.artist_id
            WHERE ar.name IS NOT NULL AND ar.name <> 'Unknown Artist'
            GROUP BY 1, 2
        ),
        yr_tot AS (
            SELECT extract(year FROM ts)::int AS yr, count(*) AS total_plays
            FROM listening_history
            GROUP BY 1
        )
        SELECT yt.yr, yt.total_plays,
               string_agg(ya.artist || ' (' || ya.plays || ')', ', ' ORDER BY ya.rn) AS top_artists
        FROM yr_tot yt
        LEFT JOIN yr_art ya ON ya.yr = yt.yr AND ya.rn <= 3
        WHERE yt.total_plays >= 20
        GROUP BY yt.yr, yt.total_plays
        ORDER BY yt.yr DESC
        LIMIT 12
        """,
    )
    if era_rows:
        # Group recent/notable years into concise chunks of 3 years each so queries on any year/era hit cleanly
        for i in range(0, len(era_rows), 3):
            chunk = era_rows[i : i + 3]
            yrs = [str(int(r[0])) for r in chunk]
            era_desc = "; ".join(
                f"{int(yr)} ({int(tp):,} plays — {tops})"
                for yr, tp, tops in chunk
                if tops
            )
            if era_desc:
                out.append(
                    _semantic_candidate(
                        session_id=session_id,
                        rule="semantic.history.era",
                        key_suffix=f"era_{'_'.join(yrs)}",
                        memory_type="observation",
                        memory_text=f"Listening era arc ({', '.join(yrs)}): {era_desc}.",
                        confidence=0.88,
                        note=f"Yearly top-artist era digest for {', '.join(yrs)}.",
                        now=now,
                    )
                )

    # Listening clock & weekend vs weekday habits
    clock_rows = await _safe_fetchall(
        session,
        """
        SELECT CASE
                 WHEN extract(hour FROM ts) BETWEEN 0 AND 5 THEN 'Late-night (00-05)'
                 WHEN extract(hour FROM ts) BETWEEN 6 AND 11 THEN 'Morning (06-11)'
                 WHEN extract(hour FROM ts) BETWEEN 12 AND 17 THEN 'Afternoon (12-17)'
                 ELSE 'Evening (18-23)'
               END AS slot,
               count(*) AS plays
        FROM listening_history
        GROUP BY 1
        ORDER BY plays DESC
        """,
    )
    if clock_rows:
        total_clock = sum(int(r[1]) for r in clock_rows) or 1
        clock_desc = ", ".join(
            f"{slot}: {100.0 * int(cnt) / total_clock:.0f}%" for slot, cnt in clock_rows
        )
        out.append(
            _semantic_candidate(
                session_id=session_id,
                rule="semantic.history.clock",
                key_suffix="daily_rhythm",
                memory_type="observation",
                memory_text=f"Listening clock habits across the day: {clock_desc}.",
                confidence=0.85,
                note="Time-of-day distribution computed across listening_history.",
                now=now,
            )
        )

    # Repeat-vs-skip loyalty signals
    repeat_rows = await _safe_fetchall(
        session,
        """
        SELECT t.name, ar.name AS artist,
               count(*) AS plays,
               avg(CASE WHEN lh.skipped IS TRUE THEN 1.0 ELSE 0.0 END) AS skip_rate
        FROM listening_history lh
        JOIN tracks t ON t.id = lh.track_id
        JOIN artists ar ON ar.id = t.artist_id
        GROUP BY t.id, t.name, ar.name
        HAVING count(*) >= 10 AND avg(CASE WHEN lh.skipped IS TRUE THEN 1.0 ELSE 0.0 END) <= 0.15
        ORDER BY plays DESC
        LIMIT 8
        """,
    )
    if repeat_rows:
        rep_str = ", ".join(
            f"{trk} by {art} ({int(pl)} plays, {100 * (1 - float(sr)):.0f}% completion)"
            for trk, art, pl, sr in repeat_rows[:6]
        )
        out.append(
            _semantic_candidate(
                session_id=session_id,
                rule="semantic.history.loyalty",
                key_suffix="repeat_favorites",
                memory_type="preference",
                memory_text=f"High-completion repeat favorites with low skip rates: {rep_str}.",
                confidence=0.90,
                note="Tracks with high play count and <=15% skip rate from extended history.",
                now=now,
            )
        )

    # Seasonal listening shifts
    season_rows = await _safe_fetchall(
        session,
        """
        WITH s_art AS (
            SELECT CASE
                     WHEN extract(month FROM lh.ts) IN (12, 1, 2) THEN 'Winter'
                     WHEN extract(month FROM lh.ts) IN (3, 4, 5) THEN 'Spring'
                     WHEN extract(month FROM lh.ts) IN (6, 7, 8) THEN 'Summer'
                     ELSE 'Autumn'
                   END AS season,
                   ar.name AS artist,
                   count(*) AS plays,
                   row_number() OVER (
                       PARTITION BY CASE
                         WHEN extract(month FROM lh.ts) IN (12, 1, 2) THEN 'Winter'
                         WHEN extract(month FROM lh.ts) IN (3, 4, 5) THEN 'Spring'
                         WHEN extract(month FROM lh.ts) IN (6, 7, 8) THEN 'Summer'
                         ELSE 'Autumn'
                       END
                       ORDER BY count(*) DESC
                   ) AS rn
            FROM listening_history lh
            JOIN tracks t ON t.id = lh.track_id
            JOIN artists ar ON ar.id = t.artist_id
            WHERE ar.name IS NOT NULL AND ar.name <> 'Unknown Artist'
            GROUP BY 1, 2
        )
        SELECT season, string_agg(artist, ', ' ORDER BY rn)
        FROM s_art
        WHERE rn <= 3
        GROUP BY season
        """,
    )
    if season_rows:
        s_str = "; ".join(f"{season}: {arts}" for season, arts in season_rows if arts)
        if s_str:
            out.append(
                _semantic_candidate(
                    session_id=session_id,
                    rule="semantic.history.seasons",
                    key_suffix="seasonal_shifts",
                    memory_type="observation",
                    memory_text=f"Seasonal listening shifts across extended history: {s_str}.",
                    confidence=0.84,
                    note="Top artists per meteorological season in listening_history.",
                    now=now,
                )
            )
    return out


async def _consolidate_playlists(session: Any, session_id: str) -> list[Candidate]:
    """Distill User Playlists and curatorship patterns into semantic memories."""
    now = datetime.now(UTC)
    out: list[Candidate] = []

    overview = await _safe_fetchall(
        session,
        "SELECT count(*), COALESCE(sum(track_count), 0) FROM user_playlists",
    )
    if not overview or int(overview[0][0] or 0) == 0:
        return out

    pl_count, total_tracks = int(overview[0][0]), int(overview[0][1] or 0)
    top_pls = await _safe_fetchall(
        session,
        """
        SELECT up.id, up.name, up.track_count
        FROM user_playlists up
        ORDER BY up.track_count DESC, up.name ASC
        LIMIT 8
        """,
    )
    pl_names = ", ".join(f"{name} ({int(cnt)} tracks)" for _, name, cnt in top_pls[:6])
    out.append(
        _semantic_candidate(
            session_id=session_id,
            rule="semantic.playlists.overview",
            key_suffix="curatorship",
            memory_type="observation",
            memory_text=(
                f"Playlist curatorship spans {pl_count} curated playlists totaling "
                f"{total_tracks:,} playlist track entries; largest collections include {pl_names}."
            ),
            confidence=0.90,
            note="Curated playlist portfolio overview from user_playlists.",
            now=now,
        )
    )

    cross_artists = await _safe_fetchall(
        session,
        """
        SELECT ar.name, count(DISTINCT pt.playlist_id) AS pl_cnt, count(*) AS appearances
        FROM playlist_tracks pt
        JOIN tracks t ON t.id = pt.track_id
        JOIN artists ar ON ar.id = t.artist_id
        WHERE ar.name IS NOT NULL AND ar.name <> 'Unknown Artist'
        GROUP BY ar.name
        HAVING count(DISTINCT pt.playlist_id) >= 3
        ORDER BY pl_cnt DESC, appearances DESC
        LIMIT 8
        """,
    )
    if cross_artists:
        ca_str = ", ".join(
            f"{name} ({int(pc)} playlists)" for name, pc, _ in cross_artists
        )
        out.append(
            _semantic_candidate(
                session_id=session_id,
                rule="semantic.playlists.anchors",
                key_suffix="cross_playlist_artists",
                memory_type="preference",
                memory_text=f"Recurring playlist curatorship anchors appearing across multiple playlists: {ca_str}.",
                confidence=0.89,
                note="Artists appearing across the greatest number of distinct curated playlists.",
                now=now,
            )
        )

    for pl_id, pl_name, pl_tracks in top_pls[:5]:
        pl_arts = await _safe_fetchall(
            session,
            f"""
            SELECT ar.name, count(*) AS c
            FROM playlist_tracks pt
            JOIN tracks t ON t.id = pt.track_id
            JOIN artists ar ON ar.id = t.artist_id
            WHERE pt.playlist_id = {int(pl_id)} AND ar.name IS NOT NULL
            GROUP BY ar.name
            ORDER BY c DESC
            LIMIT 5
            """,
        )
        if pl_arts:
            arts = ", ".join(f"{a} ({int(c)})" for a, c in pl_arts)
            out.append(
                _semantic_candidate(
                    session_id=session_id,
                    rule="semantic.playlists.theme",
                    key_suffix=f"pl_{int(pl_id)}",
                    memory_type="preference",
                    memory_text=(
                        f"Curated playlist '{pl_name}' ({int(pl_tracks)} tracks) features core artists: {arts}."
                    ),
                    confidence=0.86,
                    note=f"Per-playlist artist theme extracted for playlist id={pl_id}.",
                    now=now,
                )
            )
    return out


async def _consolidate_liked_songs(session: Any, session_id: str) -> list[Candidate]:
    """Distill Liked Songs into permanent artist, genre, and sonic anchor memories."""
    now = datetime.now(UTC)
    out: list[Candidate] = []

    liked_cnt_rows = await _safe_fetchall(session, "SELECT count(*) FROM saved_tracks")
    if not liked_cnt_rows or int(liked_cnt_rows[0][0] or 0) == 0:
        return out
    liked_total = int(liked_cnt_rows[0][0])

    top_liked_artists = await _safe_fetchall(
        session,
        """
        SELECT ar.name, count(*) AS cnt
        FROM saved_tracks st
        JOIN tracks t ON t.id = st.track_id
        JOIN artists ar ON ar.id = t.artist_id
        WHERE ar.name IS NOT NULL AND ar.name <> 'Unknown Artist'
        GROUP BY ar.name
        ORDER BY cnt DESC
        LIMIT 10
        """,
    )
    if top_liked_artists:
        la_str = ", ".join(
            f"{name} ({int(cnt)})" for name, cnt in top_liked_artists[:8]
        )
        out.append(
            _semantic_candidate(
                session_id=session_id,
                rule="semantic.likes.artists",
                key_suffix="permanent_anchors",
                memory_type="preference",
                memory_text=(
                    f"Liked Songs library holds {liked_total:,} permanent saved tracks anchored by artists: {la_str}."
                ),
                confidence=0.94,
                note="High-confidence permanent favorite artists derived from saved_tracks.",
                now=now,
            )
        )

    genre_rows = await _safe_fetchall(
        session,
        """
        SELECT g.genre, count(*) AS cnt
        FROM saved_tracks st
        JOIN tracks t ON t.id = st.track_id
        JOIN artists ar ON ar.id = t.artist_id
        CROSS JOIN LATERAL jsonb_array_elements_text(COALESCE(ar.genres, '[]'::jsonb)) AS g(genre)
        GROUP BY g.genre
        ORDER BY cnt DESC
        LIMIT 10
        """,
    )
    if genre_rows:
        g_str = ", ".join(f"{g} ({int(c)})" for g, c in genre_rows[:8])
        out.append(
            _semantic_candidate(
                session_id=session_id,
                rule="semantic.likes.genres",
                key_suffix="liked_genres",
                memory_type="preference",
                memory_text=f"Dominant genres across Liked Songs catalog: {g_str}.",
                confidence=0.90,
                note="Artist genre distribution across saved_tracks.",
                now=now,
            )
        )

    feature_rows = await _safe_fetchall(
        session,
        """
        SELECT count(*) AS n,
               round(avg(tf.energy)::numeric, 2),
               round(avg(tf.valence)::numeric, 2),
               round(avg(tf.danceability)::numeric, 2),
               round(avg(tf.acousticness)::numeric, 2),
               round(avg(tf.tempo)::numeric, 0)
        FROM saved_tracks st
        JOIN track_features tf ON tf.track_id = st.track_id
        """,
    )
    if feature_rows and int(feature_rows[0][0] or 0) > 0:
        cnt, en, val, dan, aco, tmp = feature_rows[0]
        out.append(
            _semantic_candidate(
                session_id=session_id,
                rule="semantic.likes.sound",
                key_suffix="audio_profile",
                memory_type="observation",
                memory_text=(
                    f"Sonic profile across {int(cnt):,} Liked Songs: energy {en}, valence {val}, "
                    f"danceability {dan}, acousticness {aco}, average tempo ~{tmp} BPM."
                ),
                confidence=0.87,
                note="Mean audio features across Liked Songs.",
                now=now,
            )
        )
    return out
