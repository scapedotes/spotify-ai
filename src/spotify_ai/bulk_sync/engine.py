"""D-7's execution half: chunked writes, backoff, and one audit row per batch.

The roadmap's acceptance is a triad and this module is the two thirds of it that
:mod:`spotify_ai.bulk_sync.ops` does not own:

* **chunked to Spotify's rate limits with backoff** — the plan is split at
  :data:`spotify_ai.bulk_sync.ops.BATCH_SIZE`, and a batch that comes back 429 or
  5xx is retried with exponential backoff, honouring ``Retry-After``;
* **every batch writes an audit row** — after each batch, success or failure, one
  :class:`BatchAudit` goes to the caller's :class:`AuditSink`.  A failed audit
  does not abort the run (auditing must never turn a good run into a failure) but
  it *is* recorded: the batch's outcome carries ``audited=False`` and the run's
  status degrades to ``partial``, so a missing row cannot hide;
* **a dry run performs no writes** — :func:`execute` defaults to ``dry_run=True``,
  returns the requests it *would* send and touches neither the client nor the
  sink.  Every test in ``tests/test_bulk_sync.py`` uses that default.

Nothing here decides *whether* an operation is allowed: the A-11 capability check
is the caller's, and :func:`execute` re-states it for the non-dry-run path so a
caller that forgot cannot write anyway.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from spotify_ai.bulk_sync import ops
from spotify_ai.bulk_sync import scope as scope_module
from spotify_ai.bulk_sync.ops import (
    TARGET_FOLLOWS,
    TARGET_LIBRARY,
    TARGET_PLAYLIST,
    SyncItem,
    SyncPlan,
)

logger = logging.getLogger(__name__)

#: How many times one request is attempted (the first try plus its retries).
MAX_ATTEMPTS = 4

#: The first backoff delay, in seconds.  Each further attempt doubles it.
BASE_DELAY_SECONDS = 1.0

#: The longest a single backoff sleep may be, whatever ``Retry-After`` says.
MAX_DELAY_SECONDS = 60.0

#: The reasons a non-dry-run execution stops before sending anything.
REFUSED_CAPABILITY = (
    "the token measurably lacks {scope}, so this write is refused (A-11)"
)
REFUSED_TRUNCATED = (
    "the playlist read was truncated, so the affected count is a floor — a write "
    "is refused until the whole playlist is read"
)
REFUSED_NO_CLIENT = "no Spotify client is configured, so nothing can be sent"
NO_ITEMS_REASON = (
    "nothing to do: the playlist is already in the state this operation wants"
)


class RateLimited(Exception):
    """Spotify answered 429.  ``retry_after`` is the header's own value, if any."""

    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class WriteFailed(Exception):
    """A write Spotify refused.  ``retryable`` says whether another try can help."""

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


@dataclass(frozen=True, slots=True)
class WriteCall:
    """One HTTP request a batch becomes — the whole of what an execution sends.

    It is a value, not a closure, so a dry run can hand back exactly the requests
    a real run would send and a test can assert them without a network.
    """

    op: str
    target: str
    method: str
    path: str
    items: int
    params: tuple[tuple[str, str], ...] = ()
    json: dict[str, Any] | None = None

    def describe(self) -> str:
        """A one-line rendering for the preview and the run's read-back."""
        return f"{self.method} {self.path} — {self.items} item(s)"


class BulkWriteClient(Protocol):
    """What the executor needs from a Spotify client — one method, no more."""

    async def send(self, call: WriteCall) -> None:
        """Perform *call*, raising :class:`RateLimited` or :class:`WriteFailed`."""


@dataclass(frozen=True, slots=True)
class BatchAudit:
    """The audit row one batch writes, whatever the batch's outcome."""

    op: str
    target: str
    playlist_id: int
    index: int
    total_batches: int
    items: int
    keys: tuple[str, ...]
    status: str
    attempts: int
    error: str | None = None

    def details(self) -> dict[str, Any]:
        """The JSON-safe body the sink stores alongside the row."""
        return {
            "op": self.op,
            "target": self.target,
            "playlist_id": self.playlist_id,
            "batch_index": self.index,
            "total_batches": self.total_batches,
            "items": self.items,
            "keys": list(self.keys),
            "attempts": self.attempts,
            "error": self.error,
        }


class AuditSink(Protocol):
    """Where a batch's audit row goes."""

    async def record(self, row: BatchAudit) -> None:
        """Persist *row*; raising is reported on the batch, never swallowed."""


