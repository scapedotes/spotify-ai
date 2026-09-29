"""Data-lifecycle discipline (roadmap H-9): the retention windows, and erasure that proves itself.

Two claims, and the module is shaped so a test can hold each one still.

**The retention windows live here, once.**  :data:`MEMORY_RETENTION_DAYS`,
:data:`LOG_RETENTION_DAYS` and :data:`EXPORT_RETENTION_DAYS` are defined in this
module and nowhere else, and :data:`RETENTION` is the one object the memory
sweep, the log sweep and the export path all read.  ``tests/test_data_lifecycle.py``
scans the whole source tree and fails the build when a second module hard-codes a
window of its own; a second test moves the constant and asserts each cutoff
moves with it, because a constant nothing reads would pass the first test and
fail the second.

**An erasure removes the data and leaves a row that proves it.**  The audit row
in ``lifecycle.data_erasure_log`` is written **first** — committed on its own,
before a single ``DELETE`` runs — the deletion then goes in its own transaction,
and the same audit row is completed afterwards.  The audit table lives in the
``lifecycle`` schema, outside every table the erasure empties, so it survives the
deletion it records, including a deletion that fails; that is the one case where
the row matters most.  :func:`request_erasure` refuses to delete anything when
the audit table is missing (:class:`ErasureAuditUnavailable`), because a deletion
with no proof is the bug this item exists to close.

Retention is implemented as explicit sweeps, not a silent schedule.  Nothing
here runs on its own: :func:`sweep` is a call anyone can make and a test can
drive against fixture rows, and the module states the windows so the export
bucket's lifecycle rule and the code can be checked against one another.
"""

import json
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.db.models import (
    ERASURE_COMPLETED,
    ERASURE_FAILED,
    ERASURE_STARTED,
    LIFECYCLE_SCHEMA,
    DataErasureLog,
)
from spotify_ai.db.session import async_session_factory

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# The retention windows — the ONE place they are defined
# ---------------------------------------------------------------------------
#: Memory rows older than this are retired by :func:`sweep_memory`.  A year is
#: the same horizon the taste model's own lookback uses, so the store keeps what
#: the model still reads.
MEMORY_RETENTION_DAYS = 365

#: Job-run rows older than this are retired by :func:`sweep_logs`.  Long enough
#: to see a quarter's ingest/enrich/learn history, short enough that the audit
#: trail is not an unbounded append-only log.
LOG_RETENTION_DAYS = 90

#: How long a stored playlist/listening-history *export* lives in the bucket.
#: P0-5 configured the ``exports/`` prefix's lifecycle rule at this many days;
#: :mod:`spotify_ai.services.playlist_export` reads the constant rather than
#: repeating the number, so the rule and the code cannot drift apart.
EXPORT_RETENTION_DAYS = 30

#: The erasure audit row is the *proof* a deletion happened.  ``None`` means it
#: is kept forever: sweeping the evidence would defeat the point of writing it.
AUDIT_RETENTION_DAYS: int | None = None


@dataclass(frozen=True, slots=True)
class RetentionWindows:
    """The retention windows, as one object every consumer reads.

    Frozen so a reader cannot mutate the policy in passing, and constructed once
    as :data:`RETENTION`.  ``None`` in :attr:`audit_days` means "keep forever".
    """

    memory_days: int = MEMORY_RETENTION_DAYS
    logs_days: int = LOG_RETENTION_DAYS
    exports_days: int = EXPORT_RETENTION_DAYS
    audit_days: int | None = AUDIT_RETENTION_DAYS

    def window_days(self, kind: str) -> int | None:
        """The window in days for *kind* (``memory``, ``logs``, ``exports``, ``audit``)."""
        try:
            return getattr(self, f"{kind}_days")
        except AttributeError:
            raise KeyError(kind) from None


#: The single retention policy the sweeps and the export path read.
RETENTION = RetentionWindows()

#: The same windows, by name, for a caller that iterates them.
RETENTION_WINDOWS: dict[str, int | None] = {
    "memory": RETENTION.memory_days,
    "logs": RETENTION.logs_days,
    "exports": RETENTION.exports_days,
    "audit": RETENTION.audit_days,
}


def _cutoff(now: datetime, days: int) -> datetime:
    """The moment *days* before *now* — every sweep's one boundary rule."""
    return now - timedelta(days=days)


@dataclass(frozen=True, slots=True)
class SweepReport:
    """What one sweep removed, and the windows it read."""

    memory_deleted: int
    logs_deleted: int
    exports_days: int
    audit_days: int | None
    swept_at: datetime


