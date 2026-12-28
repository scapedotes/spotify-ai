"""Memory retirement — the owner's "stop using this" switch for a stored memory.

Roadmap **F-11**: the browser is *editable and retirable on a phone*, and a
**retired memory stops being recalled**.  Retirement is a soft, reversible
decision: the row stays in ``conversation_memory`` — the journal still counts the
night it was written, the browser still lists it and the owner can restore it —
but it must never reach the model again.

Where the flag lives, and why it is not a column here
-----------------------------------------------------
A ``retired_at`` column on ``conversation_memory`` belongs to **F-10** (memory
lifecycle: importance, decay, consolidation, supersede).  F-11 ships the browser
and the journal that make the switch reachable, so this module is the single seam
between the two items: every reader and writer of the flag goes through the three
functions below.

Until F-10 lands, the flag is stored where this app already keeps every
server-side flag that costs no migration — ``sync_state``, the ``source`` primary
key plus JSONB ``details`` table the theme choice and the first-run dismissal are
also written to (see ``web/pages.py``).  It is additive: no schema change, so the
live database and a from-scratch rebuild stay identical (KI-023).

When F-10 adds the column, this module is the *only* place that changes; the
browser, the API and the recall filter all follow it for free.
"""

import hashlib
import logging
import re
from datetime import UTC, datetime
from typing import Any, Mapping, Sequence

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.db.models import ConversationMemory, SyncState

log = logging.getLogger(__name__)

#: ``sync_state.source`` under which the retired memory ids are recorded.
RETIRED_SOURCE = "memory_retired"

#: ``sync_state.source`` under which owner-pinned memory ids are recorded.
PINNED_SOURCE = "memory_pinned"

#: The key inside ``sync_state.details`` holding ``{memory_id: retired_at_iso}``.
_RETIRED_KEY = "retired_at"

#: The key inside ``sync_state.details`` holding ``{memory_id: pinned_at_iso}``.
_PINNED_KEY = "pinned_at"

#: The memory types the extractor writes.  Defined here, in the memory subsystem,
#: rather than in the route module that exposes them, so the per-type filter the
#: browser renders and the ``memory_type`` the API accepts cannot drift apart.
MEMORY_TYPES = ("preference", "observation", "behavioral_pattern", "sentimental")

# ---------------------------------------------------------------------------
# F-10 · the lifecycle constants, in one place
# ---------------------------------------------------------------------------

#: How long it takes an unreinforced memory to lose half its importance.  Ninety
#: days is a season of listening: long enough that a preference stated in spring
#: still counts in summer, short enough that a one-off observation from a year ago
#: does not outlive its usefulness.
DECAY_HALF_LIFE_DAYS = 90.0

#: The importance a decayed memory falls to before it is retired.  Two dials move
#: this: how important the fact is, and how long it has been since it was last
#: *evidence* — a recall resets that clock (see :func:`decayed_importance`).
RETIRE_BELOW = 0.05

#: Above this, decay never sweeps the row.  The acceptance clause is *"a decay test
#: retires stale **low-value** rows"*, and without this dial it would be false:
#: exponential decay carries every importance under :data:`RETIRE_BELOW` eventually
#: (even 1.0 crosses it after about 390 days) and the sweep would become "delete
#: the old", which is not the same rule.  A memory this valuable goes only when the
#: owner says so, or when a newer statement supersedes it.
PROTECT_IMPORTANCE = 0.7

#: Importance a row is read as when it carries none (pre-F-10 rows, or a partial
#: read).  The middle of the range: judgement stays honest rather than confident.
DEFAULT_IMPORTANCE = 0.5

#: How much a restatement is worth.  Restating a fact *is* evidence that it still
#: holds, and unlike a recall it is the owner's own words — so it moves importance,
#: not just the clock.  Ten restatements carry a memory from the default to
#: certainty, which is slow enough to mean something and fast enough to matter.
MERGE_IMPORTANCE_BUMP = 0.1

#: The longest key the column holds; see :func:`dedupe_key` for what happens past it.
MAX_KEY_CHARS = 128

