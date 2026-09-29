"""D-9 · the six write-back operations, as plans over rows — never as calls.

The roadmap row names them exactly: *create / rename / reorder / delete a
playlist and add / remove tracks, all preview-first*.  This module is the
"preview-first" half — one :func:`plan` per operation, and one :func:`plan_all`
that plans all six over a playlist that was already read.

Three rules, each one an acceptance clause:

* **A plan is not a write.**  Every function here is pure: it turns rows into
  numbers, sentences and the exact request the engine *would* send.  The first
  statement of every plan says that nothing has been written.
* **An affordance is hidden unless A-11 measured the capability granted.**  The
  verdict is :func:`spotify_ai.bulk_sync.scope.capability_view`'s — the same
  reader D-7 uses — and :attr:`~WriteBackPlan.executable` is ``False`` for an
  absent or unreadable report.  That is the safe default the roadmap's "with it
  absent, every write affordance is hidden with a stated reason" asks for, and it
  is why the surface renders :attr:`~WriteBackPlan.hidden_reason` instead of a
  control.
* **The reason is stated, never implied.**  :attr:`~WriteBackPlan.blockers` is
  the ordered list of what stops the operation — the missing scope first, then
  the plan's own gaps (no Spotify id, no new name, nothing to change, a count
  that is only a floor).  A blocker is a sentence, because "the button is not
  there" is not a reason.

Nothing here calls Spotify, imports HTTP, or reads a database.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

from spotify_ai.bulk_sync import scope as scope_module

#: The one A-11 capability every operation in this module needs.  ``playlist_write``
#: covers ``playlist-modify-public`` + ``playlist-modify-private``; the key is
#: A-11's, not this item's, so the two surfaces gate on the identical measurement.
CAPABILITY = "playlist_write"

#: The six operations, in the roadmap row's own order —
#: "create/rename/reorder/delete a playlist and add/remove tracks".
OP_CREATE = "create_playlist"
OP_RENAME = "rename_playlist"
OP_REORDER = "reorder_playlist"
OP_DELETE = "delete_playlist"
OP_ADD = "add_tracks"
OP_REMOVE = "remove_tracks"

WRITEBACK_OPS: tuple[str, ...] = (
    OP_CREATE,
    OP_RENAME,
    OP_REORDER,
    OP_DELETE,
    OP_ADD,
    OP_REMOVE,
)

#: What each operation is, in the words the surface renders.
OP_TEXT: dict[str, str] = {
    OP_CREATE: "Create a playlist in your Spotify account",
    OP_RENAME: "Rename the playlist on Spotify",
    OP_REORDER: "Move one track to another position on Spotify",
    OP_DELETE: "Remove the playlist from your Spotify library",
    OP_ADD: "Add tracks to the playlist on Spotify",
    OP_REMOVE: "Remove tracks from the playlist on Spotify",
}

#: The local resource each operation changes.  ``playlist`` for all six: unlike
#: D-7's six, none of these touches the saved-tracks library or the follow list.
OP_TARGET: dict[str, str] = {op: "playlist" for op in WRITEBACK_OPS}

#: Spotify's documented ceiling for one ``POST``/``DELETE .../tracks`` request.
#: A plan longer than this is chunked by the engine, and the plan states how many
#: requests that is rather than pretending one call carries a thousand uris.
TRACK_BATCH = 100

#: How many rows of a resulting order a plan names.  The count is always the
#: whole order; the sample is bounded because a 400-row order does not belong in
#: one screenful, and a truncated list that looked complete would be a wrong
#: number.
ORDER_SAMPLE_LIMIT = 50

#: Operations whose count is a number of *changes*: a zero there means there is
#: nothing to do, which is stated rather than offered.
NOTHING_TO_DO_OPS: tuple[str, ...] = (OP_REORDER, OP_ADD, OP_REMOVE)

#: The Spotify host's own meaning of "delete a playlist".  The Web API has no hard
#: delete: ``DELETE /playlists/{id}/followers`` removes the playlist from the
#: owner's library (it keeps existing for its other followers).  The roadmap says
#: *delete*; the plan says what actually happens, because a control that claims
#: more than the call does is the failure this item exists to prevent.
DELETE_MEANS = (
    "Spotify's Web API has no hard delete: this removes the playlist from your "
    "library (DELETE /playlists/{id}/followers), which is the whole of what the "
    "API offers."
)


def _field(source: Any, name: str, default: Any = None) -> Any:
    """Read *name* off an object or a mapping, without caring which it is."""
    if isinstance(source, dict):
        return source.get(name, default)
    return getattr(source, name, default)


@dataclass(frozen=True, slots=True)
class PlanRow:
    """One membership row as a write-back needs it: where it is, what it is."""

    position: int
    uri: str
    label: str


@dataclass(frozen=True, slots=True)
class WriteBackPlan:
    """One operation, planned: its count, its sentences, its blockers.

    ``capability_state`` is A-11's three-way answer (``granted`` / ``hidden`` /
    ``not_measured``, see ``spotify_ai.bulk_sync.scope``) and ``executable`` is
    the single question a surface asks before rendering a control.
    """

    op: str
    playlist_id: int
    playlist_name: str
    spotify_id: str | None
    capability: str
    capability_state: str
    capability_measured: bool
    capability_reason: str | None
    count: int
    exact: bool
    executable: bool
    blockers: tuple[str, ...]
    spotify_playlist_id: str | None
    new_name: str | None
    public: bool
    from_position: int | None
    to_position: int | None
    uris: tuple[str, ...]
    positions: tuple[int, ...]
    order: tuple[PlanRow, ...]
    order_total: int
    moved_uri: str | None
    moved_index: int | None
    range_start: int | None
    insert_before: int | None
    statements: tuple[str, ...]
    notes: tuple[str, ...]
    #: Every row a removal would send — the *whole* set, not the display sample.
    #: ``order`` is cut at :data:`ORDER_SAMPLE_LIMIT` for the screen, and both the
    #: batching and the read-back verification were reading that cut instead of the
    #: plan, so a removal of more than 50 positions sent only the first 50 and then
    #: reported success (GitLab Duo found it in wave 23's review).  Empty for every
    #: operation that is not a removal.
    removal_rows: tuple[PlanRow, ...] = ()

    @property
    def text(self) -> str:
        """The operation's own sentence."""
        return OP_TEXT.get(self.op, self.op)

    @property
    def target(self) -> str:
        """The local resource this changes."""
        return OP_TARGET.get(self.op, "playlist")

    @property
    def writes(self) -> bool:
        """``False``, always — a plan is not a write (Phase D's standing rule)."""
        return False

    @property
    def batches(self) -> int:
        """How many requests Spotify's ceiling makes of this plan."""
        if self.op == OP_CREATE:
            return _batches(len(self.uris))
        if self.op in (OP_ADD, OP_REMOVE):
            return _batches(len(self.uris))
        return 1 if self.count else 0

    @property
    def hidden_reason(self) -> str:
        """The stated reason the affordance is not offered (``""`` when it is)."""
        return self.blockers[0] if self.blockers else ""

    @property
    def sample_truncated(self) -> bool:
        """Whether the named order is shorter than the order itself."""
        return len(self.order) < self.order_total


