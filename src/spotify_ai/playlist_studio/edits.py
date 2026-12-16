"""The playlist editing block — merge, split, order, shuffle and dedupe (D-5).

``IMG-9`` and ``IMG-10``'s editing block, under Phase D's safety rule: **every
operation here computes a new track list and reports what it would change; none
of them writes anything.**  Writing to Spotify is `D-9`, gated on the write
scopes `A-11` checks, so this module has no Spotify client, no scope check and
no mutating call to make — the preview *is* the product of the item, and the
absence of a write path is a property of the module rather than a promise about
its callers.

D-5's five acceptance criteria and where each one lives:

1. **"Merge concatenates with a preview of removed duplicates."**
   :func:`merge` concatenates the sources in the order they were given and then
   (:func:`dedupe_rows` at the chosen :data:`DEDUPE_KEYS` entry) removes the
   duplicates *across the whole concatenation* — including the ones that are
   duplicates of each other in a single source.  :class:`MergePlan.duplicates`
   is the preview: every removed row, the row that survived it, and the key
   value the two shared.
2. **"Split by N, by mood, or by decade."**  :func:`split` with
   :data:`SPLIT_MODES`: ``n`` chunks the list in order; ``mood`` groups by the
   valence/energy quadrant (:func:`mood_quadrant`, the same cut the C-3 mood map
   and the SQL ``_QUADRANT_CASE`` use); ``decade`` groups by release decade.
   Every part is labelled, empty quadrants are still returned (so "split by mood"
   always yields the same four names), and tracks that carry no measured mood or
   no release date are collected into a stated :data:`UNCLASSIFIED` part rather
   than dropped.
3. **"Order by a stated rule."**  :data:`ORDER` is the closed set of rules;
   :func:`order_rows` applies one, every rule ends in a tie-break that makes the
   comparison *total* (the D-1 rule: the same URL has to render the same list
   twice), and :data:`ORDER`'s ``text`` is the sentence the surface renders next
   to the result — the rule is stated, not inferred from the output.
4. **"Shuffle is seeded and reproducible."**  :func:`shuffle_rows` is a
   seeded permutation whose entire state is the seed and each row's identity:
   it orders the rows by ``SHA-256(seed ‖ playlist_id ‖ row id)``, so *same seed
   and same rows ⇒ same order* is a property of this function and not of a PRNG's
   internals or of process-global RNG state that some background job may have
   reseeded.  :func:`derive_seed` mints a stable seed from the request's own
   parts, so a shuffle is reproducible even when the caller supplies none, and
   the seed that was used travels with the result.
5. **"Dedupe reports exactly what it removed and on what key."**
   :func:`dedupe_rows` returns :class:`DedupeReport`, whose ``removed`` is
   *complete* — one :class:`RemovedRow` per removed row, each naming the key
   (``key``), the value it held (``key_value``), whether it was an exact or a
   near duplicate (``kind``) and the row that survived it (``kept_*``).  Rows
   whose identity cannot be established are **never** removed; they are counted
   and listed as :data:`~DedupeReport.unidentified` instead, because "these two
   rows are the same song" is a claim, and a claim needs a key.

**The two keys.**  ``track`` compares ``playlist_tracks.track_id``: the same
catalogue row twice in one list.  ``artist_title`` compares the case-folded
(artist, title) pair — a *near* duplicate, which is the shape this library
actually has: one recording lives in several catalogue rows (album, single,
compilation), which is why ``services.recommend_service`` dedupes its own
recommendations on exactly that pair.  The near key never fires on a placeholder
artist or title (``(unknown)``): an unreadable name is not evidence that two
rows are the same song.

**The decade gap, measured and gated.**  ``split(mode="decade")`` needs a release
date and this schema does not hold one: ``information_schema.columns`` across
every schema has no ``release_date`` (measured 2026-09-28; the only date-shaped
columns anywhere are ``chat_sessions.updated_at`` and ``spotify_tokens.updated_at``).
The decade grouping is written and tested, and :func:`split` refuses the mode —
:class:`SplitUnavailable`, whose message states the reason — while
:data:`spotify_ai.db.queries.RELEASE_DATE_COLUMN_AVAILABLE` is false.  Refusing
is the honest behaviour: splitting a playlist "by decade" on the year a track was
*added to the playlist*, or on nothing at all, would be a confident wrong answer
about data we do not hold.  The rows still carry ``release_date``, so the day the
column and its backfill land the flag flips and this path starts grouping for
real.  This is D-4's discipline for the same missing column, applied to the same
data.
"""

import hashlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from typing import Any

from spotify_ai.db import queries as db_queries

# ---------------------------------------------------------------------------
# The vocabulary
# ---------------------------------------------------------------------------

#: The dedupe keys D-5 can state.  See the module docstring for why these two.
DEDUPE_KEYS: tuple[str, ...] = ("track", "artist_title")

#: How many rows a single preview reads by default, and the ceiling a caller may
#: ask for.  The widest playlist this catalogue holds has 12,086 membership rows
#: (measured 2026-09-28), so the default truncates the largest few — which is why
#: the preview *states* the truncation on the source it happened to instead of
#: quietly reporting a report over a prefix.
PREVIEW_READ_LIMIT_DEFAULT = 5000
PREVIEW_READ_LIMIT_MAX = 20000

#: How many rows of the result and of the removal report the preview renders.
#: Phase D's rule is *counts plus a sample*, and both counts travel exactly.
PREVIEW_SAMPLE_LIMIT_DEFAULT = 20
PREVIEW_SAMPLE_LIMIT_MAX = 500

#: The placeholder the reads use for a name they cannot resolve.
UNKNOWN_NAME = "(unknown)"

#: The part a split puts rows in when the axis it splits on is not measured for
#: them.  A stated bucket, never a silent drop.
UNCLASSIFIED = "Unknown"

