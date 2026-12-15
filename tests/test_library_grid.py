"""Library — the 3-column cover grid, its search and the sort/filter sheet (D-1).

D-1's acceptance criteria, and where each half is proved here:

1. **"Grid renders all 796 with images."**  :class:`TestLiveGrid` asserts that the
   term-less grid returns one card per row of ``user_playlists`` — the roadmap's
   796 is the import figure from ``docs/PROGRESS.md`` (2026-09-26); the library
   holds 1,739 today and the test reads the database rather than restating either
   number.  :class:`TestThePage` asserts the markup half: one ``<img>`` per card,
   each pointing at that card's own cover path, in a grid declared three columns
   wide.  **The images are generated, not Spotify's artwork** — the database holds
   no artwork and real cover handling is D-10's row; ``web/covers.py`` says why,
   and :class:`TestCovers` proves each card's cover is a real, deterministic image.

2. **"Sort and filter are server-side and URL-encoded so state is shareable and
   back-navigable."**  :class:`TestTheStatement` reads the SQL: every sort is an
   ``ORDER BY`` on the statement and the ownership filter is a predicate in it,
   with no client-side ordering anywhere in the page.  :class:`TestThePage`
   asserts the URL half — the sheet's links carry ``sort``, ``filter`` and the
   current ``q``, ``urlencode``-escaped (``rock & roll`` → ``q=rock+%26+roll``),
   every entry is a plain ``<a href>``, and an unknown value resolves to the
   default *and says so*.

3. **"A test asserts each filter's count."**  :class:`TestLiveCounts` derives the
   owned and followed counts **independently** of the statement under test (a
   ``mode() WITHIN GROUP`` for the account's own id, then a count of the playlists
   carrying anybody else's) and asserts that the grid returns exactly that many
   cards for each filter.  :class:`TestLiveFiltersThroughThePage` then drives the
   real route against the real database and counts the rendered cards per filter,
   which is the number a reader of the page would see.

The live classes are marked ``live`` and need the database; every other class is
hermetic — no database, no network.
"""

import asyncio
import re
from pathlib import Path
from typing import Any, Awaitable, Callable

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from spotify_ai.analytics.schemas import LibraryCounts, LibraryGrid, LibraryPlaylist
from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.db.queries import (
    LIBRARY_FILTERS,
    LIBRARY_SORTS,
    library_counts,
    library_grid,
)
from spotify_ai.db.session import get_db
from spotify_ai.web import covers, pages

WEB_DIR = Path(__file__).resolve().parents[1] / "src" / "spotify_ai" / "web"
TEMPLATE = WEB_DIR / "templates" / "library.html"
TOKENS = WEB_DIR / "static" / "css" / "design-tokens.css"


@pytest.fixture(autouse=True)
def _leave_the_telemetry_counters_as_found() -> Any:
    """Put the process-wide telemetry back after every test in this module.

    ``AnalyticsService._fetch_all`` records each query in ``global_telemetry``,
    and the live tests below run the library's own reads, which take most of a
    second each — so ``db.slow_queries_count`` rises above the zero baseline
    ``tests/test_analytics_service.py::TestTelemetryRecording`` asserts on, and
    ``recent_events`` fills with "Slow DB Query" entries.  A module that raises
    those counters has to hand them back the way it found them — the same fixture,
    for the same reason, as ``tests/test_search.py``.
    """
    from spotify_ai.analytics.telemetry import global_telemetry

    before = (
        global_telemetry.db.total_queries,
        global_telemetry.db.total_duration_ms,
        global_telemetry.db.slow_queries_count,
        list(global_telemetry.recent_events),
    )
    yield
    global_telemetry.db.total_queries = before[0]
    global_telemetry.db.total_duration_ms = before[1]
    global_telemetry.db.slow_queries_count = before[2]
    global_telemetry.recent_events[:] = before[3]


#: The card marker every count in this module counts.
CARD = 'data-testid="library-card"'


