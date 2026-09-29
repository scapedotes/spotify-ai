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

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.db.models import ConversationMemory, SyncState

log = logging.getLogger(__name__)

#: ``sync_state.source`` under which the retired memory ids are recorded.
RETIRED_SOURCE = "memory_retired"

#: The key inside ``sync_state.details`` holding ``{memory_id: retired_at_iso}``.
_RETIRED_KEY = "retired_at"

#: The memory types the extractor writes.  Defined here, in the memory subsystem,
#: rather than in the route module that exposes them, so the per-type filter the
#: browser renders and the ``memory_type`` the API accepts cannot drift apart.
MEMORY_TYPES = ("preference", "observation", "behavioral_pattern")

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

#: The longest key the column holds; see :func:`dedupe_key` for what happens past it.
MAX_KEY_CHARS = 128

_WHITESPACE = re.compile(r"\s+")
#: Punctuation that ends a sentence without changing what it says.  Stripped only
#: from the end, so "lo-fi" and "lo - fi" stay different facts.
_TRAILING = " \t\r\n.!?,;:…\"'”’"


def retired_map(details: Any) -> dict[int, str]:
    """Parse a stored ``details`` payload into ``{memory_id: retired_at}``.

    Tolerant by design: a missing row, a ``None`` payload, a payload written by
    an older shape or a garbage value all read as "nothing is retired" rather
    than raising.  A corrupt flag must not take the recall path down with it —
    the honest worst case is that a retired memory is recalled, which the owner
    sees and can act on, not a chat that 500s.
    """
    if not isinstance(details, dict):
        return {}
    raw = details.get(_RETIRED_KEY)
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


def is_retired(retired: dict[int, str], memory_id: object) -> bool:
    """Whether *memory_id* is in a parsed retirement map."""
    return memory_id in retired


async def read_retired(db: AsyncSession) -> dict[int, str]:
    """Every retired memory id, mapped to the moment it was retired."""
    stmt = select(SyncState.details).where(SyncState.source == RETIRED_SOURCE)
    details = (await db.execute(stmt)).scalar_one_or_none()
    return retired_map(details)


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

    The caller owns the transaction: this writes the map and leaves the commit to
    the request session (``get_db``) or the test that drives it.  Committing here
    would expire the very row the route is about to render, and an expired ORM
    object refreshed lazily inside an async request is a greenlet error, not a
    stale field.

    Idempotent: retiring an already-retired memory rewrites the same map, and
    restoring one that is not retired leaves a valid map behind.  The write itself
    is a single upsert, so the stored map is never half-written.
    """
    current = await read_retired(db)
    if retired:
        current[memory_id] = datetime.now(UTC).isoformat()
    else:
        current.pop(memory_id, None)

    stmt = pg_insert(SyncState).values(
        source=RETIRED_SOURCE,
        details={_RETIRED_KEY: {str(key): value for key, value in current.items()}},
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[SyncState.source],
        set_={"details": stmt.excluded.details},
    )
    await db.execute(stmt)
    return retired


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
