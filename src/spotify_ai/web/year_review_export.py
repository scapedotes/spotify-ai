"""C-12 · the year-in-review export: a real image, and a real PDF.

**What "exportable as an image or PDF" means here, and why it is drawn rather
than screenshotted.**  C-12's acceptance line is "the export is a real file whose
bytes are asserted non-empty".  The obvious route — drive a headless browser and
print the page — is not available to this app: ``playwright`` is a *dev*
dependency, the deployed image has no browser in it, and an export that only
works on a developer's machine is not an export.  So both artefacts are drawn
from the payload in Python:

* :func:`render_year_svg` returns a **self-contained SVG** — a real image file,
  ``image/svg+xml``, the same medium :mod:`spotify_ai.web.covers` already serves
  the library grid in;
* :func:`render_year_pdf` returns a **one-page PDF** written byte by byte by
  :class:`_PdfWriter` — real PDF object syntax, a real cross-reference table
  with real byte offsets, the base-14 Helvetica fonts every viewer has.  No
  library, no font embedding, no browser.

Both render the *same* :class:`~spotify_ai.analytics.schemas.YearInReview`
object the page renders, and both draw their bar widths from the payload's own
``share``/``plays`` fields, so the page and the export cannot disagree about a
number.  Both are deterministic: the same payload produces the same bytes, which
is what makes the response's ``ETag`` honest.

**The palette comes from the token stylesheet** (B-1), through
:func:`spotify_ai.web.covers.token_value`, so an export cannot drift from the
theme it was drawn for.  Every interpolated string is escaped for its own
format — XML for the SVG, PDF string syntax for the PDF — because track and
artist names are user data and both artefacts are opened as documents.

**Empty years are drawn, not faked.**  A year with no listening renders the
header plus the payload's own honest sentence and *no* bars or rows; there is no
placeholder number to mistake for a measurement.
"""

from dataclasses import dataclass
from hashlib import sha256
from xml.sax.saxutils import escape

from spotify_ai.analytics.schemas import YearInReview
from spotify_ai.analytics.year_review import (
    bar_share,
    is_promised,
    requested_year,
    window_label,
)
from spotify_ai.web.covers import token_value

__all__ = [
    "ExportFile",
    "export_etag",
    "export_filename",
    "export_media_type",
    "render_year_export",
    "render_year_pdf",
    "render_year_svg",
    "unavailable_review",
]


# ---------------------------------------------------------------------------
# Palette and geometry
# ---------------------------------------------------------------------------

#: ``(token, fallback)`` for every colour either renderer uses.  The fallbacks
#: are the token file's own dark values: a stylesheet that cannot be read is a
#: broken install, and a poster in the right colours beats a 500.
_BACKGROUND = ("--color-surface", "#121212")
_CARD = ("--color-surface-card", "#1e1e2e")
_TEXT = ("--color-text", "#eeeeee")
_MUTED = ("--color-text-secondary", "#a0a0a0")
_ACCENT = ("--color-accent", "#1db954")
_BORDER = ("--border-color", "#2a2a3e")

#: The SVG canvas: A4's ratio at 1000 px wide, which is what a "poster" wants to
#: be when someone saves it and prints it.
VIEW_WIDTH = 1000
VIEW_HEIGHT = 1414

#: The PDF page: A4 in points, the one size every printer and viewer agrees on.
PAGE_WIDTH = 595.28
PAGE_HEIGHT = 841.89


def _colour(token_and_fallback: tuple[str, str]) -> str:
    """The token's value from the stylesheet, or its dark-mode fallback."""
    token, fallback = token_and_fallback
    return token_value(token, fallback)


# ---------------------------------------------------------------------------
# Text: wrapping and clipping without a font engine
# ---------------------------------------------------------------------------

#: Average glyph width as a fraction of the font size, for Helvetica and for the
#: sans stack the SVG names.  A real export asks the font; this one has no font
#: engine — it has to *estimate* to know where a line ends.  The estimate is the
#: pessimistic end of Helvetica's range (digits and caps measure ~0.556 em, mixed
#: case ~0.5), because a line that stops early is readable and a line that runs
#: past the margin is not.  The geometry test in
#: ``tests/test_year_review.py`` measures the drawn elements against the canvas
#: with the same ratio and a wider one, so an underestimate here fails there.
_GLYPH_RATIO = 0.62


