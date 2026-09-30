"""The studio's front door: one resolved request plus the rows it names (D-5).

:mod:`spotify_ai.playlist_studio.edits` is the rules — pure functions over rows
it is handed; :mod:`spotify_ai.playlist_studio.schemas` is the payload.  This
module is the middle the two were missing: it takes an :class:`~edits.EditRequest`
(a URL, resolved) together with the :class:`~edits.PlaylistSource` rows that
request names, applies the operation the request asks for, and returns the
:class:`~schemas.StudioPreview` the surface renders.

**The order of the two steps, stated once.**  Every operation that removes rows
(``merge``, ``dedupe``) removes them from the *concatenation in the order the
sources were given* and only then applies the requested order rule to what
survived.  That is one rule rather than two: the survivor of a duplicate pair is
the row the playlist's own order reaches first, which is the only choice that
needs no further justification, and re-ordering the result cannot change which
row was kept.  :func:`assemble` states it in ``notes`` for every result, so a
reader of the preview does not have to infer it from the diff.

**Nothing here writes.**  The preview is the product: D-9 is the item that
writes to Spotify, behind A-11's scope check, and this module has no client to
call.  The absence is a property of the module, not a promise about callers.

**One seed, derived or given.**  ``?seed=`` when the caller supplied one, and
otherwise :func:`edits.derive_seed` over the request's own identity — so the
shuffle of a URL is reproducible without the caller inventing anything, and the
seed that was used travels in the payload and in every link.

**A missing axis is stated, never faked.**  The decade split needs a release date
this catalogue does not hold (:class:`~edits.SplitUnavailable`, the D-4 gap); a
``?split=`` naming no axis is not a split.  Both return ``status="unavailable"``
with the reason in ``notes`` and the rows left as they were read — which is the
honest description of an edit that did not happen.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from spotify_ai.playlist_studio import edits, schemas
from spotify_ai.playlist_studio.edits import (
    DEDUPE_KEY_DEFS,
    EDIT_OPS,
    OP_TEXT,
    ORDER,
    SHUFFLE_ALGORITHM,
    EditRequest,
    PlaylistSource,
    SplitUnavailable,
    dedupe_rows,
    derive_seed,
    merge,
    order_rows,
    resolve_edit_request,
    shuffle_rows,
    split,
)

#: The operation ran and its result is below.
STATUS_OK = "ok"
#: The operation asked for a playlist this library does not hold.
STATUS_MISSING_PLAYLIST = "missing_playlist"
#: The operation is not available against this data; ``notes`` says why.
STATUS_UNAVAILABLE = "unavailable"

#: The sizes ``?op=split&split=n`` offers as links.  Not a default: a split by N
#: with no N is refused rather than silently given one, and these are the choices
#: the surface puts in front of the caller instead.
SPLIT_SIZE_CHOICES: tuple[int, ...] = (10, 25, 50, 100)

#: The text beside a shuffle's seed, rendered with the algorithm's name.
SHUFFLE_TEXT = (
    f"{SHUFFLE_ALGORITHM}: rows ordered by SHA-256 of the seed and the row's "
    "playlist and membership id — the same seed and the same rows give the same "
    "order, in this process or any other"
)


def seed_for(request: EditRequest) -> int:
    """The seed this request shuffles with: its own ``?seed=``, or a derived one.

    Deriving from the request's identity (the operation, the playlist ids, the
    order rule) is what makes an unseeded shuffle *still* reproducible: the same
    URL gives the same order tomorrow, and the payload says which seed it used.
    """
    if request.seed is not None:
        return request.seed
    return derive_seed((request.op, *request.playlist_ids, request.order))


def _int_list(values: Any) -> list[int]:
    """Every integer in *values* — a list, a repeated key, or ``"879,880"``."""
    items = (
        list(values)
        if isinstance(values, (list, tuple))
        else ([values] if values is not None else [])
    )
    found: list[int] = []
    for item in items:
        for part in str(item).split(","):
            text = part.strip()
            if not text:
                continue
            try:
                found.append(int(text))
            except ValueError:
                continue
    return found


def _raw_playlist_ids(raw: Mapping[str, Any] | Any) -> list[int]:
    """The ``playlist_id`` parameters of *raw*, whether repeated or comma-joined."""
    getter = getattr(raw, "getlist", None)
    values = getter("playlist_id") if callable(getter) else raw.get("playlist_id")
    return _int_list(values)


def request_for_path(
    path_playlist_id: int, raw: Mapping[str, Any] | Any
) -> EditRequest:
    """The request a studio URL asks for (D-5).

    The playlist in the *path* is the first source and any ``?playlist_id=``
    parameters follow it, in order — that is how a merge is reached from the
    playlist the owner is looking at, and why the merge's concatenation order is
    the order the caller wrote rather than the order a set happened to keep.
    Every other parameter is read by :func:`edits.resolve_edit_request`, so the
    page and any future API cannot validate differently.
    """
    merged: dict[str, Any] = dict(raw.items())
    extras = [value for value in _raw_playlist_ids(raw) if value != path_playlist_id]
    merged["playlist_id"] = [str(path_playlist_id), *extras]
    return resolve_edit_request(merged)


@dataclass(frozen=True, slots=True)
class StudioLink:
    """One choice the studio page offers, as a plain link (the D-1/D-4 rule).

    ``group`` is which block the link belongs to (the operation switcher, the
    order rules, the dedupe keys, the split axes, the seeds), ``active`` whether
    it is the choice in force for this response.
    """

    group: str
    label: str
    href: str
    active: bool = False


def _base_params(request: EditRequest, path_playlist_id: int) -> dict[str, list[str]]:
    """The query parameters a studio link carries forward.

    Built from the *resolved* request rather than from the raw query string, so
    a link cannot carry forward a value the resolver rejected, and every link is
    a valid studio URL by construction.
    """
    params: dict[str, list[str]] = {
        "op": [request.op],
        "order": [request.order],
        "sample": [str(request.sample_limit)],
    }
    if request.seed is not None:
        params["seed"] = [str(request.seed)]
    if request.op in ("merge", "dedupe"):
        params["key"] = [request.dedupe_key]
    if request.op == "merge" and not request.dedupe:
        params["dedupe"] = ["0"]
    if request.split_mode is not None:
        params["split"] = [request.split_mode]
    if request.split_size is not None:
        params["size"] = [str(request.split_size)]
    extras = [p for p in request.playlist_ids if p != path_playlist_id]
    if extras:
        params["playlist_id"] = [str(p) for p in extras]
    return params


def studio_links(request: EditRequest, path_playlist_id: int) -> tuple[StudioLink, ...]:
    """Every choice the studio page offers for *request*, as URL-encoded links.

    The page renders these as ordinary ``<a href>``, so the editing block's state
    is the URL (D-1's rule for the library sheet, applied to the editing block):
    a link is shareable, a back tap restores the previous operation, and the
    whole surface works with JavaScript off.
    """
    base = _base_params(request, path_playlist_id)
    path = f"/playlist/{path_playlist_id}/studio"

    def href(**overrides: list[str]) -> str:
        params = {key: list(values) for key, values in base.items()}
        for key, values in overrides.items():
            if values and any(value != "" for value in values):
                params[key] = list(values)
            else:
                params.pop(key, None)
        return f"{path}?{urlencode(params, doseq=True)}"

    links: list[StudioLink] = [
        StudioLink(
            group="op",
            label=f"{op} — {OP_TEXT[op]}",
            href=href(op=[op]),
            active=op == request.op,
        )
        for op in EDIT_OPS
    ]

    if request.op in ("order", "shuffle"):
        links.extend(
            StudioLink(
                group="order",
                label=f"order by {name} — {rule.text}",
                href=href(order=[name]),
                active=name == request.order,
            )
            for name, rule in ORDER.items()
        )
    if request.op == "shuffle":
        seed = seed_for(request)
        links.append(
            StudioLink(
                group="seed",
                label=f"seed {seed} (this order)",
                href=href(seed=[str(seed)]),
                active=request.seed == seed,
            )
        )
        links.append(
            StudioLink(
                group="seed",
                label=f"seed {seed + 1} (a different order)",
                href=href(seed=[str(seed + 1)]),
                active=False,
            )
        )
    if request.op in ("merge", "dedupe"):
        links.extend(
            StudioLink(
                group="key",
                label=f"dedupe on {name} — {definition.description}",
                href=href(key=[name]),
                active=name == request.dedupe_key,
            )
            for name, definition in DEDUPE_KEY_DEFS.items()
        )
    if request.op == "merge":
        links.append(
            StudioLink(
                group="dedupe",
                label="keep duplicates — a plain concatenation",
                href=href(dedupe=["0"]),
                active=not request.dedupe,
            )
        )
        links.append(
            StudioLink(
                group="dedupe",
                label=f"remove duplicates on {request.dedupe_key}",
                href=href(),
                active=request.dedupe,
            )
        )
    if request.op == "split":
        links.extend(
            StudioLink(
                group="axis",
                label=f"split by {mode}",
                # Switching axis drops the other axis's parameters — a size belongs
                # to "by n" and a key to the dedupe operations — and an empty
                # override is how ``href`` is told to drop rather than to set.
                href=(
                    href(split=[mode])
                    if mode == "n"
                    else href(split=[mode], size=[""], key=[""])
                ),
                active=mode == (request.split_mode or ""),
            )
            for mode in edits.SPLIT_MODES
        )
        links.extend(
            StudioLink(
                group="size",
                label=f"{count} per part",
                href=href(split=[request.split_mode or "n"], size=[str(count)]),
                active=request.split_size == count
                and (request.split_mode or "n") == "n",
            )
            for count in SPLIT_SIZE_CHOICES
        )
    return tuple(links)


def _dedupe_view(report: Any, sample_limit: int) -> schemas.DedupeView:
    """*report* as the payload renders it: the exact counts, then a sample."""
    return schemas.DedupeView(
        key=report.key,
        key_description=report.key_description,
        kind=report.kind,
        input_rows=report.input_rows,
        kept_rows=report.kept_rows,
        removed_count=report.removed_count,
        groups=report.groups,
        removed=[
            schemas.RemovedDuplicate.model_validate(row)
            for row in report.removed[:sample_limit]
        ],
        sample_truncated=report.removed_count > sample_limit,
        removed_by_source=report.removed_label_counts,
        unidentified_count=report.unidentified_count,
        unidentified=[
            schemas.RowRefView.model_validate(row)
            for row in report.unidentified[:sample_limit]
        ],
    )


def _split_view(plan: Any, sample_limit: int) -> schemas.SplitView:
    """*plan* as the payload renders it: every part, its exact count, a sample."""
    return schemas.SplitView(
        mode=plan.mode,
        mode_text=plan.mode_text,
        size=plan.size,
        total_rows=plan.total_rows,
        counts=plan.counts,
        parts=[
            schemas.SplitPartView(
                label=part.label,
                count=part.count,
                sample=[
                    schemas.StudioTrack.of(row) for row in part.rows[:sample_limit]
                ],
                sample_truncated=part.count > sample_limit,
            )
            for part in plan.parts
        ],
        notes=list(plan.notes),
    )


#: The sentence every preview carries: which of the two steps came first.
REMOVAL_ORDER_NOTE = (
    "removals are decided in the order the sources were read (the playlist's own "
    "order, then the order the merge was given) and the requested order rule is "
    "applied to what survived — so the row that is kept is the one that order "
    "reaches first"
)


def _normalize_view(
    plan: edits.NormalizePlan, sample_limit: int
) -> schemas.NormalizeView:
    """The rendered form of a normalize plan (D-11).

    The sample is capped by the same ``sample_limit`` every other block uses, so a
    12,000-row playlist renders as many rows here as it does anywhere else — and
    ``measured_count`` still states the whole truth.
    """
    return schemas.NormalizeView(
        target_lufs=plan.target,
        text=edits.NORMALIZE_TEXT,
        measured_count=plan.measured,
        unmeasured_count=plan.unmeasured,
        max_step_before=plan.max_step_before,
        max_step_after=plan.max_step_after,
        gains=[
            schemas.NormalizeGainView(
                playlist_track_id=gain.row.playlist_track_id,
                title=gain.row.title,
                loudness=gain.loudness,
                gain_db=gain.gain_db,
            )
            for gain in plan.gains[:sample_limit]
        ],
    )


def assemble(
    request: EditRequest,
    sources: Sequence[PlaylistSource],
    *,
    missing: Sequence[int] = (),
) -> schemas.StudioPreview:
    """Apply *request* to *sources* and render the preview (D-5's five criteria).

    Pure: same request and same rows, same preview.  ``missing`` names the
    playlist ids the caller asked for that this library does not hold; they are
    stated in ``notes`` and set ``status="missing_playlist"`` rather than being
    dropped, because a merge over two playlists that quietly answered for one of
    them is the failure class this item exists to remove.
    """
    statements = list(edits.plan_in_words(request, seed_for(request)))
    notes: list[str] = []
    rows = tuple(row for source in sources for row in source.rows)
    status = STATUS_OK
    duplicates: schemas.DedupeView | None = None
    split_view: schemas.SplitView | None = None
    shuffle_view: schemas.ShuffleView | None = None
    normalize_view: schemas.NormalizeView | None = None

    if missing:
        status = STATUS_MISSING_PLAYLIST
        notes.append(
            "no playlist in this library carries id "
            + ", ".join(str(one) for one in missing)
            + " — nothing was read for it and it is not in the result"
        )

    if request.op == "merge":
        if len(sources) < 2:
            notes.append(
                "a merge of one source is that source's own list; no other "
                "playlist was named (?playlist_id=<id> adds one)"
            )
        plan = merge(sources, dedupe=request.dedupe, key=request.dedupe_key)
        rows = plan.rows
        notes.extend(plan.notes)
        if plan.duplicates is not None:
            duplicates = _dedupe_view(plan.duplicates, request.sample_limit)
        notes.append(REMOVAL_ORDER_NOTE)
        rows = order_rows(rows, request.order)

    elif request.op == "dedupe":
        result = dedupe_rows(rows, request.dedupe_key)
        duplicates = _dedupe_view(result.report, request.sample_limit)
        notes.append(REMOVAL_ORDER_NOTE)
        rows = order_rows(result.rows, request.order)

    elif request.op == "order":
        rows = order_rows(rows, request.order)

    elif request.op == "shuffle":
        seed = seed_for(request)
        rows = shuffle_rows(order_rows(rows, request.order), seed)
        shuffle_view = schemas.ShuffleView(
            algorithm=SHUFFLE_ALGORITHM, seed=seed, text=SHUFFLE_TEXT
        )

    elif request.op == "normalize":
        plan = edits.normalize_rows(rows)
        rows = plan.rows
        notes.extend(plan.notes)
        normalize_view = _normalize_view(plan, request.sample_limit)

    else:  # "split"
        ordered = order_rows(rows, request.order)
        size = request.split_size
        if request.split_mode is None:
            status = STATUS_UNAVAILABLE
            notes.append(
                "no split axis was named, so nothing was split; split by one of "
                + ", ".join(edits.SPLIT_MODES)
                + " with ?op=split&split=<axis>"
            )
            rows = ordered
        elif request.split_mode == "n" and (size is None or size < 1):
            status = STATUS_UNAVAILABLE
            notes.append(
                "split by n needs a part size of at least 1 and none was named; "
                f"add ?size=<rows> (the page offers {', '.join(str(c) for c in SPLIT_SIZE_CHOICES)})"
            )
            rows = ordered
        else:
            try:
                plan = split(ordered, request.split_mode, size)
            except SplitUnavailable as exc:
                status = STATUS_UNAVAILABLE
                notes.append(exc.reason)
                rows = ordered
            else:
                split_view = _split_view(plan, request.sample_limit)
                notes.extend(plan.notes)
                rows = tuple(row for part in plan.parts for row in part.rows)

    short = [source for source in sources if len(source.rows) < source.rows_total]
    if short and not any("were read" in note for note in notes):
        # A merge states each short read per source already (``MergePlan.notes``);
        # every other operation gets the same sentence from here, because a count
        # over a truncated read is a count over *these* rows and not the playlist.
        notes.append(
            "read short of "
            + "; ".join(
                f"{source.name} (#{source.playlist_id}: {len(source.rows)} of "
                f"{source.rows_total} rows)"
                for source in short
            )
            + " — this edit covers only the rows read, and every count above is "
            "about those"
        )

    result_count = len(rows)
    sample = rows[: request.sample_limit]
    return schemas.StudioPreview(
        status=status,
        op=request.op,
        op_text=OP_TEXT[request.op],
        statements=statements,
        sources=[
            schemas.SourceView(
                playlist_id=source.playlist_id,
                name=source.name,
                rows_read=len(source.rows),
                rows_total=source.rows_total,
                truncated=len(source.rows) < source.rows_total,
            )
            for source in sources
        ],
        read_rows=sum(len(source.rows) for source in sources),
        read_truncated=any(len(source.rows) < source.rows_total for source in sources),
        result_count=result_count,
        result=[schemas.StudioTrack.of(row) for row in sample],
        result_truncated=result_count > len(sample),
        order=schemas.OrderView(
            name=request.order,
            keys=list(ORDER[request.order].keys),
            text=ORDER[request.order].text,
        ),
        shuffle=shuffle_view,
        duplicates=duplicates,
        split=split_view,
        normalize=normalize_view,
        skipped=[
            schemas.SkippedParamView(name=one.name, value=one.value, reason=one.reason)
            for one in request.skipped
        ],
        notes=notes,
    )
