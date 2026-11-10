"""Provenance — where a memory came from, and how much it is trusted.

Roadmap **F-9** requires that every memory written back from real activity
carries ``source``, ``observed_at`` and ``confidence``.  A memory store you
cannot date or attribute is a memory store you cannot check, so the three
fields are not optional metadata here: :class:`MemoryProvenance` refuses to be
constructed without all of them, and :meth:`MemoryStore.store_memory` refuses to
write a memory without one (``tests/test_memory_write_back.py`` asserts both).

Where the triple is stored, and why it is not three new columns
---------------------------------------------------------------
The obvious home is three columns on ``conversation_memory``.  They cannot be
added from here: a schema change to the live database is the owner's, not an
agent's, and a migration that live has not applied yet makes a from-scratch
rebuild disagree with live — which is exactly the drift ``KI-023``'s
rebuild-parity guard fails on.  This project already has the precedent for the
honest alternative: state the app needs lives in an existing table
(``sync_state`` carries the theme choice, the onboarding dismissal and the
retirement flags) rather than forcing a migration that cannot be run.

So provenance is stored in ``app_feedback``, the table the app already keeps for
*evidence observed from real activity* — and whose columns literally are the
triple the item asks for:

===============================  ==========================================
``app_feedback.source``          the provenance ``source`` (chat | ingest |
                                 enrichment | feedback)
``app_feedback.created_at``      ``observed_at``, set explicitly, never
                                 defaulted
``app_feedback.weight``          ``confidence`` in [0, 1]
===============================  ==========================================

The row is written **in the same transaction as the memory it describes**, so a
memory row and its provenance row commit together or not at all.
``app_feedback.context`` carries the machine-readable rest of the record
(``memory_id``, ``memory_type``, ``observed_at``, ``confidence``, ``rule``,
``session_id``) so a single row is self-describing, and ``note`` carries the
plain sentence naming the rule that decided this memory was worth keeping.

The write-back rows are deliberately inert in the learning engine: they set
``signal = 'remember'`` (no entry in ``FeedbackService.SIGNAL_WEIGHTS``) and no
``track_id``, so the taste engine's feedback boost
(``SUM(CASE WHEN signal = ANY(:positive/negative) …)`` grouped by ``track_id
IS NOT NULL``) contributes exactly ``0`` for them.
``tests/test_memory_write_back.py::TestProvenanceRowsAreInertInTheLearningEngine``
asserts that against the real SQL.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

__all__ = [
    "GLOBAL_SESSION_ID",
    "MEMORY_SIGNAL",
    "MemoryProvenance",
    "MemorySource",
    "ProvenanceError",
    "SYNTHESIS_SOURCE",
    "insert_provenance",
    "missing_provenance",
    "provenance_for",
    "provenance_rows",
]

#: ``app_feedback.signal`` value that marks a provenance row.  Not a taste
#: signal: it is never in ``SIGNAL_WEIGHTS`` and always carries no ``track_id``.
MEMORY_SIGNAL = "remember"

#: The session a memory is filed under when it was observed outside a chat —
#: an ingest run, an enrichment pass, a feedback signal.  Recall treats it as
#: every session's memory (see :mod:`spotify_ai.ai.memory.store`), because a
#: fact learned from the owner's own listening is not the property of one turn.
GLOBAL_SESSION_ID = "global"

#: ``app_feedback.context`` key holding the kind of record this is.
CONTEXT_KIND = "memory_writeback"


class MemorySource(StrEnum):
    """Which real activity a memory was written back from."""

    CHAT = "chat"
    INGEST = "ingest"
    ENRICHMENT = "enrichment"
    FEEDBACK = "feedback"


#: The source string for batch/hindsight synthesis insights
SYNTHESIS_SOURCE = "synthesis"


class ProvenanceError(ValueError):
    """A memory was about to be written without complete provenance.

    Raised by :class:`MemoryProvenance` on a missing or malformed field and by
    ``MemoryStore.store_memory`` when no provenance is given at all.
    """


@dataclass(frozen=True)
class MemoryProvenance:
    """Where one memory came from: which source, observed when, trusted how far.

    Attributes:
        source: The activity that produced the memory.
        observed_at: The moment the activity happened (timezone-aware).  This is
            not the row's write time: a batched write-back runs later than the
            signal it remembers, and the two must not be confused.
        confidence: How much the memory is trusted, in [0, 1].
        rule: The name of the "worth remembering" rule that fired, e.g.
            ``chat.turn_extraction``.  A rule name is required — "something
            remembered it" is not provenance.
        note: The rule in one human sentence, stored on the row.
        details: Any further provenance (counts, ids, model names).
    """

    source: MemorySource
    observed_at: datetime
    confidence: float
    rule: str
    note: str = ""
    details: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Refuse anything that is not a complete, checkable provenance."""
        if not isinstance(self.source, MemorySource):
            if str(self.source) == SYNTHESIS_SOURCE:
                object.__setattr__(self, "source", SYNTHESIS_SOURCE)
            else:
                try:
                    object.__setattr__(self, "source", MemorySource(self.source))
                except ValueError as exc:
                    known = ", ".join(sorted(m.value for m in MemorySource))
                    raise ProvenanceError(
                        f"unknown memory source {self.source!r} (expected one of {known})"
                    ) from exc

        if not isinstance(self.observed_at, datetime):
            raise ProvenanceError(
                f"observed_at must be a datetime, got {type(self.observed_at).__name__}"
            )
        if self.observed_at.tzinfo is None or self.observed_at.utcoffset() is None:
            raise ProvenanceError(
                "observed_at must be timezone-aware — a memory you cannot place in "
                "time cannot be checked"
            )

        if isinstance(self.confidence, bool) or not isinstance(
            self.confidence, (int, float)
        ):
            raise ProvenanceError(
                f"confidence must be a number, got {type(self.confidence).__name__}"
            )
        if not math.isfinite(float(self.confidence)):
            raise ProvenanceError(f"confidence must be finite, got {self.confidence!r}")
        if not 0.0 <= float(self.confidence) <= 1.0:
            raise ProvenanceError(
                f"confidence must be within [0, 1], got {self.confidence!r}"
            )

        if not (self.rule or "").strip():
            raise ProvenanceError(
                "rule must name the worth-remembering rule that fired — an "
                "unattributed memory is not provenance"
            )

    # ── serialisation ───────────────────────────────────────────────────────

    def context(
        self, memory_id: int, memory_type: str, session_id: str
    ) -> dict[str, Any]:
        """The full record as stored in ``app_feedback.context``.

        The three named fields are repeated here on purpose: the row's columns
        are ``source`` / ``created_at`` / ``weight``, and a reader that asks for
        ``observed_at``/``confidence`` by name should find them without knowing
        that mapping.
        """
        payload: dict[str, Any] = {
            "kind": CONTEXT_KIND,
            "memory_id": int(memory_id),
            "memory_type": memory_type,
            "session_id": session_id,
            "source": self.source.value
            if hasattr(self.source, "value")
            else str(self.source),
            "observed_at": self.observed_at.isoformat(),
            "confidence": float(self.confidence),
            "rule": self.rule,
        }
        if self.details:
            payload["details"] = self.details
            if "source_memory_ids" in self.details:
                payload["source_memory_ids"] = list(self.details["source_memory_ids"])
            if "topic" in self.details:
                payload["topic"] = str(self.details["topic"])
        return payload