def _fit(text: str, width: float, font_size: float) -> int:
    """How many characters of *text* fit in *width* at *font_size*."""
    per_char = max(font_size * _GLYPH_RATIO, 1.0)
    return max(1, int(width / per_char))


def _truncate(text: str, width: float, font_size: float) -> str:
    """*text*, cut to fit *width*, with an ellipsis when it had to be cut."""
    limit = _fit(text, width, font_size)
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)].rstrip() + "…"


def _wrap(text: str, width: float, font_size: float, max_lines: int) -> list[str]:
    """*text* broken into at most *max_lines* lines that fit *width*.

    The last line is truncated with an ellipsis when the sentence does not fit,
    so a long track name or a long headline never draws outside the poster.
    """
    limit = _fit(text, width, font_size)
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if len(candidate) <= limit or not current:
            if len(candidate) > limit:
                lines.append(_truncate(candidate, width, font_size))
                current = ""
                continue
            current = candidate
            continue
        lines.append(current)
        current = word
        if len(lines) == max_lines:
            break
    if current and len(lines) < max_lines:
        lines.append(current)
    elif current:
        lines[-1] = _truncate(f"{lines[-1]} {current}", width, font_size)
    return lines or [""]


# ---------------------------------------------------------------------------
# The SVG poster
# ---------------------------------------------------------------------------

#: The poster's vertical budget, in one place.  Every band is a constant rather
#: than a running total, so the third section cannot drift off the bottom of the
#: canvas as a longer list or a longer sentence is added: the tests walk the
#: drawn geometry and assert it is inside the viewBox, and these numbers are what
#: makes that check meaningful rather than lucky.
_MARGIN = 72.0
_HEADLINE_STEP = 44.0
_HEADLINE_MAX_LINES = 3
_STATS_Y = 420.0
_STATS_COLUMN = 220.0
_MONTH_HEADER_Y = 505.0
_CHART_TOP = 530.0
_CHART_HEIGHT = 150.0
_BAR_WIDTH = 52.0
_BAR_GAP = 22.0
_SECTION_TOP = 760.0
_SECTION_HEADER_GAP = 30.0
_ROW_PITCH = 48.0
_SECTION_GAP = 24.0
#: How many rows each leaderboard band draws.  Fixed, so the three bands and the
#: footer have a known height (see :data:`_SECTION_TOP`).
_ROWS_PER_SECTION = 3
#: Footer baselines, measured from the bottom of the canvas.
_FOOTER_YS = (VIEW_HEIGHT - 62, VIEW_HEIGHT - 32)


def _svg_stat(x: float, y: float, value: str, label: str) -> str:
    """One headline number with its label underneath."""
    return (
        f'  <text x="{x:.0f}" y="{y:.0f}" fill="{_colour(_TEXT)}"'
        f' font-size="42" font-weight="700">{escape(value)}</text>\n'
        f'  <text x="{x:.0f}" y="{y + 28:.0f}" fill="{_colour(_MUTED)}"'
        f' font-size="20">{escape(label)}</text>\n'
    )


def _svg_section(title: str, y: float) -> str:
    """A band's small accent heading."""
    return (
        f'  <text x="{_MARGIN:.0f}" y="{y:.0f}" fill="{_colour(_ACCENT)}"'
        f' font-size="22" font-weight="700" letter-spacing="2">'
        f"{escape(title.upper())}</text>\n"
    )