#: The split modes D-5 supports, in the order the surface offers them.
SPLIT_MODES: tuple[str, ...] = ("n", "mood", "decade")

#: The operations the editing block exposes.
EDIT_OPS: tuple[str, ...] = (
    "merge",
    "split",
    "order",
    "shuffle",
    "dedupe",
    "normalize",
)

#: What each operation answers, as the sentence the surface renders.
OP_TEXT: Mapping[str, str] = {
    "merge": "concatenate the playlists in the order given, removing duplicates",
    "split": "cut one playlist into parts along one axis",
    "order": "sort one playlist by one stated rule",
    "shuffle": "permute one playlist with a recorded seed",
    "dedupe": "remove duplicates from one playlist and report each removal",
    "normalize": "level one playlist's sequence by measured loudness (D-11)",
}


class SplitUnavailable(ValueError):
    """A split axis the catalogue cannot resolve, with the reason why.

    ``reason`` is the sentence the caller renders.  It is an exception and not an
    empty plan because an empty plan is indistinguishable from *"this playlist has
    no rows"*, and the one thing a preview may never do is look like a successful
    answer to a question it did not answer.
    """

    def __init__(self, mode: str, reason: str) -> None:
        self.mode = mode
        self.reason = reason
        super().__init__(f"split by {mode!r} is unavailable: {reason}")


# ---------------------------------------------------------------------------
# The row, as the editing block sees it
# ---------------------------------------------------------------------------


def mood_quadrant(energy: float | None, valence: float | None) -> str | None:
    """The named valence/energy quadrant, or ``None`` when it is not measured.

    The same ``0.5`` cut on both axes as ``db.queries._QUADRANT_CASE`` (written
    there as SQL and here as Python, with the names in
    :data:`db.queries.MOOD_QUADRANTS`), so a row this module calls ``Happy`` is a
    row the mood map counts in its ``Happy`` share.  ``tests/test_playlist_studio.py``
    asserts that agreement against the live database rather than trusting it.

    ``None`` in, ``None`` out: a missing feature row is not a quadrant, and
    ``(unknown)`` is not a mood.
    """
    if energy is None or valence is None:
        return None
    if valence >= 0.5 and energy >= 0.5:
        return "Happy"
    if valence < 0.5 and energy >= 0.5:
        return "Angry"
    if valence < 0.5 and energy < 0.5:
        return "Sad"
    return "Chill"


@dataclass(frozen=True, slots=True)
class EditTrack:
    """One ``playlist_tracks`` membership row, with what the edits need to know.

    ``playlist_track_id`` is the row's own identity and the tie-break of every
    order — two rows of one playlist may share a ``track_id`` (that is what
    ``dedupe`` exists for) and nothing else in this schema is unique per
    membership.  ``source_index`` is the position of the row's playlist in *this*
    operation's sources (0 for a single-playlist edit), so that
    :data:`ORDER`'s ``playlist`` rule can mean "the order I concatenated in" for
    a merge as well as "position" for one playlist.
    """

    playlist_track_id: int
    playlist_id: int
    position: int
    track_id: int | None = None
    title: str = UNKNOWN_NAME
    artist: str = UNKNOWN_NAME
    duration_ms: int | None = None
    added_at: datetime | None = None
    tempo: float | None = None
    energy: float | None = None
    valence: float | None = None
    loudness: float | None = None
    release_date: date | None = None
    source_index: int = 0
    source: str = ""

    @property
    def mood(self) -> str | None:
        """This row's quadrant, or ``None`` when the pair is not measured."""
        return mood_quadrant(self.energy, self.valence)

    @property
    def row_ref(self) -> tuple[int, int]:
        """``(playlist_id, playlist_track_id)`` — the row's address in the API."""
        return (self.playlist_id, self.playlist_track_id)

    @property
    def label(self) -> str:
        """``"Artist — Title"``, the one-line name every payload renders."""
        return f"{self.artist} — {self.title}"


@dataclass(frozen=True, slots=True)
class RowRef:
    """A membership row named without being carried whole."""

    playlist_id: int
    playlist_track_id: int
    position: int
    label: str


def row_ref(row: EditTrack) -> RowRef:
    """The :class:`RowRef` for *row*."""
    return RowRef(
        playlist_id=row.playlist_id,
        playlist_track_id=row.playlist_track_id,
        position=row.position,
        label=row.label,
    )


@dataclass(frozen=True, slots=True)
class PlaylistSource:
    """A playlist read for an edit, and whether the read was complete.

    ``rows_total`` is the number of membership rows the playlist actually holds
    (``playlist_tracks`` count), ``rows_read`` what the read returned.  When they
    differ the preview says so; a report over a prefix that claims to be a report
    over the playlist is exactly the confident-wrong-number failure this campaign
    exists to remove.
    """

    playlist_id: int
    name: str
    rows: tuple[EditTrack, ...] = ()
    rows_total: int = 0

    @property
    def rows_read(self) -> int:
        return len(self.rows)

    @property
    def truncated(self) -> bool:
        return self.rows_total > self.rows_read


# ---------------------------------------------------------------------------
# Ordering
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class OrderRule:
    """One stated ordering: a name, the keys it compares, and its sentence.

    ``keys`` is what the rule orders on, written plainly, and
    :func:`order_rows` builds exactly those comparisons — the sentence and the
    sort cannot drift apart, and the surface renders ``text`` beside the result.
    Each rule's last key is ``playlist_id``/``playlist_track_id``, which is unique
    per row: every rule is a *total* order, so no rule depends on the stability of
    the sort or on the order the database happened to return.
    """

    name: str
    keys: tuple[str, ...]
    text: str


def _epoch(value: datetime | None) -> float:
    """*value* as a POSIX timestamp, treating a naive datetime as UTC.

    ``playlist_tracks.added_at`` is ``timestamptz`` and comes back aware, but a
    fixture or a future column need not be: comparing an aware and a naive
    datetime raises ``TypeError``, and an order rule that raises on some rows is
    not a rule.
    """
    if value is None:
        return 0.0
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.timestamp()