# ── the row ──────────────────────────────────────────────────────────────────

_INSERT_PROVENANCE = text(
    """
    INSERT INTO app_feedback
        (user_id, signal, track_id, artist_id, playlist_id, weight,
         source, context, note, created_at)
    VALUES
        (:user_id, :signal, NULL, NULL, NULL, :confidence,
         :source, :context, :note, :observed_at)
    RETURNING id
    """
)

_PROVENANCE_COLUMNS = """
    id,
    source,
    created_at AS observed_at,
    weight AS confidence,
    context,
    note
"""


async def insert_provenance(
    session: AsyncSession,
    *,
    memory_id: int,
    memory_type: str,
    session_id: str,
    provenance: MemoryProvenance,
    user_id: str = "default",
) -> int:
    """Write one provenance row for *memory_id* and return its id.

    Called by :meth:`MemoryStore.store_memory` inside the same transaction that
    inserts the memory, so the two cannot be separated by a crash.
    """
    result = await session.execute(
        _INSERT_PROVENANCE,
        {
            "user_id": user_id,
            "signal": MEMORY_SIGNAL,
            "confidence": float(provenance.confidence),
            "source": (
                provenance.source.value
                if hasattr(provenance.source, "value")
                else str(provenance.source)
            ),
            "context": json.dumps(
                provenance.context(memory_id, memory_type, session_id)
            ),
            "note": provenance.note or provenance.rule,
            "observed_at": provenance.observed_at,
        },
    )
    return int(result.scalar_one())


async def provenance_for(
    session: AsyncSession, memory_id: int
) -> dict[str, Any] | None:
    """The provenance row for one memory, or ``None`` when it has none."""
    result = await session.execute(
        text(
            f"""
            SELECT {_PROVENANCE_COLUMNS}
            FROM app_feedback
            WHERE signal = :signal AND context->>'memory_id' = :memory_id
            ORDER BY id DESC
            LIMIT 1
            """
        ),
        {"signal": MEMORY_SIGNAL, "memory_id": str(int(memory_id))},
    )
    row = result.first()
    return dict(row._mapping) if row is not None else None


async def provenance_rows(
    session: AsyncSession, limit: int = 100
) -> list[dict[str, Any]]:
    """The newest write-back records, each already carrying its provenance.

    This is the query the acceptance criterion names: every row returned here
    carries ``source``, ``observed_at`` and ``confidence`` — from the columns,
    not from a convention.
    """
    result = await session.execute(
        text(
            f"""
            SELECT {_PROVENANCE_COLUMNS}
            FROM app_feedback
            WHERE signal = :signal
            ORDER BY created_at DESC, id DESC
            LIMIT :limit
            """
        ),
        {"signal": MEMORY_SIGNAL, "limit": int(limit)},
    )
    return [dict(row._mapping) for row in result.fetchall()]


async def missing_provenance(
    session: AsyncSession, limit: int = 20
) -> list[dict[str, Any]]:
    """Write-back rows that do **not** carry a complete provenance record.

    Always expected to be empty.  ``tests/test_memory_write_back.py`` asserts
    exactly that against the live database, which is how "a row without
    provenance fails the test" is enforced on the store rather than assumed.
    """
    result = await session.execute(
        text(
            """
            SELECT id, source, created_at, weight, context
            FROM app_feedback
            WHERE signal = :signal
              AND (
                    source IS NULL OR btrim(source) = ''
                 OR weight IS NULL
                 OR context->>'observed_at' IS NULL
                 OR context->>'confidence' IS NULL
                 OR context->>'rule' IS NULL
                 OR context->>'memory_id' IS NULL
              )
            ORDER BY id DESC
            LIMIT :limit
            """
        ),
        {"signal": MEMORY_SIGNAL, "limit": int(limit)},
    )
    return [dict(row._mapping) for row in result.fetchall()]