def _svg_rows(rows: list[tuple[str, str, float]], y: float) -> str:
    """Bars and labels for one band: ``(name, caption, share)`` rows.

    ``share`` is the row's own proportion (already ``value / max(value)`` for the
    band), so the width is a multiplication here and the *rule* stays in the
    payload.  The caption is drawn right-aligned at the same margin the name
    starts from, and both are truncated to the space they have.
    """
    parts: list[str] = []
    usable = VIEW_WIDTH - _MARGIN * 2
    #: The row is split between the name (left) and the caption (right, anchored
    #: at the margin), and the split is what keeps the two from overlapping: any
    #: caption is truncated into the right-hand share, any name into the left.
    name_width = usable * 0.68
    caption_width = usable - name_width
    for index, (name, caption, share) in enumerate(rows):
        top = y + index * _ROW_PITCH
        parts.append(
            f'  <text x="{_MARGIN:.0f}" y="{top + 22:.0f}"'
            f' fill="{_colour(_TEXT)}" font-size="28">'
            f"{escape(_truncate(name, name_width, 28))}</text>\n"
        )
        parts.append(
            f'  <text x="{VIEW_WIDTH - _MARGIN:.0f}" y="{top + 22:.0f}"'
            f' fill="{_colour(_MUTED)}" font-size="22" text-anchor="end">'
            f"{escape(_truncate(caption, caption_width, 22))}</text>\n"
        )
        parts.append(
            f'  <rect x="{_MARGIN:.0f}" y="{top + 30:.0f}" width="{usable:.0f}"'
            f' height="10" rx="5" fill="{_colour(_CARD)}"/>\n'
        )
        parts.append(
            f'  <rect x="{_MARGIN:.0f}" y="{top + 30:.0f}"'
            f' width="{max(2.0, usable * share):.2f}" height="10" rx="5"'
            f' fill="{_colour(_ACCENT)}"/>\n'
        )
    return "".join(parts)


def _bands(review: YearInReview) -> list[tuple[str, list[tuple[str, str, float]]]]:
    """The three leaderboard bands: ``(title, rows)``, each with real rows only.

    ``rows`` are ``(name, caption, share)`` where the share is the row's own
    ``value / max(value)`` within the band — C-2's proportional-bar rule, applied
    once here so the poster and the PDF cannot draw two different widths for the
    same fact.  A band the payload has nothing for is dropped rather than drawn
    empty, so a year whose artists carry no synced genres shows two bands, not a
    third one saying "nobody".
    """
    bands = [
        (
            "Top artists",
            [(a.name, f"{a.plays:,} plays", a.plays) for a in review.top_artists],
        ),
        (
            "Top tracks",
            [
                (t.name, f"{t.artist_name} · {t.plays:,} plays", t.plays)
                for t in review.top_tracks
            ],
        ),
        (
            "Top genres",
            [
                (g.genre, f"{g.percentage:.1f}% of plays", g.plays)
                for g in review.top_genres
            ],
        ),
    ]
    drawn: list[tuple[str, list[tuple[str, str, float]]]] = []
    for title, rows in bands:
        head = rows[:_ROWS_PER_SECTION]
        if not head:
            continue
        peak = max(value for _, _, value in head) or 1
        drawn.append(
            (
                title,
                [
                    (name, caption, bar_share(value, peak))
                    for name, caption, value in head
                ],
            )
        )
    return drawn


