"""C-12 · Year in review against the campaign's real database.

The unit suite (``tests/test_year_review.py``) proves the shapes with doubled
rows.  This module proves the same three acceptance claims on the real 271,650
plays, where a wrong window or a wrong join actually shows:

* a real year's payload carries real top items, each equal to an independent
  count of the same window computed beside it;
* the picker's number for a year and that year's own review are the *same*
  number — the "two numbers, one fact" rule C-2 established;
* both exports of a real payload are non-empty files, and a year the data does
  not hold is answered with the honest empty state rather than another year's
  numbers.

Every check is read-only.  A database that cannot be reached skips the class
rather than failing it — that is the environment's problem, not the item's.
"""

import asyncio
import re
from typing import Any, Awaitable, Callable

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from spotify_ai.analytics import year_review as yr
from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.db.session import async_engine, get_db
from spotify_ai.web import pages
from spotify_ai.web.year_review_export import render_year_pdf, render_year_svg

#: A year late enough to have a leaderboard worth checking and early enough to
#: be complete in the data.
CHECKED_YEAR = 2024


def _live(call: Callable[[AnalyticsService, Any], Awaitable[Any]]) -> Any:
    """Run *call* against the real database on an event loop of its own."""

    async def run() -> Any:
        engine = create_async_engine(async_engine.url, poolclass=NullPool)
        try:
            async with AsyncSession(engine) as session:
                return await call(service_over(session), session)
        finally:
            await engine.dispose()

    try:
        return asyncio.run(run())
    except (SQLAlchemyError, OSError) as exc:
        pytest.skip(f"the campaign's database is unreachable: {exc}")


def service_over(session: Any) -> AnalyticsService:
    """The service bound to *session* (a real session, no cast needed)."""
    return AnalyticsService(session)


