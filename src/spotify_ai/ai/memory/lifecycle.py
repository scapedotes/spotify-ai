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

import logging
from datetime import UTC, datetime
from typing import Any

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
