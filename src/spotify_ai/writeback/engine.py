"""D-9 · the executor: the planned calls, then the read-back that settles it.

The engine is the only place in this package that touches the network, and its
shape is D-7's: the plan in, a :class:`WriteBackRun` out, and a ``dry_run`` flag
that defaults to *on*.  A dry run renders exactly the requests a real run would
send and sends nothing — which is what makes the confirmation button's effect
knowable before it is pressed (Phase D's standing rule), and what lets the tests
exercise the whole path without a Spotify token.

**Nothing is a success without a read-back.**  A real run sends its calls, then
re-reads the affected playlist through the API and hands the result to
:mod:`spotify_ai.writeback.verify`.  The run's status is
:data:`STATUS_OK` only when that verdict is *ok*; anything else is
:data:`STATUS_UNCONFIRMED` with the verifier's own sentence, and ``applied`` stays
0.  A 200 from Spotify is not evidence that the owner's account changed, so it is
never reported as one.

**A refused run sends nothing at all** — the gates are checked before a client is
even built: an unknown operation, a plan A-11's measurement does not permit, a
plan with a gap in it, or a count that is only a floor.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from spotify_ai.writeback import ops, verify
from spotify_ai.writeback.verify import ReadBack, ReadBackView

#: The run's outcomes.  ``ok`` is the only one that means "the account changed
#: and the re-read says so"; ``unconfirmed`` means the calls went out and the
#: re-read could not back them up.
STATUS_DRY_RUN = "dry_run"
STATUS_OK = "ok"
STATUS_UNCONFIRMED = "unconfirmed"
STATUS_REFUSED = "refused"
STATUS_NO_CLIENT = "no-client"
STATUS_ERROR = "error"


class WriteBackError(RuntimeError):
    """A call did not complete, or Spotify refused it, with its own message."""


@runtime_checkable
class WriteBackClient(Protocol):
    """Everything the executor needs from a client — and the tests need nothing more."""

    async def create_playlist(self, *, name: str, public: bool) -> str: ...

    async def rename_playlist(self, playlist_id: str, name: str) -> None: ...

    async def reorder_playlist(
        self,
        playlist_id: str,
        *,
        range_start: int,
        insert_before: int,
        range_length: int = 1,
    ) -> None: ...

    async def add_tracks(self, playlist_id: str, uris: list[str]) -> None: ...

    async def remove_tracks(
        self, playlist_id: str, rows: list[tuple[str, tuple[int, ...]]]
    ) -> None: ...

    async def delete_playlist(self, playlist_id: str) -> None: ...

    async def read_back(self, playlist_id: str) -> ReadBackView: ...


@dataclass(frozen=True, slots=True)
class WriteCall:
    """One request a plan would send, named before it is sent."""

    method: str
    path: str
    body: Any = None

    def describe(self) -> str:
        """The one-line form a dry run renders."""
        suffix = f" {_compact(self.body)}" if self.body is not None else ""
        return f"{self.method} {self.path}{suffix}"


def _compact(body: Any, limit: int = 120) -> str:
    """A short, deterministic rendering of a request body for the dry run."""
    text = repr(body)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _chunks(values: Sequence[Any], size: int) -> list[list[Any]]:
    """*values* in ``size``-long batches — Spotify's ceiling, applied locally."""
    return [list(values[index : index + size]) for index in range(0, len(values), size)]


def remove_batches(
    plan: ops.WriteBackPlan,
) -> list[list[tuple[str, tuple[int, ...]]]]:
    """The removal requests the plan needs: uris grouped with their positions.

    Spotify takes ``{"tracks": [{"uri": ..., "positions": [...]}]}``, and a single
    uri may appear at several positions.  The batches are cut at the same ceiling
    as the adds, because it is the same endpoint's limit.

    Iterates ``plan.removal_rows`` — the *whole* set — and not ``plan.order``,
    which is cut at :data:`ops.ORDER_SAMPLE_LIMIT` for the screen.  Reading the
    sample here sent the first 50 positions of a larger removal and dropped the
    rest silently.
    """
    grouped: dict[str, list[int]] = {}
    for row in plan.removal_rows or plan.order:
        grouped.setdefault(row.uri, []).append(row.position)
    rows = [(uri, tuple(positions)) for uri, positions in grouped.items()]
    return _chunks(rows, ops.TRACK_BATCH)


def calls_for(plan: ops.WriteBackPlan) -> tuple[WriteCall, ...]:
    """Every request *plan* would send, in order — no client, no network.

    The create case names the playlist the create call is about to make as
    ``{created}``, because its id does not exist until Spotify answers; the dry
    run says that rather than inventing a number.
    """
    if plan.op == ops.OP_CREATE:
        calls = [
            WriteCall(
                "POST",
                "/users/{owner}/playlists",
                {"name": plan.new_name, "public": plan.public},
            )
        ]
        calls.extend(
            WriteCall("POST", "/playlists/{created}/tracks", {"uris": chunk})
            for chunk in _chunks(list(plan.uris), ops.TRACK_BATCH)
        )
        return tuple(calls)
    playlist = plan.spotify_playlist_id or "{playlist}"
    if plan.op == ops.OP_RENAME:
        return (WriteCall("PUT", f"/playlists/{playlist}", {"name": plan.new_name}),)
    if plan.op == ops.OP_REORDER:
        return (
            WriteCall(
                "PUT",
                f"/playlists/{playlist}/tracks",
                {
                    "range_start": plan.range_start,
                    "insert_before": plan.insert_before,
                    "range_length": 1,
                },
            ),
        )
    if plan.op == ops.OP_ADD:
        return tuple(
            WriteCall("POST", f"/playlists/{playlist}/tracks", {"uris": chunk})
            for chunk in _chunks(list(plan.uris), ops.TRACK_BATCH)
        )
    if plan.op == ops.OP_REMOVE:
        return tuple(
            WriteCall(
                "DELETE",
                f"/playlists/{playlist}/tracks",
                {
                    "tracks": [
                        {"uri": uri, "positions": list(positions)}
                        for uri, positions in batch
                    ]
                },
            )
            for batch in remove_batches(plan)
        )
    return (WriteCall("DELETE", f"/playlists/{playlist}/followers"),)


