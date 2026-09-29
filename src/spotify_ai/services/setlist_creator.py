"""G-3 · Setlist Creator — a recent concert's setlist, as a playlist.

Roadmap acceptance (verbatim): *"A pasted setlist produces a playlist whose row
count equals the parsed track count (asserted); unmatched entries are listed
rather than dropped; if a setlist API is added, its source is recorded per row"*.

Three clauses, and this module is where each one is *built*, not merely obeyed:

* **the row count is the parsed count, asserted** — :func:`build_playlist`
  writes exactly one :class:`SetlistRow` per :class:`SetlistEntry` and then
  checks it: :meth:`SetlistPlaylist.verify_complete` raises
  :class:`SetlistInvariantError` when the two disagree, and the dataclass cannot
  even be constructed with a mismatch (``__post_init__``).  A line that matched
  nothing is still a row of the playlist — with ``track_id=None`` and
  ``match="none"`` — because dropping it is the one thing the acceptance
  excludes.  The alternative reading (a shorter playlist and a separate list of
  near-misses) is exactly what *"unmatched entries are listed rather than
  dropped"* rules out: the list of unmatched entries is a *view* of the
  playlist's own rows (:attr:`SetlistPlaylist.unmatched`), never a second list
  built from a different set of lines.
* **unmatched entries are listed** — every row carries its own evidence
  (:attr:`SetlistRow.why`) and the pages render the unmatched ones by name, with
  the pasted text they came from, so a line the catalogue does not hold is
  visible rather than silent.
* **the source is recorded per row** — :attr:`SetlistEntry.source` and
  :attr:`SetlistRow.source` are set at parse time and never inferred later.
  :data:`SOURCE_PASTE` is the only source implemented here, because no setlist
  API is reachable from this deployment (:func:`paste_only_statement` says so on
  the surface); :data:`SETLIST_SOURCES` is the registry a future API source is
  added to, and :meth:`SetlistPlaylist.sources` reports which sources the rows of
  a playlist actually used, so a mixed paste-and-API playlist is a fact about
  the rows rather than a guess from a flag.

**What this module does not do.**  It writes nothing: no ``user_playlists`` row,
no Spotify call.  D-8's :func:`spotify_ai.db.playlist_copies.create_copy` is the
in-app write and D-9 is the Spotify one; a saved setlist would need a new
``studio.playlist_copies.op`` value, which is an owner-applied migration
(``COPY_OPS`` is a check constraint), so this item stays read-only and says so.
The playlist this module builds is a row set in the D-5/D-8 sense — every row is
an :class:`~spotify_ai.playlist_studio.exports.ExportRow`, so the studio's
renderers and verifier work on it unchanged.

**Matching, in one place.**  The database is asked only for a *superset* of the
rows that could match (:func:`spotify_ai.db.queries.setlist_catalogue_candidates`
filters on the artists named and on the titles' prefixes); every decision about
what matched what is made here, in Python, by the same normalisation on both
sides.  Tiers, in order:

1. ``exact`` — normalised artist **and** title are equal;
2. ``loose`` — equal artist, and the title equal after its *suffix* decorations
   (a bracketed tail, ``feat.``, ``- Live``, ``- Remastered``…) are stripped —
   which is what a concert setlist needs, because it is exactly where
   ``(Live)`` lives;
3. ``title`` — the line named no artist, and exactly **one** catalogue track
   carries that title (a second one would be a guess, so it is left unmatched).

A song the catalogue holds on several albums resolves to the **lowest
``track_id``** — deterministic, and the row states how many candidates there
were (``1 of 5 releases``) so the choice is visible.  Fuzzy string similarity is
deliberately absent: a near-match that guessed the wrong song is precisely the
failure the acceptance's *"listed rather than dropped"* exists to prevent.
"""

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.db.queries import setlist_catalogue_candidates
from spotify_ai.playlist_studio.exports import ExportRow

#: The surface's route.  G-3 is a one-off tool rather than one of E-1's five
#: discovery cards, so it is reachable at its own path and linked from its own
#: page; nothing else in the information architecture moves for it.
PATH = "/setlist"

#: The one source implemented here.  It is written onto every row at parse time
#: (``SetlistEntry.source``) and travels with the row into the playlist, which is
#: the acceptance's third clause: a row says where it came from.
SOURCE_PASTE = "paste"

