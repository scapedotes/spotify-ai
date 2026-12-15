"""One definition of a trailing calendar window, shared by SQL and Python.

Every dashboard surface that says "30 days" must count the *same* 30 calendar
days.  A strict trailing window of ``N`` days ending on an anchor date runs
from ``anchor - (N - 1)`` through ``anchor`` inclusive (exactly ``N`` dates).
The SQL helper in :mod:`spotify_ai.db.queries` mirrors :func:`trailing_window_bounds`
so the KPI cards and the daily-trend chart can never disagree by one day.
"""

from datetime import date, timedelta


def normalize_window_days(days: int) -> int:
    """Clamp a window width to at least one day."""
    return max(1, int(days))


def trailing_window_bounds(anchor: date, days: int) -> tuple[date, date]:
    """Return ``(from_date, to_date)`` for an exact *days*-calendar-day window."""
    window = normalize_window_days(days)
    end = anchor
    start = end - timedelta(days=window - 1)
    return start, end