async def sweep_memory(session: AsyncSession, *, now: datetime | None = None) -> int:
    """Delete ``conversation_memory`` rows older than :data:`MEMORY_RETENTION_DAYS`.

    Returns the number of rows removed.  The caller owns the transaction.
    """
    at = now or datetime.now(UTC)
    result = await session.execute(
        text("DELETE FROM conversation_memory WHERE created_at < :cutoff"),
        {"cutoff": _cutoff(at, RETENTION.memory_days)},
    )
    return int(result.rowcount or 0)


async def sweep_logs(session: AsyncSession, *, now: datetime | None = None) -> int:
    """Delete ``learning_runs`` rows older than :data:`LOG_RETENTION_DAYS`.

    Returns the number of rows removed.  The caller owns the transaction.
    """
    at = now or datetime.now(UTC)
    result = await session.execute(
        text("DELETE FROM learning_runs WHERE started_at < :cutoff"),
        {"cutoff": _cutoff(at, RETENTION.logs_days)},
    )
    return int(result.rowcount or 0)


async def sweep(session: AsyncSession, *, now: datetime | None = None) -> SweepReport:
    """Apply every database-side retention window, and report them.

    Exports are not rows: they live in the bucket under the ``exports/`` prefix,
    whose lifecycle rule :data:`EXPORT_RETENTION_DAYS` describes, so the report
    carries the window rather than pretending to sweep a remote object store.
    """
    at = now or datetime.now(UTC)
    memory_deleted = await sweep_memory(session, now=at)
    logs_deleted = await sweep_logs(session, now=at)
    return SweepReport(
        memory_deleted=memory_deleted,
        logs_deleted=logs_deleted,
        exports_days=RETENTION.exports_days,
        audit_days=RETENTION.audit_days,
        swept_at=at,
    )


# ---------------------------------------------------------------------------
# The erasure path
# ---------------------------------------------------------------------------
#: The scope recorded when an erasure request covers everything, which is what
#: ``DELETE /api/gdpr/data`` asks for.  It is stored in the audit row so a future
#: scoped request is distinguishable from this one in the same trail.
SCOPE_ALL = "all"

#: Tables included in erasure (and, for the export path, in the data export).
#: Public application data only; the audit table itself is deliberately absent —
#: it lives in the ``lifecycle`` schema and must outlive the rows it records.
#: A table the database does not have is skipped, not an error: the same code
#: runs against a from-scratch schema and against live.
DATA_TABLES: tuple[str, ...] = (
    "listening_history",
    "tracks",
    "artists",
    "albums",
    "track_features",
    "enriched_tracks",
    "lyrical_sentiment",
    "cultural_relevance",
    "semantic_vibe_vectors",
    "track_stats",
    "conversation_memory",
    "conversation_history",
    "enrichment_jobs",
    "user_playlists",
    "playlist_tracks",
    "saved_tracks",
    "saved_albums",
    "followed_artists",
    "spotify_tokens",
    "cultural_references",
    "scraper_cache",
    "analytics_cache",
    "curation_queue",
    "user_profiles",
    "album_completion_rate",
    "historical_skip_ratio",
    "feature_vectors",
    "dynamic_tolerance",
)

_RELATION_RE = re.compile(r"^[a-z_][a-z0-9_]*$")


class ErasureAuditUnavailable(RuntimeError):
    """The audit table is missing, so the erasure refused instead of deleting unproven."""


@dataclass(frozen=True, slots=True)
class ErasureReport:
    """One completed erasure: its audit row, and what that row records."""

    audit_id: int
    scope: str
    status: str
    tables_cleared: int
    rows_deleted: dict[str, int]
    requested_at: datetime
    finished_at: datetime

    @property
    def total_rows(self) -> int:
        """Every row the erasure removed, summed across tables."""
        return sum(self.rows_deleted.values())


def audit_relation() -> str:
    """The schema-qualified name of the erasure audit table."""
    return f"{LIFECYCLE_SCHEMA}.{DataErasureLog.__tablename__}"


def _sanitise_table_name(table: str) -> str:
    """Validate *table* is an approved identifier before it reaches SQL.

    Raises ``ValueError`` otherwise, so a caller iterating a different
    collection in the future cannot interpolate an arbitrary name.
    """
    if table not in DATA_TABLES:
        raise ValueError(f"Table {table!r} is not in the approved erasure list")
    for part in table.split("."):
        if not _RELATION_RE.match(part):
            raise ValueError(f"Refusing to interpolate relation {table!r}")
    return table