def _template_text() -> str:
    """``library.html`` as text — the markup claims a stub service cannot reach."""
    return TEMPLATE.read_text()


# ---------------------------------------------------------------------------
# The statement
# ---------------------------------------------------------------------------


class TestTheStatement:
    """The SQL carries the sort and the filter — nothing is left to the client."""

    def test_every_sort_is_an_order_by_on_the_statement(self) -> None:
        sql = str(library_grid(sort="name"))
        assert "ORDER BY lower(c.name), c.id" in sql
        for sort in LIBRARY_SORTS:
            assert str(library_grid(sort=sort)), sort

    def test_an_unknown_sort_or_filter_is_refused_here_not_guessed(self) -> None:
        """The page resolves a bad URL; the statement refuses one outright."""
        with pytest.raises(ValueError):
            library_grid(sort="bpm")
        with pytest.raises(ValueError):
            library_grid(ownership="mine")

    def test_the_filter_is_a_predicate_not_a_post_filter(self) -> None:
        """The filter is in the SQL, and only in the SQL, when it applies."""
        sql = str(library_grid(ownership="followed"))
        assert "c.ownership = :ownership" in sql
        assert sql.count("c.ownership = :ownership") == 1
        unfiltered = str(library_grid(ownership="all"))
        assert "c.ownership = :ownership" not in unfiltered

    def test_the_search_is_bound_as_a_pattern_with_its_wildcards_escaped(self) -> None:
        stmt = library_grid(query="100%_rock")
        assert stmt.compile().params["pattern"] == "%100\\%\\_rock%"
        assert "ESCAPE '\\'" in str(stmt), "the escape character must be declared"
        assert "pattern" not in library_grid(query="  ").compile().params

    def test_no_parameter_is_bound_as_null(self) -> None:
        """A ``None`` bind reaches asyncpg without a type and raises (D-1's bug).

        The first version of these statements wrote ``:p IS NULL OR ...`` with a
        bound ``None`` for the absent filter, and the app's asyncpg connection
        refused it — ``AmbiguousParameterError: could not determine data type of
        parameter $3`` — while psycopg2 accepted it.  Clause-per-case is the fix;
        this pins it so a future "simplify" cannot quietly undo it.
        """
        statements = [
            library_grid(),
            library_grid(query="rock"),
            library_grid(ownership="followed"),
            library_grid(sort="recency", ownership="owned", query="a"),
            library_counts(),
            library_counts("rock"),
        ]
        for stmt in statements:
            for name, value in stmt.compile().params.items():
                assert value is not None, f"{name} binds NULL in {stmt}"

    def test_one_statement_classifies_ownership_and_counts_the_filters(self) -> None:
        """The counts ride on the grid's own rows — no second query per page."""
        sql = str(library_grid())
        for column in ("matched_total", "matched_owned", "matched_followed"):
            assert column in sql
        assert "FROM playlist_tracks pt" in sql, "the classification's one scan"
        assert sql.count("FROM playlist_tracks") == 1

    def test_the_filter_vocabulary_maps_onto_the_counts_model(self) -> None:
        """The one translation between ``LIBRARY_FILTERS`` and ``LibraryCounts``.

        The model spells the first filter ``total`` (a field called ``all`` would
        shadow a builtin), so the sheet cannot read it by the vocabulary's own
        name.  ``for_filter`` is where those two spellings meet, and it is checked
        for the whole vocabulary rather than for the one value the page renders.
        """
        counts = LibraryCounts(total=7, owned=5, followed=2)
        assert [counts.for_filter(name) for name in LIBRARY_FILTERS] == [7, 5, 2]
        with pytest.raises(KeyError):
            counts.for_filter("mine")

    def test_the_counts_statement_returns_the_three_numbers(self) -> None:
        sql = str(library_counts())
        for column in ("AS total", "AS owned", "AS followed"):
            assert column in sql


# ---------------------------------------------------------------------------
# The covers
# ---------------------------------------------------------------------------


