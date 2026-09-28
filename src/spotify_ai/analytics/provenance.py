"""Chart honesty (C-13): what a series came from, and what it does not cover.

The worst bug this repository can produce is a *confident wrong number*: a bar
proportional to a figure nobody can trace, a line drawn across a fortnight the
owner did not listen to, a coverage claim beside a query that never counted the
denominator.  This module is the vocabulary that makes every chart state four
facts instead of implying them:

``query``
    The statement that produced the numbers — the ``db.queries`` function name,
    so a reader can open the SQL and count the rows themselves.
``period_days`` / ``period_label``
    The window the query named in its own SQL, never a label the page re-derived.
``rows``
    How many rows that query returned.  A chart that draws anything other than
    these rows is lying about its own series.
``coverage``
    The fraction of the thing being described that the series actually holds —
    *"99.45 % of 347 played tracks have audio features"* — with the excluded
    remainder stated rather than folded in.  ``None`` when the query is a
    complete statement about its domain (a leaderboard draws every row it was
    given; nothing is excluded).

Two rules the module makes structural rather than aspirational:

*No interpolation.*  :func:`build_daily_series` lays the query's rows onto the
calendar **window** they were measured over, one point per calendar day, and
marks a day with no row ``present=False``.  The query's own rows are the only
present points — :func:`line_segments` then returns one run per stretch of
present days, so a gap breaks the line instead of being smoothed across.  A
test asserts the invariant directly: ``{p.day for p in series.points if
p.present} == set(query rows)``.

*No fabrication.*  A missing day carries no value at all — it is a gap, not a
zero.  Zero is a measurement (the meditation hour with no plays is a real zero
in a complete hourly histogram); a day the aggregate has no row for is an
absence, and it is rendered as one.

``interpolated`` exists on :class:`ChartProvenance` as a declared ``False`` and
is asserted by the tests: if a future chart ever needs to draw a synthesised
point, it has to say so on its own footer rather than do it quietly.
"""

from datetime import date, timedelta
from typing import Iterable

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "ChartProvenance",
    "Coverage",
    "DailySeriesPoint",
    "DailyTrendSeries",
    "build_daily_series",
    "coverage_phrase",
    "line_segments",
]


def coverage_phrase(
    covered: int, total: int, *, unit: str, subject: str, verb: str = "have"
) -> str:
    """The one sentence a coverage claim is allowed to be.

    ``coverage_phrase(347, 349, unit="played tracks", subject="audio features")``
    → ``"99.43 % of 349 played tracks have audio features"``.  The denominator is
    always stated: a percentage with no visible denominator is the shape of the
    confident wrong number this item exists to remove.

    A zero denominator yields ``0.00 %`` rather than a division error — "nothing
    was played" is a true statement, not a missing one.
    """
    percent = (covered / total * 100.0) if total else 0.0
    return f"{percent:.2f} % of {total:,} {unit} {verb} {subject}"


class Coverage(BaseModel):
    """How much of a denominator a series actually holds.

    ``total`` is the complete population the chart claims to describe and
    ``covered`` is the part the series contains.  The excluded remainder is
    ``total - covered`` and is a first-class number: C-3, C-8 and C-9 must render
    it, never silently drop it.
    """

    model_config = ConfigDict(frozen=True)

    covered: int = Field(ge=0, description="Rows the series contains")
    total: int = Field(ge=0, description="The complete population, the denominator")
    unit: str = Field(description="What is counted, e.g. 'played tracks'")
    subject: str = Field(
        description="What the covered rows have, e.g. 'audio features'"
    )
    verb: str = Field(default="have", description="'have' or 'has' for the sentence")

    @property
    def percent(self) -> float:
        """The share covered, as a percentage rounded to two places."""
        return round(self.covered / self.total * 100.0, 2) if self.total else 0.0

    @property
    def excluded(self) -> int:
        """The rows the chart cannot place — displayed, never folded in."""
        return max(self.total - self.covered, 0)

    @property
    def is_partial(self) -> bool:
        """True when the series covers less than the whole population."""
        return self.covered < self.total

    @property
    def phrase(self) -> str:
        """The sentence, e.g. ``"99.45 % of 347 played tracks have features"``."""
        return coverage_phrase(
            self.covered,
            self.total,
            unit=self.unit,
            subject=self.subject,
            verb=self.verb,
        )


class ChartProvenance(BaseModel):
    """The four facts a chart states about its own series (C-13)."""

    model_config = ConfigDict(frozen=True)

    query: str = Field(description="The db.queries function that produced the series")
    rows: int = Field(ge=0, description="Rows that query returned")
    period_days: int | None = Field(
        default=None, ge=1, description="The window the query named in its own SQL"
    )
    period_label: str = Field(default="", description="Human name for that window")
    coverage: Coverage | None = Field(
        default=None,
        description="Covered/total when the series is a subset; None when complete",
    )
    interpolated: bool = Field(
        default=False,
        description="True only if a synthesised point is drawn — never True here",
    )
    note: str = Field(default="", description="A caveat the numbers cannot carry")

    @property
    def coverage_phrase(self) -> str | None:
        """The coverage sentence, or ``None`` when the series is complete."""
        return self.coverage.phrase if self.coverage else None

    @property
    def excluded(self) -> int:
        """Rows excluded from the series (``0`` when nothing is excluded)."""
        return self.coverage.excluded if self.coverage else 0

    @property
    def is_honest(self) -> bool:
        """False for a series that interpolates — the one thing C-13 forbids."""
        return not self.interpolated


