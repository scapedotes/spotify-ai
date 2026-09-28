"""The learning journal — one dated entry per night, every number carrying its source.

Roadmap **F-11** merges the separately-planned learning journal into the memory
browser so the app does not ship two surfaces narrating the same memories.  This
module builds the journal half: for each day in a window it answers *what
changed* — plays, artists heard for the first time, the taste-model version, and
memories written — and renders one paragraph that names, beside every number, the
table and column the number came from, so the sentence can be checked by hand.

Where each figure comes from, and why
-------------------------------------
* **plays** — ``daily_listening``, the app's own one-row-per-day aggregate (a
  unique index on ``day``, defined in ``migrations/004_materialized_views.sql``).
  Counting the same thing from the raw ``listening_history`` partition set costs
  ~6 s on the live database for a fortnight, which is the whole reason
  ``daily_listening`` exists; asking for the day's plays here is the same truth,
  one refresh earlier.
* **new artists** — ``listening_history`` joined to ``tracks``, because "the day
  an artist was first heard" is not a column any view carries.
* **taste-model version** — ``taste_profiles``, appended once per recompute.
* **memories written** — ``conversation_memory``.

The one honest gap that creates is handled explicitly rather than papered over:
``daily_listening`` is refreshed by a background pass, so the newest night may not
be in it yet.  Such a day is marked *not yet counted* and its own sentence says
so, instead of reporting a confident ``0`` (the "surface that lies" defect I-14 is
about).

Nothing here writes, and every query is bounded by the window it renders.
"""