#: Every source this creator knows.  A setlist API (setlist.fm and friends) is
#: not reachable from this deployment — no key, no allowance, and the brief says
#: not to reach for a third-party service — so ``paste`` is the only member
#: today.  A future source is added to this tuple and to
#: :func:`parse_setlist`'s callers; because each row carries its own
#: ``source``, a playlist built from a mix of them needs no schema change to
#: stay honest.
SETLIST_SOURCES: tuple[str, ...] = (SOURCE_PASTE,)

#: The match tiers, in the order they are tried.  ``none`` is not a guess: it is
#: the absence of one, and the row says so.
MATCH_EXACT = "exact"
MATCH_LOOSE = "loose"
MATCH_TITLE = "title"
MATCH_NONE = "none"
MATCH_KINDS: tuple[str, ...] = (MATCH_EXACT, MATCH_LOOSE, MATCH_TITLE, MATCH_NONE)

#: How many lines one paste may carry.  A concert setlist is 15–40 songs; this is
#: a ceiling on a form field, not an expectation — and a truncated paste says so
#: rather than silently building a shorter playlist than the text named.
SETLIST_MAX_ENTRIES = 200

#: The playlist's name when the caller does not give one.
DEFAULT_PLAYLIST_NAME = "Setlist playlist"


class SetlistError(ValueError):
    """A setlist that cannot be built or is not what it claims to be."""


class SetlistInvariantError(SetlistError):
    """The playlist's row count disagreed with the parsed track count.

    The acceptance clause failing, so it is an error and never a warning: a
    playlist one row short of the setlist is a playlist that lost a song.
    """


# ---------------------------------------------------------------------------
# Normalisation
# ---------------------------------------------------------------------------

#: Typographic apostrophes folded to the plain one, so ``Don’t Stop`` and
#: ``Don't Stop`` are one title.
_APOSTROPHES = str.maketrans(
    {"\u2019": "'", "\u2018": "'", "\u0060": "'", "\u00b4": "'"}
)

_WHITESPACE = re.compile(r"\s+")

#: Runs of *spaces* (a tab is a separator, not spacing) collapsed when a pasted
#: line is cleaned up, so ``Gorillaz\tClint Eastwood`` keeps its tab.
_SPACE_RUNS = re.compile(r"[^\S\t]+")

#: A bracketed group at the *end* of a title: ``(Live)``, ``[Remastered 2011]``.
#: Only a trailing group is stripped, which is what keeps the stripped form a
#: **prefix** of the title — the property the SQL filter relies on.
_TRAILING_GROUP = re.compile(r"[\(\[\{][^\)\]\}]*[\)\]\}]\s*$")

#: A ``feat.`` / ``ft.`` / ``featuring`` / ``with`` clause, from the token to the
#: end of the title — the common shape of a catalogue credit.
_TRAILING_CREDIT = re.compile(
    r"\s*[\(\[]?\s*\b(?:feat\.?|ft\.?|featuring|with)\b.*$", re.IGNORECASE
)

#: A ``- Live``-style performance tail: a dash (or a bare word) followed by a
#: decoration and optionally a year, to the end of the title.
_TRAILING_DECORATION = re.compile(
    r"(?:\s*[-\u2013\u2014]\s*|\s+)"
    r"(?:live(?:\s+version)?|remaster(?:ed)?(?:\s+\d{1,4})?|acoustic|unplugged|demo|"
    r"edit|version|mix|remix|instrumental|radio\s+edit|single\s+version|"
    r"album\s+version|bonus\s+track|deluxe(?:\s+edition)?|mono|stereo|"
    r"session(?:s)?|reprise|re-?recorded)\b.*$",
    re.IGNORECASE,
)


def strip_decorations(title: str) -> str:
    """*title* with its trailing decorations removed, repeatedly.

    A bracket group, a ``feat.`` credit and a ``- Live``/``- Remastered`` tail
    are removed in a loop because they stack (``Song (Live) [Remastered]``).  The
    result is always a **prefix** of the input's own text — that is the property
    :func:`spotify_ai.db.queries.setlist_catalogue_candidates` is built on, and
    ``tests/test_setlist_creator.py`` pins it over a fixture list.
    """
    text = str(title or "").strip()
    previous: str | None = None
    while previous != text:
        previous = text
        text = _TRAILING_GROUP.sub("", text).rstrip()
        text = _TRAILING_CREDIT.sub("", text).rstrip()
        text = _TRAILING_DECORATION.sub("", text).rstrip()
    return text