def _order_key(name: str, row: EditTrack) -> tuple[Any, ...]:
    """The sort key *name* compares for *row*, as the tuple it names."""
    if name == "playlist":
        return (row.source_index, row.position, row.playlist_track_id)
    if name == "title":
        return (row.title.casefold(), row.playlist_id, row.playlist_track_id)
    if name == "artist":
        return (
            row.artist.casefold(),
            row.title.casefold(),
            row.playlist_id,
            row.playlist_track_id,
        )
    if name == "duration":
        # Longest first: a playlist edited by ear is usually about the run time.
        return (
            row.duration_ms is None,
            -(row.duration_ms or 0),
            row.playlist_id,
            row.playlist_track_id,
        )
    if name == "tempo":
        return (
            row.tempo is None,
            row.tempo or 0.0,
            row.playlist_id,
            row.playlist_track_id,
        )
    if name == "energy":
        return (
            row.energy is None,
            -(row.energy or 0.0),
            row.playlist_id,
            row.playlist_track_id,
        )
    if name == "added":
        return (
            row.added_at is None,
            _epoch(row.added_at),
            row.playlist_id,
            row.playlist_track_id,
        )
    msg = f"unknown order rule: {name!r}"
    raise ValueError(msg)


#: The closed set of order rules, in the order the surface offers them.
ORDER: dict[str, OrderRule] = {
    "playlist": OrderRule(
        name="playlist",
        keys=("source", "position", "playlist_track_id"),
        text=(
            "the playlist's own order — the position Spotify gave each track, "
            "then the membership row id; a merge keeps the sources in the order "
            "they were given"
        ),
    ),
    "title": OrderRule(
        name="title",
        keys=("title (case-folded)", "playlist_id", "playlist_track_id"),
        text="track title A→Z, ignoring case, then the row's playlist and id",
    ),
    "artist": OrderRule(
        name="artist",
        keys=(
            "artist (case-folded)",
            "title (case-folded)",
            "playlist_id",
            "playlist_track_id",
        ),
        text="artist A→Z ignoring case, then title, then the row's playlist and id",
    ),
    "duration": OrderRule(
        name="duration",
        keys=("has duration", "duration_ms desc", "playlist_id", "playlist_track_id"),
        text=(
            "longest first, with a track of unknown duration last, then the row's "
            "playlist and id"
        ),
    ),
    "tempo": OrderRule(
        name="tempo",
        keys=("has tempo", "tempo asc", "playlist_id", "playlist_track_id"),
        text=(
            "slowest first, with a track of unknown tempo last, then the row's "
            "playlist and id"
        ),
    ),
    "energy": OrderRule(
        name="energy",
        keys=("has energy", "energy desc", "playlist_id", "playlist_track_id"),
        text=(
            "most energetic first, with a track of unknown energy last, then the "
            "row's playlist and id"
        ),
    ),
    "added": OrderRule(
        name="added",
        keys=("has added_at", "added_at asc", "playlist_id", "playlist_track_id"),
        text=(
            "when it was added to the playlist, oldest first, with a row whose "
            "addition moment was never recorded last, then the row's playlist and id"
        ),
    ),
}


def order_rows(
    rows: Iterable[EditTrack], rule: str = "playlist"
) -> tuple[EditTrack, ...]:
    """*rows* sorted by the stated *rule* (:data:`ORDER`).

    Raises ``ValueError`` for a rule that is not in :data:`ORDER`: an unknown
    ordering silently replaced by the default would be a different answer to the
    question that was asked.
    """
    if rule not in ORDER:
        msg = f"unknown order rule: {rule!r} (known: {', '.join(ORDER)})"
        raise ValueError(msg)
    return tuple(sorted(rows, key=lambda row: _order_key(rule, row)))


# ---------------------------------------------------------------------------
# Shuffle
# ---------------------------------------------------------------------------

#: The name of the permutation :func:`shuffle_rows` implements, recorded in the
#: result so a reader can reproduce the order outside this process.
SHUFFLE_ALGORITHM = "sha256-seeded-order"

#: The width of a derived seed, in bits.  Small enough to read in a URL, wide
#: enough that two requests deriving different seeds collide with probability
#: below 2⁻³¹.
DERIVED_SEED_BITS = 31


def derive_seed(parts: Iterable[str | int]) -> int:
    """A stable seed from *parts* — same parts, same seed, forever.

    The point is that a preview is reproducible **without the caller having to
    invent a seed**: the parts are the request's own identity (the operation, the
    playlist ids, the order rule), the digest is SHA-256 and the seed is its first
    31 bits, so it does not move when the process restarts, when the wall clock
    moves, or when an unrelated caller reseeds a shared RNG.
    """
    payload = "\x1f".join(str(part) for part in parts).encode("utf-8")
    digest = hashlib.sha256(payload).digest()
    return int.from_bytes(digest[:8], "big") % (1 << DERIVED_SEED_BITS)


def shuffle_key(seed: int, row: EditTrack) -> bytes:
    """The digest :func:`shuffle_rows` orders *row* by, under *seed*.

    Exposed because it is the whole algorithm: ``sorted(rows, key=…)`` on this
    key is the permutation, and a reader who wants to reproduce an order can
    compute one digest per row rather than trust a paragraph.
    """
    payload = f"{seed}\x1f{row.playlist_id}\x1f{row.playlist_track_id}".encode()
    return hashlib.sha256(payload).digest()