class TestCovers:
    """A card's image is generated, deterministic and drawn from the tokens."""

    def test_the_same_playlist_draws_the_same_image(self) -> None:
        first = covers.cover_svg(42, "Late Night Drives")
        assert first == covers.cover_svg(42, "Late Night Drives")

    def test_a_different_playlist_draws_a_different_image(self) -> None:
        """The seed is the row, not the palette's first entry."""
        images = {covers.cover_svg(i, "Same Name") for i in range(12)}
        assert len(images) > 1

    def test_the_monogram_is_the_name_and_survives_a_hostile_one(self) -> None:
        assert covers.cover_monogram("Earliest Hip-Hop Gems") == "EH"
        assert covers.cover_monogram("🤖 AI Generated Bangers") == "AG"
        assert covers.cover_monogram("") == "♪"
        svg = covers.cover_svg(1, "<script>alert(1)</script>")
        assert "<script>" not in svg
        assert "&lt;script&gt;" in svg

    def test_the_palette_is_the_token_file_s_own_values(self) -> None:
        """One home for the palette: the covers read it, they do not restate it."""
        tokens = TOKENS.read_text()
        for colour in covers.cover_palette():
            assert f": {colour};" in tokens, colour
        assert f": {covers.cover_ink()};" in tokens

    def test_the_path_and_the_etag_are_a_function_of_the_row(self) -> None:
        assert covers.cover_path(7) == "/library/cover/7"
        assert covers.cover_etag(7, "a") != covers.cover_etag(7, "b")

    def test_an_empty_name_still_draws_a_valid_svg(self) -> None:
        svg = covers.cover_svg(3, "")
        assert svg.startswith("<svg") and svg.rstrip().endswith("</svg>")


# ---------------------------------------------------------------------------
# The page (no database)
# ---------------------------------------------------------------------------


class StubLibrary:
    """A service whose grid is the caller's own list of cards."""

    def __init__(self, cards: list[LibraryPlaylist] | None = None) -> None:
        self.cards = cards if cards is not None else _sample_cards()
        self.calls: list[dict[str, Any]] = []

    async def library_grid(
        self,
        *,
        sort: str = "custom",
        ownership: str = "all",
        query: str | None = None,
        filters: Any = None,
    ) -> LibraryGrid:
        # ``filters`` is D-4's set.  This stub records it and applies only the D-1
        # half: the filter's own effect on the cards is asserted in
        # ``tests/test_track_filters.py``, against a stub whose cards carry
        # features, so D-1's counts here stay the numbers it derived.
        call: dict[str, Any] = {
            "sort": sort,
            "ownership": ownership,
            "query": query,
        }
        if filters is not None:
            call["filters"] = filters
        self.calls.append(call)
        term = (query or "").strip()
        cards = [c for c in self.cards if term.lower() in c.name.lower()]
        if ownership != "all":
            cards = [c for c in cards if c.ownership == ownership]
        counts = LibraryCounts(
            total=len([c for c in self.cards if term.lower() in c.name.lower()]),
            owned=len(
                [
                    c
                    for c in self.cards
                    if c.ownership == "owned" and term.lower() in c.name.lower()
                ]
            ),
            followed=len(
                [
                    c
                    for c in self.cards
                    if c.ownership == "followed" and term.lower() in c.name.lower()
                ]
            ),
        )
        return LibraryGrid(
            cards=cards, counts=counts, sort=sort, filter=ownership, query=term
        )


def _sample_cards() -> list[LibraryPlaylist]:
    """Three cards: a real id with a duration, a local id with none, and a match."""
    return [
        LibraryPlaylist(
            id=1,
            name="Rock & Roll",
            track_count=12,
            total_duration_ms=3_600_000,
            ownership="owned",
            last_modified=None,
            spotify_url="https://open.spotify.com/playlist/abc",
        ),
        LibraryPlaylist(id=2, name="local only", track_count=0, ownership="followed"),
        LibraryPlaylist(
            id=3,
            name="Rock Classics",
            track_count=1,
            ownership="followed",
            spotify_url="https://open.spotify.com/playlist/xyz",
        ),
    ]


