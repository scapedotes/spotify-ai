"""Streak maths for the C-14 streak calendar.

Everything here is a pure function over calendar days, on purpose: the database
supplies *which* days had a play (one row per day, from the ``daily_listening``
materialised view) and this module decides what the current and longest streaks
are, how hot each day's cell is, and the sentence the stats home shows.  That
split is what makes the year-boundary and timezone cases testable without a
database.

Two definitions the tests pin down:

* **A streak is a run of consecutive days.**  ``2025-12-31`` and ``2026-01-01``
  are consecutive, so a streak crosses the year boundary without noticing it.
* **The current streak is the *last* run, and only while it is still alive.**
  A run counts as current when it reaches *today* or *yesterday* in the caller's
  local calendar: a day that has not finished cannot have broken a streak (you
  may still press play), while a run that ended two or more days ago is history
  and reports a current streak of zero.  "Today" therefore has to come from a
  timezone — near midnight the local date and the UTC date disagree — which is
  why the local-timezone day edge is a real case and not a rounding detail.

The module deliberately has no database, no settings and no cache: the service
layer (:meth:`spotify_ai.analytics.service.AnalyticsService.streak_calendar`)
reads the rows and hands them here.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from datetime import timezone as dt_timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

__all__ = [
    "Calendar",
    "CalendarCell",
    "Streak",
    "StreakSummary",
    "build_calendar",
    "compute_streaks",
    "heat_level",
    "local_today",
    "streak_sentence",
]

#: How many heat levels a cell can take: 0 is "no listening", 1-4 are quarters of
#: the busiest day's play count.  The template's CSS classes are named after these.
MAX_HEAT_LEVEL = 4

#: Days in the calendar a heatmap is drawn over, matching the roadmap's "a year".
YEAR_DAYS = 365


@dataclass(frozen=True, slots=True)
class Streak:
    """One run of consecutive listening days.

    ``days`` is the run's length; ``start``/``end`` are its first and last days
    (both ``None`` when ``days`` is 0, so an absent streak cannot be mistaken for
    a streak on some date).
    """

    days: int
    start: date | None
    end: date | None


@dataclass(frozen=True, slots=True)
class StreakSummary:
    """What the calendar says about streaks.

    ``current`` is the last run while it is still alive (see the module
    docstring); ``longest`` is the longest run in the days it was given, and
    ``last_listened`` is the newest day with a play at all.
    """

    current: Streak
    longest: Streak
    last_listened: date | None
    listened_days: int


@dataclass(frozen=True, slots=True)
class CalendarCell:
    """One day's square in the heatmap."""

    day: date
    plays: int
    hours: float
    level: int


@dataclass(frozen=True, slots=True)
class Calendar:
    """A window of days laid out as a Monday-first calendar grid.

    ``cells`` holds every day of ``[start, end]`` in order, including days with
    no listening (level 0) — a year heatmap shows the gaps, not only the hot
    days.  ``leading_blanks`` is how many empty squares the first column needs
    before ``start`` (its weekday), and ``weeks`` is how many columns the grid
    needs.  The template therefore needs no date arithmetic of its own.
    """

    start: date
    end: date
    weeks: int
    leading_blanks: int
    cells: tuple[CalendarCell, ...]


def local_today(tz: str | None = None, *, now: datetime | None = None) -> date:
    """The calendar date *now* falls on in *tz*.

    ``tz`` is an IANA zone name (``"Europe/Stockholm"``).  ``None`` or an
    unreadable name means the host's own local timezone — never UTC on the sly,
    because the whole point of this function is that the answer differs from
    UTC's date near midnight.  ``now`` is injectable so the edge is testable; an
    aware value is converted, a naive one is read as UTC.
    """
    if now is None:
        moment = datetime.now(dt_timezone.utc)
    elif now.tzinfo is None:
        moment = now.replace(tzinfo=dt_timezone.utc)
    else:
        moment = now

    zone: ZoneInfo | None = None
    if tz:
        try:
            zone = ZoneInfo(tz)
        except ZoneInfoNotFoundError, ValueError:
            zone = None

    if zone is None:
        return moment.astimezone().date()
    return moment.astimezone(zone).date()