def render_year_svg(review: YearInReview) -> str:
    """The review as a self-contained SVG poster.

    A year with data draws the headline sentence, four headline numbers, twelve
    month bars, and the top items of three bands (three rows each) with
    proportional bars.  A year *without* data draws the header and the payload's
    honest sentence and stops there — nothing on the poster claims a number that
    was not measured.
    """
    text = _colour(_TEXT)
    muted = _colour(_MUTED)
    accent = _colour(_ACCENT)
    body: list[str] = [
        f'  <rect width="{VIEW_WIDTH}" height="{VIEW_HEIGHT}"'
        f' fill="{_colour(_BACKGROUND)}"/>\n',
        f'  <text x="{_MARGIN:.0f}" y="130" fill="{text}" font-size="118"'
        f' font-weight="700">{review.year}</text>\n',
        f'  <text x="{_MARGIN:.0f}" y="172" fill="{accent}" font-size="32"'
        f' font-weight="600" letter-spacing="3">YEAR IN REVIEW</text>\n',
        f'  <text x="{_MARGIN:.0f}" y="210" fill="{muted}" font-size="22">'
        f"{escape(review.window_label)} · counted in {escape(review.timezone)}"
        "</text>\n",
    ]

    y = 258.0
    for line in _wrap(
        review.headline_sentence, VIEW_WIDTH - _MARGIN * 2, 34, _HEADLINE_MAX_LINES
    ):
        body.append(
            f'  <text x="{_MARGIN:.0f}" y="{y:.0f}" fill="{text}"'
            f' font-size="34" font-weight="600">{escape(line)}</text>\n'
        )
        y += _HEADLINE_STEP

    if not review.has_data:
        # The honest empty poster: the year and its sentence, and a line saying
        # why there is nothing else.  No axis, no zeroed bar, no fake leader.
        empty_lines = _wrap(
            "Nothing is drawn for this year: an honest blank beats a placeholder.",
            VIEW_WIDTH - _MARGIN * 2,
            24,
            2,
        )
        for index, line in enumerate(empty_lines):
            body.append(
                f'  <text x="{_MARGIN:.0f}"'
                f' y="{_STATS_Y + index * 32:.0f}" fill="{muted}"'
                f' font-size="24">{escape(line)}</text>\n'
            )
        return _svg_document(review, "".join(body))

    stats = [
        (f"{review.total_plays:,}", "plays"),
        (f"{review.total_hours:,.1f}", "hours"),
        (f"{review.active_days:,}", "days with listening"),
        (f"{review.unique_artists:,}", "artists"),
    ]
    for index, (value, label) in enumerate(stats):
        body.append(_svg_stat(_MARGIN + index * _STATS_COLUMN, _STATS_Y, value, label))

    body.append(_svg_section("By month", _MONTH_HEADER_Y))
    for index, month in enumerate(review.months):
        x = _MARGIN + index * (_BAR_WIDTH + _BAR_GAP)
        height = max(2.0, _CHART_HEIGHT * month.share)
        body.append(
            f'  <rect x="{x:.0f}" y="{_CHART_TOP + _CHART_HEIGHT - height:.2f}"'
            f' width="{_BAR_WIDTH:.0f}" height="{height:.2f}" rx="4"'
            f' fill="{accent}" opacity="0.85"/>\n'
        )
        body.append(
            f'  <text x="{x + _BAR_WIDTH / 2:.0f}"'
            f' y="{_CHART_TOP + _CHART_HEIGHT + 26:.0f}" fill="{muted}"'
            f' font-size="18" text-anchor="middle">{escape(month.label)}</text>\n'
        )

    y = _SECTION_TOP
    for title, rows in _bands(review):
        body.append(_svg_section(title, y))
        body.append(_svg_rows(rows, y + _SECTION_HEADER_GAP))
        y += _SECTION_HEADER_GAP + len(rows) * _ROW_PITCH + _SECTION_GAP

    body.append(
        f'  <text x="{_MARGIN:.0f}" y="{_FOOTER_YS[0]:.0f}" fill="{muted}"'
        f' font-size="18">Spotify AI Analytics · {review.total_plays:,} plays'
        f" in {review.year}</text>\n"
    )
    body.append(
        f'  <text x="{_MARGIN:.0f}" y="{_FOOTER_YS[1]:.0f}" fill="{muted}"'
        f' font-size="18">{review.skipped_plays:,} skipped '
        f"({review.skip_rate * 100:.1f}%) · {review.active_days:,} days with "
        f"listening · counted in {escape(review.timezone)}</text>\n"
    )
    return _svg_document(review, "".join(body))


def _svg_document(review: YearInReview, body: str) -> str:
    """Wrap *body* as a standalone SVG document with a title and a description."""
    title = f"{review.year} — year in review"
    return (
        '<svg xmlns="http://www.w3.org/2000/svg"'
        f' viewBox="0 0 {VIEW_WIDTH} {VIEW_HEIGHT}"'
        f' width="{VIEW_WIDTH}" height="{VIEW_HEIGHT}"'
        f' role="img" aria-labelledby="year-title year-desc">\n'
        f'  <title id="year-title">{escape(title)}</title>\n'
        f'  <desc id="year-desc">{escape(review.headline_sentence)}</desc>\n'
        f"{body}"
        "</svg>\n"
    )