async def _relation_exists(session: AsyncSession, relation: str) -> bool:
    """Whether *relation* resolves on this session's search path (read-only)."""
    result = await session.execute(
        text("SELECT to_regclass(:name) IS NOT NULL"), {"name": relation}
    )
    return bool(result.scalar())


async def record_erasure_started(
    session: AsyncSession, *, scope: str = SCOPE_ALL, now: datetime | None = None
) -> int:
    """Write the audit row that proves the erasure, and return its id.

    This is the **first** write of an erasure.  It refuses when the audit table
    is absent: deleting data with no proof of it is the failure mode this item
    closes, so the refusal is the honest answer rather than a silent deletion.
    The caller commits it before any deletion runs.
    """
    if not await _relation_exists(session, audit_relation()):
        raise ErasureAuditUnavailable(
            f"{audit_relation()} does not exist; refusing to erase without a proof"
        )
    at = now or datetime.now(UTC)
    result = await session.execute(
        text(
            f"INSERT INTO {audit_relation()} (scope, status, requested_at) "
            "VALUES (:scope, :status, :now) RETURNING id"
        ),
        {"scope": scope, "status": ERASURE_STARTED, "now": at},
    )
    return int(result.scalar_one())


async def erase_data(
    session: AsyncSession, *, tables: tuple[str, ...] = DATA_TABLES
) -> dict[str, int]:
    """Delete every row from each present table in *tables*, in reverse order.

    Returns ``{table: rows_deleted}``.  Missing tables are skipped.  The caller
    owns the transaction; the audit row is written before this is ever called.
    """
    counts: dict[str, int] = {}
    for table in reversed(tables):
        name = _sanitise_table_name(table)
        if not await _relation_exists(session, name):
            continue
        result = await session.execute(text(f"DELETE FROM {name}"))
        counts[name] = int(result.rowcount or 0)
    return counts


async def record_erasure_finished(
    session: AsyncSession,
    audit_id: int,
    *,
    status: str,
    counts: dict[str, int],
    now: datetime | None = None,
    error: str | None = None,
) -> None:
    """Complete the audit row with the outcome and the per-table counts."""
    at = now or datetime.now(UTC)
    await session.execute(
        text(
            f"UPDATE {audit_relation()} SET status = :status, finished_at = :now, "
            "tables_cleared = :tables, rows_deleted = :rows, "
            "detail = CAST(:detail AS jsonb), error = :error WHERE id = :id"
        ),
        {
            "status": status,
            "now": at,
            "tables": len(counts),
            "rows": sum(counts.values()),
            "detail": json.dumps(counts),
            "error": error,
            "id": audit_id,
        },
    )


async def request_erasure(
    *,
    session_factory: Any = None,
    scope: str = SCOPE_ALL,
    now: datetime | None = None,
) -> ErasureReport:
    """Erase the application data, proving it with an audit row that survives it.

    Three transactions, deliberately in this order:

    1. the audit row is inserted and committed on its own — *before* any
       deletion, so it cannot be lost with the data, and so a later failure is
       still recorded;
    2. the deletion runs and commits;
    3. the same audit row is completed with the per-table counts.

    A deletion that raises is recorded as ``failed`` and re-raised: the audit row
    written in step 1 already stands, which is the whole point of writing it
    first.  ``session_factory`` is injectable so a test can point the path at a
    throw-away database and never at the owner's rows.
    """
    factory = session_factory or async_session_factory
    requested_at = now or datetime.now(UTC)

    async with factory() as session:
        async with session.begin():
            audit_id = await record_erasure_started(
                session, scope=scope, now=requested_at
            )

    try:
        async with factory() as session:
            async with session.begin():
                counts = await erase_data(session)
    except Exception as exc:
        failed_at = now or datetime.now(UTC)
        try:
            async with factory() as session:
                async with session.begin():
                    await record_erasure_finished(
                        session,
                        audit_id,
                        status=ERASURE_FAILED,
                        counts={},
                        now=failed_at,
                        error=str(exc)[:2000],
                    )
        except Exception:  # noqa: BLE001 — the original failure must win
            logger.exception("could not mark erasure %s as failed", audit_id)
        raise

    finished_at = now or datetime.now(UTC)
    async with factory() as session:
        async with session.begin():
            await record_erasure_finished(
                session,
                audit_id,
                status=ERASURE_COMPLETED,
                counts=counts,
                now=finished_at,
            )

    return ErasureReport(
        audit_id=audit_id,
        scope=scope,
        status=ERASURE_COMPLETED,
        tables_cleared=len(counts),
        rows_deleted=counts,
        requested_at=requested_at,
        finished_at=finished_at,
    )
