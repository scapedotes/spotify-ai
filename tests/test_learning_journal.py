"""The learning journal — a dated entry per night, every number cited (F-11).

Offline half: the window arithmetic, the day filter's parsing, the quiet-night
rule, and the paragraph's citations.  Live half: the four aggregates against the
real database, including the cross-check that the plays figure the page shows is
the one ``daily_listening`` carries.
"""

import asyncio
from contextlib import asynccontextmanager
from datetime import date, timedelta
from typing import Any

import pytest

from spotify_ai.services.learning_journal import (
    DEFAULT_DAYS,
    MAX_DAYS,
    Journal,
    JournalDay,
    build_journal,
    journal_window,
    parse_day,
)


# ---------------------------------------------------------------------------
# The window
# ---------------------------------------------------------------------------


class TestJournalWindow:
    """The window is oldest-first, ends on the requested night, and is bounded."""

    def test_ends_on_the_requested_night_and_has_the_requested_length(self) -> None:
        window = journal_window(date(2026, 9, 28), 3)
        assert window == [date(2026, 9, 26), date(2026, 9, 27), date(2026, 9, 28)]

    def test_an_oversized_window_is_clamped_to_the_ceiling(self) -> None:
        assert len(journal_window(date(2026, 9, 28), 10_000)) == MAX_DAYS

    @pytest.mark.parametrize("days", [0, -5])
    def test_a_useless_window_still_narrates_one_night(self, days: int) -> None:
        assert journal_window(date(2026, 9, 28), days) == [date(2026, 9, 28)]

    def test_default_window_is_a_fortnight(self) -> None:
        assert len(journal_window(date(2026, 9, 28), DEFAULT_DAYS)) == 14


class TestParseDay:
    """``?day=`` is a filter, not a contract: a bad value falls back, never 422s."""

    def test_parses_an_iso_day(self) -> None:
        assert parse_day("2026-09-27") == date(2026, 9, 27)

    def test_trims_whitespace(self) -> None:
        assert parse_day("  2026-09-27 ") == date(2026, 9, 27)

    @pytest.mark.parametrize("raw", [None, "", "yesterday", "2026-13-01", "27/09/2026"])
    def test_anything_else_is_absent(self, raw: str | None) -> None:
        assert parse_day(raw) is None


# ---------------------------------------------------------------------------
# One night
# ---------------------------------------------------------------------------


class TestJournalDayNarrative:
    """The paragraph must name the source of every number it states."""

    def _day(self, **overrides: Any) -> JournalDay:
        values: dict[str, Any] = {
            "day": date(2026, 9, 27),
            "plays": 42,
            "new_artists": 3,
            "taste_version": 14,
            "memories_added": 2,
        }
        values.update(overrides)
        return JournalDay(**values)

    def test_cites_every_source_it_counts_from(self) -> None:
        text = self._day().narrative()
        assert "42 plays" in text
        assert "daily_listening.plays" in text
        assert "3 artists" in text
        assert "listening_history" in text
        assert "tracks" in text
        assert "v14" in text
        assert "taste_profiles.version" in text
        assert "2 memories" in text
        assert "conversation_memory.created_at" in text

    def test_states_the_date_it_narrates(self) -> None:
        assert "27 Sep 2026" in self._day().narrative()

    def test_a_night_the_aggregate_has_not_reached_says_so(self) -> None:
        text = self._day(plays=0, plays_counted=False).narrative()
        assert "not counted yet" in text
        # The lie this avoids: a confident zero for a night nothing counted.
        assert "0 plays" not in text

    def test_a_night_without_a_taste_rebuild_says_so(self) -> None:
        text = self._day(taste_version=None).narrative()
        assert "was not rebuilt" in text
        assert "no taste_profiles row" in text

    def test_singulars_are_singular(self) -> None:
        text = self._day(plays=1, new_artists=1, memories_added=1).narrative()
        assert "1 play " in text
        assert "1 artist " in text
        assert "1 memory " in text


class TestQuietNight:
    """``is_quiet`` only ever means "nothing changed", never "nothing counted"."""

    def test_nothing_at_all_is_quiet(self) -> None:
        assert JournalDay(date(2026, 9, 20), 0, 0, None, 0).is_quiet is True

    def test_one_memory_is_not_quiet(self) -> None:
        assert JournalDay(date(2026, 9, 20), 0, 0, None, 1).is_quiet is False

    def test_an_uncounted_night_is_not_called_quiet(self) -> None:
        assert (
            JournalDay(date(2026, 9, 20), 0, 0, None, 0, plays_counted=False).is_quiet
            is False
        )