def _batches(count: int) -> int:
    """The number of ``TRACK_BATCH``-sized requests *count* items need."""
    return (count + TRACK_BATCH - 1) // TRACK_BATCH


def _label(row: Any) -> str:
    """One row's human label, falling back to its uri rather than to nothing."""
    title = _field(row, "title")
    artist = _field(row, "artist_name")
    if title and artist:
        return f"{artist} — {title}"
    uri = _field(row, "track_uri")
    return str(title or uri or "unknown track")


def plan_rows(rows: Sequence[Any]) -> tuple[PlanRow, ...]:
    """The rows a write-back can name: those carrying a Spotify track uri.

    A row without a uri is not a track Spotify has heard of, so it cannot appear
    in any call this package sends.  Those rows are *counted out* by the caller
    (see :func:`plan`) rather than dropped silently.
    """
    planned: list[PlanRow] = []
    for index, row in enumerate(rows):
        uri = _field(row, "track_uri")
        if not uri or not str(uri).strip():
            continue
        planned.append(
            PlanRow(
                position=int(_field(row, "position", index)),
                uri=str(uri).strip(),
                label=_label(row),
            )
        )
    return tuple(planned)


def _duplicate_positions(rows: Sequence[PlanRow]) -> tuple[int, ...]:
    """The positions of rows whose uri already appeared earlier in the order.

    This is D-5's dedupe rule, in Spotify's terms: the second and later
    occurrences are what a removal can name, because the first one is the row the
    playlist means to keep.
    """
    seen: set[str] = set()
    duplicates: list[int] = []
    for row in rows:
        if row.uri in seen:
            duplicates.append(row.position)
        else:
            seen.add(row.uri)
    return tuple(duplicates)