def normalize_name(value: Any) -> str:
    """The key two names are compared by: NFKC, folded quotes, casefolded.

    Applied to an artist and a title alike, so ``The Cure``/``the cure`` and
    ``Don’t``/``Don't`` are the same string.  Whitespace is collapsed, which is
    what makes a paste from a web page (which carries runs of spaces) match a
    catalogue name that does not.
    """
    text = unicodedata.normalize("NFKC", str(value or ""))
    text = text.translate(_APOSTROPHES)
    return _WHITESPACE.sub(" ", text).strip().casefold()


def normalize_title(value: Any) -> str:
    """A title's key with its trailing decorations already stripped."""
    return normalize_name(strip_decorations(str(value or "")))


#: Every apostrophe spelling to try against the catalogue: the plain one, plus
#: each typographic form :data:`_APOSTROPHES` folds.  Derived from that table so
#: the two cannot drift apart.
_SQL_APOSTROPHES: tuple[str, ...] = tuple(
    sorted({"'"}.union(chr(code) for code in _APOSTROPHES if code != ord("'")))
)


def _sql_spellings(value: Any) -> tuple[str, ...]:
    """The spellings of *value* the statement's ``lower(btrim(name))`` may meet.

    The statement compares the raw catalogue spelling — ``lower`` and ``btrim``
    only, no NFKC, no quote folding — against the keys it is handed, so the folded
    key alone does not cover it: a row tagged ``Don’t`` is not reachable by the
    key ``don't``.  Measured on the live library, 331 of its 84,230 track names
    and 12 of its 19,654 artist names have a ``casefold`` form that differs from
    their ``lower`` one, overwhelmingly for exactly this reason.  Naming an artist
    usually hid the gap (that branch fetched the row anyway); the title branch is
    the only way in for a line that names none, and it is where the miss showed.

    Returning several spellings keeps the statement a *superset*; the decision
    itself stays in Python, where both sides go through :func:`normalize_name`.
    """
    text = _WHITESPACE.sub(" ", unicodedata.normalize("NFKC", str(value or ""))).strip()
    if not text:
        return ()
    spellings = {normalize_name(text)}
    for apostrophe in _SQL_APOSTROPHES:
        spellings.add(text.lower().replace("'", apostrophe))
    return tuple(sorted(spellings))


# ---------------------------------------------------------------------------
# The parsed line and the catalogue track
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SetlistEntry:
    """One line of a pasted setlist, as parsed.

    ``position`` is 1-based and in paste order, ``raw`` is the line exactly as it
    arrived (so the surface can show the owner what it read), and ``source`` is
    where the line came from — ``paste`` today, the acceptance's per-row
    provenance.
    """

    position: int
    raw: str
    artist: str
    title: str
    source: str = SOURCE_PASTE

    @property
    def artist_key(self) -> str:
        """The artist as matching compares it."""
        return normalize_name(self.artist)

    @property
    def title_key(self) -> str:
        """The title as the *exact* tier compares it."""
        return normalize_name(self.title)

    @property
    def loose_title_key(self) -> str:
        """The title as the *loose* tier compares it (decorations stripped)."""
        return normalize_title(self.title)

    @property
    def label(self) -> str:
        """``"Artist — Title"``, or the title alone when the line named no artist."""
        if self.artist and self.title:
            return f"{self.artist} — {self.title}"
        return self.title or self.artist or self.raw


@dataclass(frozen=True, slots=True)
class CatalogueTrack:
    """One ``tracks`` row as matching sees it, with its keys precomputed."""

    track_id: int
    artist: str
    title: str
    duration_ms: int | None = None
    spotify_uri: str = ""

    @property
    def artist_key(self) -> str:
        """The artist's matching key."""
        return normalize_name(self.artist)

    @property
    def title_key(self) -> str:
        """The title's exact matching key."""
        return normalize_name(self.title)

    @property
    def loose_title_key(self) -> str:
        """The title's loose matching key."""
        return normalize_title(self.title)

    @property
    def label(self) -> str:
        """``"Artist — Title"`` as the catalogue spells it."""
        return f"{self.artist} — {self.title}"