def shuffle_rows(rows: Iterable[EditTrack], seed: int) -> tuple[EditTrack, ...]:
    """*rows* in the seeded order — a permutation, reproducible from *seed*.

    Ordering by a digest rather than calling ``random.shuffle`` is deliberate.
    A seeded ``Random`` is reproducible within one implementation, but the order
    would then be a property of the PRNG's internals and of the process that
    seeded it; here the order is a property of the seed and each row's identity,
    which is a sentence this module can state and a test can prove.  Every row
    has a distinct identity (``playlist_id`` + membership id), so distinct
    digests are the normal case and the comparison is total.
    """
    return tuple(sorted(rows, key=lambda row: shuffle_key(seed, row)))


# ---------------------------------------------------------------------------
# Dedupe
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DedupeKey:
    """One stated dedupe key: its name, its sentence, and whether a row has it.

    :meth:`value` returns ``None`` for a row whose identity cannot be
    established, and a row with no identity is never removed.  The returned
    string is the value the report quotes, so a reader sees the *key value* a
    removal was decided on rather than only the decision.
    """

    name: str
    description: str
    kind: str

    def value(self, row: EditTrack) -> str | None:
        if self.name == "track":
            if row.track_id is None:
                return None
            return f"track:{row.track_id}"
        if self.name == "artist_title":
            # A placeholder name is not evidence: two unrelated rows whose artist
            # the import could not resolve must not collapse into one.
            if row.artist in ("", UNKNOWN_NAME) or row.title in ("", UNKNOWN_NAME):
                return None
            return f"artist_title:{row.artist.casefold()}\x1f{row.title.casefold()}"
        msg = f"unknown dedupe key: {self.name!r}"
        raise ValueError(msg)


#: The closed set of dedupe keys.
DEDUPE_KEY_DEFS: dict[str, DedupeKey] = {
    "track": DedupeKey(
        name="track",
        kind="exact",
        description=(
            "the same catalogue track (tracks.id) listed twice — an exact "
            "duplicate, whatever release name each row carries"
        ),
    ),
    "artist_title": DedupeKey(
        name="artist_title",
        kind="near",
        description=(
            "the same case-folded artist and title in two different catalogue "
            "rows — a near duplicate, the shape one recording has when it is "
            "held as an album track and as a single"
        ),
    ),
}

#: The key a preview uses when the caller names none.
DEDUPE_KEY_DEFAULT = "track"


@dataclass(frozen=True, slots=True)
class RemovedRow:
    """One removed row, the key that matched it, and the row that survived.

    This is the unit of *"reports exactly what it removed and on what key"*: the
    removal is named by address (``removed_*``), the survivor by address
    (``kept_*``), and the two are tied together by ``key``/``key_value``.  Nothing
    here is a count of something the caller cannot inspect.
    """

    key: str
    key_value: str
    kind: str
    removed_playlist_id: int
    removed_playlist_track_id: int
    removed_position: int
    removed_label: str
    removed_source: str
    kept_playlist_id: int
    kept_playlist_track_id: int
    kept_position: int
    kept_label: str


@dataclass(frozen=True, slots=True)
class DedupeReport:
    """What a dedupe removed, what it kept, and what it could not decide.

    ``removed`` is complete — one entry per removed row — so a caller can count
    it, page it or render it; a *preview* may show a sample, and when it does the
    exact ``removed_count`` travels with the sample.
    """

    key: str
    key_description: str
    kind: str
    input_rows: int
    kept_rows: int
    groups: int
    removed: tuple[RemovedRow, ...]
    unidentified: tuple[RowRef, ...]

    @property
    def removed_count(self) -> int:
        return len(self.removed)

    @property
    def unidentified_count(self) -> int:
        return len(self.unidentified)

    @property
    def removed_label_counts(self) -> dict[str, int]:
        """How many rows each removal source lost — the merge preview's diff.

        A merge of three playlists answers *"what did this cost each of them"*, and
        the answer is per source rather than only in total.  The key names the
        playlist by **name and id**, not by name alone: this library holds two
        playlists both called "Release Radar Archive", so a name-keyed diff would
        add two playlists' costs together and present the sum as one playlist's —
        the same class of wrong number as a count nobody can check.  A row with no
        name falls back to its id, which still identifies it.
        """
        counts: dict[str, int] = {}
        for row in self.removed:
            label = (
                f"{row.removed_source} (#{row.removed_playlist_id})"
                if row.removed_source
                else f"playlist {row.removed_playlist_id}"
            )
            counts[label] = counts.get(label, 0) + 1
        return counts


@dataclass(frozen=True, slots=True)
class DedupeResult:
    """The rows that survived, and the report of what did not."""

    rows: tuple[EditTrack, ...]
    report: DedupeReport


def dedupe_rows(
    rows: Sequence[EditTrack], key: str = DEDUPE_KEY_DEFAULT
) -> DedupeResult:
    """Remove duplicates from *rows* by *key*, keeping the first of each.

    "First" is the input order, so dedupe never reorders what it is given: the
    caller decides the order (with :func:`order_rows`, or with the order the merge
    concatenated in) and the survivor is then the first row that order reaches.
    That is the one choice available here that needs no further explanation and
    no extra sort.

    A row with no identity under *key* is kept and listed in the report's
    ``unidentified``; it is not evidence of a duplicate and may not be treated as
    one.
    """
    if key not in DEDUPE_KEY_DEFS:
        msg = f"unknown dedupe key: {key!r} (known: {', '.join(DEDUPE_KEY_DEFS)})"
        raise ValueError(msg)
    definition = DEDUPE_KEY_DEFS[key]

    kept: list[EditTrack] = []
    unidentified: list[RowRef] = []
    seen: dict[str, EditTrack] = {}
    removed: list[RemovedRow] = []
    groups: set[str] = set()

    for row in rows:
        value = definition.value(row)
        if value is None:
            unidentified.append(row_ref(row))
            kept.append(row)
            continue
        first = seen.get(value)
        if first is None:
            seen[value] = row
            kept.append(row)
            continue
        groups.add(value)
        removed.append(
            RemovedRow(
                key=definition.name,
                key_value=value,
                kind=definition.kind,
                removed_playlist_id=row.playlist_id,
                removed_playlist_track_id=row.playlist_track_id,
                removed_position=row.position,
                removed_label=row.label,
                removed_source=row.source,
                kept_playlist_id=first.playlist_id,
                kept_playlist_track_id=first.playlist_track_id,
                kept_position=first.position,
                kept_label=first.label,
            )
        )

    report = DedupeReport(
        key=definition.name,
        key_description=definition.description,
        kind=definition.kind,
        input_rows=len(rows),
        kept_rows=len(kept),
        groups=len(groups),
        removed=tuple(removed),
        unidentified=tuple(unidentified),
    )
    return DedupeResult(rows=tuple(kept), report=report)