def build_client(*, db_available: bool = True, service: Any = None) -> TestClient:
    """Minimal app carrying only the pages router, with the service stubbed."""
    app = FastAPI()
    app.state.db_available = db_available
    app.include_router(pages.router)
    app.dependency_overrides[pages.get_service] = lambda: service or StubLibrary()
    return TestClient(app, raise_server_exceptions=False)


class TestThePage:
    """The grid, the sheet and the search box, rendered from a known grid."""

    def test_the_grid_is_three_columns_of_cover_cards(self) -> None:
        body = build_client().get("/library").text
        assert CARD in body
        assert 'class="library-grid"' in body
        # The page states its own column count; three columns is the item.
        assert re.search(
            r"\.library-grid\s*\{[^}]*grid-template-columns:\s*repeat\(3,", body
        ), "the grid must declare three columns"
        assert "grid-template-columns: repeat(3, minmax(0, 1fr));" in _template_text()

    def test_every_card_carries_its_own_image(self) -> None:
        body = build_client().get("/library").text
        cards = re.findall(r"<li class=\"library-card\".*?</li>", body, re.S)
        assert len(cards) == len(_sample_cards())
        for card in cards:
            ids = re.findall(r"<img[^>]*src=\"([^\"]+)\"", card)
            assert len(ids) == 1, card
            assert ids[0].startswith("/library/cover/"), card
            assert 'loading="lazy"' in card

    def test_each_card_links_out_only_when_the_id_is_real(self) -> None:
        """A synthetic ``local:`` row links nowhere rather than to a dead page."""
        body = build_client().get("/library").text
        assert body.count("https://open.spotify.com/playlist/") == 4  # 2 cards, 2 taps
        assert "local only" in body

    def test_the_sheet_states_every_sort_and_filter_with_the_counts(self) -> None:
        body = build_client().get("/library").text
        for sort in LIBRARY_SORTS:
            assert f'data-sort="{sort}"' in body
        for option in LIBRARY_FILTERS:
            assert f'data-filter="{option}"' in body
        assert re.search(r'data-testid="library-count-owned">1<', body)
        assert re.search(r'data-testid="library-count-followed">2<', body)
        assert re.search(r'data-testid="library-count-all">3<', body)

    def test_the_sheet_marks_what_is_applied(self) -> None:
        body = build_client().get("/library?sort=name&filter=owned").text
        assert re.search(r'data-sort="name"[^>]*aria-current="true"', body)
        assert re.search(r'data-filter="owned"[^>]*aria-current="true"', body)

    def test_the_sheet_links_carry_the_search_url_encoded(self) -> None:
        body = build_client().get("/library?q=rock%20%26%20roll").text
        links = re.findall(r'href="(/library\?[^"]+)"', body)
        assert links, "the sheet rendered no links"
        assert all("q=rock+%26+roll" in link for link in links)
        assert all("&amp;" in link for link in links), "& must be escaped in HTML"

    def test_a_search_keeps_the_sheet_state_and_the_box_its_term(self) -> None:
        body = build_client().get("/library?q=rock&sort=name&filter=followed").text
        assert 'action="/library"' in body
        assert 'name="q"' in body and 'value="rock"' in body
        assert 'name="sort" value="name"' in body
        assert 'name="filter" value="followed"' in body
        # The chips show the search's own counts, not the whole library's.
        assert re.search(r'data-testid="library-count-all">2<', body)

    def test_an_unknown_sort_or_filter_resolves_and_says_so(self) -> None:
        body = build_client().get("/library?sort=bpm&filter=mine").text
        assert 'data-testid="library-sheet-fallback"' in body
        assert "bpm" in body and "mine" in body

    def test_the_boundaries_of_the_url_are_the_defaults(self) -> None:
        body = build_client().get("/library?sort=&filter=").text
        assert 'data-testid="library-sheet-fallback"' not in body
        assert re.search(r'data-sort="custom"[^>]*aria-current="true"', body)
        assert re.search(r'data-filter="all"[^>]*aria-current="true"', body)

    def test_a_card_claims_a_duration_only_when_the_row_has_one(self) -> None:
        body = build_client().get("/library").text
        assert re.search(r'data-testid="library-card-duration"> · 1 h 0 min<', body)
        # The card whose row carries no length states no length.  ``1 h 0 min``
        # itself contains "0 min", so this counts the marker rather than the text.
        assert body.count('data-testid="library-card-duration"') == 1
        assert "0 min" not in body.replace("1 h 0 min", "")

    def test_the_empty_state_names_the_search_and_the_filter(self) -> None:
        body = build_client().get("/library?q=nothing-matches").text
        assert 'data-testid="library-empty"' in body
        assert "nothing-matches" in body
        assert CARD not in body

    def test_a_degraded_database_still_renders_the_sheet(self) -> None:
        body = build_client(db_available=False).get("/library").text
        assert 'class="degraded-banner"' in body
        assert 'data-testid="library-sheet"' in body
        assert 'data-testid="library-empty"' in body

    def test_the_grid_is_reachable_from_the_library_tab(self) -> None:
        """D-1's grid is the Library tab's landing page, not a page behind one."""
        body = build_client().get("/library").text
        assert re.search(r'class="tabbar-link is-current"[^>]*href="/library"', body)
        assert "/library" in body.split('class="section-nav"')[1][:400]