_WHITESPACE = re.compile(r"\s+")
#: Punctuation that ends a sentence without changing what it says.  Stripped only
#: from the end, so "lo-fi" and "lo - fi" stay different facts.
_TRAILING = " \t\r\n.!?,;:…\"'”’"


def _id_timestamp_map(details: Any, field_key: str) -> dict[int, str]:
    """Parse ``details[field_key]`` into ``{memory_id: iso_timestamp}``, failing open."""
    if not isinstance(details, dict):
        return {}
    raw = details.get(field_key)
    if not isinstance(raw, dict):
        return {}
    out: dict[int, str] = {}
    for key, value in raw.items():
        try:
            memory_id = int(key)
        except TypeError, ValueError:
            continue
        out[memory_id] = str(value)
    return out


def retired_map(details: Any) -> dict[int, str]:
    """Parse a stored ``details`` payload into ``{memory_id: retired_at}``."""
    return _id_timestamp_map(details, _RETIRED_KEY)


def pinned_map(details: Any) -> dict[int, str]:
    """Parse a stored ``details`` payload into ``{memory_id: pinned_at}``."""
    return _id_timestamp_map(details, _PINNED_KEY)


def is_retired(retired: dict[int, str], memory_id: object) -> bool:
    """Whether *memory_id* is in a parsed retirement map."""
    return memory_id in retired


def is_pinned(pinned: dict[int, str], memory_id: object) -> bool:
    """Whether *memory_id* is in a parsed pin map."""
    return memory_id in pinned


async def _read_sync_map(
    db: AsyncSession, source: str, field_key: str
) -> dict[int, str]:
    stmt = select(SyncState.details).where(SyncState.source == source)
    details = (await db.execute(stmt)).scalar_one_or_none()
    return _id_timestamp_map(details, field_key)


async def _upsert_sync_map(
    db: AsyncSession,
    source: str,
    field_key: str,
    memory_id: int,
    enabled: bool,
) -> bool:
    current = await _read_sync_map(db, source, field_key)
    if enabled:
        current[memory_id] = datetime.now(UTC).isoformat()
    else:
        current.pop(memory_id, None)

    stmt = pg_insert(SyncState).values(
        source=source,
        details={field_key: {str(key): value for key, value in current.items()}},
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[SyncState.source],
        set_={"details": stmt.excluded.details},
    )
    await db.execute(stmt)
    return enabled


async def _read_column_map(db: AsyncSession, column: Any) -> dict[int, str]:
    """Read first-class pinned/retired timestamps; empty on pre-migration DBs."""
    stmt = select(ConversationMemory.id, column).where(column.is_not(None))
    rows = (await db.execute(stmt)).all()
    out: dict[int, str] = {}
    for memory_id, stamp in rows:
        if stamp is None:
            continue
        out[int(memory_id)] = (
            stamp.isoformat() if hasattr(stamp, "isoformat") else str(stamp)
        )
    return out


async def read_retired(db: AsyncSession) -> dict[int, str]:
    """Every retired memory id, mapped to the moment it was retired.

    Reads the first-class ``conversation_memory.retired_at`` column (Roadmap v6
    P3.1), folding in legacy ``sync_state`` flags so rows retired before the
    migration keep working.
    """
    legacy: dict[int, str] = {}
    try:
        legacy = await _read_sync_map(db, RETIRED_SOURCE, _RETIRED_KEY)
    except Exception:  # noqa: BLE001 — legacy map is best-effort
        legacy = {}
    try:
        rows = await _read_column_map(db, ConversationMemory.retired_at)
    except Exception:  # noqa: BLE001 — pre-migration schema falls back to legacy
        return legacy
    return {**legacy, **rows}


async def read_pinned(db: AsyncSession) -> dict[int, str]:
    """Every pinned memory id, mapped to the moment it was pinned."""
    legacy: dict[int, str] = {}
    try:
        legacy = await _read_sync_map(db, PINNED_SOURCE, _PINNED_KEY)
    except Exception:  # noqa: BLE001
        legacy = {}
    try:
        rows = await _read_column_map(db, ConversationMemory.pinned_at)
    except Exception:  # noqa: BLE001
        return legacy
    return {**legacy, **rows}