def catalogue_from_rows(rows: Iterable[Any]) -> tuple[CatalogueTrack, ...]:
    """The candidate rows one statement returned, as :class:`CatalogueTrack`s.

    A row with no id or no title is skipped: it cannot be matched *to*, and a
    blank stand-in would be a match the surface could not name.
    """
    found: list[CatalogueTrack] = []
    for record in rows:
        mapping = getattr(record, "_mapping", record)
        track_id = mapping["track_id"]
        title = str(mapping["title"] or "")
        if track_id is None or not title:
            continue
        duration = mapping["duration_ms"]
        found.append(
            CatalogueTrack(
                track_id=int(track_id),
                artist=str(mapping["artist"] or ""),
                title=title,
                duration_ms=None if duration is None else int(duration),
                spotify_uri=str(mapping["spotify_uri"] or ""),
            )
        )
    return tuple(found)


# ---------------------------------------------------------------------------
# Parsing a pasted setlist
# ---------------------------------------------------------------------------

#: The separators a pasted ``Artist - Title`` line may use, longest first so a
#: spaced dash is never split at its own edge.  A tab is here because copying
#: out of a spreadsheet is as ordinary as copying out of a web page.
_SEPARATORS: tuple[str, ...] = (" - ", " \u2013 ", " \u2014 ", " | ", "\t")

#: A line that is only a bracketed section marker: ``[Encore]``.
_BRACKETED_MARKER = re.compile(r"^[\(\[][^\)\]]*[\)\]]$")

#: A leading list number: ``1.``, ``2)``, ``10:``.
_LEADING_NUMBER = re.compile(r"^\d{1,3}\s*[.)\]]\s+")

#: Section headers a setlist carries, which are not songs.  Named rather than
#: guessed at (a short all-caps line could be a title), and matched with an
#: optional trailing colon.
_SECTION_WORDS: frozenset[str] = frozenset(
    {
        "encore",
        "encore 1",
        "encore 2",
        "encore 3",
        "intro",
        "outro",
        "set",
        "set 1",
        "set 2",
        "set 3",
        "first set",
        "second set",
        "main set",
        "opening",
        "closing",
        "acoustic",
        "electric",
        "soundcheck",
        "setlist",
        "pre-show",
    }
)


def _line_separator(line: str) -> tuple[str, str]:
    """*line* split into ``(artist, title)`` at its first separator.

    The earliest separator in the line wins (so ``A - Song - Reprise`` keeps
    ``Song - Reprise`` as the title), and a line with none is all title — the
    setlist convention is ``Artist - Title``, and inventing the other order for
    a line that could be either would be a guess.
    """
    for separator in _SEPARATORS:
        head, found, tail = line.partition(separator)
        if found:
            return head.strip(), tail.strip()
    return "", line.strip()


def parse_setlist(
    text: str, *, source: str = SOURCE_PASTE, limit: int = SETLIST_MAX_ENTRIES
) -> tuple[SetlistEntry, ...]:
    """The songs a pasted setlist names, in order, one entry per line.

    What is skipped is the format's, not the songs': blank lines, bracketed
    section markers (``[Encore]``), the named section headers below, and a
    leading list number.  Everything else becomes an entry — a line naming no
    artist included, because a title-only line is still a song somebody played.

    *source* is stamped onto every entry; :data:`SOURCE_PASTE` is the only value
    this module produces, and a caller that adds a setlist API passes its own
    name here so the rows say where they came from.
    """
    if source not in SETLIST_SOURCES:
        raise SetlistError(
            f"unknown setlist source {source!r}; known sources are "
            f"{', '.join(SETLIST_SOURCES)}"
        )
    ceiling = max(0, int(limit))
    entries: list[SetlistEntry] = []
    for raw_line in str(text or "").splitlines():
        line = _SPACE_RUNS.sub(" ", raw_line).strip()
        if not line:
            continue
        if _BRACKETED_MARKER.match(line):
            continue
        line = _LEADING_NUMBER.sub("", line).strip()
        if not line:
            continue
        # A separator-only line (``---``, ``***``, ``===``) is the paste's own
        # rule, not a song with a punctuation title.
        if not any(character.isalnum() for character in line):
            continue
        if line.rstrip(":").casefold() in _SECTION_WORDS:
            continue
        artist, title = _line_separator(line)
        artist = _WHITESPACE.sub(" ", artist).strip()
        title = _WHITESPACE.sub(" ", title).strip()
        if not title:
            continue
        entries.append(
            SetlistEntry(
                position=len(entries) + 1,
                raw=raw_line.strip(),
                artist=artist,
                title=title,
                source=source,
            )
        )
        if len(entries) >= ceiling:
            break
    return tuple(entries)


