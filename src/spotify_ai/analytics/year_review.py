"""C-12 · the years a review can be asked for, and the words a review says.

The *Year in review* surface (roadmap **C-12**) answers one question — "what did
a given calendar year sound like?" — for any year from :data:`FIRST_REVIEW_YEAR`
to the newest year the data can answer.  Everything in this module is *pure*:
the window arithmetic, the year list the picker offers, the labels and the
sentences.  The SQL lives in :mod:`spotify_ai.db.queries`, the payload in
:mod:`spotify_ai.analytics.service`, and the two renderers (page, export) read
what this module computed, so a year cannot mean one thing on the page and
another in the exported image.

**The window is a calendar year, not a trailing one.**  Every other insight
surface counts a trailing window (``period_days``); a review is *2024*, whose
first day is 1 January and whose last is 31 December, and
:func:`year_bounds` returns it half-open — ``[1 Jan, 1 Jan)`` — because that is
what an index-friendly SQL predicate needs (``ts >= :year_start AND ts <
:year_end``).  A leap year is therefore 366 days without a special case.

**The promised range is the roadmap's.**  C-12 promises 2009–2026, so
:data:`FIRST_REVIEW_YEAR` and :data:`PROMISED_LAST_YEAR` are exactly those two
numbers and :func:`offered_years` never offers fewer than that range — but it
does extend past its end when the data itself runs further, which keeps a hard
coded "2026" from becoming a stale ceiling the day a later year is imported.
A year the database holds nothing for is still *askable*; it renders the honest
empty state rather than being refused, and :func:`empty_sentence` is what it
says (two different sentences: a year inside the promised range that happens to
be empty is a different fact from a year this app does not hold).
"""

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Iterable, Mapping

__all__ = [
    "FIRST_REVIEW_YEAR",
    "MONTH_LABELS",
    "PROMISED_LAST_YEAR",
    "YearMonth",
    "bar_share",
    "default_year",
    "empty_sentence",
    "headline_sentence",
    "is_promised",
    "months",
    "offered_years",
    "requested_year",
    "window_label",
    "year_bounds",
    "year_range_label",
]

#: The first year C-12 promises a review for.  The dataset's own first play is
#: 2009-02-17, which is why the roadmap starts here.
FIRST_REVIEW_YEAR = 2009

#: The last year C-12 promises.  It is a *promise*, not a ceiling: the offered
#: list extends past it when the data does (see :func:`offered_years`).
PROMISED_LAST_YEAR = 2026

#: Month labels, in calendar order, index 0 = January.  The month's *number* is
#: always ``index + 1``; deriving one from the other twice is how a chart ends
#: up one month out.
MONTH_LABELS: tuple[str, ...] = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)


@dataclass(frozen=True, slots=True)
class YearMonth:
    """One month of a reviewed year, with the bar width its plays earn.

    ``share`` is ``plays / max(plays)`` over the year's own months — the rule
    C-2 uses for its leaderboards — so the tallest month is a full bar and the
    emptiest month with plays is a short one.  It is computed here rather than in
    either renderer so the page and the exported image draw the same widths.
    """

    month: int
    label: str
    plays: int
    hours: float
    share: float


def year_bounds(year: int) -> tuple[date, date]:
    """The half-open window of *year*: ``(1 Jan of year, 1 Jan of year + 1)``.

    Half-open because that is the predicate's shape: a play at 23:59 on 31
    December belongs to the year, and no play can belong to two years because
    the upper bound is exclusive.  A leap year needs no special case.
    """
    return date(year, 1, 1), date(year + 1, 1, 1)


def window_label(year: int) -> str:
    """The window in words, for a caption: ``"1 Jan – 31 Dec 2024"``.

    The day numbers are formatted with plain attributes rather than
    ``strftime("%-d")``: the dash modifier is a glibc extension, and a caption
    that renders differently on another libc is the sort of drift this module
    exists to avoid.
    """
    start, end = year_bounds(year)
    last = end - timedelta(days=1)
    return f"{start.day} {start.strftime('%b')} – {last.day} {last.strftime('%b %Y')}"


def year_range_label() -> str:
    """The promised range in words: ``"2009–2026"``."""
    return f"{FIRST_REVIEW_YEAR}–{PROMISED_LAST_YEAR}"


def is_promised(year: int) -> bool:
    """Whether *year* is inside the range C-12 promises.

    A year outside it is not an error and not a refusal: the review renders the
    honest empty state, which says this app holds no listening data for years
    outside :func:`year_range_label`.
    """
    return FIRST_REVIEW_YEAR <= year <= PROMISED_LAST_YEAR