async def _write_column_flag(
    db: AsyncSession, memory_id: int, column: Any, enabled: bool
) -> None:
    value = datetime.now(UTC) if enabled else None
    await db.execute(
        update(ConversationMemory)
        .where(ConversationMemory.id == int(memory_id))
        .values({column.key: value})
    )


async def count_retired(db: AsyncSession) -> int:
    """How many retirement flags still name a stored memory.

    ``DELETE /api/memory/{id}`` clears the flag as it deletes the row, so this is
    normally the size of the map; it is counted against ``conversation_memory``
    rather than assumed, so a row removed by any other route cannot leave the page
    claiming retirements that no longer exist.
    """
    retired = await read_retired(db)
    if not retired:
        return 0
    stmt = (
        select(func.count())
        .select_from(ConversationMemory)
        .where(ConversationMemory.id.in_(list(retired)))
    )
    return int((await db.execute(stmt)).scalar() or 0)


async def set_retired(db: AsyncSession, memory_id: int, retired: bool) -> bool:
    """Retire or restore *memory_id*; return the state that was written.

    Writes the first-class ``retired_at`` column and mirrors the legacy
    ``sync_state`` map for pre-migration readers (P3.1).
    """
    try:
        await _write_column_flag(db, memory_id, ConversationMemory.retired_at, retired)
    except Exception as exc:  # noqa: BLE001 — legacy schema path
        log.debug("retired_at column write skipped (%s)", exc)
    await _upsert_sync_map(db, RETIRED_SOURCE, _RETIRED_KEY, memory_id, retired)
    return retired


async def set_pinned(db: AsyncSession, memory_id: int, pinned: bool) -> bool:
    """Pin or unpin *memory_id*; return the state that was written."""
    try:
        await _write_column_flag(db, memory_id, ConversationMemory.pinned_at, pinned)
    except Exception as exc:  # noqa: BLE001 — legacy schema path
        log.debug("pinned_at column write skipped (%s)", exc)
    await _upsert_sync_map(db, PINNED_SOURCE, _PINNED_KEY, memory_id, pinned)
    return pinned


def filter_unretired(
    memories: list[dict[str, Any]], retired: dict[int, str]
) -> list[dict[str, Any]]:
    """Drop the retired rows from a recall result, keeping order intact.

    This is the "a retired memory stops being recalled" rule in one place: the
    recall path calls it immediately before the memories are handed to the
    model.  A row without an ``id`` is kept — an unknown row is not evidence of
    a retirement.
    """
    if not retired:
        return memories
    return [m for m in memories if not is_retired(retired, m.get("id"))]


def prioritise_pinned(
    memories: list[dict[str, Any]], pinned: dict[int, str]
) -> list[dict[str, Any]]:
    """Promote owner-pinned memories ahead of unpinned ones without dropping any."""
    if not pinned or not memories:
        return memories
    pinned_rows = [m for m in memories if is_pinned(pinned, m.get("id"))]
    if not pinned_rows:
        return memories
    other_rows = [m for m in memories if not is_pinned(pinned, m.get("id"))]
    return [*pinned_rows, *other_rows]


# ---------------------------------------------------------------------------
# F-10 · consolidation — the same fact stated twice is one memory
# ---------------------------------------------------------------------------


def dedupe_key(memory_type: str, memory_text: str) -> str:
    """The identity of a statement: what makes two memories *the same fact*.

    Case, spacing and trailing punctuation are noise — "User loves jazz" and
    "user  loves jazz." are one fact and must not become two rows.  The type is
    part of the identity: the same words as a ``preference`` and as an
    ``observation`` are two different claims about the listener.

    A statement with no words in it has no identity and reads as ``""``, which
    :func:`merge_target` refuses to match: otherwise every malformed extraction
    would collapse into whichever empty row came first.

    Keys stay within :data:`MAX_KEY_CHARS` for the column that holds them: short
    facts keep the readable form (they are what a human inspects in a query), and
    a fact too long for the column is keyed by its SHA-256 instead of truncated —
    truncation would make two different long statements collide and merge.
    """
    normalised = _WHITESPACE.sub(" ", (memory_text or "").strip()).casefold()
    normalised = normalised.strip(_TRAILING)
    if not normalised:
        return ""
    prefix = f"{memory_type}:"
    if len(prefix) + len(normalised) <= MAX_KEY_CHARS:
        return f"{prefix}{normalised}"
    digest = hashlib.sha256(normalised.encode("utf-8")).hexdigest()
    return f"{prefix}{digest}"