# ---------------------------------------------------------------------------
# Matching the entries against the catalogue
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Match:
    """One entry's resolution: the track, which tier matched, how many did.

    ``candidates`` is kept because a song the catalogue holds on five albums is
    a different fact from a song it holds once, and the row says which it was.
    """

    track: CatalogueTrack
    kind: str
    candidates: int


def _distinct(values: Iterable[str]) -> list[str]:
    """The non-empty values, sorted and de-duplicated — a stable bound list."""
    return sorted({value for value in values if value})


def catalogue_query_keys(
    entries: Sequence[SetlistEntry],
) -> tuple[list[str], list[str], list[str]]:
    """The three bound lists one paste is looked up with.

    ``(artist_keys, title_keys, title_prefixes)`` — the artists named, the exact
    normalised titles, and the *suffix-stripped* titles as prefixes.  The third
    is what makes the statement a superset of the loose tier (a catalogue name
    starts with its own stripped form).

    Every name is sent in **several spellings** (:func:`_sql_spellings`), because
    the statement compares ``lower(btrim(name))`` and therefore cannot fold what
    :func:`normalize_name` folds.  Sending only the folded key silently missed
    every catalogue row whose own tag spells an apostrophe the typographic way —
    the paste's ``Don't`` against the tag's ``Don’t`` matched nothing, and G-3's
    rule is that a line the catalogue *holds* must never be reported as missing.
    """
    artist_keys = _distinct(
        candidate
        for entry in entries
        if entry.artist
        for candidate in _sql_spellings(entry.artist)
    )
    title_keys = _distinct(
        candidate
        for entry in entries
        if entry.title
        for candidate in _sql_spellings(entry.title)
    )
    prefixes = _distinct(
        candidate
        for entry in entries
        if entry.title
        for candidate in _sql_spellings(strip_decorations(entry.title))
    )
    return artist_keys, title_keys, prefixes


def match_entries(
    entries: Sequence[SetlistEntry], catalogue: Sequence[CatalogueTrack]
) -> dict[int, Match]:
    """``entry position -> Match`` for the entries the catalogue holds.

    An entry absent from the result matched nothing; it is not an error and it
    is not dropped — :func:`build_playlist` writes its row with
    ``match="none"``.  See the module docstring for the three tiers and why
    they are tried in that order.
    """
    exact: dict[tuple[str, str], list[CatalogueTrack]] = {}
    loose: dict[tuple[str, str], list[CatalogueTrack]] = {}
    by_title: dict[str, list[CatalogueTrack]] = {}
    for track in catalogue:
        exact.setdefault((track.artist_key, track.title_key), []).append(track)
        loose.setdefault((track.artist_key, track.loose_title_key), []).append(track)
        by_title.setdefault(track.title_key, []).append(track)

    matches: dict[int, Match] = {}
    for entry in entries:
        artist_key = entry.artist_key
        if artist_key:
            for kind, index, key in (
                (MATCH_EXACT, exact, entry.title_key),
                (MATCH_LOOSE, loose, entry.loose_title_key),
            ):
                found = index.get((artist_key, key), [])
                if found:
                    matches[entry.position] = Match(
                        track=min(found, key=lambda track: track.track_id),
                        kind=kind,
                        candidates=len(found),
                    )
                    break
            continue
        # A line that named no artist: only a *unique* title match is one, since
        # a second track with the same title would make the choice a guess.
        found = by_title.get(entry.title_key, [])
        if len(found) == 1:
            matches[entry.position] = Match(
                track=found[0], kind=MATCH_TITLE, candidates=1
            )
    return matches