def _index_of(rows: Sequence[PlanRow], position: int) -> int:
    """The index in *rows* of the row at *position*, or *position* itself.

    Our positions come from a playlist read and are normally ``1..n``; falling
    back to the raw value keeps a sparse or zero-based read usable instead of
    indexing off the end of the list.
    """
    for index, row in enumerate(rows):
        if row.position == position:
            return index
    return position - 1 if position > 0 else 0


def reorder_order(
    rows: Sequence[PlanRow], from_position: int, to_position: int
) -> tuple[PlanRow, ...]:
    """The order after the row at *from_position* is moved to *to_position*.

    The move is "take this row out, put it at that index": every other row keeps
    its relative order, which is what Spotify's own ``range_start`` /
    ``insert_before`` pair does when the range is a single element.
    """
    order = list(rows)
    if not order:
        return ()
    source = max(0, min(_index_of(order, from_position), len(order) - 1))
    target = max(0, min(_index_of(order, to_position), len(order) - 1))
    order.insert(target, order.pop(source))
    return tuple(order)


def reorder_destination(
    rows: Sequence[PlanRow], from_position: int, to_position: int
) -> tuple[int, int, int]:
    """Spotify's ``(range_start, insert_before)`` and the destination index.

    ``insert_before`` is read against the list *before* the row is taken out, so
    a move downwards is one index further along than the destination it lands on.
    The returned destination is the index the row occupies once it has moved —
    the same index :func:`reorder_order` puts it at, which is what the read-back
    is checked against.
    """
    order = list(rows)
    if not order:
        return 0, 0, 0
    source = max(0, min(_index_of(order, from_position), len(order) - 1))
    target = max(0, min(_index_of(order, to_position), len(order) - 1))
    insert_before = target if target <= source else target + 1
    return source, min(insert_before, len(order)), target


def _capability_notes(
    view: Any,
) -> tuple[bool, str, bool, str | None, list[str]]:
    """A-11's verdict as the four values a plan carries, plus its reason sentence."""
    blocked: list[str] = []
    if view.hidden:
        if view.measured:
            reason = view.reason or "the write scope is not granted"
            blocked.append(
                f"Writing to Spotify is hidden: A-11 measured the token and it "
                f"does not carry playlist-modify-public / playlist-modify-private "
                f"— {reason}"
            )
        else:
            blocked.append(
                "Writing to Spotify is hidden: A-11 never measured the token's "
                "scopes, and an unmeasured scope is not a grant."
            )
    return view.enabled, view.state, view.measured, view.reason, blocked