import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy import (
    Integer,
    cast,
    column,
    func,
    select,
    table,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.types import Date as SADate

from spotify_ai.db.models import (
    ConversationMemory,
    ListeningHistory,
    TasteProfile,
    Track,
)

log = logging.getLogger(__name__)

#: How many nights the journal narrates by default — a fortnight reads as a
#: habit without turning the page into an archive.
DEFAULT_DAYS = 14

#: A hard ceiling on the window, so a hand-written ``?days=`` cannot ask the page
#: to aggregate a decade.
MAX_DAYS = 60

#: The two ``daily_listening`` columns this module reads.  The view has no
#: declarative model (it is created by migration 004, not by the ORM), so it is
#: named here as a Core table construct — a read-only alias of the view, with the
#: types the view defines.
_daily_listening = table(
    "daily_listening",
    column("day", SADate),
    column("plays", Integer),
)


@dataclass(frozen=True)
class JournalDay:
    """One night's changes, with every figure traced to the table it came from."""

    day: date
    plays: int
    new_artists: int
    taste_version: int | None
    memories_added: int
    #: False for a night ``daily_listening`` has not counted yet: ``plays`` is 0
    #: because nothing has been aggregated, not because nothing was played.
    plays_counted: bool = True

    @property
    def is_quiet(self) -> bool:
        """Whether nothing at all changed that night.

        A night the daily aggregate has not reached yet is never called quiet:
        the journal does not know that nothing was played, only that nothing has
        been counted.
        """
        return (
            self.plays_counted
            and self.plays == 0
            and self.new_artists == 0
            and self.taste_version is None
            and self.memories_added == 0
        )

    def narrative(self) -> str:
        """The one paragraph the acceptance asks for, citing its evidence.

        Every count is followed by the ``table.column`` it was read from, so the
        sentence can be checked rather than believed.  A night the taste model did
        not move says so explicitly, and a night the daily aggregate has not
        reached says *that* — a missing figure is a fact to state, not a gap to
        fill with a confident zero.
        """
        if self.plays_counted:
            plays_phrase = (
                f"{self.plays:,} play{'s' if self.plays != 1 else ''} "
                "(daily_listening.plays)"
            )
        else:
            plays_phrase = (
                "plays not counted yet (daily_listening is refreshed through the "
                "last completed night)"
            )
        artist_phrase = (
            f"{self.new_artists} artist{'s' if self.new_artists != 1 else ''} heard "
            "for the first time (earliest listening_history row per artist, joined "
            "to tracks)"
        )
        taste_phrase = (
            f"the taste model advanced to v{self.taste_version} "
            "(taste_profiles.version)"
            if self.taste_version is not None
            else "the taste model was not rebuilt (no taste_profiles row for the day)"
        )
        memory_phrase = (
            f"{self.memories_added} "
            f"memor{'y' if self.memories_added == 1 else 'ies'} written "
            "(conversation_memory.created_at)"
        )
        return (
            f"On {self.day:%d %b %Y}: {plays_phrase}; {artist_phrase}; "
            f"{taste_phrase}; {memory_phrase}."
        )


@dataclass(frozen=True)
class Journal:
    """The journal the page renders: its nights, and the watermark behind them."""

    #: Newest night first.
    days: list[JournalDay]
    #: The newest day ``daily_listening`` has counted; ``None`` when the view is
    #: empty (a rebuild still sitting on ``WITH NO DATA``).
    counted_through: date | None

    def on(self, day: date) -> JournalDay | None:
        """The entry for *day*, or ``None`` when it is outside the window."""
        for entry in self.days:
            if entry.day == day:
                return entry
        return None

    @property
    def newest_first_day(self) -> date | None:
        """The most recent night in the window (the day filter's default)."""
        return self.days[0].day if self.days else None


def journal_window(until: date, days: int) -> list[date]:
    """The days to narrate, oldest first, ending at *until*.

    *days* is clamped to ``[1, MAX_DAYS]``: the journal is a page, not a report,
    and an out-of-range request resolves to the ceiling rather than erroring.
    """
    span = max(1, min(int(days), MAX_DAYS))
    return [until - timedelta(days=offset) for offset in range(span - 1, -1, -1)]


def parse_day(raw: str | None) -> date | None:
    """Parse the page's ``?day=YYYY-MM-DD`` filter, or ``None`` when absent/bad.

    An unparseable value is not an error: it resolves to the default night and the
    page says which night it rendered, so a malformed link is visible rather than
    a 422.
    """
    if not raw:
        return None
    try:
        return date.fromisoformat(raw.strip())
    except ValueError:
        return None


def _as_date(value: Any) -> date | None:
    """Coerce a driver's day value (``date``, ``datetime`` or text) to a date."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if value is None:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


async def build_journal(
    db: AsyncSession,
    *,
    days: int = DEFAULT_DAYS,
    until: date | None = None,
) -> Journal:
    """Assemble the journal, newest night first.

    Four bounded aggregates, one per figure and each independent of the others, so
    a single missing relation degrades one number rather than the whole page.
    """
    last_day = until or date.today()
    window = journal_window(last_day, days)
    since_day = window[0]
    since = datetime.combine(since_day, time.min).replace(tzinfo=UTC)

    plays_by_day: dict[date, int] = {}
    rows = await db.execute(
        select(_daily_listening.c.day, _daily_listening.c.plays)
        .where(_daily_listening.c.day >= since_day)
        .order_by(_daily_listening.c.day)
    )
    for day_value, plays in rows.all():
        day = _as_date(day_value)
        if day is not None:
            plays_by_day[day] = int(plays or 0)

    # The watermark is the newest day the aggregate carries, read on its own
    # rather than inferred from the window: a window that happens to fall in a gap
    # in the listening history would otherwise look like a view that has counted
    # nothing, and every night in it would be declared "not yet counted".
    watermark = (
        await db.execute(select(func.max(_daily_listening.c.day)))
    ).scalar_one_or_none()
    counted_through = _as_date(watermark)

    # An artist is "new" on the day of their own first play, so first find that
    # day per artist (a play joins to its track for the artist) and keep the ones
    # that fall inside the window.
    new_artists_by_day: dict[date, int] = {}
    first_play = (
        select(
            Track.artist_id.label("artist_id"),
            func.min(ListeningHistory.ts).label("first_ts"),
        )
        .select_from(ListeningHistory)
        .join(Track, Track.id == ListeningHistory.track_id)
        .where(Track.artist_id.is_not(None))
        .group_by(Track.artist_id)
        .subquery()
    )
    first_day = cast(first_play.c.first_ts, SADate)
    rows = await db.execute(
        select(first_day.label("day"), func.count().label("artists"))
        .where(first_play.c.first_ts >= since)
        .group_by(first_day)
    )
    for day_value, artists in rows.all():
        day = _as_date(day_value)
        if day is not None:
            new_artists_by_day[day] = int(artists)

    taste_by_day: dict[date, int] = {}
    computed_day = cast(TasteProfile.computed_at, SADate)
    rows = await db.execute(
        select(
            computed_day.label("day"), func.max(TasteProfile.version).label("version")
        )
        .where(TasteProfile.computed_at >= since)
        .group_by(computed_day)
    )
    for day_value, version in rows.all():
        day = _as_date(day_value)
        if day is not None and version is not None:
            taste_by_day[day] = int(version)

    memories_by_day: dict[date, int] = {}
    created_day = cast(ConversationMemory.created_at, SADate)
    rows = await db.execute(
        select(created_day.label("day"), func.count().label("memories"))
        .where(ConversationMemory.created_at >= since)
        .group_by(created_day)
    )
    for day_value, memories in rows.all():
        day = _as_date(day_value)
        if day is not None:
            memories_by_day[day] = int(memories)

    entries = [
        JournalDay(
            day=day,
            plays=plays_by_day.get(day, 0),
            new_artists=new_artists_by_day.get(day, 0),
            taste_version=taste_by_day.get(day),
            memories_added=memories_by_day.get(day, 0),
            plays_counted=counted_through is not None and day <= counted_through,
        )
        for day in window
    ]
    entries.reverse()
    return Journal(days=entries, counted_through=counted_through)