def offered_years(data_years: Iterable[int]) -> tuple[int, ...]:
    """Every year the picker offers, newest first.

    The set is the promised range **unioned with the years the data actually
    holds**, so:

    * a year C-12 promises is always askable, even before any play exists in it
      (it renders its empty state rather than being missing from the list);
    * a year the data reaches past the promise extends the list instead of being
      hidden behind a hard-coded ceiling.

    Years before :data:`FIRST_REVIEW_YEAR` are never offered: the roadmap's
    promise starts there, and the reference data has nothing older either.
    """
    years = {int(year) for year in data_years}
    last = max({PROMISED_LAST_YEAR, *years}) if years else PROMISED_LAST_YEAR
    return tuple(range(last, FIRST_REVIEW_YEAR - 1, -1))


def default_year(data_years: Iterable[int]) -> int:
    """The year a review opens on when the request names none.

    The newest year the data holds — the one most likely to be wanted, and the
    only default that cannot show an empty review while a full one exists.  With
    no data at all it falls back to the promise's last year, so the surface still
    renders a real (if empty, and honestly labelled) year.
    """
    years = [int(year) for year in data_years]
    return max(years) if years else PROMISED_LAST_YEAR


def requested_year(raw: int | None, data_years: Iterable[int]) -> int:
    """The year to review for a request that may have named none.

    Deliberately *not* a clamp: a year the caller asked for is the year it is
    told about, even when this app holds nothing for it (see
    :func:`empty_sentence`).  Silently answering a 1999 request with 2026's
    numbers would be the exact defect C-13 names; the picker offers the
    promising years instead.
    """
    if raw is None:
        return default_year(data_years)
    return int(raw)


def bar_share(value: int | float, maximum: int | float) -> float:
    """``value / maximum``, or ``0.0`` when *maximum* is not positive.

    The proportional-bar rule C-2 states (``plays / max(plays)``), extracted so
    the page's CSS width and the exported SVG's rectangle come from one place.
    """
    if maximum is None or maximum <= 0:
        return 0.0
    return max(0.0, min(1.0, float(value) / float(maximum)))


def months(year: int, rows: Mapping[int, tuple[int, float]]) -> tuple[YearMonth, ...]:
    """All twelve months of *year*, in calendar order, gaps included.

    *rows* maps a month **number** (1–12) to ``(plays, hours)``.  A month with
    no plays is present with zeroes rather than missing: a review that skipped
    the quiet months would flatter the year, and a bar chart that renumbers
    itself when the data shifts is not readable.  Rows outside 1–12 are ignored
    rather than raising — this is the render path, and a stray bucket must not
    turn a page into a 500.
    """
    watch = {
        int(number): (int(plays), float(hours))
        for number, (plays, hours) in rows.items()
        if 1 <= int(number) <= 12
    }
    peak = max((plays for plays, _ in watch.values()), default=0)
    return tuple(
        YearMonth(
            month=number,
            label=MONTH_LABELS[number - 1],
            plays=plays,
            hours=round(hours, 2),
            share=bar_share(plays, peak),
        )
        for number in range(1, 13)
        for plays, hours in (watch.get(number, (0, 0.0)),)
    )


def headline_sentence(
    *,
    year: int,
    plays: int,
    hours: float,
    active_days: int,
    top_artist: str | None = None,
    top_artist_plays: int = 0,
) -> str:
    """The year in one sentence, from the year's own numbers.

    Only facts that were measured appear here.  The top-artist clause is added
    only when there *is* a most-played artist, so an empty year never gets a
    sentence that names nobody, and every number in the sentence is one the
    payload carries beside it.

    A year with **no** plays does not get "held 0 plays": that is a sentence
    about a measurement nobody made.  It gets :func:`empty_sentence`, which is
    what the empty state says too.
    """
    if plays <= 0:
        return empty_sentence(year)
    parts = [
        f"{year} held {plays:,} play{'' if plays == 1 else 's'}"
        f" and {hours:,.1f} hour{'' if hours == 1 else 's'}"
        f" across {active_days:,} day{'' if active_days == 1 else 's'}."
    ]
    if top_artist:
        parts.append(
            f" {top_artist} led the year with {top_artist_plays:,} "
            f"play{'' if top_artist_plays == 1 else 's'}."
        )
    return "".join(parts)


def empty_sentence(year: int) -> str:
    """What a year with no listening says, in the two cases that differ.

    A year inside the promised range that holds no plays is a fact about the
    listening; a year outside it is a fact about what this app holds at all.
    Both are stated plainly — the second names the range — and neither invents a
    number, which is what "an honest empty state" means here.
    """
    if is_promised(year):
        return f"No listening was recorded in {year}."
    return (
        f"{year} is outside the years this app holds. "
        f"A review can be drawn for {year_range_label()}."
    )
