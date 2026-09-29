"""One place that decides what a "period" means for every insight surface.

Before this module each surface did its own thing: ``web/pages.py`` passed a hardcoded
``3650`` for the "all time" case, a locally computed ``window`` for another page, and a
query parameter for the rest. The same screen could therefore show two different windows
at once, and no page could reflect the user's choice in the URL.

The rules are deliberately small and enforced by tests:

* the five allowed values are declared **here**, once (``PERIODS``);
* anything else resolves to ``DEFAULT_PERIOD`` and reports that it fell back, so a bad
  query string is a visible default rather than a 500 or a silently different number;
* resolution returns the ``Period`` itself, so a caller can put the same value back in the
  URL without re-deriving it.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = [
    "DEFAULT_PERIOD",
    "PERIODS",
    "Period",
    "parse_period",
    "resolve_period",
]


@dataclass(frozen=True, slots=True)
class Period:
    """A window an insight surface can be asked for.

    ``slug`` is what appears in a URL (``?period=90d``); ``days`` is what the query layer
    takes (``top_artists(period_days=90)``); ``label`` is what a human reads.
    """

    days: int
    slug: str
    label: str


#: The five allowed values, in the order a selector should offer them. Shortest first so
#: the narrowest window is the leftmost tab, and "All time" is last because it is the
#: expensive one.
PERIODS: tuple[Period, ...] = (
    Period(days=7, slug="7d", label="7 days"),
    Period(days=30, slug="30d", label="30 days"),
    Period(days=90, slug="90d", label="90 days"),
    Period(days=365, slug="1y", label="12 months"),
    Period(days=3650, slug="all", label="All time"),
)

#: The window used when nothing is asked for and when the ask is unrecognised.
DEFAULT_PERIOD: Period = PERIODS[1]

# Both spellings resolve: the slug a URL carries, and the day count an API caller sends.
_LOOKUP: dict[str, Period] = {
    **{p.slug: p for p in PERIODS},
    **{str(p.days): p for p in PERIODS},
}


def parse_period(raw: str | int | None) -> tuple[Period, bool]:
    """Resolve *raw* to a :class:`Period`.

    Returns ``(period, fell_back)``. ``fell_back`` is ``True`` only when *raw* was a real
    value that is not allowed — an absent value is not a fallback, it is the default, and
    callers that want to tell the user "that period is not a thing" can say so.
    """
    if raw is None:
        return DEFAULT_PERIOD, False
    key = str(raw).strip().lower()
    if not key:
        return DEFAULT_PERIOD, False
    period = _LOOKUP.get(key)
    if period is None:
        return DEFAULT_PERIOD, True
    return period, False


def resolve_period(raw: str | int | None) -> Period:
    """The period itself, for callers that do not care whether it was a fallback."""
    return parse_period(raw)[0]
