"""Exporting a playlist's rows — three formats, and the readers that prove them (D-8).

Roadmap acceptance (verbatim): *"A copy in-app is a new row set with a provenance
link to its source; export produces a real file validated by parsing it back;
exports land in the bucket from v2's P0-5, not /tmp"*.

The middle clause decides this module's shape.  *"Validated by parsing it back"*
is a claim about a **reader written against the file**, not about the string a
writer happened to produce, so every format here exists twice:

``render_csv`` / ``parse_csv``
    The stdlib :mod:`csv` module both ways, so a title carrying a comma, a quote
    or a newline is the *writer's* job to escape and the *reader's* to undo.
``render_m3u`` / ``parse_m3u``
    ``#EXTM3U``, one ``#EXTINF:<seconds>,<artist> - <title>`` per row, and the
    row's own location line.  An M3U's unit of data is the **location**; the
    ``#EXTINF`` line is display text and the separator inside it is the format's,
    not ours — so :func:`parse_m3u` recovers the label only where it is
    unambiguous, and :func:`verify_export` compares what the format actually
    carries rather than pretending the display line is a field.
``render_json`` / ``parse_json``
    The stdlib :mod:`json` module, one object holding the playlist's identity and
    its rows in order.

Nothing in this module writes anywhere.  The renderers are pure functions of the
rows and the parsers are pure functions of the bytes;
:mod:`spotify_ai.services.playlist_export` is the half that puts the bytes in the
bucket.  That split is the one ``preview``/``edits`` already keep in this package.

**Why the location is the Spotify URI.**  ``tracks.spotify_uri`` is the only
per-track address this database holds (there is no file path anywhere in it), and
it is exactly what a transfer to Spotify needs — so an M3U row's location is
``spotify:track:…`` and an export is a file somebody can act on rather than a
list of names.  A membership row whose track is gone carries no URI; it is still
a row of the playlist, so it is exported with its ``#EXTINF`` and its label as
the location, never dropped.
"""

import csv
import io
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime

# ---------------------------------------------------------------------------
# The formats
# ---------------------------------------------------------------------------

#: The three formats the item names, and the only values ``?format=`` may take.
EXPORT_CSV = "csv"
EXPORT_M3U = "m3u"
EXPORT_JSON = "json"
EXPORT_FORMATS: tuple[str, ...] = (EXPORT_CSV, EXPORT_M3U, EXPORT_JSON)


@dataclass(frozen=True, slots=True)
class ExportFormat:
    """One export format: how it is named, served, and spelled on disk."""

    name: str
    extension: str
    media_type: str
    text: str


EXPORT_FORMAT_DEFS: Mapping[str, ExportFormat] = {
    EXPORT_CSV: ExportFormat(
        name=EXPORT_CSV,
        extension="csv",
        media_type="text/csv; charset=utf-8",
        text="one row per track, with a header line — for a spreadsheet",
    ),
    EXPORT_M3U: ExportFormat(
        name=EXPORT_M3U,
        extension="m3u",
        media_type="audio/x-mpegurl; charset=utf-8",
        text="a playlist file whose locations are the tracks' Spotify URIs",
    ),
    EXPORT_JSON: ExportFormat(
        name=EXPORT_JSON,
        extension="json",
        media_type="application/json; charset=utf-8",
        text="the playlist and its rows, for a program to read",
    ),
}

#: The CSV's columns, in order.  Fixed and documented, because a column that
#: moves is a file that silently means something else.
CSV_COLUMNS: tuple[str, ...] = (
    "position",
    "artist",
    "title",
    "duration_ms",
    "spotify_uri",
    "track_id",
)

#: The M3U header, and the prefix of its per-row display line.
M3U_HEADER = "#EXTM3U"
M3U_EXTINF = "#EXTINF:"

#: Where an export lands inside the bucket, before the provider's own prefix is
#: added (``spotify-ai/`` by default).  ``exports/`` is the prefix P0-5 put a
#: 30-day lifecycle rule on, so a playlist export inherits the same expiry as the
#: listening-history export rather than accumulating forever.
EXPORT_KEY_PREFIX = "exports/playlists"