class TestJournalLookup:
    """The day filter looks a night up by date, and outside the window is honest."""

    def _journal(self) -> Journal:
        days = [JournalDay(date(2026, 9, 27), 1, 0, None, 0)]
        return Journal(days=days, counted_through=date(2026, 9, 27))

    def test_finds_a_night_in_the_window(self) -> None:
        assert self._journal().on(date(2026, 9, 27)) is not None

    def test_a_night_outside_the_window_is_absent(self) -> None:
        assert self._journal().on(date(2020, 1, 1)) is None

    def test_newest_first_day_defaults_the_filter(self) -> None:
        assert self._journal().newest_first_day == date(2026, 9, 27)

    def test_an_empty_journal_has_no_default_night(self) -> None:
        assert Journal(days=[], counted_through=None).newest_first_day is None


# ---------------------------------------------------------------------------
# Live
# ---------------------------------------------------------------------------


@pytest.mark.live
@asynccontextmanager
async def _live_session() -> Any:
    """A throwaway, pool-free session bound to the caller's event loop.

    An async engine is bound to the loop that opened it, and every ``asyncio.run``
    here — and every ``TestClient`` portal — is a new loop, so a pooled connection
    from the previous one surfaces as "attached to a different loop".  This is the
    pattern the neighbouring live suites use (see ``tests/test_tempo_breakdown.py``).
    """
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.pool import NullPool

    from spotify_ai.db.session import async_engine

    engine = create_async_engine(async_engine.url, poolclass=NullPool)
    try:
        async with AsyncSession(engine) as session:
            yield session
    finally:
        await engine.dispose()


def _run(coro_fn: Any) -> Any:
    """Run *coro_fn* on a fresh loop and a fresh engine, committing the result."""

    async def _main() -> Any:
        async with _live_session() as session:
            try:
                result = await coro_fn(session)
                await session.commit()
                return result
            except Exception:
                await session.rollback()
                raise

    return asyncio.run(_main())


class TestBuildJournalLive:
    """The aggregates against the real database."""

    def test_one_entry_per_night_newest_first(self) -> None:
        async def _main(session: Any) -> None:
            journal = await build_journal(session, days=7)
            assert len(journal.days) == 7
            days = [entry.day for entry in journal.days]
            assert days == sorted(days, reverse=True)
            assert days[0] == date.today()

        _run(_main)

    def test_every_night_narrates_with_its_sources(self) -> None:
        async def _main(session: Any) -> None:
            journal = await build_journal(session, days=7)
            for entry in journal.days:
                text = entry.narrative()
                assert text
                assert entry.day.strftime("%d %b %Y") in text
                # The taste line cites taste_profiles either way: it advanced, or
                # there is no row for the day and the sentence says which.
                assert "taste_profiles" in text
                assert "conversation_memory.created_at" in text
                assert "listening_history" in text
                if entry.plays_counted:
                    assert "daily_listening.plays" in text

        _run(_main)

    def test_the_plays_figure_is_the_aggregates_figure(self) -> None:
        """The number the page shows is the one ``daily_listening`` carries."""

        async def _main(session: Any) -> None:
            from sqlalchemy import text

            journal = await build_journal(session, days=5)
            for entry in journal.days:
                if not entry.plays_counted:
                    continue
                row = await session.execute(
                    text("SELECT plays FROM daily_listening WHERE day = :day"),
                    {"day": entry.day},
                )
                stored = row.scalar_one_or_none()
                if stored is not None:
                    assert entry.plays == int(stored)

        _run(_main)

    def test_the_watermark_is_the_aggregates_newest_day(self) -> None:
        async def _main(session: Any) -> None:
            from sqlalchemy import text

            journal = await build_journal(session, days=5)
            newest = (
                await session.execute(text("SELECT max(day) FROM daily_listening"))
            ).scalar_one_or_none()
            assert journal.counted_through == newest

        _run(_main)

    def test_a_window_before_the_watermark_counts_every_night(self) -> None:
        """An older window must not be marked "not counted" by a newer watermark."""

        async def _main(session: Any) -> None:
            until = date.today() - timedelta(days=30)
            journal = await build_journal(session, days=3, until=until)
            assert len(journal.days) == 3
            assert all(entry.plays_counted for entry in journal.days)

        _run(_main)
