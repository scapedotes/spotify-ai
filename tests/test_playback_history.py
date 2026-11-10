"""C-5 · playback history: newest first, relative times, cursor paging.

Roadmap acceptance, one class each:

1. *"Paging is stable under new plays (cursor, not offset)"* —
   :class:`TestPagingIsKeysetNotOffset` proves the *property* (the page after a
   cursor is the same page whether or not a play arrived above it) and then shows
   the same rows from the live database, where an offset page overlaps the page
   before it once a newer play exists.
2. *"relative times are rendered server-side from ``observed_at``"* —
   :class:`TestTheRelativeTimeIsRenderedServerSide` pins every bucket of the
   phrase and asserts the phrase is in the HTML, not computed by a script.
3. The row itself — newest first, a genre tag, the play's source, and the shared
   dual-action row (B-6) — :class:`TestTheRenderedRow`.
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from jinja2 import Environment, FileSystemLoader
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.analytics.cursor import (
    InvalidCursor,
    decode_cursor,
    encode_cursor,
)
from spotify_ai.analytics.schemas import PlaybackHistoryPage
from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.core.relative_time import relative_time
from spotify_ai.db.queries import (
    PLAYBACK_HISTORY_LIMIT_DEFAULT,
    PLAYBACK_HISTORY_LIMIT_MAX,
    get_recent_plays,
)
from spotify_ai.web import pages
from spotify_ai.web.deep_links import TEMPLATE_GLOBALS
from spotify_ai.web.pages import platform_label, source_label

TEMPLATES = pages._TEMPLATES_DIR

#: A fixed instant, so every relative phrase in these tests is determinstic.
NOW = datetime(2026, 9, 28, 12, 0, tzinfo=UTC)

#: The columns one history row carries, in the order the query projects them.
ROW_COLUMNS = (
    "play_id",
    "observed_at",
    "ms_played",
    "skipped",
    "source",
    "platform",
    "track_id",
    "name",
    "artist_name",
    "spotify_uri",
    "duration_ms",
    "genre",
)

PLAY_ROW_RE = re.compile(
    r'<li class="ranked-item history-row"[^>]*data-play-id="(?P<play_id>\d+)"'
    r"(?P<body>.*?)</li>",
    re.S,
)


# ---------------------------------------------------------------------------
# A session that answers the history query from a list of plays
# ---------------------------------------------------------------------------


class _Result:
    """The slice of a SQLAlchemy ``Result`` the service reads."""

    def __init__(self, keys: tuple[str, ...], rows: list[tuple[Any, ...]]) -> None:
        self._keys = list(keys)
        self._rows = rows

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._rows

    def keys(self) -> list[str]:
        return self._keys


class _HistorySession:
    """A session that answers :func:`get_recent_plays` from an in-memory list.

    It applies the rule the SQL applies — strictly older than the bound cursor,
    newest first, capped at the bound limit — so a test can *add a play* between
    two calls and watch what the next page contains.  That is the acceptance
    criterion, exercised through :class:`AnalyticsService` rather than asserted
    about a SQL string.
    """

    def __init__(self, plays: list[dict[str, Any]]) -> None:
        self.plays = list(plays)
        self.bounds: list[tuple[datetime | None, int | None]] = []

    def play(self, play_id: int) -> None:
        """A new play lands at the top of the history."""
        self.plays.append(self._row(play_id))

    @staticmethod
    def _row(play_id: int) -> dict[str, Any]:
        return {
            "play_id": play_id,
            "observed_at": NOW - timedelta(minutes=play_id),
            "ms_played": 200_000,
            "skipped": False,
            "source": "spotify_api_sync",
            "platform": "spotify",
            "track_id": 1000 + play_id,
            "name": f"Track {play_id}",
            "artist_name": f"Artist {play_id}",
            "spotify_uri": f"spotify:track:000000000000000000000{play_id}",
            "duration_ms": 200_000,
            "genre": "emo",
        }

    async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> _Result:
        bound = stmt.compile().params
        before_ts = bound.get("before_ts")
        before_id = bound.get("before_id")
        self.bounds.append((before_ts, before_id))
        ordered = sorted(
            self.plays,
            key=lambda play: (play["observed_at"], play["play_id"]),
            reverse=True,
        )
        if before_ts is not None:
            ordered = [
                play
                for play in ordered
                if (play["observed_at"], play["play_id"]) < (before_ts, before_id)
            ]
        limit = int(bound["limit"])
        return _Result(
            ROW_COLUMNS,
            [tuple(play[column] for column in ROW_COLUMNS) for play in ordered[:limit]],
        )


def _service(session: _HistorySession) -> AnalyticsService:
    """The real service over the in-memory session above."""
    mock = AsyncMock(spec=AsyncSession)
    mock.execute = AsyncMock(side_effect=session.execute)
    return AnalyticsService(mock)


# ---------------------------------------------------------------------------
# 1. Paging is stable under new plays — cursor, not offset
# ---------------------------------------------------------------------------


class TestTheCursorItself:
    """The token carried between pages."""

    def test_it_round_trips_the_pair(self) -> None:
        when = datetime(2026, 9, 27, 20, 32, 46, 571_000, tzinfo=UTC)
        token = encode_cursor(when, 677_056)
        assert decode_cursor(token) == (when, 677_056)

    def test_it_is_opaque(self) -> None:
        """A reader cannot read a timestamp out of it and hand-edit one."""
        token = encode_cursor(NOW, 5)
        assert "2026" not in token
        assert ":" not in token

    def test_no_cursor_is_the_newest_page(self) -> None:
        assert decode_cursor(None) is None
        assert decode_cursor("") is None

    @pytest.mark.parametrize(
        "token",
        [
            "not base64 at all!!",
            "Zm9yZXZlcg==",  # valid base64, no such version
            "s2|x|5",  # right shape, wrong version
            "s1|2026-09-27T20:32:46+00:00|not-a-number",
            "s1|not-a-date|5",
            "s1|2026-09-27T20:32:46+00:00",
        ],
    )
    def test_a_malformed_cursor_is_refused_not_guessed(self, token: str) -> None:
        with pytest.raises(InvalidCursor):
            decode_cursor(token)


class TestPagingIsKeysetNotOffset:
    """The acceptance criterion, on real service calls."""

    def _page(self, session: _HistorySession, **kwargs: Any) -> PlaybackHistoryPage:
        return asyncio.run(_service(session).recent_plays(**kwargs))

    def test_the_page_after_a_cursor_ignores_a_play_that_arrived_above_it(
        self,
    ) -> None:
        """The whole point: a new play does not disturb what you are reading.

        The history is read in pages of 5.  Between page 1 and page 2 a new play
        arrives — the single event an offset cannot survive, because it shifts
        every later row by one.
        """
        session = _HistorySession([_HistorySession._row(i) for i in range(1, 13)])
        page1 = self._page(session, limit=5)
        assert [row.play_id for row in page1.rows] == [1, 2, 3, 4, 5]
        assert page1.next_cursor is not None

        session.play(0)  # the new play: newest ts, so it sorts above page 1
        page2 = self._page(session, limit=5, cursor=page1.next_cursor)

        assert [row.play_id for row in page2.rows] == [6, 7, 8, 9, 10]
        # Nothing from page 1 came back, and nothing between 5 and 6 was skipped.
        assert not {row.play_id for row in page2.rows} & {
            row.play_id for row in page1.rows
        }

    def test_the_second_request_binds_the_last_row_delivered(self) -> None:
        """The cursor is the last row *delivered*, not the next row wanted."""
        session = _HistorySession([_HistorySession._row(i) for i in range(1, 13)])
        page1 = self._page(session, limit=5)
        self._page(session, limit=5, cursor=page1.next_cursor)
        assert session.bounds == [(None, None), (page1.rows[-1].observed_at, 5)]

    def test_the_cursor_is_the_same_pair_the_ordering_sorts_by(self) -> None:
        """``(ts, id)`` descending, compared with ``<`` — one rule, not two."""
        sql = str(get_recent_plays(limit=5))
        assert "ORDER BY lh.ts DESC, lh.id DESC" in sql
        assert "(lh.ts, lh.id) < (" in sql
        assert ":limit" in sql

    def test_a_page_that_is_not_full_ends_the_history(self) -> None:
        """No cursor means the end — not "ask again and find out"."""
        session = _HistorySession([_HistorySession._row(i) for i in range(1, 4)])
        page = self._page(session, limit=5)
        assert len(page.rows) == 3
        assert page.next_cursor is None

    def test_a_malformed_cursor_pages_from_the_top_rather_than_500ing(self) -> None:
        session = _HistorySession([_HistorySession._row(i) for i in range(1, 13)])
        page = self._page(session, limit=5, cursor="not a cursor")
        assert [row.play_id for row in page.rows] == [1, 2, 3, 4, 5]
        assert session.bounds == [(None, None)]

    def test_the_page_size_is_clamped_to_the_ceiling(self) -> None:
        session = _HistorySession([_HistorySession._row(i) for i in range(1, 300)])
        page = self._page(session, limit=10_000)
        assert page.limit == PLAYBACK_HISTORY_LIMIT_MAX
        assert len(page.rows) == PLAYBACK_HISTORY_LIMIT_MAX


# ---------------------------------------------------------------------------
# 2. Relative times, rendered server-side from observed_at
# ---------------------------------------------------------------------------


class TestTheRelativeTime:
    """The phrase itself, pinned at every bucket boundary."""

    @pytest.mark.parametrize(
        ("delta", "expected"),
        [
            (timedelta(seconds=0), "just now"),
            (timedelta(seconds=44), "just now"),
            (timedelta(seconds=60), "a minute ago"),
            (timedelta(minutes=20), "20 minutes ago"),
            (timedelta(minutes=44), "44 minutes ago"),
            (timedelta(minutes=60), "an hour ago"),
            (timedelta(hours=7), "7 hours ago"),
            (timedelta(hours=21), "21 hours ago"),
            (timedelta(hours=24), "a day ago"),
            (timedelta(days=3), "3 days ago"),
            (timedelta(days=25), "25 days ago"),
            (timedelta(days=40), "a month ago"),
            (timedelta(days=100), "3 months ago"),
            (timedelta(days=500), "a year ago"),
            (timedelta(days=900), "2 years ago"),
        ],
    )
    def test_the_phrase_for_an_age(self, delta: timedelta, expected: str) -> None:
        assert relative_time(NOW - delta, NOW) == expected

    def test_img13s_phrase_is_exactly_this(self) -> None:
        """The reference image's own words: *"a day ago"*."""
        assert relative_time(NOW - timedelta(days=1), NOW) == "a day ago"

    def test_a_clock_that_runs_backwards_says_just_now(self) -> None:
        """A play stamped in the future (skew) is never "-3 minutes ago"."""
        assert relative_time(NOW + timedelta(minutes=3), NOW) == "just now"

    def test_a_naive_timestamp_is_read_as_utc(self) -> None:
        naive = datetime(2026, 9, 27, 12, 0)
        assert relative_time(naive, NOW) == "a day ago"

    def test_the_default_reference_is_now(self) -> None:
        assert relative_time(datetime.now(UTC) - timedelta(days=1)) == "a day ago"