def plan(
    op: str,
    rows: Sequence[Any],
    *,
    playlist_id: int,
    playlist_name: str,
    spotify_id: str | None = None,
    report: Any = None,
    new_name: str | None = None,
    public: bool = False,
    from_position: int | None = None,
    to_position: int | None = None,
    add_uris: Sequence[str] | None = None,
    remove_positions: Sequence[int] | None = None,
) -> WriteBackPlan:
    """Plan *op* over *rows* — a value, with nothing sent and nothing written.

    *rows* is any sequence of objects carrying ``position`` and ``track_uri``
    (``spotify_ai.bulk_sync.schemas``/``ops.SyncRow`` is the one the route
    passes).  Rows without a uri are excluded from every count and the exclusion
    is stated in the notes — a count that quietly dropped them would be a wrong
    number wearing the shape of a right one.

    Raises ``ValueError`` for an operation outside :data:`WRITEBACK_OPS`: an
    unknown operation is refused, never defaulted.
    """
    if op not in WRITEBACK_OPS:
        raise ValueError(f"unknown write-back operation {op!r}")
    ordered = plan_rows(rows)
    unnameable = len(tuple(rows)) - len(ordered)
    view = scope_module.capability_view(report, CAPABILITY)
    granted, state, measured, reason, blockers = _capability_notes(view)

    notes: list[str] = []
    if unnameable:
        notes.append(
            f"{unnameable} row(s) carry no Spotify track uri and cannot take part "
            f"in any call this sends; they are excluded from the count, not "
            f"hidden inside it."
        )

    name = (new_name or playlist_name).strip() or "Untitled"
    uris: tuple[str, ...] = ()
    positions: tuple[int, ...] = ()
    order: tuple[PlanRow, ...] = ()
    order_total = 0
    moved_uri: str | None = None
    moved_index: int | None = None
    range_start: int | None = None
    insert_before: int | None = None
    count = 0
    statements: list[str] = []

    #: Every row a removal would send.  Empty for the operations that remove
    #: nothing; the removal branch below fills it, uncut.
    removal_rows: tuple[PlanRow, ...] = ()

    if op == OP_CREATE:
        uris = tuple(row.uri for row in ordered)
        count = len(uris)
        order = ordered[:ORDER_SAMPLE_LIMIT]
        order_total = len(ordered)
        privacy = "public" if public else "private"
        statements = [
            f"Create a new playlist in your Spotify account named “{name}”.",
            f"It would start with {count:,} track(s), {privacy} — "
            f"{_batches(count)} request(s) at Spotify's {TRACK_BATCH}-uri ceiling.",
            "Nothing is created until this preview is confirmed.",
        ]
    elif op == OP_RENAME:
        count = 1
        statements = [
            f"Rename the Spotify playlist “{playlist_name}” to “{name}”.",
            "Nothing else about the playlist changes — not its tracks, not its privacy.",
            "Nothing is renamed until this preview is confirmed.",
        ]
    elif op == OP_REORDER:
        if ordered:
            start = from_position if from_position is not None else ordered[0].position
            end = to_position if to_position is not None else ordered[-1].position
            order = reorder_order(ordered, start, end)
            order_total = len(order)
            range_start, insert_before, destination = reorder_destination(
                ordered, start, end
            )
            moved = order[destination]
            moved_uri = moved.uri
            moved_index = destination
            count = 1
            statements = [
                f"Move “{moved.label}” to row {destination + 1} of {len(order):,} on "
                f"Spotify.",
                f"The playlist keeps all {len(order):,} rows; only their order changes.",
                "Nothing moves until this preview is confirmed.",
            ]
            notes.append(
                "Spotify moves the row against the order as it is now, so the "
                "request carries range_start/insert_before rather than the "
                "positions you see here."
            )
        else:
            blockers.append(
                "There is no row to move: this playlist has no track Spotify can name."
            )
            statements = ["Nothing to move."]
    elif op == OP_DELETE:
        count = 1
        statements = [
            f"Remove “{playlist_name}” from your Spotify library.",
            DELETE_MEANS,
            "Nothing is removed until this preview is confirmed.",
        ]
    elif op == OP_ADD:
        uris = (
            tuple(str(uri).strip() for uri in add_uris if str(uri).strip())
            if add_uris is not None
            else tuple(row.uri for row in ordered)
        )
        count = len(uris)
        order = tuple(
            PlanRow(position=index + 1, uri=uri, label=uri)
            for index, uri in enumerate(uris[:ORDER_SAMPLE_LIMIT])
        )
        order_total = len(uris)
        statements = [
            f"Add {count:,} track(s) to “{playlist_name}” on Spotify, in this "
            f"order — {_batches(count)} request(s) at Spotify's {TRACK_BATCH}-uri "
            f"ceiling.",
            "The count is what would be *sent*: this preview cannot know which of "
            "them the playlist already holds, so the read-back is what proves it.",
            "Nothing is added until this preview is confirmed.",
        ]
    else:  # OP_REMOVE
        if remove_positions is not None:
            wanted = tuple(int(value) for value in remove_positions)
            positions = tuple(row.position for row in ordered if row.position in wanted)
        else:
            positions = _duplicate_positions(ordered)
        by_position = {row.position: row.uri for row in ordered}
        uris = tuple(
            dict.fromkeys(by_position[p] for p in positions if p in by_position)
        )
        count = len(positions)
        #: The rows to remove, in position order and *uncut*: the batching and the
        #: verification both need the whole set, and ``order`` is only the screen's
        #: sample.
        removal_rows = tuple(
            PlanRow(position=p, uri=by_position[p], label=by_position[p])
            for p in positions
            if p in by_position
        )
        order = tuple(
            PlanRow(position=p, uri=by_position[p], label=by_position[p])
            for p in positions[:ORDER_SAMPLE_LIMIT]
            if p in by_position
        )
        order_total = len(positions)
        statements = [
            f"Remove {count:,} row(s) from “{playlist_name}” on Spotify.",
            "By default this is the dedupe rule: the second and later occurrence "
            "of a track, never the first.",
            "Nothing is removed until this preview is confirmed.",
        ]

    if op in NOTHING_TO_DO_OPS and count == 0:
        blockers.append("Nothing to do: this operation would send no request at all.")
    if op != OP_CREATE and not spotify_id:
        blockers.append(
            "This playlist has no Spotify id in our library, so there is no "
            "playlist on Spotify to write to."
        )
    if op == OP_RENAME and not (new_name or "").strip():
        blockers.append("A rename needs a new name; none was given.")

    return WriteBackPlan(
        op=op,
        playlist_id=int(playlist_id),
        playlist_name=playlist_name,
        spotify_id=spotify_id,
        capability=CAPABILITY,
        capability_state=state,
        capability_measured=measured,
        capability_reason=reason,
        count=count,
        exact=True,
        # A plan is executable only while A-11 says the scope is granted *and*
        # the plan itself has nothing left in its way.  Hidden is the default.
        executable=granted and not blockers,
        blockers=tuple(blockers),
        spotify_playlist_id=spotify_id,
        new_name=name,
        public=bool(public),
        from_position=from_position,
        to_position=to_position,
        uris=uris,
        positions=positions,
        order=order,
        order_total=order_total,
        removal_rows=removal_rows,
        moved_uri=moved_uri,
        moved_index=moved_index,
        range_start=range_start,
        insert_before=insert_before,
        statements=tuple(statements),
        notes=tuple(notes),
    )