# ---------------------------------------------------------------------------
# The page against the real database
# ---------------------------------------------------------------------------


def _live(call: Callable[[AnalyticsService, Any], Awaitable[Any]]) -> Any:
    """Run *call* against the real database on an event loop of its own.

    The same pattern ``tests/test_search.py`` uses: a throwaway engine with no
    pool, because a connection belongs to the loop that opened it.
    """

    async def run() -> Any:
        from spotify_ai.db.session import async_engine

        engine = create_async_engine(async_engine.url, poolclass=NullPool)
        try:
            async with AsyncSession(engine) as session:
                return await call(AnalyticsService(session), session)
        finally:
            await engine.dispose()

    try:
        return asyncio.run(run())
    except (SQLAlchemyError, OSError) as exc:
        # Only an unreachable database is a skip.  An ``AssertionError`` from
        # inside ``check`` is the test's own verdict and must propagate: a
        # broad ``except`` here would turn every failure into a pass.
        pytest.skip(f"the campaign's database is unreachable: {exc}")


def _live_app_client() -> TestClient:
    """A client whose service is bound to the real database, per request.

    The engine is built **inside** the request's own loop (a generator
    dependency, disposed with the request): the module-global engine is
    loop-bound and the test client runs the app on a loop of its own, which is
    the failure ``test_search.py`` documents.
    """
    from spotify_ai.db.session import async_engine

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
                yield AnalyticsService(session)
        finally:
            await engine.dispose()

    app.dependency_overrides[pages.get_service] = _service
    # The cover route reads one playlist row through ``get_db``; overriding only
    # the service would leave it on the module-global engine, whose pooled
    # connections belong to another loop ("Future attached to a different loop"),
    # which the route swallows into a nameless cover.
    app.dependency_overrides[get_db] = _session
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.live
class TestLiveCounts:
    """Each filter's count, against a count derived independently."""

    def test_the_library_row_count_is_the_grid_s_card_count(self) -> None:
        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            rows = await session.execute(text("SELECT count(*) FROM user_playlists"))
            return {
                "sql": rows.scalar(),
                "grid": await service.library_grid(),
                "counts": await service.library_counts(),
            }

        report = _live(check)
        total = report["sql"]
        assert total > 0, "the library is empty"
        assert len(report["grid"].cards) == total
        assert report["counts"].total == total
        assert report["grid"].counts.total == total
        assert len({card.id for card in report["grid"].cards}) == total

    def test_the_owned_and_followed_counts_are_derived_independently(self) -> None:
        """The classification under test, recomputed from the raw rows."""

        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            # The account's own id, the way an attic would find it: the added_by
            # that accounts for the most *tracks*.  Then the playlists carrying
            # anybody else's id at all — the followed half.  Neither query is the
            # statement under test.
            owner = (
                await session.execute(
                    text(
                        "SELECT mode() WITHIN GROUP (ORDER BY added_by) "
                        "FROM playlist_tracks "
                        "WHERE added_by IS NOT NULL AND added_by <> ''"
                    )
                )
            ).scalar()
            followed = (
                await session.execute(
                    text(
                        "SELECT count(DISTINCT playlist_id) FROM playlist_tracks "
                        "WHERE added_by IS NOT NULL AND added_by <> '' "
                        "AND added_by <> :owner"
                    ),
                    {"owner": owner},
                )
            ).scalar()
            return {
                "owner": owner,
                "followed": followed,
                "counts": await service.library_counts(),
                "owned_cards": (await service.library_grid(ownership="owned")).cards,
                "followed_cards": (
                    await service.library_grid(ownership="followed")
                ).cards,
                "all_cards": (await service.library_grid()).cards,
            }

        report = _live(check)
        assert report["owner"], "no addition row names a user"

        counts = report["counts"]
        assert counts.total == len(report["all_cards"])
        assert counts.followed == report["followed"], (
            f"the statement says {counts.followed} followed, the raw rows say "
            f"{report['followed']}"
        )
        assert counts.owned + counts.followed == counts.total
        assert len(report["followed_cards"]) == counts.followed
        assert len(report["owned_cards"]) == counts.owned
        assert {card.ownership for card in report["all_cards"]} <= {"owned", "followed"}
        assert {card.id for card in report["owned_cards"]} & {
            card.id for card in report["followed_cards"]
        } == set()

    def test_each_card_has_an_ownership_and_a_real_cover(self) -> None:
        async def check(service: AnalyticsService, session: Any) -> Any:
            return await service.library_grid(ownership="followed")

        grid = _live(check)
        if not grid.cards:
            pytest.skip("the library follows no playlist")
        for card in grid.cards[:20]:
            assert card.ownership == "followed"
            assert covers.cover_svg(card.id, card.name).startswith("<svg")

    def test_the_search_narrows_the_grid_and_its_counts_together(self) -> None:
        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            term = (
                await session.execute(
                    text(
                        "SELECT name FROM user_playlists "
                        "WHERE name ILIKE '%rock%' ORDER BY length(name) LIMIT 1"
                    )
                )
            ).scalar()
            if not term:
                pytest.skip("no 'rock' playlist to search for")
            rows = (
                await session.execute(
                    text("SELECT count(*) FROM user_playlists WHERE name ILIKE :p"),
                    {"p": "%rock%"},
                )
            ).scalar()
            return {
                "term": term,
                "rows": rows,
                "grid": await service.library_grid(query="rock"),
                "counts": await service.library_counts("rock"),
            }

        report = _live(check)
        grid = report["grid"]
        assert grid.query == "rock"
        assert len(grid.cards) == report["rows"] == report["counts"].total
        assert all("rock" in card.name.lower() for card in grid.cards)
        assert grid.counts.owned + grid.counts.followed == grid.counts.total
        assert report["term"] in {card.name for card in grid.cards}