#: The longest slug taken from a playlist's name.
SLUG_MAX = 60

_UNSAFE_SLUG = re.compile(r"[^a-z0-9]+")


class ExportError(ValueError):
    """An export that cannot be produced, or cannot be proven."""


class ExportVerificationError(ExportError):
    """A rendered export that did not parse back to the rows it was built from.

    Raised by :func:`verify_export`.  This is the acceptance clause failing, so
    it is an error and never a warning: an export that cannot be read back is a
    file that lies about somebody's playlist.
    """


# ---------------------------------------------------------------------------
# The row
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ExportRow:
    """One ``playlist_tracks`` membership row, as an export carries it.

    ``position`` is the row's own position in the playlist (renumbered 1..n by
    :func:`renumber` for a copy), ``duration_ms``/``track_id`` are ``None`` when
    the row or its track has no such value, and ``spotify_uri`` is empty for a
    membership whose track is gone.
    """

    position: int
    artist: str
    title: str
    duration_ms: int | None = None
    spotify_uri: str = ""
    track_id: int | None = None

    @property
    def label(self) -> str:
        """``"Artist — Title"``, the one-line name a preview renders."""
        return f"{self.artist} — {self.title}"

    @property
    def extinf_label(self) -> str:
        """``"Artist - Title"`` — the M3U display line's own spelling.

        A hyphen with spaces, deliberately: that is the ``#EXTINF`` convention
        every player parses, and the separator :func:`parse_m3u` splits on.
        """
        return f"{self.artist} - {self.title}"

    @property
    def seconds(self) -> int:
        """Whole seconds for ``#EXTINF``, or ``-1`` when unmeasured."""
        if self.duration_ms is None:
            return -1
        return int(self.duration_ms // 1000)


def renumber(rows: Iterable[ExportRow]) -> tuple[ExportRow, ...]:
    """The rows with positions ``1..n``, keeping their order.

    A copy is a **new row set**, and a row set's positions start at one: the
    source's positions are its own (they may be sparse or shared) and copying
    them verbatim would carry a gap into a list that has none.
    """
    return tuple(
        replace(row, position=index) for index, row in enumerate(rows, start=1)
    )


# ---------------------------------------------------------------------------
# CSV
# ---------------------------------------------------------------------------


def render_csv(rows: Sequence[ExportRow]) -> str:
    """The rows as CSV text, header first.

    Written through :mod:`csv` so a comma, a quote or a newline inside a title is
    escaped by the module that knows how, and with ``\\r\\n`` line endings — the
    dialect CSV readers expect.  ``None`` is the empty field, which is what
    :func:`parse_csv` reads back as ``None``: an unmeasured duration is not a
    duration of zero.
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(CSV_COLUMNS)
    for row in rows:
        writer.writerow(
            [
                row.position,
                row.artist,
                row.title,
                "" if row.duration_ms is None else row.duration_ms,
                row.spotify_uri,
                "" if row.track_id is None else row.track_id,
            ]
        )
    return buffer.getvalue()


def parse_csv(text: str) -> tuple[ExportRow, ...]:
    """The rows a CSV export carries, read back through :mod:`csv`.

    The header is checked against :data:`CSV_COLUMNS` rather than trusted, so a
    file whose columns moved is refused instead of being read as a different
    file.  Blank lines are skipped (a trailing newline is not a row).
    """
    reader = csv.reader(io.StringIO(text))
    try:
        header = next(reader)
    except StopIteration as exc:
        raise ExportError("CSV export has no header line") from exc
    if tuple(header) != CSV_COLUMNS:
        raise ExportError(f"CSV header is {tuple(header)!r}, expected {CSV_COLUMNS!r}")
    rows: list[ExportRow] = []
    for fields in reader:
        if not fields:
            continue
        if len(fields) != len(CSV_COLUMNS):
            raise ExportError(
                f"CSV row has {len(fields)} fields, expected {len(CSV_COLUMNS)}"
            )
        position, artist, title, duration, uri, track_id = fields
        rows.append(
            ExportRow(
                position=int(position),
                artist=artist,
                title=title,
                duration_ms=int(duration) if duration != "" else None,
                spotify_uri=uri,
                track_id=int(track_id) if track_id != "" else None,
            )
        )
    return tuple(rows)


# ---------------------------------------------------------------------------
# M3U
# ---------------------------------------------------------------------------


def _m3u_text(value: str) -> str:
    """*value* as one M3U line: newlines and carriage returns become spaces.

    An M3U is a line-based format — one location per line, and one ``#EXTINF``
    line per location — so a title carrying a newline cannot be spelled in it
    without splitting the line and turning half a title into a location.  The
    **location** is the data and stays exact; the display line is collapsed to
    the one line the format has room for, and :func:`verify_export` knows not to
    compare it where it could not have survived.
    """
    return value.replace("\r", " ").replace("\n", " ")


def render_m3u(rows: Sequence[ExportRow]) -> str:
    """The rows as an extended M3U playlist.

    ``#EXTM3U`` first, then one ``#EXTINF:<seconds>,<artist> - <title>`` line and
    one location line per row.  The location is the track's Spotify URI when the
    row has one, and the row's own label when it does not — a membership whose
    track is gone is still a row, so it is written as a location rather than
    dropped, and the parser's own rule (below) keeps that round trip honest.
    Every line is one line: embedded newlines in a title are collapsed by
    :func:`_m3u_text`, because a line-based format has no way to carry them.
    """
    lines = [M3U_HEADER]
    for row in rows:
        lines.append(f"{M3U_EXTINF}{row.seconds},{_m3u_text(row.extinf_label)}")
        lines.append(_m3u_text(row.spotify_uri or row.label))
    return "\n".join(lines) + "\n"


def parse_m3u(text: str) -> tuple[ExportRow, ...]:
    """The rows an M3U export carries, read line by line.

    The location lines are the data — one row each, in order — and the
    ``#EXTINF`` line in front of a location supplies its duration and, when the
    label splits at the first ``" - "``, its artist and title.  A title that
    itself contains that separator is the format's own ambiguity: the display
    text is recovered as far as it unambiguously can be, the location is exact,
    and :func:`verify_export` is what decides whether the file is faithful.

    A location equal to the row's label (a row whose track is gone) reads back
    with an empty ``spotify_uri``, which is what it was.
    """
    rows: list[ExportRow] = []
    pending_seconds: int | None = None
    pending_label: str | None = None
    position = 0
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line == M3U_HEADER:
            continue
        if line.startswith(M3U_EXTINF):
            body = line[len(M3U_EXTINF) :]
            seconds_text, _, label = body.partition(",")
            pending_seconds = int(seconds_text) if seconds_text.strip() else -1
            pending_label = label
            continue
        if line.startswith("#"):
            # Any other directive is the format's business, not ours.
            continue
        position += 1
        artist = ""
        title = ""
        if pending_label:
            artist, separator, title = pending_label.partition(" - ")
            if not separator:
                title = artist
                artist = ""
        location = line
        rows.append(
            ExportRow(
                position=position,
                artist=artist,
                title=title,
                duration_ms=(
                    None
                    if pending_seconds is None or pending_seconds < 0
                    else pending_seconds * 1000
                ),
                spotify_uri=location if location.startswith("spotify:") else "",
            )
        )
        pending_seconds = None
        pending_label = None
    return tuple(rows)


# ---------------------------------------------------------------------------
# JSON
# ---------------------------------------------------------------------------


def render_json(
    rows: Sequence[ExportRow],
    *,
    playlist_id: int,
    playlist_name: str,
    exported_at: datetime,
) -> str:
    """The rows as one JSON object, with the playlist's identity around them.

    The playlist's own ``id``/``name`` ride along because an export leaves the
    app: a bare list of tracks in a bucket has no way to say which playlist it
    came from.  ``exported_at`` is stamped in so the file says when it was made,
    the same discipline I-10 applies to every rendered page.
    """
    payload = {
        "playlist": {
            "id": int(playlist_id),
            "name": playlist_name,
            "rows": len(rows),
        },
        "exported_at": exported_at.astimezone(UTC).isoformat(),
        "format": EXPORT_JSON,
        "tracks": [
            {
                "position": row.position,
                "artist": row.artist,
                "title": row.title,
                "duration_ms": row.duration_ms,
                "spotify_uri": row.spotify_uri,
                "track_id": row.track_id,
            }
            for row in rows
        ],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def parse_json(text: str) -> tuple[ExportRow, ...]:
    """The rows a JSON export carries, read back through :mod:`json`."""
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ExportError(f"JSON export is not valid JSON: {exc}") from exc
    if not isinstance(payload, dict) or "tracks" not in payload:
        raise ExportError("JSON export has no 'tracks' list")
    tracks = payload["tracks"]
    if not isinstance(tracks, list):
        raise ExportError("JSON export's 'tracks' is not a list")
    rows: list[ExportRow] = []
    for item in tracks:
        if not isinstance(item, dict):
            raise ExportError("JSON export carries a track that is not an object")
        rows.append(
            ExportRow(
                position=int(item["position"]),
                artist=str(item.get("artist", "")),
                title=str(item.get("title", "")),
                duration_ms=(
                    None
                    if item.get("duration_ms") is None
                    else int(item["duration_ms"])
                ),
                spotify_uri=str(item.get("spotify_uri", "")),
                track_id=None
                if item.get("track_id") is None
                else int(item["track_id"]),
            )
        )
    return tuple(rows)


# ---------------------------------------------------------------------------
# The one door: render and parse, by name
# ---------------------------------------------------------------------------


def is_export_format(value: str) -> bool:
    """Whether *value* names one of the three formats."""
    return value in EXPORT_FORMAT_DEFS


def format_def(fmt: str) -> ExportFormat:
    """The definition of *fmt*, or :class:`ExportError` naming the alternatives."""
    definition = EXPORT_FORMAT_DEFS.get(fmt)
    if definition is None:
        raise ExportError(
            f"unsupported export format {fmt!r}; use one of {', '.join(EXPORT_FORMATS)}"
        )
    return definition


def render_export(
    fmt: str,
    rows: Sequence[ExportRow],
    *,
    playlist_id: int,
    playlist_name: str,
    exported_at: datetime,
) -> str:
    """Render *rows* in *fmt* — the single door every caller renders through."""
    format_def(fmt)
    if fmt == EXPORT_CSV:
        return render_csv(rows)
    if fmt == EXPORT_M3U:
        return render_m3u(rows)
    return render_json(
        rows,
        playlist_id=playlist_id,
        playlist_name=playlist_name,
        exported_at=exported_at,
    )


def parse_export(fmt: str, text: str) -> tuple[ExportRow, ...]:
    """Parse *text* back in *fmt* — the single door every reader reads through."""
    format_def(fmt)
    if fmt == EXPORT_CSV:
        return parse_csv(text)
    if fmt == EXPORT_M3U:
        return parse_m3u(text)
    return parse_json(text)


def _m3u_label_is_ambiguous(row: ExportRow) -> bool:
    """Whether a row's ``#EXTINF`` display line could not survive the round trip.

    Two ways it cannot, both the format's rather than ours: a ``" - "`` inside
    the artist or the title makes the separator ambiguous (the parser splits at
    the first one), and a newline cannot be spelled on one line at all.  Those
    rows are still verified on their **location** and on the file's row count —
    which is what an M3U actually carries — and refusing a faithful file over a
    display string would be its own wrong answer.
    """
    if "\n" in row.title or "\r" in row.title:
        return True
    if "\n" in row.artist or "\r" in row.artist:
        return True
    return " - " in row.title or " - " in row.artist


def verify_export(fmt: str, content: bytes | str, rows: Sequence[ExportRow]) -> int:
    """Parse *content* back and refuse it unless it is the rows it claims to be.

    The acceptance clause, as a function.  Returns the number of rows read back,
    and raises :class:`ExportVerificationError` otherwise — so a caller in the
    write path cannot upload a file without having read it.

    What "the same" means is **the format's own**, not a convenient fiction:

    * CSV and JSON carry every field, so every field is compared;
    * an M3U carries its rows as **locations**, in order, so those are compared
      exactly (plus the row count).  Its ``#EXTINF`` line is display text and is
      compared only where it is faithful: a title containing ``" - "`` would make
      the separator ambiguous, and the line's duration is whole **seconds**
      because that is the format — 158,173 ms is spelled ``158``, and the
      comparison is made at the precision the file has.  Refusing a faithful file
      would be its own kind of wrong answer.
    """
    text = content.decode("utf-8") if isinstance(content, bytes) else content
    parsed = parse_export(fmt, text)
    expected = tuple(rows)
    if len(parsed) != len(expected):
        raise ExportVerificationError(
            f"{fmt} export read back {len(parsed)} rows, expected {len(expected)}"
        )
    if fmt == EXPORT_M3U:
        for index, (read, want) in enumerate(zip(parsed, expected, strict=True), 1):
            if read.spotify_uri != want.spotify_uri:
                raise ExportVerificationError(
                    f"{fmt} export row {index} location is "
                    f"{read.spotify_uri!r}, expected {want.spotify_uri!r}"
                )
            if _m3u_label_is_ambiguous(want):
                continue
            if (read.artist, read.title) != (want.artist, want.title):
                raise ExportVerificationError(
                    f"{fmt} export row {index} reads back as "
                    f"{read.extinf_label!r}, expected {want.extinf_label!r}"
                )
            # ``#EXTINF`` carries whole **seconds** — that is the format, not a
            # rounding choice — so the comparison is at the precision an M3U has.
            # Measured against the live library on the first real export: 158,173 ms
            # came back as 158,000, and refusing a faithful file would be wrong.
            if read.seconds != want.seconds:
                raise ExportVerificationError(
                    f"{fmt} export row {index} duration is {read.seconds}s, "
                    f"expected {want.seconds}s"
                )
        return len(parsed)
    for index, (read, want) in enumerate(zip(parsed, expected, strict=True), 1):
        if read != want:
            raise ExportVerificationError(
                f"{fmt} export row {index} reads back as {read!r}, expected {want!r}"
            )
    return len(parsed)


# ---------------------------------------------------------------------------
# Where the file goes
# ---------------------------------------------------------------------------


def slug(name: str) -> str:
    """A file-name-safe slug of a playlist's name, or ``"playlist"``.

    Lower-cased ASCII words joined by hyphens, truncated: a name is the owner's
    text and a key is not a place to discover that a playlist is called
    ``../../etc/passwd``.  The playlist's **id** is what identifies the export —
    the slug is there so a human reading the bucket can tell the files apart.
    """
    collapsed = _UNSAFE_SLUG.sub("-", name.strip().lower()).strip("-")
    if not collapsed:
        return "playlist"
    return collapsed[:SLUG_MAX].strip("-") or "playlist"


def export_filename(
    fmt: str,
    *,
    playlist_name: str,
    exported_at: datetime,
) -> str:
    """``<slug>_<UTC stamp>.<extension>`` — the file's name inside its folder."""
    definition = format_def(fmt)
    stamp = exported_at.astimezone(UTC).strftime("%Y%m%dT%H%M%S")
    return f"{slug(playlist_name)}_{stamp}.{definition.extension}"


def export_key(
    fmt: str,
    *,
    playlist_id: int,
    playlist_name: str,
    exported_at: datetime,
) -> str:
    """The bucket key for one playlist export, before the provider's prefix.

    ``exports/playlists/<playlist_id>/<slug>_<stamp>.<ext>`` — under the
    ``exports/`` prefix P0-5 configured, so the lifecycle rule that expires a
    listening-history export expires this one too, and one playlist's exports are
    one folder rather than a flat pile.
    """
    return (
        f"{EXPORT_KEY_PREFIX}/{int(playlist_id)}/"
        f"{export_filename(fmt, playlist_name=playlist_name, exported_at=exported_at)}"
    )