class TestTheRelativeTimeIsRenderedServerSide:
    """The phrase is in the HTML the server sends — no script involved."""

    def _page(self, **kwargs: Any) -> PlaybackHistoryPage:
        session = _HistorySession([_HistorySession._row(i) for i in range(1, 4)])
        return asyncio.run(_service(session).recent_plays(now=NOW, **kwargs))

    def test_the_label_is_computed_from_observed_at_at_render_time(self) -> None:
        session = _HistorySession([_HistorySession._row(1)])
        page = asyncio.run(
            _service(session).recent_plays(now=NOW + timedelta(days=2), limit=5)
        )
        assert page.rows[0].observed_at_label == "2 days ago"

    def test_the_label_is_on_the_row_the_template_prints(self) -> None:
        page = self._page(limit=5)
        html = self._render(page)
        assert "data-history-time" in html
        assert page.rows[0].observed_at_label in html
        # The absolute instant rides along as a tooltip, not as the label.
        assert page.rows[0].observed_at.isoformat() in html

    def test_the_page_carries_the_phrase_not_a_script(self) -> None:
        """ "a day ago" is in the first response, and nothing formats it in JS."""
        session = _HistorySession([_HistorySession._row(1)])
        session.plays[0]["observed_at"] = NOW - timedelta(days=1)
        page = asyncio.run(_service(session).recent_plays(now=NOW, limit=5))
        body = _client(_StubService(page)).get("/history").text
        assert "a day ago" in body
        assert "Intl.RelativeTimeFormat" not in body
        assert "timeago" not in body

    @staticmethod
    def _render(page: PlaybackHistoryPage) -> str:
        env = Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=True)
        # The rows carry the action macro, which builds its Spotify addresses
        # through ``spotify_link`` — the global ``web/pages.py`` registers on the
        # app's environment.  Registering the same dict here keeps this harness
        # rendering exactly what the app renders.
        env.globals.update(TEMPLATE_GLOBALS)
        # ...and the two row formatters ``web/pages.py`` registers: the partial
        # now prints ``platform | platform_label`` and ``source | source_label``
        # so a ``product;;version`` column cannot reach the page raw.
        env.filters["platform_label"] = platform_label
        env.filters["source_label"] = source_label
        template = env.from_string(
            '{% from "_macros.html" import track_actions with context %}'
            '{% include "partials/_history_rows.html" %}'
        )
        return template.render(history=page)


