"""D-7's rules: the six sync operations, as pure functions over playlist rows.

IMG-7's *syncing tools* are six, and ``docs/image-inspiration-inventory.md``
transcribes them verbatim: **Like all songs**, **Unlike all songs**, **Remove
liked songs**, **Remove unliked songs**, **Follow all artists**, **Unfollow all
artists**.  The roadmap compresses the middle pair into "remove liked-but-unliked";
they are kept as two operations here, because they select two different sets and a
preview that merged them would state one number for two operations.

The reference set is always the playlist:

===============  =================================================================
operation        what it changes
===============  =================================================================
``like_all``     Spotify's **library** — saves every song in the playlist
``unlike_all``   Spotify's **library** — removes every song in the playlist
``remove_liked`` the **playlist** — drops every song already in Liked Songs
``remove_unliked`` the **playlist** — drops every song that is *not* in Liked Songs
``follow_all``   the owner's **followed artists** — follows every credited artist
``unfollow_all`` the owner's **followed artists** — unfollows every credited artist
===============  =================================================================

Two of those targets are Spotify's library and following, which is exactly what
A-11's ``library_write`` and ``follow_write`` capabilities gate and what A-11 pins
to D-7.  The other two are playlist edits, which A-11 gates behind
``playlist_write`` and pins to **D-9**: this module still *plans* them (the
preview and its exact count are the roadmap's own acceptance line), and the
executor refuses them while that capability is measurably missing, naming D-9.

**Every count is traceable.**  An item carries the ``playlist_tracks`` ids it
covers, so ``count`` is the number of items and ``rows_affected`` the number of
membership rows behind them — the two numbers the roadmap's "explicit count"
means, and the pair that makes a truncated list impossible to mistake for a
complete one.  A row whose track has no real Spotify identity (KI-027's synthetic
``local:`` URIs) is never silently dropped: it is returned as a
:class:`SkippedRow` with the reason, and the preview states how many there were.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from math import ceil
from typing import Any

from spotify_ai.analytics.service import spotify_track_id

# ---------------------------------------------------------------------------
# The operation vocabulary
# ---------------------------------------------------------------------------

#: The six *syncing tools*, in IMG-7's order.  The order is load-bearing: the
#: preview page renders the operations in it, and a test pins the tuple so
#: re-scoping the item has to change the test too.
SYNC_OPS: tuple[str, ...] = (
    "like_all",
    "unlike_all",
    "remove_liked",
    "remove_unliked",
    "follow_all",
    "unfollow_all",
)

#: The one sentence each operation states about itself — the preview's heading.
OP_TEXT: dict[str, str] = {
    "like_all": "Save every song in this playlist to Liked Songs",
    "unlike_all": "Remove every song in this playlist from Liked Songs",
    "remove_liked": "Remove from this playlist every song already in Liked Songs",
    "remove_unliked": "Remove from this playlist every song that is not in Liked Songs",
    "follow_all": "Follow every artist this playlist's songs credit",
    "unfollow_all": "Unfollow every artist this playlist's songs credit",
}

#: What an operation changes.  ``library`` and ``follows`` are Spotify's own
#: surfaces; ``playlist`` is the playlist itself.
TARGET_LIBRARY = "library"
TARGET_PLAYLIST = "playlist"
TARGET_FOLLOWS = "follows"

OP_TARGET: dict[str, str] = {
    "like_all": TARGET_LIBRARY,
    "unlike_all": TARGET_LIBRARY,
    "remove_liked": TARGET_PLAYLIST,
    "remove_unliked": TARGET_PLAYLIST,
    "follow_all": TARGET_FOLLOWS,
    "unfollow_all": TARGET_FOLLOWS,
}

#: The A-11 capability each operation's write needs.  The keys are A-11's own
#: (``spotify_scopes.CAPABILITY_BY_KEY``), so the preview and the scope table
#: cannot disagree about what hides which operation.
OP_CAPABILITY: dict[str, str] = {
    "like_all": "library_write",
    "unlike_all": "library_write",
    "remove_liked": "playlist_write",
    "remove_unliked": "playlist_write",
    "follow_all": "follow_write",
    "unfollow_all": "follow_write",
}

#: The roadmap item that owns the *execution* of each target.  ``library`` and
#: ``follows`` are D-7's; a playlist edit is D-9's write-back, and the preview
#: says so rather than offering a control that would fail on use.
OP_OWNER: dict[str, str] = {
    TARGET_LIBRARY: "D-7",
    TARGET_FOLLOWS: "D-7",
    TARGET_PLAYLIST: "D-9",
}

#: How many items one request may carry — Spotify's documented ceilings for the
#: endpoints these operations use (50 for ``/me/tracks`` and ``/me/following``,
#: 100 for a playlist's tracks).  The executor chunks to these and never sends a
#: longer request, so the "chunked to Spotify's rate limits" criterion is a
#: property of the plan rather than of the caller's diligence.
BATCH_SIZE: dict[str, int] = {
    TARGET_LIBRARY: 50,
    TARGET_PLAYLIST: 100,
    TARGET_FOLLOWS: 50,
}

#: How many items the preview lists before it says it is showing a sample.
#: ``count`` is always over the whole set; only the *list* is capped.
SAMPLE_LIMIT_DEFAULT = 25

#: The hard ceiling on a playlist read.  A preview must state an *exact* number,
#: so a read that hits this ceiling cannot: the plan is marked ``exact=False``,
#: the preview says the number is a floor, and the executor refuses it.  1,739
#: playlists and 636,229 membership rows are already imported, so a real playlist
#: is nowhere near this — the ceiling exists so a pathological one degrades
#: honestly instead of exhausting the process.
MAX_SYNC_ROWS = 50_000

#: Why a row cannot take part, in the row's own words.
NO_TRACK_IDENTITY = "the track has no Spotify id (a synthetic local: URI, KI-027)"
NO_ARTIST_IDENTITY = "the artist has no Spotify id (a synthetic local: URI, KI-027)"
NO_PLAYLIST_IDENTITY = (
    "this playlist has no Spotify id, so a playlist edit cannot be sent to Spotify"
)

_SPOTIFY_ARTIST_PREFIX = "spotify:artist:"
_SPOTIFY_PLAYLIST_PREFIX = "spotify:playlist:"


# ---------------------------------------------------------------------------
# The rows the plan is built from
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SyncRow:
    """One membership row of the playlist, with the identity a write needs.

    A row is the unit ``playlist_tracks`` counts in, which is what lets a plan
    state both numbers the roadmap asks for: the *items* an operation changes and
    the *membership rows* behind them.
    """

    playlist_track_id: int
    position: int
    track_id: int | None
    title: str
    artist_id: int | None
    artist_name: str
    track_uri: str | None
    artist_uri: str | None
    artist_spotify_id: str | None
    liked: bool
    followed: bool


@dataclass(frozen=True, slots=True)
class SkippedRow:
    """A membership row the operation cannot touch, and why."""

    playlist_track_id: int
    label: str
    reason: str


@dataclass(frozen=True, slots=True)
class SyncItem:
    """One item an operation would change: a track, an artist, or a playlist row.

    ``rows`` and ``positions`` are the ``playlist_tracks`` ids and positions this
    item covers, in the playlist's own order — so a count can always be walked
    back to the rows it came from, and a playlist removal can name the exact
    positions it would drop.
    """

    kind: str
    key: str
    request_value: str
    label: str
    detail: str
    track_id: int | None
    artist_id: int | None
    rows: tuple[int, ...]
    positions: tuple[int, ...]

    @property
    def occurrences(self) -> int:
        """How many membership rows this item covers."""
        return len(self.rows)


@dataclass(frozen=True, slots=True)
class SyncPlan:
    """What one operation would do to one playlist, before anything happens.

    ``items`` **is** the count: there is no separate integer that could drift
    from the list a preview renders.  ``already`` is the other half of the
    arithmetic — the items (library/follows) or membership rows (playlist) that
    are already in the state the operation wants, which it leaves alone.
    """

    op: str
    target: str
    capability: str
    playlist_id: int
    playlist_name: str
    playlist_spotify_id: str | None
    items: tuple[SyncItem, ...]
    skipped: tuple[SkippedRow, ...]
    already: int
    rows_read: int
    rows_total: int
    truncated: bool
    batch_size: int
    notes: tuple[str, ...]

    @property
    def count(self) -> int:
        """The exact number of items this operation would affect."""
        return len(self.items)

    @property
    def rows_affected(self) -> int:
        """The number of membership rows the affected items cover."""
        return sum(item.occurrences for item in self.items)

    @property
    def exact(self) -> bool:
        """Whether ``count`` is a fact rather than a floor.

        A read that hit :data:`MAX_SYNC_ROWS` saw only part of the playlist, so
        its count is a floor.  A preview may show it — labelled — but an executor
        must refuse it, because "at least 50,000" is not a number to act on.
        """
        return not self.truncated

    @property
    def batches(self) -> int:
        """How many requests the operation takes at :data:`BATCH_SIZE`."""
        if not self.items:
            return 0
        return ceil(len(self.items) / self.batch_size)

    def chunks(self) -> tuple[tuple[SyncItem, ...], ...]:
        """``items`` split into the requests the executor would send."""
        size = self.batch_size
        return tuple(
            self.items[index : index + size]
            for index in range(0, len(self.items), size)
        )


# ---------------------------------------------------------------------------
# Identity — the only place a row's URI becomes the id Spotify accepts
# ---------------------------------------------------------------------------


def spotify_artist_id(uri: str | None, spotify_id: str | None = None) -> str | None:
    """The real Spotify artist id inside *uri* (or *spotify_id*), else ``None``.

    ``artists.spotify_id`` is the resolved id migration 012 added; the URI is the
    fallback, and a synthetic ``local:`` URI has no id at all — which is the case
    that must be *reported*, not sent.
    """
    if spotify_id is not None and spotify_id.strip():
        return spotify_id.strip()
    if not uri:
        return None
    candidate = uri.strip()
    if candidate.startswith(_SPOTIFY_ARTIST_PREFIX):
        return candidate[len(_SPOTIFY_ARTIST_PREFIX) :] or None
    if "/artist/" in candidate:
        tail = candidate.split("/artist/", 1)[1].split("?", 1)[0].split("/", 1)[0]
        return tail or None
    return None


def spotify_playlist_id(value: str | None) -> str | None:
    """The real Spotify playlist id inside ``user_playlists.spotify_id``, else ``None``.

    The column holds a ``spotify:playlist:<id>`` URI for an imported playlist and a
    synthetic ``local:`` id for one that never existed on Spotify (KI-027), which
    is why a playlist edit needs this check before it can name a request path.
    """
    if not value:
        return None
    candidate = value.strip()
    if candidate.startswith(_SPOTIFY_PLAYLIST_PREFIX):
        return candidate[len(_SPOTIFY_PLAYLIST_PREFIX) :] or None
    if "/playlist/" in candidate:
        tail = candidate.split("/playlist/", 1)[1].split("?", 1)[0].split("/", 1)[0]
        return tail or None
    return None


# ---------------------------------------------------------------------------
# The plan
# ---------------------------------------------------------------------------


def _group_by_key(
    rows: Sequence[SyncRow],
    key_of: Any,
    *,
    reason: str,
) -> tuple[list[str], dict[str, list[SyncRow]], list[SkippedRow]]:
    """Group *rows* by their Spotify identity, in the playlist's own order.

    The order is the order the rows arrived in (``playlist_tracks`` ordered by
    position then id), so the plan is reproducible: the same playlist plans the
    same items in the same order on every read.
    """
    order: list[str] = []
    grouped: dict[str, list[SyncRow]] = {}
    skipped: list[SkippedRow] = []
    for row in rows:
        key = key_of(row)
        if key is None:
            skipped.append(
                SkippedRow(
                    playlist_track_id=row.playlist_track_id,
                    label=row.title,
                    reason=reason,
                )
            )
            continue
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(row)
    return order, grouped, skipped


def _track_item(key: str, group: Sequence[SyncRow]) -> SyncItem:
    head = group[0]
    return SyncItem(
        kind="track",
        key=key,
        request_value=f"spotify:track:{key}",
        label=head.title,
        detail=head.artist_name,
        track_id=head.track_id,
        artist_id=head.artist_id,
        rows=tuple(row.playlist_track_id for row in group),
        positions=tuple(row.position for row in group),
    )


def _artist_item(key: str, group: Sequence[SyncRow]) -> SyncItem:
    head = group[0]
    credits = len({row.playlist_track_id for row in group})
    return SyncItem(
        kind="artist",
        key=key,
        request_value=key,
        label=head.artist_name,
        detail=f"credited on {credits} song{'' if credits == 1 else 's'} here",
        track_id=None,
        artist_id=head.artist_id,
        rows=tuple(row.playlist_track_id for row in group),
        positions=tuple(row.position for row in group),
    )


def _library_plan(
    op: str, order: list[str], grouped: dict[str, list[SyncRow]]
) -> tuple[list[SyncItem], int]:
    """``like_all`` / ``unlike_all``: the delta between the playlist and the library."""
    want_liked = op == "like_all"
    items: list[SyncItem] = []
    already = 0
    for key in order:
        group = grouped[key]
        # ``saved_tracks`` is 1:1 with ``tracks``, so every row of one track
        # carries the same liked flag; the head's is the track's.
        if group[0].liked == want_liked:
            already += 1
            continue
        items.append(_track_item(key, group))
    return items, already


def _follow_plan(
    op: str, order: list[str], grouped: dict[str, list[SyncRow]]
) -> tuple[list[SyncItem], int]:
    """``follow_all`` / ``unfollow_all``: the delta between the playlist and the follows."""
    want_followed = op == "follow_all"
    items: list[SyncItem] = []
    already = 0
    for key in order:
        group = grouped[key]
        if group[0].followed == want_followed:
            already += 1
            continue
        items.append(_artist_item(key, group))
    return items, already


def _playlist_plan(
    op: str, order: list[str], grouped: dict[str, list[SyncRow]]
) -> tuple[list[SyncItem], int]:
    """``remove_liked`` / ``remove_unliked``: the playlist rows to drop.

    The unit is the *track*, carrying every position it occupies, because
    Spotify's removal takes a URI with the positions to drop — so a track that
    appears twice is one item with two positions, and both occurrences go.
    """
    drop_liked = op == "remove_liked"
    items: list[SyncItem] = []
    already = 0
    for key in order:
        group = grouped[key]
        if group[0].liked != drop_liked:
            already += len(group)
            continue
        items.append(_track_item(key, group))
    return items, already


def _notes_for(
    op: str, skipped: Sequence[SkippedRow], truncated: bool
) -> tuple[str, ...]:
    """The sentences the preview prints under one operation's count."""
    target = OP_TARGET[op]
    notes: list[str] = []
    if target == TARGET_LIBRARY:
        notes.append(
            "The liked state is the local mirror in saved_tracks, as of the last "
            "ingest — the number is exact for that mirror, not a live Spotify read."
        )
    elif target == TARGET_FOLLOWS:
        notes.append(
            "The followed state is the local mirror in followed_artists, as of the "
            "last ingest — the number is exact for that mirror."
        )
    else:
        notes.append(
            "This drops tracks from the playlist itself. A11 gates playlist edits "
            "behind playlist_write and pins them to D-9, so the write stays hidden "
            "until that capability is granted; the count above is the plan."
        )
    if skipped:
        notes.append(
            f"{len(skipped)} membership row"
            f"{'' if len(skipped) == 1 else 's'} cannot take part and "
            f"{'is' if len(skipped) == 1 else 'are'} listed below, never dropped."
        )
    if truncated:
        notes.append(
            "The playlist is longer than this read's ceiling, so the count is a "
            "floor — the operation is refused until the whole playlist is read."
        )
    return tuple(notes)


