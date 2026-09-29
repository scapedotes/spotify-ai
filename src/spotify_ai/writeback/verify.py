"""D-9 · the read-back: a re-read through the API, turned into a verdict.

The roadmap's last clause is the one this module exists for: *nothing claims
success without a read-back*.  A write to Spotify answers with a snapshot id and
an HTTP status, and neither of those is evidence that the owner's account now
holds what was asked for — a 200 on a reorder that landed somewhere else is still
a 200.  So the engine sends the plan, **re-reads the playlist through the API**,
and asks this module what the re-read says.

Each verifier is a pure function of the plan and a :class:`ReadBackView` — the
playlist as the API returned it — and each one answers *no* when it cannot tell,
which is the whole point: "we could not confirm it" and "it worked" are different
answers, and the first one must never be reported as the second.

What each operation is checked against:

=================  ==========================================================
create             the new playlist is reachable by its id, carries the name
                   the plan stated, and holds at least the planned tracks
rename             the playlist's name is the name the plan stated
reorder            the moved uri sits at the index the plan said it would
add                every uri the plan sent is present in the playlist
remove             none of the removed uris still sits at the position it was
                   removed from
delete             the playlist is no longer reachable (404 / left the library)
=================  ==========================================================
"""

from dataclasses import dataclass

from spotify_ai.writeback import ops

#: What a read-back says when the playlist is shorter than the plan expects
#: because the read hit its own page ceiling: a check that could not look at
#: every row is *unconfirmed*, never confirmed.
_TRUNCATED = "the read-back was truncated, so it could not confirm every row"


@dataclass(frozen=True, slots=True)
class ReadBackView:
    """One playlist as the API returned it after a write.

    ``present`` is ``False`` when the re-read of the playlist answered 404 — the
    only thing a delete can be checked against.  ``uris`` is the track order the
    re-read saw, bounded by the reader's own page ceiling, and ``truncated``
    records that the bound was hit.
    """

    playlist_id: str
    name: str | None = None
    uris: tuple[str, ...] = ()
    total: int | None = None
    present: bool = True
    truncated: bool = False


@dataclass(frozen=True, slots=True)
class ReadBack:
    """The verdict, and the sentence a surface renders with it."""

    ok: bool
    detail: str


def _missing(
    wanted: tuple[str, ...], seen: tuple[str, ...], limit: int = 5
) -> tuple[str, ...]:
    """The first few of *wanted* that *seen* does not hold."""
    present = set(seen)
    return tuple(uri for uri in wanted if uri not in present)[:limit]


def verify_create(plan: ops.WriteBackPlan, view: ReadBackView) -> ReadBack:
    """The new playlist exists, is named what the plan promised, holds the tracks."""
    if not view.present:
        return ReadBack(
            False,
            f"the created playlist {view.playlist_id} could not be re-read through "
            f"the API, so its creation is unconfirmed",
        )
    if view.name != plan.new_name:
        return ReadBack(
            False,
            f"the playlist re-read as “{view.name}” rather than “{plan.new_name}”",
        )
    if view.total is not None and view.total != len(plan.uris):
        return ReadBack(
            False,
            f"the created playlist holds {view.total} track(s) and the plan created "
            f"it with {len(plan.uris)}",
        )
    if plan.uris and view.truncated:
        return ReadBack(False, _TRUNCATED)
    missing = _missing(plan.uris, view.uris)
    if missing:
        return ReadBack(
            False,
            f"the created playlist holds {view.total if view.total is not None else len(view.uris)} "
            f"track(s) and is missing {len(missing)} of the {len(plan.uris)} that were sent",
        )
    return ReadBack(
        True,
        f"re-read playlist {view.playlist_id}: “{view.name}”, "
        f"{view.total if view.total is not None else len(view.uris)} track(s)",
    )


def verify_rename(plan: ops.WriteBackPlan, view: ReadBackView) -> ReadBack:
    """The playlist's name is the name the plan stated."""
    if not view.present:
        return ReadBack(False, f"playlist {view.playlist_id} could not be re-read")
    if view.name != plan.new_name:
        return ReadBack(
            False,
            f"the playlist re-read as “{view.name}” rather than “{plan.new_name}”",
        )
    return ReadBack(True, f"re-read name: “{view.name}”")