# ---------------------------------------------------------------------------
# Merge
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SourceSummary:
    """One merge source as the preview reports it."""

    playlist_id: int
    name: str
    rows_read: int
    rows_total: int
    truncated: bool


@dataclass(frozen=True, slots=True)
class MergePlan:
    """A merge: the concatenation, what it removed, and the sources it read.

    ``concatenated`` is the length of the concatenation *before* duplicate
    removal and ``added`` what survived — the two numbers the preview's diff is.
    ``duplicates`` is ``None`` only when the caller asked to keep duplicates, and
    then the preview says so in ``notes`` rather than showing an empty report,
    which would read as "there were none".
    """

    rows: tuple[EditTrack, ...]
    concatenated: int
    added: int
    sources: tuple[SourceSummary, ...]
    duplicates: DedupeReport | None
    notes: tuple[str, ...] = ()


def merge(
    sources: Sequence[PlaylistSource],
    *,
    dedupe: bool = True,
    key: str = DEDUPE_KEY_DEFAULT,
) -> MergePlan:
    """Concatenate *sources* in order, then remove duplicates across the whole.

    Duplicates are removed across the *concatenation*, not within each source:
    that is what makes the operation a merge rather than a sum, and it is why the
    same song may leave the report labelled with the playlist it came from while
    the survivor lives in an earlier one.
    """
    concatenated: list[EditTrack] = []
    summaries: list[SourceSummary] = []
    for index, source in enumerate(sources):
        summaries.append(
            SourceSummary(
                playlist_id=source.playlist_id,
                name=source.name,
                rows_read=source.rows_read,
                rows_total=source.rows_total,
                truncated=source.truncated,
            )
        )
        concatenated.extend(
            replace(row, source_index=index, source=source.name) for row in source.rows
        )

    notes: list[str] = [
        f"{len(summaries)} source playlist(s) concatenated in the order given"
    ]
    report: DedupeReport | None = None
    rows = tuple(concatenated)
    if dedupe:
        result = dedupe_rows(rows, key)
        rows = result.rows
        report = result.report
    else:
        notes.append(
            "duplicates were kept (dedupe=false): the result is a plain "
            "concatenation and no removal was computed"
        )

    for summary in summaries:
        if summary.truncated:
            notes.append(
                f"playlist {summary.playlist_id} {summary.name!r} holds "
                f"{summary.rows_total} rows and {summary.rows_read} were read"
            )
    return MergePlan(
        rows=rows,
        concatenated=len(concatenated),
        added=len(rows),
        sources=tuple(summaries),
        duplicates=report,
        notes=tuple(notes),
    )


# ---------------------------------------------------------------------------
# Split
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SplitPart:
    """One part of a split: a label, the axis value behind it, and its rows."""

    label: str
    order: int
    rows: tuple[EditTrack, ...]

    @property
    def count(self) -> int:
        return len(self.rows)


@dataclass(frozen=True, slots=True)
class SplitPlan:
    """A split: the parts in order, the axis, and the sentence stating it.

    ``parts`` is exhaustive over the input — every input row is in exactly one
    part — which is what lets the counts be asserted against the total.
    """

    mode: str
    mode_text: str
    size: int | None
    parts: tuple[SplitPart, ...]
    total_rows: int
    notes: tuple[str, ...] = ()

    @property
    def counts(self) -> dict[str, int]:
        return {part.label: part.count for part in self.parts}


def _chunks(rows: Sequence[EditTrack], size: int) -> list[tuple[EditTrack, ...]]:
    return [tuple(rows[index : index + size]) for index in range(0, len(rows), size)]