def _runs(ordered: list[date]) -> list[list[date]]:
    """Split sorted, unique days into runs of consecutive days."""
    runs: list[list[date]] = []
    for day in ordered:
        if runs and day - runs[-1][-1] == timedelta(days=1):
            runs[-1].append(day)
        else:
            runs.append([day])
    return runs


def compute_streaks(days: Iterable[date], *, today: date) -> StreakSummary:
    """Current and longest runs of consecutive listening days.

    *days* are the days with at least one play, read in the caller's local
    calendar; *today* is that same calendar's current date (see
    :func:`local_today`).  Duplicates and disorder are tolerated.

    The longest run wins by length and, on a tie, by recency, so the answer does
    not depend on the input order.  The current streak is the last run only while
    it reaches *today* or *yesterday*; otherwise it is zero and
    ``current.start``/``current.end`` are ``None``.
    """
    ordered = sorted(set(days))
    if not ordered:
        empty = Streak(days=0, start=None, end=None)
        return StreakSummary(
            current=empty, longest=empty, last_listened=None, listened_days=0
        )

    runs = _runs(ordered)
    longest_run = max(runs, key=lambda run: (len(run), run[0]))

    last = ordered[-1]
    current_run = runs[-1] if last >= today - timedelta(days=1) else None

    return StreakSummary(
        current=Streak(
            days=len(current_run),
            start=current_run[0],
            end=current_run[-1],
        )
        if current_run is not None
        else Streak(days=0, start=None, end=None),
        longest=Streak(
            days=len(longest_run), start=longest_run[0], end=longest_run[-1]
        ),
        last_listened=last,
        listened_days=len(ordered),
    )


def heat_level(plays: int, busiest: int) -> int:
    """A cell's heat, 0-4: quarters of the busiest day in the window.

    Zero plays is always level 0, and any day with plays is at least level 1, so
    the darkest cell is always the busiest day and no day with listening is
    invisible.  *busiest* is the window's maximum play count; a non-positive one
    (an empty window) makes every day level 0.
    """
    if plays <= 0 or busiest <= 0:
        return 0
    if plays >= busiest:
        return MAX_HEAT_LEVEL
    ceiling = -(-plays * MAX_HEAT_LEVEL // busiest)
    return max(1, min(MAX_HEAT_LEVEL, ceiling))


def build_calendar(
    plays: Mapping[date, int],
    hours: Mapping[date, float] | None = None,
    *,
    start: date,
    end: date,
) -> Calendar:
    """Lay ``[start, end]`` out as a Monday-first heatmap grid.

    Every day in the window gets a cell, whether or not it has plays, so the
    month the owner listened daily and the fortnight they vanished look
    different.  ``hours`` is optional per-day listening time for the cell's
    tooltip.  Raises ``ValueError`` when the window is inverted, which the
    caller builds from a single anchor and can therefore never do by accident.
    """
    if end < start:
        msg = f"calendar window ends before it starts: {start} > {end}"
        raise ValueError(msg)

    by_hours = hours or {}
    busiest = max(plays.values(), default=0)

    cells: list[CalendarCell] = []
    day = start
    while day <= end:
        day_plays = int(plays.get(day, 0) or 0)
        cells.append(
            CalendarCell(
                day=day,
                plays=day_plays,
                hours=round(float(by_hours.get(day, 0.0) or 0.0), 2),
                level=heat_level(day_plays, busiest),
            )
        )
        day += timedelta(days=1)

    grid_start = start - timedelta(days=start.weekday())
    weeks = ((end - grid_start).days // 7) + 1
    return Calendar(
        start=start,
        end=end,
        weeks=weeks,
        leading_blanks=start.weekday(),
        cells=tuple(cells),
    )


def streak_sentence(current_days: int) -> str:
    """The current streak, in words, with its number in the sentence.

    The stats home renders this verbatim next to the current-streak figure, so
    the sentence and the number cannot disagree: the only input is the number.
    """
    if current_days <= 0:
        return "No current listening streak"
    if current_days == 1:
        return "Your current listening streak is 1 day"
    return f"Your current listening streak is {current_days} days"