def verify_reorder(plan: ops.WriteBackPlan, view: ReadBackView) -> ReadBack:
    """The moved uri sits at the index the plan said it would."""
    if not view.present:
        return ReadBack(False, f"playlist {view.playlist_id} could not be re-read")
    if plan.moved_uri is None or plan.moved_index is None:
        return ReadBack(False, "the plan carries no row to check the order against")
    if view.truncated and plan.moved_index >= len(view.uris):
        return ReadBack(False, _TRUNCATED)
    if plan.moved_index >= len(view.uris):
        return ReadBack(
            False,
            f"the re-read holds {len(view.uris)} row(s) and has no row "
            f"{plan.moved_index + 1} to check",
        )
    found = view.uris[plan.moved_index]
    if found != plan.moved_uri:
        return ReadBack(
            False,
            f"row {plan.moved_index + 1} re-read as {found} rather than the moved "
            f"{plan.moved_uri}",
        )
    return ReadBack(True, f"re-read row {plan.moved_index + 1}: {found}")


def verify_add(plan: ops.WriteBackPlan, view: ReadBackView) -> ReadBack:
    """Every uri the plan sent is present in the playlist."""
    if not view.present:
        return ReadBack(False, f"playlist {view.playlist_id} could not be re-read")
    if not plan.uris:
        return ReadBack(False, "the plan sent no uri, so there is nothing to confirm")
    missing = _missing(plan.uris, view.uris)
    if missing and view.truncated:
        return ReadBack(False, _TRUNCATED)
    if missing:
        return ReadBack(
            False,
            f"{len(missing)} of the {len(plan.uris)} added uri(s) are not in the "
            f"playlist re-read",
        )
    return ReadBack(
        True,
        f"re-read {view.total if view.total is not None else len(view.uris)} row(s): "
        f"every one of the {len(plan.uris)} added uri(s) is there",
    )


def verify_remove(plan: ops.WriteBackPlan, view: ReadBackView) -> ReadBack:
    """None of the removed rows still sits at the position it was removed from.

    Checks the plan's *whole* removal set (``removal_rows``), not the screen's
    sample: verifying ``order`` alone confirmed the first 50 positions and
    reported "no removed row is still in place" for a removal that had sent
    hundreds.  If only the cut sample is available, the read-back is *not* a
    confirmation and says so rather than guessing.
    """
    if not view.present:
        return ReadBack(False, f"playlist {view.playlist_id} could not be re-read")
    rows = plan.removal_rows or plan.order
    if not rows:
        return ReadBack(
            False, "the plan names no position, so there is nothing to confirm"
        )
    if plan.sample_truncated and not plan.removal_rows:
        return ReadBack(
            False,
            f"{plan.order_total} position(s) were to be removed but the plan "
            f"carries only the first {len(plan.order)}, so the read-back cannot "
            f"confirm them",
        )
    if view.truncated and max(row.position for row in rows) > len(view.uris):
        return ReadBack(False, _TRUNCATED)
    still: list[str] = []
    for row in rows:
        index = row.position - 1
        if 0 <= index < len(view.uris) and view.uris[index] == row.uri:
            still.append(str(row.position))
    if still:
        return ReadBack(
            False,
            f"{len(still)} row(s) still hold the removed track at the position it "
            f"was removed from ({', '.join(still[:5])})",
        )
    return ReadBack(
        True,
        f"re-read {len(view.uris)} row(s): no removed row of {len(rows)} is still "
        f"in place",
    )


def verify_delete(plan: ops.WriteBackPlan, view: ReadBackView) -> ReadBack:
    """The playlist is no longer reachable through the API."""
    if view.present:
        return ReadBack(
            False,
            f"playlist {view.playlist_id} is still reachable after the removal, so "
            f"it is unconfirmed",
        )
    return ReadBack(True, f"re-read playlist {view.playlist_id}: gone (404)")


_VERIFIERS = {
    ops.OP_CREATE: verify_create,
    ops.OP_RENAME: verify_rename,
    ops.OP_REORDER: verify_reorder,
    ops.OP_ADD: verify_add,
    ops.OP_REMOVE: verify_remove,
    ops.OP_DELETE: verify_delete,
}


def verify(plan: ops.WriteBackPlan, view: ReadBackView) -> ReadBack:
    """Check *plan* against the re-read *view* — one entry point for the engine."""
    verifier = _VERIFIERS.get(plan.op)
    if verifier is None:
        return ReadBack(False, f"no read-back check exists for {plan.op!r}")
    return verifier(plan, view)
