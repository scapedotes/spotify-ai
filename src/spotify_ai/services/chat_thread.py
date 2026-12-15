"""F-1 · whose thread is it — the **owner's**, not the process's.

The chat is a layer now: a sheet the shell renders on every page, seeded from
whatever the page is showing.  That makes one question load-bearing that the
page-shaped chat could dodge: *which thread am I in?*

Today the browser posts ``session_id: "default"`` — a constant, but a constant
that only survives a deploy because nobody ever changed it.  A thread id minted
per process (a boot-time uuid, an in-memory counter, a token in the render
context) would be gone the moment Cloud Run replaced the process, and the
roadmap's acceptance is exactly that failure: *a thread started before a deploy
is still present, with its messages, after the deploy*.

So the id is derived from the **owner's identity**, not from the running
process:

* when the session gate is configured (``SESSION_SECRET`` set — see
  ``api/session.py``), the id is an HMAC of that secret, so the same owner
  always lands on the same thread, on any instance, in any revision, until the
  secret itself is rotated.  It carries no readable secret material — a
  truncated digest — and it is stable across re-logins because a login
  re-issues a *cookie*, not the secret;
* with no secret configured (local development, the test suite) it is the
  legacy constant ``"default"``, which is also stable and also not
  process-local.  Keeping that value means the turns already in
  ``chat_messages`` under ``default`` stay reachable instead of being orphaned
  by this item.

A *new* chat is the same owner id with a UTC stamp appended, so the whole
keyspace an owner can have is ``<owner_id>`` plus ``<owner_id>-*``: the session
list can tell the owner's threads from anything else in the shared table, and
``resolve_thread`` can pick the newest one back up with no pointer stored in the
browser (a pointer in ``localStorage`` is the other way this breaks — the phone
that closed the sheet, the laptop that never opened it).

Nothing here touches the database: it is identity, answering a question the
process may not remember.
"""

import hashlib
import hmac
from datetime import UTC, datetime
from typing import Any, Optional

#: The namespace the digest is taken over, so the chat thread id can never
#: collide with another secret-derived id in the app.
_THREAD_NAMESPACE = b"spotify-ai:chat-thread"

#: The id used before F-1 and still used when no secret is configured.  Turns
#: already stored under it are the owner's, so it stays part of the keyspace.
LEGACY_THREAD_ID = "default"

#: Marks an id as derived from the owner's secret rather than the legacy
#: constant, so a reader of ``chat_sessions.session_id`` can tell them apart.
OWNER_PREFIX = "owner-"

#: Hex characters of the digest kept.  20 hex chars is 80 bits: far past the
#: point where two owners collide, and short enough to read in a log line.
_DIGEST_CHARS = 20

#: How many sessions to look through when finding the owner's newest thread.
#: The store lists newest first, so the first owned row wins; this only bounds
#: how far past a shared table's noise the search will walk.
SESSION_SCAN_LIMIT = 200


def owner_thread_id(settings: Any) -> str:
    """The owner's stable chat thread id.

    Deterministic in the session secret: the same owner gets the same id in
    every process, deployment and revision (see the module docstring).  An
    object without a usable ``session_secret`` — the gate is off — gets
    :data:`LEGACY_THREAD_ID`.
    """
    secret = str(getattr(settings, "session_secret", "") or "")
    if not secret:
        return LEGACY_THREAD_ID
    digest = hmac.new(
        secret.encode("utf-8"), _THREAD_NAMESPACE, hashlib.sha256
    ).hexdigest()
    return f"{OWNER_PREFIX}{digest[:_DIGEST_CHARS]}"


def new_thread_id(owner_id: str, *, now: Optional[datetime] = None) -> str:
    """A fresh thread in *owner_id*'s keyspace.

    The stamp is UTC and microsecond-precision: two "new chat" taps in the same
    second are two threads, never one.
    """
    stamp = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%S%fZ")
    return f"{owner_id}-{stamp}"


def belongs_to_owner(session_id: str, owner_id: str) -> bool:
    """Is *session_id* a thread this owner can be shown?

    True for the owner id itself and for anything minted by
    :func:`new_thread_id`.  A session the shared table holds under some other
    id (an integration test's fixture, a previous campaign's probe) is not the
    owner's and must not be resumed as if it were.
    """
    if not session_id or not owner_id:
        return False
    return session_id == owner_id or session_id.startswith(f"{owner_id}-")


async def resolve_thread(settings: Any, *, history_limit: int = 300) -> dict[str, Any]:
    """The owner's current thread and its messages, read from the store.

    "Current" is the most recently updated thread in the owner's keyspace, and
    it is decided by the *database*, not by the browser: that is what makes a
    thread started before a deploy still be there after one, on a device that
    has never seen it.

    Degrades instead of raising: a database that cannot be read reports an
    empty thread for the owner id, and the client says so, rather than the
    sheet failing to open.
    """
    from spotify_ai.services.chat_store import ChatStore

    owner_id = owner_thread_id(settings)
    try:
        sessions = await ChatStore.list_sessions(limit=SESSION_SCAN_LIMIT)
    except Exception:  # noqa: BLE001 — the sheet must open on a broken database
        return {
            "thread_id": owner_id,
            "owner_thread_id": owner_id,
            "messages": [],
            "turn_count": 0,
            "available": False,
        }

    owned = [
        session
        for session in sessions
        if belongs_to_owner(str(session.get("session_id") or ""), owner_id)
    ]
    if not owned:
        return {
            "thread_id": owner_id,
            "owner_thread_id": owner_id,
            "messages": [],
            "turn_count": 0,
            "available": True,
        }

    thread_id = str(owned[0]["session_id"])
    try:
        messages = await ChatStore.history(thread_id, limit=history_limit)
    except Exception:  # noqa: BLE001 — same reason as above
        messages = []
    return {
        "thread_id": thread_id,
        "owner_thread_id": owner_id,
        "messages": messages,
        "turn_count": int(owned[0].get("turn_count") or 0),
        "available": True,
    }


async def owner_sessions(
    settings: Any, *, limit: int = 50, include_archived: bool = False
) -> list[dict[str, Any]]:
    """The owner's threads, newest first — what the sheet's session list shows.

    ``ChatStore.list_sessions`` reports every session in the table; this keeps
    the ones in the owner's keyspace so a shared test fixture cannot appear in
    the owner's switcher.
    """
    from spotify_ai.services.chat_store import ChatStore

    owner_id = owner_thread_id(settings)
    sessions = await ChatStore.list_sessions(
        limit=limit, include_archived=include_archived
    )
    return [
        session
        for session in sessions
        if belongs_to_owner(str(session.get("session_id") or ""), owner_id)
    ]