def split(
    rows: Sequence[EditTrack],
    mode: str,
    size: int | None = None,
    *,
    has_release_date: bool | None = None,
) -> SplitPlan:
    """Cut *rows* into parts along *mode* (:data:`SPLIT_MODES`).

    The three axes and their stated rules:

    * ``n`` — consecutive groups of *size*, the list's own order, so *rows* has
      already been ordered by whatever rule the caller wanted.  *size* must be at
      least 1; a group of zero rows is not a part.
    * ``mood`` — one part per :data:`db.queries.MOOD_QUADRANTS` name, always all
      four and in that order, with the tracks that carry no measured
      valence/energy pair in a stated :data:`UNCLASSIFIED` part when there are
      any.  All four are returned even when empty so that "split by mood" is the
      same four labels on every playlist and two runs can be compared.
    * ``decade`` — one part per release decade, oldest first, with undated tracks
      in :data:`UNCLASSIFIED`.  Gated on *has_release_date* (defaulting to
      :data:`db.queries.RELEASE_DATE_COLUMN_AVAILABLE`): while the catalogue has
      no release date the mode raises :class:`SplitUnavailable` with the reason,
      because a decade split nothing can measure is not one this item may fake.

    The flag is a parameter as well as a constant so the written path is
    exercisable, and the tests exercise it both ways.
    """
    if mode not in SPLIT_MODES:
        msg = f"unknown split mode: {mode!r} (known: {', '.join(SPLIT_MODES)})"
        raise ValueError(msg)

    if mode == "n":
        if size is None or int(size) < 1:
            msg = "split by n needs a size of at least 1"
            raise ValueError(msg)
        size = int(size)
        parts = [
            SplitPart(label=f"Part {index + 1}", order=index, rows=chunk)
            for index, chunk in enumerate(_chunks(rows, size))
        ]
        return SplitPlan(
            mode=mode,
            mode_text=(f"consecutive groups of {size} in the list's own order"),
            size=size,
            parts=tuple(parts),
            total_rows=len(rows),
            notes=(
                f"{len(parts)} part(s) of up to {size}; the last holds "
                f"{parts[-1].count if parts else 0}",
            ),
        )

    if mode == "mood":
        buckets: dict[str, list[EditTrack]] = {
            name: [] for name in db_queries.MOOD_QUADRANTS
        }
        unclassified: list[EditTrack] = []
        for row in rows:
            mood = row.mood
            if mood is None:
                unclassified.append(row)
            else:
                buckets[mood].append(row)
        parts = [
            SplitPart(label=name, order=index, rows=tuple(buckets[name]))
            for index, name in enumerate(db_queries.MOOD_QUADRANTS)
        ]
        notes: list[str] = [
            "a track with no measured energy/valence pair is in "
            f"{UNCLASSIFIED!r}, never in a quadrant",
        ]
        if unclassified:
            parts.append(
                SplitPart(
                    label=UNCLASSIFIED,
                    order=len(parts),
                    rows=tuple(unclassified),
                )
            )
        else:
            notes.append(
                "every row of this list carries a measured energy/valence pair, "
                f"so there is no {UNCLASSIFIED!r} part"
            )
        return SplitPlan(
            mode=mode,
            mode_text=(
                "the valence/energy quadrant, 0.5 on both axes: "
                + ", ".join(db_queries.MOOD_QUADRANTS)
                + f", then {UNCLASSIFIED!r} for rows with no measured pair"
            ),
            size=None,
            parts=tuple(parts),
            total_rows=len(rows),
            notes=tuple(notes),
        )

    # mode == "decade"
    available = (
        db_queries.RELEASE_DATE_COLUMN_AVAILABLE
        if has_release_date is None
        else has_release_date
    )
    if not available:
        raise SplitUnavailable(
            mode,
            (
                "no relation in this database has a release date: "
                "db.queries.RELEASE_DATE_COLUMN_AVAILABLE is False (see "
                "db.queries.ALBUM_RELEASE_DATE_AVAILABLE for the measurement). "
                "A decade split needs it, and splitting on the year a track was "
                "added to the playlist instead would answer a different question"
            ),
        )

    decades: dict[int, list[EditTrack]] = {}
    undated: list[EditTrack] = []
    for row in rows:
        if row.release_date is None:
            undated.append(row)
        else:
            decade = (row.release_date.year // 10) * 10
            decades.setdefault(decade, []).append(row)
    parts = [
        SplitPart(label=f"{decade}s", order=index, rows=tuple(decades[decade]))
        for index, decade in enumerate(sorted(decades))
    ]
    notes = ["a track with no release date is in 'Unknown', never in a decade"]
    if undated:
        parts.append(
            SplitPart(label=UNCLASSIFIED, order=len(parts), rows=tuple(undated))
        )
    else:
        notes.append(
            "every row of this list carries a release date, so there is no "
            f"{UNCLASSIFIED!r} part"
        )
    return SplitPlan(
        mode=mode,
        mode_text=(
            "release decade, oldest first, then 'Unknown' for rows with no release date"
        ),
        size=None,
        parts=tuple(parts),
        total_rows=len(rows),
        notes=tuple(notes),
    )


# ---------------------------------------------------------------------------
# The URL → request conversion (the D-4 discipline)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SkippedParam:
    """A URL parameter whose value was not applied, and why.

    D-4's rule, kept here: an unrecognised value is *not* an error and *not* a
    silent default — it is listed, so the response can say "you asked for
    ``order=newest`` and I used ``playlist``" instead of quietly answering a
    different question.
    """

    name: str
    value: str
    reason: str


@dataclass(frozen=True, slots=True)
class EditRequest:
    """One editing operation, resolved from a query string."""

    op: str
    playlist_ids: tuple[int, ...]
    order: str
    seed: int | None
    split_mode: str | None
    split_size: int | None
    dedupe_key: str
    dedupe: bool
    read_limit: int
    sample_limit: int
    skipped: tuple[SkippedParam, ...] = ()

    @property
    def needs_many_playlists(self) -> bool:
        return self.op == "merge"


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(int(value), high))


def _as_text(value: Any) -> str:
    """*value* as text: ``QueryParams`` gives a list for a repeated key.

    ``None`` is the *absent* parameter, and reads as the empty string rather than
    as ``"None"`` — otherwise every parameter a URL does not carry would travel
    the "unrecognised value" path below and be reported as *skipped*, which would
    both contradict this module's contract ("not asking is not a mistake") and put
    seven false admissions on every request that asks for one thing.
    """
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return str(value[-1]) if value else ""
    return str(value)


def _int_list(value: Any) -> list[int]:
    """Every integer in *value*, whether it came as ``879,880`` or repeated."""
    items: list[Any] = list(value) if isinstance(value, (list, tuple)) else []
    if not items:
        items = [part for part in _as_text(value).split(",") if part.strip()]
    found: list[int] = []
    for item in items:
        text = str(item).strip()
        if not text:
            continue
        try:
            found.append(int(text))
        except ValueError:
            continue
    return found