# ---------------------------------------------------------------------------
# The playlist
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SetlistRow:
    """One row of the playlist: one parsed entry, and what it matched.

    Either the catalogue's own spelling (when matched) or the pasted one (when
    not) is what the row renders, so an unmatched row still names the song the
    setlist named.  ``source`` is the entry's own.
    """

    position: int
    entry: SetlistEntry
    source: str
    match: str
    track_id: int | None
    artist: str
    title: str
    duration_ms: int | None = None
    spotify_uri: str = ""
    candidates: int = 0

    @property
    def matched(self) -> bool:
        """Whether a catalogue track was resolved for this row."""
        return self.track_id is not None

    @property
    def label(self) -> str:
        """The row's one-line name."""
        if self.artist and self.title:
            return f"{self.artist} — {self.title}"
        return self.title or self.artist or self.entry.raw

    @property
    def pasted_label(self) -> str:
        """The line as it was pasted — what an unmatched row points back at."""
        return self.entry.label

    @property
    def why(self) -> str:
        """The row's own evidence — the sentence the surface prints under it."""
        releases = (
            f"{self.candidates} catalogue rows carry it, lowest track id kept"
            if self.candidates > 1
            else "one catalogue row carries it"
        )
        if self.match == MATCH_EXACT:
            return f"Matched exactly: {self.label} ({releases})."
        if self.match == MATCH_LOOSE:
            return (
                f"Matched {self.label} after dropping the pasted line's own "
                f"decoration ((Live), feat., - Remastered) ({releases})."
            )
        if self.match == MATCH_TITLE:
            return (
                f"Matched on the title alone — the line named no artist, and "
                f"exactly one catalogue track is called “{self.title}”."
            )
        return (
            f"Not in your catalogue: no track by "
            f"“{self.entry.artist or 'anyone'}” called “{self.entry.title}”. "
            "Kept as an unmatched row rather than dropped."
        )

    def as_export_row(self) -> ExportRow:
        """This row as the studio's own row shape (D-5/D-8).

        The playlist this item builds is therefore an ordinary row set: the
        export renderers and :func:`verify_export` accept it unchanged.
        """
        return ExportRow(
            position=self.position,
            artist=self.artist,
            title=self.title,
            duration_ms=self.duration_ms,
            spotify_uri=self.spotify_uri,
            track_id=self.track_id,
        )


@dataclass(frozen=True, slots=True)
class SetlistPlaylist:
    """A setlist, as a playlist: one row per parsed line, in order.

    ``parsed_count`` is stored beside the rows so the acceptance is a check
    rather than a hope: constructing this with a mismatch raises
    :class:`SetlistInvariantError` before any caller can render it.
    """

    name: str
    source: str
    rows: tuple[SetlistRow, ...]
    parsed_count: int
    catalogue_candidates: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(self, "rows", tuple(self.rows))
        self.verify_complete()

    def verify_complete(self) -> int:
        """Assert the row count equals the parsed count; return that count.

        The acceptance's first clause, as a method: ``build_playlist`` calls it
        and raises rather than returning a playlist that lost a line.
        """
        if len(self.rows) != self.parsed_count:
            raise SetlistInvariantError(
                f"playlist has {len(self.rows)} rows for {self.parsed_count} "
                "parsed entries; a setlist line must never be dropped"
            )
        return len(self.rows)

    @property
    def row_count(self) -> int:
        """How many rows the playlist has — equal to :attr:`parsed_count`."""
        return len(self.rows)

    @property
    def matched_rows(self) -> tuple[SetlistRow, ...]:
        """The rows a catalogue track was resolved for."""
        return tuple(row for row in self.rows if row.matched)

    @property
    def unmatched(self) -> tuple[SetlistRow, ...]:
        """The rows nothing matched — the same rows, seen a second way."""
        return tuple(row for row in self.rows if not row.matched)

    @property
    def unmatched_count(self) -> int:
        """How many rows are unmatched."""
        return sum(1 for row in self.rows if not row.matched)

    @property
    def sources(self) -> tuple[str, ...]:
        """The sources the rows actually carry, sorted — per-row provenance read back."""
        return tuple(sorted({row.source for row in self.rows}))

    def as_export_rows(self) -> tuple[ExportRow, ...]:
        """The playlist as studio rows, in playlist order."""
        return tuple(row.as_export_row() for row in self.rows)


def build_playlist(
    entries: Sequence[SetlistEntry],
    matches: Mapping[int, Match],
    *,
    name: str | None = None,
    source: str = SOURCE_PASTE,
    catalogue_candidates: int = 0,
) -> SetlistPlaylist:
    """The playlist *entries* become, one row each, in paste order.

    Every entry gets a row whether or not it matched: the matched ones carry the
    catalogue's own spelling and ids, the unmatched ones carry the pasted text
    and ``match="none"``.  The result asserts its own completeness before it is
    returned.
    """
    rows: list[SetlistRow] = []
    for entry in entries:
        found = matches.get(entry.position)
        if found is None:
            rows.append(
                SetlistRow(
                    position=entry.position,
                    entry=entry,
                    source=entry.source,
                    match=MATCH_NONE,
                    track_id=None,
                    artist=entry.artist,
                    title=entry.title,
                    duration_ms=None,
                    spotify_uri="",
                    candidates=0,
                )
            )
            continue
        track = found.track
        rows.append(
            SetlistRow(
                position=entry.position,
                entry=entry,
                source=entry.source,
                match=found.kind,
                track_id=track.track_id,
                artist=track.artist,
                title=track.title,
                duration_ms=track.duration_ms,
                spotify_uri=track.spotify_uri,
                candidates=found.candidates,
            )
        )
    playlist = SetlistPlaylist(
        name=(name or "").strip() or DEFAULT_PLAYLIST_NAME,
        source=source,
        rows=tuple(rows),
        parsed_count=len(entries),
        catalogue_candidates=int(catalogue_candidates),
    )
    playlist.verify_complete()
    return playlist