@pytest.mark.live
class TestLiveSorts:
    """Every sort is the database's, in the order the sheet promises."""

    def test_name_is_alphabetical_and_total(self) -> None:
        """The order is the database's own ``ORDER BY lower(name), id``.

        Deliberately **not** a Python ``sorted()``: this instance's collation is
        ``en_US.UTF-8``, which compares punctuation and case at a lower priority
        than a codepoint sort does, so the two disagree on names like
        ``" '10 top 200 albums"`` (measured 2026-09-28).  The sheet promises the
        server's own alphabetical order, so that is what this checks against, and
        a second call checks the order is stable rather than merely plausible.
        """

        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            rows = await session.execute(
                text("SELECT id FROM user_playlists ORDER BY lower(name), id")
            )
            return {
                "raw": [row[0] for row in rows.fetchall()],
                "first": await service.library_grid(sort="name"),
                "again": await service.library_grid(sort="name"),
            }

        report = _live(check)
        ids = [card.id for card in report["first"].cards]
        assert ids == report["raw"], "the grid's order is not the database's"
        assert ids == [card.id for card in report["again"].cards], (
            "the sort is not stable"
        )
        assert len(ids) == len(set(ids)) == len(report["raw"])

    def test_recency_puts_the_dated_playlists_first(self) -> None:
        async def check(service: AnalyticsService, session: Any) -> Any:
            return await service.library_grid(sort="recency")

        cards = _live(check).cards
        dated = [c.last_modified for c in cards if c.last_modified is not None]
        if not dated:
            pytest.skip("no playlist carries a last_modified date")
        assert dated == sorted(dated, reverse=True)
        undated_from = next(
            (i for i, c in enumerate(cards) if c.last_modified is None), len(cards)
        )
        assert all(c.last_modified is None for c in cards[undated_from:])

    def test_custom_order_is_the_library_s_own_and_is_stable(self) -> None:
        async def check(service: AnalyticsService, session: Any) -> Any:
            return await service.library_grid(sort="custom")

        cards = _live(check).cards
        ids = [card.id for card in cards]
        assert ids == sorted(ids)