# ---------------------------------------------------------------------------
# 3. The rendered row: newest first, genre tag, source, dual-action row
# ---------------------------------------------------------------------------


class _StubService:
    """The pages' service, answering only the history calls."""

    def __init__(self, page: PlaybackHistoryPage) -> None:
        self.page = page
        self.cursors: list[str | None] = []

    async def recent_plays(
        self, limit: int = 25, cursor: str | None = None, **_kwargs: Any
    ) -> PlaybackHistoryPage:
        self.cursors.append(cursor)
        return self.page


def _client(service: Any) -> TestClient:
    app = FastAPI()
    app.state.db_available = True
    app.include_router(pages.router)
    app.dependency_overrides[pages.get_service] = lambda: service
    return TestClient(app, raise_server_exceptions=False)


def _page_of(plays: int, limit: int = 5) -> PlaybackHistoryPage:
    session = _HistorySession([_HistorySession._row(i) for i in range(1, plays + 1)])
    return asyncio.run(_service(session).recent_plays(limit=limit, now=NOW))


def _rows(html: str) -> list[re.Match[str]]:
    return list(PLAY_ROW_RE.finditer(html))


class TestTheRenderedRow:
    """One row per play, newest first, with the three things IMG-13 shows."""

    def test_the_page_lists_the_plays_newest_first(self) -> None:
        page = _page_of(5)
        body = _client(_StubService(page)).get("/history").text
        listed = [int(match.group("play_id")) for match in _rows(body)]
        assert listed == [1, 2, 3, 4, 5]

    def test_every_row_carries_a_genre_tag(self) -> None:
        body = _client(_StubService(_page_of(3))).get("/history").text
        for match in _rows(body):
            assert "data-history-genre" in match.group("body")
        assert body.count("data-history-genre") == 3

    def test_every_row_names_the_source_of_the_play(self) -> None:
        body = _client(_StubService(_page_of(3))).get("/history").text
        assert body.count("data-history-source") == 3
        assert "spotify_api_sync" in body

    def test_a_row_without_a_genre_omits_the_tag(self) -> None:
        """An artist with no synced genre yields no tag, not an empty one."""
        session = _HistorySession([_HistorySession._row(1)])
        session.plays[0]["genre"] = None
        page = asyncio.run(_service(session).recent_plays(limit=5, now=NOW))
        body = _client(_StubService(page)).get("/history").text
        assert page.rows[0].genre is None
        assert "data-history-genre" not in body

    def test_every_row_renders_the_shared_dual_action_row(self) -> None:
        """B-6's one macro, not a second copy of the row's markup."""
        body = _client(_StubService(_page_of(3))).get("/history").text
        assert body.count("data-track-actions") == 3
        assert body.count("Open on Spotify") == 3
        assert body.count("Open context") == 3
        assert "Add to queue" not in body  # A-11's scope is still not granted

    def test_the_relative_time_is_a_phrase_and_the_instant_is_a_tooltip(self) -> None:
        row = _page_of(1).rows[0]
        body = _client(_StubService(_page_of(1))).get("/history").text
        assert f'title="{row.observed_at.isoformat()}"' in body
        assert f">{row.observed_at_label}<" in body

    def test_the_page_says_when_there_is_nothing_to_show(self) -> None:
        empty = PlaybackHistoryPage(rows=[], next_cursor=None, limit=5)
        body = _client(_StubService(empty)).get("/history").text
        assert "No plays to show" in body
        assert not _rows(body)

    def test_the_degraded_page_shows_no_rows_and_no_cursor(self) -> None:
        """A database that cannot be read is not an empty history."""
        service = _StubService(_page_of(5))
        app = FastAPI()
        app.state.db_available = False
        app.include_router(pages.router)
        app.dependency_overrides[pages.get_service] = lambda: service
        body = TestClient(app, raise_server_exceptions=False).get("/history").text
        assert "Database unavailable" in body
        assert not _rows(body)
        assert service.cursors == []  # the query was not attempted at all