async def build_from_paste(
    session: AsyncSession,
    text: str,
    *,
    name: str | None = None,
    source: str = SOURCE_PASTE,
) -> SetlistPlaylist:
    """Parse *text*, ask the catalogue once, and build the playlist.

    The read half of the item: one statement
    (:func:`spotify_ai.db.queries.setlist_catalogue_candidates`) for the whole
    paste, then the matching above.  An empty paste asks nothing and answers an
    empty playlist — which is still a playlist, with the invariant holding at
    zero rows.
    """
    entries = parse_setlist(text, source=source)
    if not entries:
        return build_playlist(entries, {}, name=name, source=source)
    artist_keys, title_keys, title_prefixes = catalogue_query_keys(entries)
    result = await session.execute(
        setlist_catalogue_candidates(artist_keys, title_keys, title_prefixes)
    )
    catalogue = catalogue_from_rows(result.all())
    matches = match_entries(entries, catalogue)
    return build_playlist(
        entries,
        matches,
        name=name,
        source=source,
        catalogue_candidates=len(catalogue),
    )


# ---------------------------------------------------------------------------
# The surface's words — one home, so the page and the tests read one wording
# ---------------------------------------------------------------------------

#: What the surface says about where its rows come from.  This is the honest
#: half of the item: no setlist API is wired here, so the source is the paste,
#: and it says so instead of implying a fetch it never makes.
PASTE_ONLY_STATEMENT = (
    "No setlist API is wired into this app — setlist.fm and friends are not "
    "reachable from here — so the source is the list you paste. Every row "
    "records that source, so a row from a future API could be told apart from a "
    "pasted one."
)

#: The one-line description under the page title.
SUBTITLE = "Paste a concert's setlist and get a playlist, in the order it was played."


def source_statement() -> str:
    """The per-row provenance, in one sentence, read from the source registry."""
    return (
        "Each row is stamped with its source at parse time (today: "
        f"{', '.join(SETLIST_SOURCES)}), and the playlist reports the sources its "
        "rows actually carry."
    )


def matched_sentence(playlist: SetlistPlaylist) -> str:
    """How many rows resolved a track, of how many lines were parsed."""
    return (
        f"{len(playlist.matched_rows)} of {playlist.parsed_count} lines matched a "
        "track in your catalogue; the playlist below has exactly "
        f"{playlist.row_count} rows, one per parsed line."
    )


def unmatched_sentence(playlist: SetlistPlaylist) -> str:
    """The unmatched lines, named as the playlist's own rows."""
    count = playlist.unmatched_count
    if not count:
        return "Every line matched a track in your catalogue."
    return (
        f"{count} line{'s' if count != 1 else ''} matched no track and "
        f"{'are' if count != 1 else 'is'} listed below — still a row of the "
        "playlist, never dropped."
    )


def empty_reason() -> str:
    """What the page says before anything has been pasted."""
    return (
        "Paste a setlist above — one song per line, as “Artist - Title” — and "
        "this page builds the playlist, matching each line against the tracks "
        "already in your catalogue."
    )


def nothing_parsed_reason() -> str:
    """What the page says when the pasted text named no songs."""
    return (
        "Nothing in that text looked like a song — no line carried a title after "
        "blank lines, section markers and list numbers were removed. Nothing was "
        "built, and nothing was dropped."
    )


def truncated_reason(parsed: int) -> str:
    """What the page says when a paste was longer than the ceiling."""
    return (
        f"The paste was longer than {SETLIST_MAX_ENTRIES} lines, so only the "
        f"first {parsed} were read — split it into two runs to get the rest."
    )