# ---------------------------------------------------------------------------
# The PDF
# ---------------------------------------------------------------------------

#: WinAnsi is the encoding the base-14 fonts are read with in every viewer, so
#: declaring it is what makes a ``"`` or a ``·`` come out as itself rather than
#: as a control character.  Text outside it (CJK, emoji, the odd ligature) is
#: replaced on the way in — a poster with a ``?`` in one name is readable; a
#: poster whose text stream is invalid is not.
_PDF_ENCODING = "cp1252"


def _pdf_string(text: str) -> bytes:
    """*text* as a PDF literal string: WinAnsi bytes, syntax escaped."""
    raw = text.encode(_PDF_ENCODING, errors="replace").decode(_PDF_ENCODING)
    escaped = raw.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
    return escaped.encode(_PDF_ENCODING, errors="replace")


class _PdfWriter:
    """A minimal, deterministic PDF writer: objects, one content stream, xref.

    Not a general PDF library — it writes exactly the one page this module
    needs: a catalogue, a page tree, two base-14 fonts, a content stream and a
    cross-reference table whose offsets are computed from the bytes actually
    emitted.  That last part is the whole point of doing it here rather than
    with string formatting at the call site: a PDF whose xref is wrong opens as
    a blank page in some readers and not others.
    """

    def __init__(self) -> None:
        self._objects: list[bytes] = []
        self.content: list[bytes] = []

    def _add(self, body: bytes) -> int:
        """Append one indirect object, returning its number (1-based)."""
        self._objects.append(body)
        return len(self._objects)

    def text(
        self,
        x: float,
        y: float,
        text: str,
        *,
        size: float = 11.0,
        bold: bool = False,
        colour: tuple[float, float, float] = (0.93, 0.93, 0.93),
    ) -> None:
        """Draw *text* with its baseline at ``(x, y)``, origin bottom-left."""
        font = "F2" if bold else "F1"
        self.content.append(
            b"BT "
            + b"%.3f %.3f %.3f rg " % colour
            + b"/%s %.2f Tf " % (font.encode("ascii"), size)
            + b"%.2f %.2f Td " % (x, y)
            + b"("
            + _pdf_string(text)
            + b") Tj ET\n"
        )

    def rect(
        self,
        x: float,
        y: float,
        width: float,
        height: float,
        colour: tuple[float, float, float],
    ) -> None:
        """Fill a rectangle, origin bottom-left (PDF's own coordinates)."""
        self.content.append(
            b"%.3f %.3f %.3f rg %.2f %.2f %.2f %.2f re f\n"
            % (colour[0], colour[1], colour[2], x, y, width, height)
        )

    def build(self) -> bytes:
        """Assemble the file: objects, xref, trailer, ``%%EOF``."""
        stream = b"".join(self.content)
        content_number = self._add(
            # The data between ``stream`` and ``endstream`` is exactly the
            # declared length: the EOL before ``endstream`` is a delimiter, not
            # part of the stream, which is why it is written explicitly rather
            # than left to the content's own last newline.
            b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream"
        )
        page_number = len(self._objects) + 1
        font_number = page_number + 1
        bold_number = font_number + 1
        pages_number = bold_number + 1
        catalog_number = pages_number + 1
        # The page names its own parents and resources; the fonts are two of the
        # base fourteen, so nothing is embedded and nothing is missing.
        self._add(
            b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 %.2f %.2f]"
            b" /Resources << /Font << /F1 %d 0 R /F2 %d 0 R >> >>"
            b" /Contents %d 0 R >>"
            % (
                pages_number,
                PAGE_WIDTH,
                PAGE_HEIGHT,
                font_number,
                bold_number,
                content_number,
            )
        )
        self._add(
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica"
            b" /Encoding /WinAnsiEncoding >>"
        )
        self._add(
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold"
            b" /Encoding /WinAnsiEncoding >>"
        )
        self._add(b"<< /Type /Pages /Kids [%d 0 R] /Count 1 >>" % page_number)
        self._add(b"<< /Type /Catalog /Pages %d 0 R >>" % pages_number)

        out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets: list[int] = []
        for number, body in enumerate(self._objects, start=1):
            offsets.append(len(out))
            out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
        start_xref = len(out)
        size = len(self._objects) + 1
        out += b"xref\n0 %d\n" % size
        out += b"0000000000 65535 f \n"
        for offset in offsets:
            out += b"%010d 00000 n \n" % offset
        out += b"trailer\n<< /Size %d /Root %d 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
            size,
            catalog_number,
            start_xref,
        )
        return bytes(out)