def plan_all(
    rows: Sequence[Any],
    *,
    playlist_id: int,
    playlist_name: str,
    spotify_id: str | None = None,
    report: Any = None,
    new_name: str | None = None,
    public: bool = False,
    from_position: int | None = None,
    to_position: int | None = None,
    truncated: bool = False,
) -> tuple[WriteBackPlan, ...]:
    """All six operations over one playlist, in :data:`WRITEBACK_OPS` order (D-9).

    *truncated* records a read that stopped at its ceiling.  Every count below it
    is then a floor rather than a number, so each plan says so and none of them is
    executable — "we read 50,000 of them" is never rendered as "50,000".
    """
    plans = [
        plan(
            op,
            rows,
            playlist_id=playlist_id,
            playlist_name=playlist_name,
            spotify_id=spotify_id,
            report=report,
            new_name=new_name,
            public=public,
            from_position=from_position,
            to_position=to_position,
        )
        for op in WRITEBACK_OPS
    ]
    if not truncated:
        return tuple(plans)
    floored: list[WriteBackPlan] = []
    for planned in plans:
        blockers = (
            *planned.blockers,
            "The playlist read was truncated, so this count is a floor and no "
            "write is offered until it is read whole.",
        )
        floored.append(
            replace(planned, exact=False, executable=False, blockers=blockers)
        )
    return tuple(floored)