def _live_page_client() -> TestClient:
    """A client whose pages read the real database, per request."""
    app = FastAPI()
    app.state.db_available = True
    app.include_router(pages.router)

    async def _session() -> Any:
        engine = create_async_engine(async_engine.url, poolclass=NullPool)
        try:
            async with AsyncSession(engine) as session:
                yield session
        finally:
            await engine.dispose()

    async def _service() -> Any:
        engine = create_async_engine(async_engine.url, poolclass=NullPool)
        try:
            async with AsyncSession(engine) as session:
                yield service_over(session)
        finally:
            await engine.dispose()

    app.dependency_overrides[pages.get_service] = _service
    app.dependency_overrides[get_db] = _session
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.live
class TestLiveYearInReview:
    """C-12's acceptance line, measured on the real data."""

    def test_a_real_year_carries_real_top_items(self) -> None:
        """Every headline number is the window's own, counted twice."""

        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            review = await service.year_in_review(CHECKED_YEAR, limit=5)
            tz = review.timezone
            independent = (
                await session.execute(
                    text(
                        """
                        SELECT count(*), count(DISTINCT t.artist_id),
                               count(DISTINCT lh.track_id)
                        FROM listening_history lh
                        JOIN tracks t ON t.id = lh.track_id
                        WHERE lh.ts >= make_timestamptz(:year,1,1,0,0,0,:tz)
                          AND lh.ts <  make_timestamptz(:year + 1,1,1,0,0,0,:tz)
                        """
                    ),
                    {"year": CHECKED_YEAR, "tz": tz},
                )
            ).one()
            top = review.top_artists[0]
            artist_plays = (
                await session.execute(
                    text(
                        """
                        SELECT count(*) FROM listening_history lh
                        JOIN tracks t ON t.id = lh.track_id
                        WHERE t.artist_id = :artist_id
                          AND lh.ts >= make_timestamptz(:year,1,1,0,0,0,:tz)
                          AND lh.ts <  make_timestamptz(:year + 1,1,1,0,0,0,:tz)
                        """
                    ),
                    {"artist_id": top.artist_id, "year": CHECKED_YEAR, "tz": tz},
                )
            ).scalar_one()
            return {
                "review": review,
                "plays": int(independent[0]),
                "artists": int(independent[1]),
                "tracks": int(independent[2]),
                "top_plays": int(artist_plays),
            }

        result = _live(check)
        review = result["review"]
        assert review.year == CHECKED_YEAR
        assert review.has_data is True
        # The totals are the same numbers an independent count of the same
        # window gives — not a different window's aggregate with a label on it.
        assert review.total_plays == result["plays"] > 0
        assert review.unique_artists == result["artists"] > 0
        assert review.unique_tracks == result["tracks"] > 0
        assert review.total_hours > 0
        assert review.active_days > 0
        # Real top items: named rows with real play counts and a link target.
        assert review.top_artists and review.top_artists[0].name
        assert review.top_artists[0].plays == result["top_plays"] > 0
        assert review.top_artists[0].artist_id is not None
        assert review.top_tracks and review.top_tracks[0].name
        assert review.top_tracks[0].plays > 0
        assert review.top_tracks[0].track_id is not None
        assert review.top_genres and review.top_genres[0].plays > 0
        # Twelve months, and their sum is the year's own play count.
        assert len(review.months) == 12
        assert sum(month.plays for month in review.months) == review.total_plays
        assert max(month.share for month in review.months) == 1.0

    def test_the_picker_and_the_review_agree_for_the_same_year(self) -> None:
        """One fact, one number — the picker's count is the review's count."""

        async def check(service: AnalyticsService, _session: Any) -> dict[str, Any]:
            index = (await service.year_in_review()).years
            row = next(entry for entry in index if entry.year == CHECKED_YEAR)
            review = await service.year_in_review(CHECKED_YEAR)
            return {"index_plays": row.plays, "review_plays": review.total_plays}

        result = _live(check)
        assert result["index_plays"] == result["review_plays"] > 0

    def test_the_default_is_the_newest_year_the_data_holds(self) -> None:
        """No year asked for means the newest one that has listening."""

        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            newest = (
                await session.execute(text("SELECT max(ts) FROM listening_history"))
            ).scalar_one()
            review = await service.year_in_review()
            return {"review": review, "newest_ts": newest}

        result = _live(check)
        review = result["review"]
        assert review.year == result["newest_ts"].year
        assert review.has_data is True

    def test_every_promised_year_is_offered_and_carries_its_own_data(self) -> None:
        """2009–2026 are all on the page; the data decides which hold plays."""

        async def check(service: AnalyticsService, _session: Any) -> Any:
            return await service.year_in_review()

        review = _live(check)
        offered = [entry.year for entry in review.years]
        assert offered == list(
            range(yr.PROMISED_LAST_YEAR, yr.FIRST_REVIEW_YEAR - 1, -1)
        )
        assert review.first_year == yr.FIRST_REVIEW_YEAR
        assert review.last_year == yr.PROMISED_LAST_YEAR
        # The picker's own rows are read from the database, so this is a fact
        # about the data and not a promise the code makes on its behalf.
        with_data = [entry for entry in review.years if entry.has_data]
        assert with_data, "the campaign's database holds no year at all"
        assert all(entry.plays > 0 for entry in with_data)

    def test_the_page_renders_the_real_rows_from_the_real_database(self) -> None:
        client = _live_page_client()
        response = client.get(f"/year-in-review?year={CHECKED_YEAR}")
        assert response.status_code == 200
        body = response.text
        assert f'data-year="{CHECKED_YEAR}"' in body
        assert 'data-surface-state="ready"' in body
        assert "/artist/" in body and "/track/" in body
        # Rows are named and none of them claims zero plays: a zero would be a
        # row the year did not earn.  (">0 plays" is anchored, so a real "30
        # plays" cannot satisfy it.)
        names = re.findall(
            r'data-testid="year-(?:artist|track)-row" data-name="([^"]*)"', body
        )
        assert names and all(name.strip() for name in names)
        assert not re.search(r">\s*0 plays", body)
        assert re.search(r'data-plays="[1-9]', body)

    def test_both_exports_of_a_real_payload_are_real_files(self) -> None:
        async def check(service: AnalyticsService, _session: Any) -> Any:
            return await service.year_in_review(CHECKED_YEAR, limit=5)

        review = _live(check)
        svg = render_year_svg(review).encode("utf-8")
        pdf = render_year_pdf(review)
        assert len(svg) > 1000 and svg.startswith(b"<svg")
        assert len(pdf) > 1000 and pdf.startswith(b"%PDF-")
        assert pdf.rstrip().endswith(b"%%EOF")
        offsets = [
            int(match.group(1))
            for match in re.finditer(rb"^(\d{10}) \d{5} n", pdf, re.M)
        ]
        assert len(offsets) >= 6
        for number, offset in enumerate(offsets, start=1):
            assert pdf[offset:].startswith(f"{number} 0 obj".encode())
        # The real names reach the artefacts.
        assert review.top_artists[0].name.split("(")[0][:12] in svg.decode("utf-8")

    def test_the_export_routes_serve_those_files_over_http(self) -> None:
        """The route's bytes are *the* file — not a fallback drawing."""

        async def check(service: AnalyticsService, _session: Any) -> Any:
            # The route's own call: same year, same default limit, so the two
            # payloads are the same object by construction.
            return await service.year_in_review(CHECKED_YEAR)

        review = _live(check)
        client = _live_page_client()
        svg = client.get(f"/year-in-review/export.svg?year={CHECKED_YEAR}")
        pdf = client.get(f"/year-in-review/export.pdf?year={CHECKED_YEAR}")
        assert svg.status_code == 200 and pdf.status_code == 200
        assert svg.headers["content-type"].startswith("image/svg+xml")
        assert pdf.headers["content-type"].startswith("application/pdf")
        # Byte-for-byte the file the renderer draws from this payload.  A
        # length check alone would pass a served *empty* poster, which is what
        # this assertion is here to catch.
        assert svg.content == render_year_svg(review).encode("utf-8")
        assert pdf.content == render_year_pdf(review)
        again = client.get(f"/year-in-review/export.svg?year={CHECKED_YEAR}")
        assert again.headers.get("etag")
        assert again.content == svg.content

    def test_a_year_the_data_does_not_hold_is_an_honest_empty_state(self) -> None:
        """1999 is outside the range: the answer says so, and draws nothing."""

        async def check(service: AnalyticsService, _session: Any) -> Any:
            return await service.year_in_review(1999)

        review = _live(check)
        assert review.year == 1999
        assert review.has_data is False
        assert review.promised is False
        assert "1999" in review.empty_message
        assert yr.year_range_label() in review.empty_message
        assert review.top_artists == [] and review.top_tracks == []
        assert review.months == []
        # And the file is still a real file, saying the same thing.
        svg = render_year_svg(review)
        assert len(svg.encode("utf-8")) > 1000
        assert "1999" in svg
        assert "No listening" in svg or "outside the years" in svg