def plan(
    op: str,
    rows: Sequence[SyncRow],
    *,
    playlist_id: int,
    playlist_name: str,
    playlist_spotify_id: str | None,
    rows_total: int,
    truncated: bool = False,
) -> SyncPlan:
    """The plan for one operation over one playlist's rows (D-7).

    Pure: the same rows and the same playlist plan the same items, so a preview
    and the execution that follows it cannot disagree.  ``rows_total`` is the
    playlist's own length (``playlist_edit_source``'s count) and ``truncated``
    whether this read saw all of it — the pair that makes "we read 400 of 3,000"
    impossible to render as "400".
    """
    if op not in SYNC_OPS:
        raise ValueError(f"unknown sync operation: {op!r}")

    target = OP_TARGET[op]
    if target == TARGET_FOLLOWS:
        order, grouped, skipped = _group_by_key(
            rows,
            lambda row: spotify_artist_id(row.artist_uri, row.artist_spotify_id),
            reason=NO_ARTIST_IDENTITY,
        )
        items, already = _follow_plan(op, order, grouped)
    else:
        order, grouped, skipped = _group_by_key(
            rows, lambda row: spotify_track_id(row.track_uri), reason=NO_TRACK_IDENTITY
        )
        if target == TARGET_LIBRARY:
            items, already = _library_plan(op, order, grouped)
        else:
            items, already = _playlist_plan(op, order, grouped)
            if playlist_spotify_id is None and items:
                # A playlist edit needs the playlist's Spotify id.  There is no
                # partial answer: every item becomes a skipped row with the
                # reason, so the count is zero and the preview says why.
                skipped = [
                    *skipped,
                    *(
                        SkippedRow(
                            playlist_track_id=item.rows[0],
                            label=item.label,
                            reason=NO_PLAYLIST_IDENTITY,
                        )
                        for item in items
                    ),
                ]
                items = []
                already = 0

    return SyncPlan(
        op=op,
        target=target,
        capability=OP_CAPABILITY[op],
        playlist_id=playlist_id,
        playlist_name=playlist_name,
        playlist_spotify_id=playlist_spotify_id,
        items=tuple(items),
        skipped=tuple(skipped),
        already=already,
        rows_read=len(rows),
        rows_total=rows_total,
        truncated=truncated,
        batch_size=BATCH_SIZE[target],
        notes=_notes_for(op, skipped, truncated),
    )


def plan_all(
    rows: Sequence[SyncRow],
    *,
    playlist_id: int,
    playlist_name: str,
    playlist_spotify_id: str | None,
    rows_total: int,
    truncated: bool = False,
) -> tuple[SyncPlan, ...]:
    """Every operation's plan for one playlist, in :data:`SYNC_OPS` order."""
    return tuple(
        plan(
            op,
            rows,
            playlist_id=playlist_id,
            playlist_name=playlist_name,
            playlist_spotify_id=playlist_spotify_id,
            rows_total=rows_total,
            truncated=truncated,
        )
        for op in SYNC_OPS
    )


def ops_for_target(target: str) -> tuple[str, ...]:
    """The operations that write to *target* — how the preview groups them."""
    return tuple(op for op in SYNC_OPS if OP_TARGET[op] == target)


def sample(
    items: Iterable[SyncItem], limit: int = SAMPLE_LIMIT_DEFAULT
) -> tuple[SyncItem, ...]:
    """The first *limit* items — the preview's sample, never the count."""
    out: list[SyncItem] = []
    for item in items:
        if len(out) >= limit:
            break
        out.append(item)
    return tuple(out)