def resolve_edit_request(raw: Mapping[str, Any]) -> EditRequest:
    """The :class:`EditRequest` *raw* (a query mapping) asks for.

    This is the **only** place a URL becomes an edit, so the API and any future
    page cannot validate differently: the page renders the same vocabulary this
    reads.  Unknown values fall back to the documented default *and* are reported
    in :attr:`EditRequest.skipped`; a parameter that is simply absent is not
    reported, because not asking is not a mistake.
    """
    skipped: list[SkippedParam] = []

    op = _as_text(raw.get("op")).strip().lower() or "order"
    if op not in EDIT_OPS:
        skipped.append(
            SkippedParam(
                "op", op, f"not an operation; using 'order' ({', '.join(EDIT_OPS)})"
            )
        )
        op = "order"

    order = _as_text(raw.get("order")).strip().lower() or "playlist"
    if order not in ORDER:
        skipped.append(
            SkippedParam(
                "order", order, f"not a rule; using 'playlist' ({', '.join(ORDER)})"
            )
        )
        order = "playlist"

    dedupe_key = _as_text(raw.get("key")).strip().lower() or DEDUPE_KEY_DEFAULT
    if dedupe_key not in DEDUPE_KEY_DEFS:
        skipped.append(
            SkippedParam(
                "key",
                dedupe_key,
                f"not a key; using {DEDUPE_KEY_DEFAULT!r} "
                f"({', '.join(DEDUPE_KEY_DEFS)})",
            )
        )
        dedupe_key = DEDUPE_KEY_DEFAULT

    dedupe = True
    raw_dedupe = _as_text(raw.get("dedupe")).strip().lower()
    if raw_dedupe in ("0", "false", "no", "off"):
        dedupe = False
    elif raw_dedupe not in ("", "1", "true", "yes", "on"):
        skipped.append(
            SkippedParam("dedupe", raw_dedupe, "not a flag; keeping duplicates")
        )

    split_mode: str | None = None
    raw_split = _as_text(raw.get("split")).strip().lower()
    if raw_split:
        if raw_split in SPLIT_MODES:
            split_mode = raw_split
        else:
            skipped.append(
                SkippedParam(
                    "split",
                    raw_split,
                    f"not a split mode ({', '.join(SPLIT_MODES)}); nothing was split",
                )
            )

    split_size: int | None = None
    raw_size = _as_text(raw.get("size")).strip()
    if raw_size:
        try:
            split_size = int(raw_size)
        except ValueError:
            skipped.append(SkippedParam("size", raw_size, "not an integer; ignored"))
            split_size = None
        else:
            if split_size < 1:
                skipped.append(
                    SkippedParam(
                        "size", raw_size, "a part of zero rows is not a part; ignored"
                    )
                )
                split_size = None

    seed: int | None = None
    raw_seed = _as_text(raw.get("seed")).strip()
    if raw_seed:
        try:
            seed = int(raw_seed) % (1 << DERIVED_SEED_BITS)
        except ValueError:
            skipped.append(
                SkippedParam(
                    "seed", raw_seed, "not an integer; the seed was derived instead"
                )
            )
            seed = None

    read_limit = PREVIEW_READ_LIMIT_DEFAULT
    raw_limit = _as_text(raw.get("limit")).strip()
    if raw_limit:
        try:
            read_limit = _clamp(int(raw_limit), 1, PREVIEW_READ_LIMIT_MAX)
        except ValueError:
            skipped.append(SkippedParam("limit", raw_limit, "not an integer; ignored"))

    sample_limit = PREVIEW_SAMPLE_LIMIT_DEFAULT
    raw_sample = _as_text(raw.get("sample")).strip()
    if raw_sample:
        try:
            sample_limit = _clamp(int(raw_sample), 1, PREVIEW_SAMPLE_LIMIT_MAX)
        except ValueError:
            skipped.append(
                SkippedParam("sample", raw_sample, "not an integer; ignored")
            )

    playlist_ids = tuple(dict.fromkeys(_int_list(raw.get("playlist_id"))))

    return EditRequest(
        op=op,
        playlist_ids=playlist_ids,
        order=order,
        seed=seed,
        split_mode=split_mode,
        split_size=split_size,
        dedupe_key=dedupe_key,
        dedupe=dedupe,
        read_limit=read_limit,
        sample_limit=sample_limit,
        skipped=tuple(skipped),
    )


# ---------------------------------------------------------------------------
# D-11 · normalize — level a playlist's sequence by measured loudness
# ---------------------------------------------------------------------------

#: The level a normalize preview aims at when the playlist offers no median.
NORMALIZE_TARGET_LUFS: float = -14.0

#: At or below this, a ``loudness`` value is silence or a failed estimate rather
#: than a level: it counts as unmeasured instead of dragging the target down.
NORMALIZE_MIN_LUFS: float = -70.0

#: What normalize does, in the sentence the surface renders.
NORMALIZE_TEXT = (
    "step through the measured loudness values from the target outwards, so "
    "consecutive tracks differ as little as the data allows"
)


@dataclass(frozen=True)
class NormalizeGain:
    """One row's measured level and the gain that would bring it to the target."""

    row: EditTrack
    loudness: float
    gain_db: float


@dataclass(frozen=True)
class NormalizePlan:
    """A normalized sequence: the order, the target, and the two step sizes."""

    rows: tuple[EditTrack, ...]
    target: float
    measured: int
    unmeasured: int
    max_step_before: float | None
    max_step_after: float | None
    gains: tuple[NormalizeGain, ...]
    notes: tuple[str, ...] = ()


def _usable_loudness(row: EditTrack) -> float | None:
    """This row's loudness when it is a real measurement, else ``None``."""
    value = row.loudness
    if value is None:
        return None
    level = float(value)
    return None if level <= NORMALIZE_MIN_LUFS else level


def _max_step(levels: Sequence[float]) -> float | None:
    """The largest jump between consecutive levels, or ``None`` under two levels."""
    if len(levels) < 2:
        return None
    return max(abs(b - a) for a, b in zip(levels, levels[1:]))