@dataclass(frozen=True, slots=True)
class WriteBackRun:
    """One execution, dry or real, as the surface reads it back."""

    op: str
    dry_run: bool
    status: str
    applied: int
    calls: tuple[str, ...]
    read_back: ReadBack | None
    reason: str
    error: str = ""

    @property
    def ok(self) -> bool:
        """Whether the account is known to hold what the plan asked for."""
        return self.status == STATUS_OK

    @property
    def confirmed(self) -> bool:
        """The read-back verdict, spelled as a question a template can ask."""
        return bool(self.read_back and self.read_back.ok)


def _refusal(plan: ops.WriteBackPlan) -> str:
    """Why this plan may not be sent, in the stated words of its first blocker."""
    if plan.hidden_reason:
        return plan.hidden_reason
    return "This plan is not executable."


async def execute(
    plan: ops.WriteBackPlan,
    client: WriteBackClient | None,
    *,
    dry_run: bool = True,
) -> WriteBackRun:
    """Run *plan* — a dry run by default, and a read-back before any success.

    A dry run needs no client and is always allowed: it returns the calls the
    plan would send.  A real run is refused unless the plan is executable
    (A-11's measurement granted *and* the plan itself complete), needs a client,
    and only reports :data:`STATUS_OK` when the re-read confirms it.
    """
    calls = calls_for(plan)
    rendered = tuple(call.describe() for call in calls)

    if dry_run:
        return WriteBackRun(
            op=plan.op,
            dry_run=True,
            status=STATUS_DRY_RUN,
            applied=0,
            calls=rendered,
            read_back=None,
            reason="Dry run: these requests were not sent.",
        )
    if not plan.executable:
        return WriteBackRun(
            op=plan.op,
            dry_run=False,
            status=STATUS_REFUSED,
            applied=0,
            calls=rendered,
            read_back=None,
            reason=_refusal(plan),
        )
    if client is None:
        return WriteBackRun(
            op=plan.op,
            dry_run=False,
            status=STATUS_NO_CLIENT,
            applied=0,
            calls=rendered,
            read_back=None,
            reason=(
                "No Spotify token is configured on this instance, so the write "
                "could not be attempted."
            ),
        )

    target = plan.spotify_playlist_id or ""
    try:
        target = await _send(plan, client, target)
    except WriteBackError as exc:
        return WriteBackRun(
            op=plan.op,
            dry_run=False,
            status=STATUS_ERROR,
            applied=0,
            calls=rendered,
            read_back=None,
            reason="The write was refused by Spotify or did not complete.",
            error=str(exc),
        )

    try:
        view = await client.read_back(target)
    except WriteBackError as exc:
        return WriteBackRun(
            op=plan.op,
            dry_run=False,
            status=STATUS_UNCONFIRMED,
            applied=0,
            calls=rendered,
            read_back=None,
            reason=(
                "The write was sent, but the playlist could not be re-read, so "
                "nothing is claimed about it."
            ),
            error=str(exc),
        )

    verdict = verify.verify(plan, view)
    return WriteBackRun(
        op=plan.op,
        dry_run=False,
        status=STATUS_OK if verdict.ok else STATUS_UNCONFIRMED,
        applied=plan.count if verdict.ok else 0,
        calls=rendered,
        read_back=verdict,
        reason=(
            "The re-read confirms it."
            if verdict.ok
            else "The re-read does not confirm it."
        ),
    )


async def _send(plan: ops.WriteBackPlan, client: WriteBackClient, target: str) -> str:
    """Send the plan's calls, returning the playlist the read-back must look at."""
    if plan.op == ops.OP_CREATE:
        created = await client.create_playlist(
            name=plan.new_name or "", public=plan.public
        )
        for chunk in _chunks(list(plan.uris), ops.TRACK_BATCH):
            await client.add_tracks(created, chunk)
        return created
    if plan.op == ops.OP_RENAME:
        await client.rename_playlist(target, plan.new_name or "")
        return target
    if plan.op == ops.OP_REORDER:
        await client.reorder_playlist(
            target,
            range_start=int(plan.range_start or 0),
            insert_before=int(plan.insert_before or 0),
            range_length=1,
        )
        return target
    if plan.op == ops.OP_ADD:
        for chunk in _chunks(list(plan.uris), ops.TRACK_BATCH):
            await client.add_tracks(target, chunk)
        return target
    if plan.op == ops.OP_REMOVE:
        for batch in remove_batches(plan):
            await client.remove_tracks(target, batch)
        return target
    await client.delete_playlist(target)
    return target