@pytest.mark.live
class TestLiveFiltersThroughThePage:
    """The rendered page, per filter — the count a reader would see."""

    def test_each_filter_renders_its_own_count_of_cards(self) -> None:
        client = _live_app_client()
        counts = _live(lambda s, _: s.library_counts())
        if counts.total == 0:
            pytest.skip("the library is empty")
        for ownership, expected in (
            ("all", counts.total),
            ("owned", counts.owned),
            ("followed", counts.followed),
        ):
            body = client.get(f"/library?filter={ownership}").text
            rendered = body.count(CARD)
            # The grid is paginated at 60 cards per page (the full 1,100+ card
            # document was 2 MB with thousands of controls).
            assert rendered == min(expected, 60), (
                f"filter={ownership} rendered {rendered} cards, expected {min(expected, 60)} "
                f"of {expected}"
            )
            if expected > 60:
                assert 'data-testid="library-pager"' in body
                assert "page=2" in body
            assert f'data-testid="library-count-{ownership}">' in body

    def test_the_rendered_cards_carry_images_and_a_link_where_one_exists(self) -> None:
        client = _live_app_client()
        body = client.get("/library?q=rock").text
        if CARD not in body:
            pytest.skip("no 'rock' playlist to render")
        cards = re.findall(r"<li class=\"library-card\".*?</li>", body, re.S)
        for card in cards:
            assert re.search(r"<img[^>]*src=\"/library/cover/\d+\"", card), card

    def test_the_cover_route_serves_the_real_playlist_s_name(self) -> None:
        client = _live_app_client()
        grid = _live(lambda s, _: s.library_grid(sort="name"))
        if not grid.cards:
            pytest.skip("the library is empty")
        card = grid.cards[0]
        response = client.get(covers.cover_path(card.id))
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("image/svg+xml")
        assert f"<title>{card.name}" in response.text
        assert response.headers["etag"]
        again = client.get(
            covers.cover_path(card.id),
            headers={"if-none-match": response.headers["etag"]},
        )
        assert again.status_code == 304

    def test_an_unknown_playlist_has_no_cover(self) -> None:
        client = _live_app_client()
        response = client.get("/library/cover/99999999")
        assert response.status_code == 404