class LearningRunSink:
    """The default sink: one ``learning_runs`` row per batch.

    ``learning_runs`` is the repository's existing audit trail (migration 010) and
    needs no new table, which matters because this campaign may not apply a
    migration to the live database.  ``kind`` is namespaced
    ``bulk_sync.<op>`` so these rows are distinguishable from the ingest and
    enrichment jobs that share the table.
    """

    def __init__(self, session: Any) -> None:
        self._session = session

    async def record(self, row: BatchAudit) -> None:
        from spotify_ai.db.models import LearningRun

        self._session.add(
            LearningRun(
                kind=f"bulk_sync.{row.op}",
                status="success" if row.status == "ok" else "error",
                items_processed=row.items,
                items_created=row.items if row.status == "ok" else 0,
                details=row.details(),
                error=row.error,
            )
        )
        await self._session.commit()


@dataclass(frozen=True, slots=True)
class BatchOutcome:
    """What one request did, and whether its audit row was written."""

    index: int
    items: int
    status: str
    attempts: int
    audited: bool
    error: str | None = None


@dataclass(frozen=True, slots=True)
class SyncRun:
    """The result of one execution (or one dry run)."""

    op: str
    target: str
    dry_run: bool
    status: str
    planned: int
    applied: int
    batches: tuple[BatchOutcome, ...]
    calls: tuple[WriteCall, ...]
    reason: str | None = None


# ---------------------------------------------------------------------------
# The request a batch becomes
# ---------------------------------------------------------------------------


def write_call_for(plan: SyncPlan, batch: Sequence[SyncItem], index: int) -> WriteCall:
    """The Spotify request batch *index* of *plan* becomes.

    Spotify's own shapes: ``/me/tracks`` takes the URIs in a JSON body;
    ``/me/following`` takes the artist ids in the query string (with
    ``type=artist``); a playlist removal takes ``{uri, positions}`` objects in a
    JSON body.  A batch is never longer than the plan's own
    :data:`~spotify_ai.bulk_sync.ops.BATCH_SIZE`.
    """
    if plan.target == TARGET_LIBRARY:
        return WriteCall(
            op=plan.op,
            target=plan.target,
            method="PUT" if plan.op == "like_all" else "DELETE",
            path="/me/tracks",
            items=len(batch),
            json={"ids": [item.request_value for item in batch]},
        )
    if plan.target == TARGET_FOLLOWS:
        return WriteCall(
            op=plan.op,
            target=plan.target,
            method="PUT" if plan.op == "follow_all" else "DELETE",
            path="/me/following",
            items=len(batch),
            params=(
                ("type", "artist"),
                ("ids", ",".join(item.request_value for item in batch)),
            ),
        )
    if plan.target == TARGET_PLAYLIST:
        if not plan.playlist_spotify_id:
            raise ValueError(ops.NO_PLAYLIST_IDENTITY)
        return WriteCall(
            op=plan.op,
            target=plan.target,
            method="DELETE",
            path=f"/playlists/{plan.playlist_spotify_id}/tracks",
            items=len(batch),
            json={
                "tracks": [
                    {"uri": item.request_value, "positions": list(item.positions)}
                    for item in batch
                ]
            },
        )
    raise ValueError(f"unknown sync target: {plan.target!r}")


def calls_for(plan: SyncPlan) -> tuple[WriteCall, ...]:
    """Every request *plan* would send, in order — what a dry run returns."""
    if plan.target == TARGET_PLAYLIST and not plan.playlist_spotify_id:
        return ()
    return tuple(
        write_call_for(plan, batch, index) for index, batch in enumerate(plan.chunks())
    )


# ---------------------------------------------------------------------------
# The executor
# ---------------------------------------------------------------------------


async def _send_with_backoff(
    client: BulkWriteClient,
    call: WriteCall,
    *,
    sleep: Callable[[float], Awaitable[None]],
    max_attempts: int,
    base_delay: float,
) -> tuple[int, str | None]:
    """Send *call*, retrying rate limits and transient failures.

    Returns ``(attempts, error)`` — ``error`` is ``None`` on success.  A refusal
    that another attempt cannot fix (:class:`WriteFailed` with
    ``retryable=False``) is returned immediately rather than retried.
    """
    delay = base_delay
    attempts = 0
    last: str | None = None
    while attempts < max_attempts:
        attempts += 1
        try:
            await client.send(call)
            return attempts, None
        except RateLimited as exc:
            last = str(exc) or "rate limited"
            wait = exc.retry_after if exc.retry_after is not None else delay
            retryable = True
        except WriteFailed as exc:
            last = str(exc) or "write failed"
            wait = delay
            retryable = exc.retryable
        except Exception as exc:  # noqa: BLE001 — an unknown failure gets one retry, then is reported
            last = f"{type(exc).__name__}: {exc}"
            wait = delay
            retryable = True
        if not retryable or attempts >= max_attempts:
            return attempts, last
        await sleep(min(max(wait, 0.0), MAX_DELAY_SECONDS))
        delay *= 2
    return attempts, last