def _pdf_palette() -> dict[str, tuple[float, float, float]]:
    """Every colour the PDF draws with, as 0-1 triples, from the tokens."""

    def triple(token_and_fallback: tuple[str, str]) -> tuple[float, float, float]:
        value = _colour(token_and_fallback).lstrip("#")
        if len(value) != 6:
            return (0.5, 0.5, 0.5)
        return (
            int(value[0:2], 16) / 255,
            int(value[2:4], 16) / 255,
            int(value[4:6], 16) / 255,
        )

    return {
        "background": triple(_BACKGROUND),
        "card": triple(_CARD),
        "text": triple(_TEXT),
        "muted": triple(_MUTED),
        "accent": triple(_ACCENT),
        "border": triple(_BORDER),
    }


@dataclass(frozen=True, slots=True)
class ExportFile:
    """One rendered export: its bytes, its media type and its filename."""

    content: bytes
    media_type: str
    filename: str


def export_media_type(suffix: str) -> str:
    """The media type for an export suffix — ``svg`` or ``pdf``.

    An unknown suffix is a programming error (the two routes below are the only
    callers), so it raises rather than quietly answering ``octet-stream``: a
    mislabelled image is a browser that downloads instead of renders.
    """
    kinds = {"svg": "image/svg+xml", "pdf": "application/pdf"}
    if suffix not in kinds:
        msg = f"unknown export suffix: {suffix!r}"
        raise ValueError(msg)
    return kinds[suffix]


def export_filename(year: int, suffix: str) -> str:
    """``year-in-review-2024.svg`` — a name a downloads folder can sort."""
    return f"year-in-review-{year}.{suffix}"


def export_etag(content: bytes) -> str:
    """A short validator for a rendered export, so a repeat click is a 304.

    Derived from the bytes themselves: the drawing is deterministic, so the same
    payload always produces the same tag, and a year whose numbers move produces
    a different one.  There is no window to be stale inside — a tag that does not
    match *is* different content.
    """
    return f'"{sha256(content).hexdigest()[:16]}"'


def render_year_export(review: YearInReview, suffix: str) -> ExportFile:
    """Render one export: the bytes, the media type and the filename (C-12).

    The one place a suffix becomes an artefact, so the two routes below cannot
    disagree about what ``svg`` means — and so a test can assert the bytes of
    both without re-implementing either.
    """
    if suffix == "svg":
        content = render_year_svg(review).encode("utf-8")
    elif suffix == "pdf":
        content = render_year_pdf(review)
    else:
        msg = f"unknown export suffix: {suffix!r}"
        raise ValueError(msg)
    return ExportFile(
        content=content,
        media_type=export_media_type(suffix),
        filename=export_filename(review.year, suffix),
    )


def unavailable_review(
    year: int | None, timezone_name: str, reason: str
) -> YearInReview:
    """A real payload for a year whose numbers could not be read (C-12).

    An export is a *file*: a request must not answer with a 500 body or an empty
    download because the database is unreachable.  This builds the same payload
    shape a readable year has, with ``has_data`` false and the failure stated in
    the sentence the poster draws — the honest empty state, not a placeholder and
    not a fabricated number.  The year is still the one that was asked for, so
    the filename and the header do not silently move to another year.
    """
    chosen = requested_year(year, ())
    message = f"{reason} No numbers are drawn for {chosen}."
    return YearInReview(
        year=chosen,
        window_label=window_label(chosen),
        timezone=timezone_name,
        promised=is_promised(chosen),
        has_data=False,
        empty_message=message,
        headline_sentence=message,
        first_year=chosen,
        last_year=chosen,
    )