class TestTheCursorControl:
    """The "load older plays" control is the rendered cursor, nothing else."""

    def test_the_control_carries_the_cursors_the_page_handed_out(self) -> None:
        page = _page_of(12, limit=5)
        body = _client(_StubService(page)).get("/history").text
        assert page.next_cursor is not None
        assert f"cursor={page.next_cursor}" in body
        assert "Load older plays" in body

    def test_the_fragment_pages_with_the_cursor_it_is_given(self) -> None:
        service = _StubService(_page_of(5))
        token = encode_cursor(NOW, 5)
        response = _client(service).get(f"/history/rows?cursor={token}")
        assert response.status_code == 200
        assert service.cursors == [token]

    def test_the_last_page_offers_no_control(self) -> None:
        page = _page_of(5, limit=25)  # a short page: the end of the history
        body = _client(_StubService(page)).get("/history").text
        assert "Load older plays" not in body
        assert "That is every play in the history." in body

    def test_the_fragment_upholds_the_row_contract(self) -> None:
        """The fragment renders the same rows the page does, from one partial."""
        page = _page_of(5)
        body = _client(_StubService(page)).get("/history/rows").text
        assert len(_rows(body)) == 5
        assert body.count("data-track-actions") == 5


class TestTheRowContract:
    """The default page size and the ceiling are declared in one place."""

    def test_the_route_uses_the_declared_default(self) -> None:
        service = _StubService(_page_of(5))
        _client(service).get("/history")
        assert service.cursors == [None]
        assert PLAYBACK_HISTORY_LIMIT_DEFAULT == 25

    def test_the_route_refuses_a_page_larger_than_the_ceiling(self) -> None:
        service = _StubService(_page_of(5))
        response = _client(service).get("/history?limit=100000")
        assert response.status_code == 422
        assert service.cursors == []