def merge_target(key: str, existing: Sequence[Mapping[str, Any]]) -> int | None:
    """The id of the memory *key* belongs to, or ``None`` to write a new row.

    The first live match wins.  A **retired** row is not a target: the owner took
    that statement out of recall, and re-stating it must not quietly write back
    *into* the row they switched off.  A **superseded** row is not a target either
    — it is kept for the trail, not for reuse.
    """
    if not key:
        return None
    for candidate in existing:
        if candidate.get("retired_at") is not None:
            continue
        if candidate.get("superseded_by") is not None:
            continue
        memory_id = candidate.get("id")
        if memory_id is None:
            continue
        if (
            dedupe_key(
                candidate.get("memory_type", ""), candidate.get("memory_text", "")
            )
            == key
        ):
            return int(memory_id)
    return None


# ---------------------------------------------------------------------------
# F-10 · decay — what stops being worth recalling
# ---------------------------------------------------------------------------


def _as_datetime(value: Any) -> datetime | None:
    """*value* as an aware UTC datetime, or ``None`` when it is not one."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    return None


def decayed_importance(
    importance: float,
    *,
    created_at: datetime,
    now: datetime,
    last_recalled_at: datetime | None = None,
) -> float:
    """The importance left after decay, given the age of the *evidence*.

    Exponential with :data:`DECAY_HALF_LIFE_DAYS` as its half-life, measured from
    the last time the memory was **recalled** — a memory the model was just handed
    is evidence about today, whatever its age.  A row never recalled falls back to
    when it was written.
    """
    reference = _as_datetime(last_recalled_at) or _as_datetime(created_at) or now
    age_days = max((now - reference).total_seconds() / 86400.0, 0.0)
    if age_days <= 0:
        return float(importance)
    return float(importance) * 0.5 ** (age_days / DECAY_HALF_LIFE_DAYS)


def decay_targets(rows: Sequence[Mapping[str, Any]], *, now: datetime) -> list[int]:
    """The memories decay has made stale and low-value: the ones to retire.

    Retirement, not deletion — F-11 made it reversible and the browser shows it —
    so a wrong judgement here costs a row the owner can restore, never the words
    themselves.  A row is a target when its decayed importance falls *strictly*
    below :data:`RETIRE_BELOW`; the boundary itself is kept, so the rule is
    arithmetic the tests can pin rather than a tolerance.

    Rows already retired or superseded are not targets: the sweep must be
    idempotent and must not spend a second stamp on a decision already made.  A
    row with no id, or with no usable age, is kept — the sweep only acts on what
    it can judge.  So is a row at or above :data:`PROTECT_IMPORTANCE`: decay
    retires the stale *low-value* tail, it does not delete what the owner values.
    """
    targets: list[int] = []
    for row in rows:
        if row.get("retired_at") is not None or row.get("superseded_by") is not None:
            continue
        memory_id = row.get("id")
        if memory_id is None:
            continue
        created_at = _as_datetime(row.get("created_at"))
        if created_at is None:
            continue
        raw_importance = row.get("importance")
        importance = (
            float(raw_importance)
            if isinstance(raw_importance, (int, float))
            and not isinstance(raw_importance, bool)
            else DEFAULT_IMPORTANCE
        )
        if importance >= PROTECT_IMPORTANCE:
            continue
        left = decayed_importance(
            importance,
            created_at=created_at,
            now=now,
            last_recalled_at=_as_datetime(row.get("last_recalled_at")),
        )
        if left < RETIRE_BELOW:
            targets.append(int(memory_id))
    return targets


# ---------------------------------------------------------------------------
# F-10 · the sweep — decay actually running, through F-11's one flag
# ---------------------------------------------------------------------------


async def set_many_retired(
    db: AsyncSession, memory_ids: Sequence[int], *, at: datetime | None = None
) -> list[int]:
    """Retire several memories in **one** write; return the ids now retired.

    :func:`set_retired` is the browser's path — one id, one gesture — and rewrites
    the whole flag map for each call.  A sweep names dozens at once, so this is the
    same write done once: read the map, add the ids, upsert it.  Retirement is
    F-11's flag and stays in F-11's shape; only the arity differs.

    An id that is already retired keeps its original stamp (``setdefault``): the
    moment the owner switched it off is a fact about the memory, and a later sweep
    must not rewrite history to say otherwise.  The caller owns the transaction, as
    with :func:`set_retired`.
    """
    ids = [int(memory_id) for memory_id in memory_ids]
    if not ids:
        return []
    current = await read_retired(db)
    stamp = (at or datetime.now(UTC)).isoformat()
    for memory_id in ids:
        current.setdefault(memory_id, stamp)

    stmt = pg_insert(SyncState).values(
        source=RETIRED_SOURCE,
        details={_RETIRED_KEY: {str(key): value for key, value in current.items()}},
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[SyncState.source],
        set_={"details": stmt.excluded.details},
    )
    await db.execute(stmt)
    return ids


#: How many memories one sweep reads.  Bounded on purpose: retirement is
#: reversible and the next sweep continues where this one stopped, so acting on a
#: few hundred judged rows beats reading a whole history to find them.
SWEEP_LIMIT = 500


async def sweep(
    db: AsyncSession,
    *,
    now: datetime | None = None,
    limit: int = SWEEP_LIMIT,
    dry_run: bool = False,
) -> list[int]:
    """Retire everything decay has made stale and low-value; return what it retired.

    The read is the ledger's access path — every memory with its importance and the
    age of its evidence, oldest evidence first, so a bounded pass spends its budget
    where a retirement is most likely and the next pass picks up the rest.

    A row with no ledger entry (written before F-10) is read at
    :data:`DEFAULT_IMPORTANCE` and dated by when it was written, which is the
    honest reading: nobody has judged it yet, and its age is the only evidence
    there is.

    The judgement is :func:`decay_targets`; the write is :func:`set_many_retired`.
    Both already exist and are tested, so this function is only the join between
    them — which is exactly where a rule goes to die unnoticed, so it is asserted
    end to end below rather than trusted.

    ``dry_run`` returns the same ids and writes nothing: the sweep's judgement is
    what an operator needs to see *before* it acts, and retirement is reversible
    but not silent — the owner's browser would show the change either way.
    """
    moment = now or datetime.now(UTC)
    rows = (
        (
            await db.execute(
                text("""
                    SELECT m.id,
                           m.created_at,
                           COALESCE(e.importance, :default_importance) AS importance,
                           e.last_evidence_at
                    FROM conversation_memory m
                    LEFT JOIN lifecycle.memory_entry e ON e.memory_id = m.id
                    WHERE e.superseded_by IS NULL
                    ORDER BY COALESCE(e.last_evidence_at, m.created_at) ASC
                    LIMIT :limit
                """),
                {"limit": int(limit), "default_importance": DEFAULT_IMPORTANCE},
            )
        )
        .mappings()
        .all()
    )
    if not rows:
        return []
    retired = await read_retired(db)
    candidates = [
        {
            "id": row["id"],
            "importance": row["importance"],
            "created_at": row["created_at"],
            # The ledger's clock is the evidence clock; a row without one is dated
            # by when it was written (decay_targets' own fallback).
            "last_recalled_at": row["last_evidence_at"],
            "retired_at": retired.get(int(row["id"])),
        }
        for row in rows
    ]
    targets = decay_targets(candidates, now=moment)
    if not targets:
        return []
    if dry_run:
        log.info(
            "memory.sweep dry run: %d stale low-value memory(ies) would be retired",
            len(targets),
        )
        return targets
    log.info("memory.sweep retiring %d stale low-value memory(ies)", len(targets))
    return await set_many_retired(db, targets, at=moment)