def render_year_pdf(review: YearInReview) -> bytes:
    """The review as a real, one-page A4 PDF.

    The same facts as :func:`render_year_svg`, laid out for print: the year, the
    headline sentence, the four headline numbers, twelve month bars, the top
    three artists with proportional bars, the top three tracks and the top three
    genres — and, for a year with no data, the honest sentence and nothing else.
    """
    palette = _pdf_palette()
    pdf = _PdfWriter()
    margin = 48.0
    width = PAGE_WIDTH - margin * 2

    pdf.rect(0, 0, PAGE_WIDTH, PAGE_HEIGHT, palette["background"])

    y = PAGE_HEIGHT - 96
    pdf.text(margin, y, str(review.year), size=54, bold=True, colour=palette["text"])
    y -= 22
    pdf.text(margin, y, "YEAR IN REVIEW", size=13, bold=True, colour=palette["accent"])
    y -= 18
    pdf.text(
        margin,
        y,
        f"{review.window_label} · counted in {review.timezone}",
        size=10,
        colour=palette["muted"],
    )

    y -= 34
    for line in _wrap(review.headline_sentence, width, 15, 3):
        pdf.text(margin, y, line, size=15, bold=True, colour=palette["text"])
        y -= 20

    if not review.has_data:
        pdf.text(
            margin,
            y - 12,
            "Nothing is drawn for this year: the export states what the data holds.",
            size=11,
            colour=palette["muted"],
        )
        return pdf.build()

    y -= 14
    stats = [
        (f"{review.total_plays:,}", "plays"),
        (f"{review.total_hours:,.1f}", "hours"),
        (f"{review.active_days:,}", "days with listening"),
        (f"{review.unique_artists:,}", "artists"),
    ]
    column = width / len(stats)
    for index, (value, label) in enumerate(stats):
        x = margin + index * column
        pdf.text(x, y, value, size=20, bold=True, colour=palette["text"])
        pdf.text(x, y - 14, label, size=9, colour=palette["muted"])
    y -= 52

    pdf.text(margin, y, "BY MONTH", size=11, bold=True, colour=palette["accent"])
    y -= 12
    chart_height = 110.0
    bar_width, gap = 26.0, 12.5
    for index, month in enumerate(review.months):
        x = margin + index * (bar_width + gap)
        height = max(1.5, chart_height * month.share)
        # A bar grows upwards from the chart's floor; PDF's y axis points up, so
        # the rectangle's origin is the bar's own bottom edge.
        pdf.rect(x, y - chart_height, bar_width, height, palette["accent"])
        pdf.text(
            x + bar_width / 2 - 8,
            y - chart_height - 12,
            month.label,
            size=7,
            colour=palette["muted"],
        )
    y -= chart_height + 34

    for title, rows in _bands(review):
        pdf.text(margin, y, title.upper(), size=11, bold=True, colour=palette["accent"])
        y -= 6
        for name, caption, share in rows:
            y -= 16
            pdf.text(
                margin,
                y,
                _truncate(name, width * 0.6, 11),
                size=11,
                colour=palette["text"],
            )
            pdf.text(margin + width * 0.62, y, caption, size=9, colour=palette["muted"])
            y -= 8
            pdf.rect(margin, y, width * 0.6, 4, palette["card"])
            pdf.rect(margin, y, max(1.0, width * 0.6 * share), 4, palette["accent"])
        y -= 16

    pdf.text(
        margin,
        72,
        f"Exported from Spotify AI Analytics · {review.total_plays:,} plays in "
        f"{review.year}",
        size=9,
        colour=palette["muted"],
    )
    pdf.text(
        margin,
        60,
        f"{review.skipped_plays:,} of those plays were skipped "
        f"({review.skip_rate * 100:.1f}%), {review.active_days:,} of the year's "
        "days had listening.",
        size=9,
        colour=palette["muted"],
    )
    pdf.text(
        margin,
        48,
        "Drawn from this account's own play history; no number on this page is a "
        "placeholder.",
        size=9,
        colour=palette["muted"],
    )
    return pdf.build()