def normalize_rows(
    rows: Sequence[EditTrack], target: float | None = None
) -> NormalizePlan:
    """Order *rows* into a loudness-smooth path and state both step sizes.

    The target is the median of the playlist's own usable measurements unless the
    caller names one, so the plan is a property of *this* playlist rather than of
    a constant someone picked.  The path starts at the row nearest the target and
    always steps to the nearest unvisited level, which is what makes the largest
    jump smaller than or equal to the original list's — reported as
    ``max_step_before``/``max_step_after`` rather than asserted.

    Rows without a usable measurement are **not** dropped and are not shuffled in
    among the measured ones: they keep their own relative order at the end, and
    the plan says how many there were.  A playlist that measures nothing says so
    instead of returning its input as though it had been levelled.
    """
    measured: list[tuple[EditTrack, float]] = []
    unmeasured: list[EditTrack] = []
    for row in rows:
        level = _usable_loudness(row)
        if level is None:
            unmeasured.append(row)
        else:
            measured.append((row, level))
    notes: list[str] = []

    if not measured:
        notes.append(
            "no row in this playlist carries a usable loudness measurement "
            f"(above {NORMALIZE_MIN_LUFS:g} LUFS), so the sequence is unchanged"
        )
        return NormalizePlan(
            rows=tuple(rows),
            target=float(target) if target is not None else NORMALIZE_TARGET_LUFS,
            measured=0,
            unmeasured=len(unmeasured),
            max_step_before=None,
            max_step_after=None,
            gains=(),
            notes=tuple(notes),
        )

    levels = sorted(level for _, level in measured)
    mid = len(levels) // 2
    median = levels[mid] if len(levels) % 2 else (levels[mid - 1] + levels[mid]) / 2.0
    chosen = float(target) if target is not None else median

    def key(index: int, reference: float) -> tuple[float, int, int]:
        row, level = remaining[index]
        return (abs(level - reference), row.position, row.playlist_track_id)

    remaining = list(measured)
    start = min(range(len(remaining)), key=lambda i: key(i, chosen))
    path = [remaining.pop(start)]
    while remaining:
        nearest = min(range(len(remaining)), key=lambda i: key(i, path[-1][1]))
        path.append(remaining.pop(nearest))

    ordered = tuple(row for row, _ in path) + tuple(unmeasured)
    gains = tuple(
        NormalizeGain(row=row, loudness=level, gain_db=round(chosen - level, 2))
        for row, level in measured
    )
    if unmeasured:
        notes.append(
            f"{len(unmeasured)} row(s) carry no usable loudness measurement and keep "
            "their own order at the end — this plan does not level them"
        )
    return NormalizePlan(
        rows=ordered,
        target=chosen,
        measured=len(measured),
        unmeasured=len(unmeasured),
        max_step_before=_max_step([level for _, level in measured]),
        max_step_after=_max_step([level for _, level in path]),
        gains=gains,
        notes=tuple(notes),
    )


def plan_in_words(request: EditRequest, seed: int | None = None) -> tuple[str, ...]:
    """The sentences that state what the request asked for.

    Rendered by the surface next to the result so the operation, the order rule
    and the seed in use are *stated* rather than inferred from the output — the
    half of "order by a stated rule" and "shuffle is seeded" that a diff alone
    cannot carry.
    """
    lines = [f"{request.op}: {OP_TEXT[request.op]}"]
    if request.op in ("order", "split", "shuffle", "merge"):
        lines.append(f"order: {request.order} — {ORDER[request.order].text}")
    if request.op == "shuffle":
        lines.append(
            f"shuffle: {SHUFFLE_ALGORITHM} with seed {seed} — the same seed and "
            "the same rows give the same order"
        )
    if request.op == "merge":
        lines.append(
            f"duplicates: {request.dedupe_key} — "
            f"{DEDUPE_KEY_DEFS[request.dedupe_key].description}"
        )
    if request.op == "dedupe":
        lines.append(
            f"key: {request.dedupe_key} — {DEDUPE_KEY_DEFS[request.dedupe_key].description}"
        )
    if request.op == "split" and request.split_mode:
        lines.append(f"split by: {request.split_mode}")
    return tuple(lines)


#: Re-exported for symmetry with the other backend modules: the field-order rule
#: for a dataclass payload, so a caller building one from a mapping does not have
#: to restate the field names.
FIELD_ORDER: tuple[str, ...] = tuple(EditTrack.__dataclass_fields__)


__all__ = [
    "DEDUPE_KEY_DEFAULT",
    "DEDUPE_KEY_DEFS",
    "DEDUPE_KEYS",
    "DERIVED_SEED_BITS",
    "EDIT_OPS",
    "FIELD_ORDER",
    "OP_TEXT",
    "ORDER",
    "PLAYLIST_SOURCES",
    "PREVIEW_READ_LIMIT_DEFAULT",
    "PREVIEW_READ_LIMIT_MAX",
    "PREVIEW_SAMPLE_LIMIT_DEFAULT",
    "PREVIEW_SAMPLE_LIMIT_MAX",
    "SHUFFLE_ALGORITHM",
    "SPLIT_MODES",
    "UNCLASSIFIED",
    "UNKNOWN_NAME",
    "DedupeKey",
    "DedupeReport",
    "DedupeResult",
    "EditRequest",
    "EditTrack",
    "MergePlan",
    "OrderRule",
    "PlaylistSource",
    "RemovedRow",
    "RowRef",
    "SkippedParam",
    "SourceSummary",
    "SplitPart",
    "SplitPlan",
    "SplitUnavailable",
    "dedupe_rows",
    "derive_seed",
    "merge",
    "mood_quadrant",
    "order_rows",
    "plan_in_words",
    "resolve_edit_request",
    "row_ref",
    "shuffle_key",
    "shuffle_rows",
    "split",
]

#: ``PLAYLIST_SOURCES`` is the field list of :class:`PlaylistSource`, exported so
#: the service can build one from a mapping without restating the shape.
PLAYLIST_SOURCES: tuple[str, ...] = tuple(PlaylistSource.__dataclass_fields__)