async def _write_audit(sink: AuditSink | None, row: BatchAudit) -> bool:
    """Write one audit row; ``False`` when it could not be written."""
    if sink is None:
        return False
    try:
        await sink.record(row)
        return True
    except Exception as exc:  # noqa: BLE001 — auditing must never abort a run
        logger.warning(
            "bulk_sync audit row for %s batch %s failed: %s", row.op, row.index, exc
        )
        return False


async def _no_sleep(seconds: float) -> None:
    """The default sleep is real; tests inject their own so nothing waits."""
    await asyncio.sleep(seconds)


async def execute(
    plan: SyncPlan,
    client: BulkWriteClient | None,
    *,
    dry_run: bool = True,
    audit: AuditSink | None = None,
    report: Any = None,
    sleep: Callable[[float], Awaitable[None]] | None = None,
    max_attempts: int = MAX_ATTEMPTS,
    base_delay: float = BASE_DELAY_SECONDS,
) -> SyncRun:
    """Run *plan*, or (by default) do not run it at all.

    ``dry_run=True`` — the default, and what the tests use — returns the requests
    that *would* be sent and touches neither *client* nor *audit*.  With
    ``dry_run=False`` the plan is chunked, each batch is sent with backoff, and
    each batch writes one audit row before the next is attempted.

    The A-11 check is repeated here for the write path: a capability that is
    *measurably* missing refuses the run with A-11's reason, and a plan whose
    count is a floor is refused outright, because "at least N" is not a number to
    act on.
    """
    planned = plan.count
    if dry_run:
        return SyncRun(
            op=plan.op,
            target=plan.target,
            dry_run=True,
            status="dry_run",
            planned=planned,
            applied=0,
            batches=(),
            calls=calls_for(plan),
            reason=None,
        )

    view = scope_module.capability_view(report, plan.capability)
    if view.refuses:
        return SyncRun(
            op=plan.op,
            target=plan.target,
            dry_run=False,
            status="refused",
            planned=planned,
            applied=0,
            batches=(),
            calls=(),
            reason=REFUSED_CAPABILITY.format(
                scope=" / ".join(_scopes_for(plan.capability))
            ),
        )
    if not plan.exact:
        return SyncRun(
            op=plan.op,
            target=plan.target,
            dry_run=False,
            status="refused",
            planned=planned,
            applied=0,
            batches=(),
            calls=(),
            reason=REFUSED_TRUNCATED,
        )
    if planned == 0:
        return SyncRun(
            op=plan.op,
            target=plan.target,
            dry_run=False,
            status="ok",
            planned=0,
            applied=0,
            batches=(),
            calls=(),
            reason=NO_ITEMS_REASON,
        )
    if client is None:
        return SyncRun(
            op=plan.op,
            target=plan.target,
            dry_run=False,
            status="refused",
            planned=planned,
            applied=0,
            batches=(),
            calls=(),
            reason=REFUSED_NO_CLIENT,
        )

    waiter = sleep or _no_sleep
    chunks = plan.chunks()
    outcomes: list[BatchOutcome] = []
    calls: list[WriteCall] = []
    applied = 0
    for index, batch in enumerate(chunks):
        call = write_call_for(plan, batch, index)
        calls.append(call)
        attempts, error = await _send_with_backoff(
            client,
            call,
            sleep=waiter,
            max_attempts=max_attempts,
            base_delay=base_delay,
        )
        ok = error is None
        audited = await _write_audit(
            audit,
            BatchAudit(
                op=plan.op,
                target=plan.target,
                playlist_id=plan.playlist_id,
                index=index,
                total_batches=len(chunks),
                items=len(batch),
                keys=tuple(item.key for item in batch),
                status="ok" if ok else "error",
                attempts=attempts,
                error=error,
            ),
        )
        outcomes.append(
            BatchOutcome(
                index=index,
                items=len(batch),
                status="ok" if ok else "error",
                attempts=attempts,
                audited=audited,
                error=error,
            )
        )
        if ok:
            applied += len(batch)

    failed = sum(1 for outcome in outcomes if outcome.status != "ok")
    unaudited = sum(1 for outcome in outcomes if not outcome.audited)
    if failed and failed == len(outcomes):
        status = "error"
    elif failed or unaudited:
        status = "partial"
    else:
        status = "ok"
    reason = None
    if unaudited:
        reason = (
            f"{unaudited} batch(es) could not write their audit row; the run is "
            "recorded as partial rather than claimed clean"
        )
    return SyncRun(
        op=plan.op,
        target=plan.target,
        dry_run=False,
        status=status,
        planned=planned,
        applied=applied,
        batches=tuple(outcomes),
        calls=tuple(calls),
        reason=reason,
    )


def _scopes_for(capability: str) -> tuple[str, ...]:
    """The scopes behind capability *capability*, from A-11's own table."""
    from spotify_ai.services.spotify_scopes import CAPABILITY_BY_KEY

    entry = CAPABILITY_BY_KEY.get(capability)
    return entry.scopes if entry else ()