# ---------------------------------------------------------------------------
# 4. The live database: the ordering, the tags and the offset's failure
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def live_engine() -> Any:
    """The real database, or a skip when it is unreachable."""
    from spotify_ai.db.session import sync_engine

    try:
        with sync_engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 — any failure means "unreachable"
        pytest.skip(f"live database unreachable: {exc}")
    return sync_engine


def _page(
    engine: Any, limit: int = 5, before: tuple[datetime, int] | None = None
) -> list[Any]:
    """One page of the real history — or a skip when it cannot be read.

    The shared proxy is intermittently unreachable; that is not a defect in this
    item, so it skips.  A reachable database answering wrongly still fails.
    """
    from sqlalchemy.exc import InterfaceError, OperationalError

    stmt = get_recent_plays(limit=limit)
    params: dict[str, Any] = {}
    if before is not None:
        params = {"before_ts": before[0], "before_id": before[1]}
    try:
        with engine.connect() as conn:
            return list(conn.execute(stmt, params).mappings())
    except (OperationalError, InterfaceError, TimeoutError, OSError) as exc:
        pytest.skip(f"live database unreachable: {exc}")


@pytest.mark.live
class TestTheLiveHistory:
    """The same claims, against 271,629 real plays."""

    def test_the_rows_are_newest_first_and_tagged(self, live_engine: Any) -> None:
        rows = _page(live_engine, limit=10)
        assert len(rows) == 10
        stamps = [row["observed_at"] for row in rows]
        assert stamps == sorted(stamps, reverse=True)
        assert all(row["source"] for row in rows)
        assert all(row["name"] and row["artist_name"] for row in rows)
        # Genre coverage is partial by design (the genre sync fills it in), but
        # a page of the newest plays in this dataset does carry tags.
        assert any(row["genre"] for row in rows)

    def test_two_pages_do_not_overlap_and_do_not_skip(self, live_engine: Any) -> None:
        first = _page(live_engine, limit=5)
        last = first[-1]
        second = _page(
            live_engine, limit=5, before=(last["observed_at"], last["play_id"])
        )
        assert len(second) == 5
        ids = {row["play_id"] for row in first} | {row["play_id"] for row in second}
        assert len(ids) == 10
        assert second[0]["observed_at"] <= last["observed_at"]

    def test_the_cursor_page_is_stable_where_an_offset_page_is_not(
        self, live_engine: Any
    ) -> None:
        """The acceptance criterion, shown on real rows.

        A page of 5 is read.  Then 3 plays arrive *above* it — modelled here,
        without writing to the shared database, by standing the newest plays in
        for the ones that would arrive.  A reader who asks for "the next 5" by
        ``OFFSET`` now gets rows they have already seen; the reader who asks for
        "the 5 older than the last row I have" gets exactly what came next.
        """
        window = _page(live_engine, limit=15)
        assert len(window) == 15
        page1 = window[:5]
        cursor_page2 = _page(
            live_engine,
            limit=5,
            before=(page1[-1]["observed_at"], page1[-1]["play_id"]),
        )

        # The keyset query returns precisely the slice that follows the cursor,
        # which is the property an offset cannot have once rows are added above.
        assert [row["play_id"] for row in cursor_page2] == [
            row["play_id"] for row in window[5:10]
        ]

        arrivals = window[:3]  # the 3 newer plays
        offset_page2 = list(arrivals) + window  # one list, newest first
        offset_page2 = offset_page2[5:10]

        page1_ids = {row["play_id"] for row in page1}
        cursor_ids = {row["play_id"] for row in cursor_page2}
        offset_ids = {row["play_id"] for row in offset_page2}

        assert cursor_ids.isdisjoint(page1_ids)
        assert offset_ids & page1_ids, (
            "the offset comparison is not exercising the shift: it should hand "
            "back rows the reader has already seen"
        )