class DailySeriesPoint(BaseModel):
    """One calendar day of a daily series — present, or an explicit gap.

    ``index`` is the day's position in the window, so a template positions it by
    *calendar distance* rather than by its position in the row list.  That is the
    difference between a chart that spaces 1 January and 20 January evenly
    because they are rows 1 and 2, and one that draws the nineteen days between
    them as the gap they are.
    """

    model_config = ConfigDict(frozen=True)

    day: date = Field(description="The calendar day this point is")
    index: int = Field(ge=0, description="Position in the window (0 = window_start)")
    plays: int = Field(default=0, ge=0, description="Plays that day, 0 when absent")
    hours: float = Field(default=0.0, ge=0, description="Hours that day, 0 when absent")
    present: bool = Field(
        description="True when the query returned this day; False = a rendered gap"
    )


def line_segments(
    points: Iterable[DailySeriesPoint],
) -> tuple[tuple[DailySeriesPoint, ...], ...]:
    """Maximal runs of consecutive present days.

    One run is one unbroken line.  A gap between two present days ends the run
    and starts another, so a caller drawing one path per segment cannot smooth
    across a day it has no data for — the geometry, not the good intentions,
    is what forbids it.
    """
    segments: list[tuple[DailySeriesPoint, ...]] = []
    current: list[DailySeriesPoint] = []
    for point in points:
        if point.present:
            current.append(point)
        elif current:
            segments.append(tuple(current))
            current = []
    if current:
        segments.append(tuple(current))
    return tuple(segments)


class DailyTrendSeries(BaseModel):
    """A daily series laid over its whole window, gaps included (C-13).

    ``points`` holds one entry per calendar day of ``[window_start,
    window_end]``.  Every row the query returned is present at its own day; every
    other day is a gap.  ``provenance.rows`` is the query's row count and
    ``provenance.coverage`` is ``present_days / window_days`` — the chart's own
    coverage of the window it is drawing.
    """

    model_config = ConfigDict(frozen=True)

    period_days: int = Field(ge=1, description="The requested trailing window, in days")
    period_label: str = Field(description="Human name for the window")
    window_start: date = Field(description="First calendar day drawn")
    window_end: date = Field(description="Last calendar day drawn")
    points: list[DailySeriesPoint] = Field(description="One entry per calendar day")
    provenance: ChartProvenance = Field(description="Query, rows and coverage")

    @property
    def window_days(self) -> int:
        """How many calendar days the window spans."""
        return len(self.points)

    @property
    def present_days(self) -> int:
        """Days the query returned — the series' real length."""
        return sum(1 for point in self.points if point.present)

    @property
    def gap_days(self) -> tuple[date, ...]:
        """The days the window covers and the query has no row for."""
        return tuple(point.day for point in self.points if not point.present)

    @property
    def has_data(self) -> bool:
        """False when every day of the window is a gap."""
        return self.present_days > 0

    @property
    def segments(self) -> tuple[tuple[DailySeriesPoint, ...], ...]:
        """Runs of present days — one line per run, broken at each gap."""
        return line_segments(self.points)

    @property
    def max_plays(self) -> int:
        """The busiest present day — the y-axis ceiling; 0 when there is nothing."""
        return max((point.plays for point in self.points if point.present), default=0)

    @property
    def total_plays(self) -> int:
        """Every play the present days account for."""
        return sum(point.plays for point in self.points if point.present)

    @property
    def peak(self) -> DailySeriesPoint | None:
        """The busiest present day, or ``None`` when the window is all gaps."""
        present = [point for point in self.points if point.present]
        return max(present, key=lambda point: point.plays) if present else None


def build_daily_series(
    rows: Iterable[tuple[date, int, float]],
    *,
    window_start: date,
    window_end: date,
    period_days: int,
    period_label: str = "",
    query: str = "get_daily_trend",
    unit: str = "days in the window",
    subject: str = "plays",
) -> DailyTrendSeries:
    """Lay *rows* onto ``[window_start, window_end]``, one point per calendar day.

    *rows* is the query's own output: ``(day, plays, hours)`` triples.  Each one
    becomes a present point; every other day of the window becomes a gap with no
    value.

    The window is widened to contain every row, so the invariant the tests assert
    holds by construction: ::

        {p.day for p in series.points if p.present} == {day for day, _, _ in rows}

    A row outside the caller's window is a row the query returned for a window
    the caller mis-stated — dropping it is the bug this function exists to
    prevent, so the window follows the data instead.
    """
    by_day: dict[date, tuple[int, float]] = {}
    for day, plays, hours in rows:
        by_day[day] = (int(plays), float(hours))

    start, end = window_start, window_end
    if end < start:
        start, end = end, start
    if by_day:
        start = min(start, min(by_day))
        end = max(end, max(by_day))

    points: list[DailySeriesPoint] = []
    day = start
    index = 0
    while day <= end:
        plays, hours = by_day.get(day, (0, 0.0))
        points.append(
            DailySeriesPoint(
                day=day,
                index=index,
                plays=plays,
                hours=hours,
                present=day in by_day,
            )
        )
        day += timedelta(days=1)
        index += 1

    present = sum(1 for point in points if point.present)
    coverage = Coverage(covered=present, total=len(points), unit=unit, subject=subject)
    return DailyTrendSeries(
        period_days=period_days,
        period_label=period_label or f"last {period_days} days",
        window_start=start,
        window_end=end,
        points=points,
        provenance=ChartProvenance(
            query=query,
            rows=len(by_day),
            period_days=period_days,
            period_label=period_label or f"last {period_days} days",
            coverage=coverage,
            interpolated=False,
        ),
    )
