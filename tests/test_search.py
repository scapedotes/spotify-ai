"""Search — one field across tracks, artists, albums and playlists (roadmap E-9).

E-9's acceptance criteria, and where each is proved here:

1. **Ranking — exact titles above partials.** :class:`TestTheStatement` asserts
   the rule the statement encodes (exact title → title prefix → substring, then
   artist → track → album → playlist, then popularity, then name);
   :class:`TestLiveSearch` asserts it on the real database with a hit pair the
   database itself supplies (an exact title that is also a strict prefix of a
   longer one).
2. **One field across four catalogues.** :class:`TestServiceMapping` and
   :class:`TestSearchEndpoint` carry artist, track, album and playlist rows
   through the service and the endpoint; :class:`TestTheEndpointIsWired`
   asserts the library header renders the field, that ``/api/search`` is a page
   surface (so the browser's own fetch is not 401'd, the defect ``/chat``
   shipped with) and that the path is still in the app's own OpenAPI document.
3. **The endpoint stops being dead code.** Same class: the field is in
   ``insights.html``, the script is loaded by that page, and the path is the one
   the script calls.
4. **< 200 ms on the deployed app.** Not provable from here — that half needs
   the owner's deploy, and the campaign's rules leave it open.  What is provable
   locally is the database's own execution time, and
   :class:`TestLiveLatency` measures it and encodes the target as an **xfail**:
   measured 2026-09-28 it is 490–990 ms server-side for a common artist name,
   because no name column is indexed and the instance's scans are CPU-bound
   (a 4.7 MB ``artists`` scan takes 207 ms with every buffer already in shared
   memory), and ``pg_trgm`` is not installed (extensions: ``plpgsql``,
   ``vector``).  An ``xfail`` rather than a ``skip``: the target stays visible,
   and the day the owner applies the index the test reports an unexpected pass
   instead of staying quiet.
"""

import asyncio
from typing import Any, Awaitable, Callable

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool
from unittest.mock import AsyncMock, MagicMock, patch

from spotify_ai.analytics.schemas import SearchKind, SearchResult
from spotify_ai.analytics.service import AnalyticsService, search_entity_id
from spotify_ai.api.analytics_routes import router as analytics_router
from spotify_ai.api.security import is_page_surface
from spotify_ai.db.queries import SEARCH_KINDS, search_catalog
from spotify_ai.web import pages

#: The columns ``search_catalog`` selects, in order — the shape every branch of
#: the UNION ALL has to keep so the four can be combined.
SEARCH_COLUMNS = [
    "kind",
    "id",
    "name",
    "subtitle",
    "duration_ms",
    "display",
    "spotify_uri",
    "match_rank",
]


def _asyncio_run(coro: Any) -> Any:
    """Synchronous helper, as the neighbouring analytics tests use."""
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def _leave_the_telemetry_counters_as_found() -> Any:
    """Put the process-wide telemetry back after every test in this module.

    ``AnalyticsService._fetch_all`` records each query in ``global_telemetry``,
    and the live tests below run real searches that take 490-990 ms — so
    ``db.slow_queries_count`` rises above the zero baseline
    ``tests/test_analytics_service.py::TestTelemetryRecording`` asserts on, and
    ``recent_events`` fills with "Slow DB Query" entries.  A module that raises
    those counters has to hand them back the way it found them.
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


def _make_session(
    columns: list[str], rows: list[tuple[Any, ...]] | None = None
) -> MagicMock:
    """A MagicMock ``AsyncSession`` whose ``execute`` yields *rows*."""
    result = MagicMock()
    result.keys.return_value = columns
    result.fetchall.return_value = rows or []
    session = MagicMock(spec=AsyncSession)
    session.execute = AsyncMock(return_value=result)
    return session


def _bound_params(stmt: Any) -> dict[str, Any]:
    """The parameters a ``TextClause`` will bind, via the public compiler."""
    return dict(stmt.compile().params)


# =============================================================================
# The statement: coverage, escaping, ordering
# =============================================================================


class TestTheStatement:
    def test_every_catalogue_has_a_branch_by_default(self) -> None:
        sql = str(search_catalog("imagine"))
        for kind in SEARCH_KINDS:
            assert f"'{kind}'" in sql, kind
        assert "AS kind" in sql
        assert sql.count("UNION ALL") == len(SEARCH_KINDS) - 1

    def test_a_subset_of_kinds_selects_only_those_branches(self) -> None:
        sql = str(search_catalog("imagine", kinds=("artist",)))
        assert "'artist'" in sql
        assert "'track'" not in sql
        assert "UNION ALL" not in sql

    def test_a_search_with_no_kind_is_refused(self) -> None:
        with pytest.raises(ValueError, match="at least one kind"):
            search_catalog("imagine", kinds=())

    def test_wildcards_the_user_types_are_escaped(self) -> None:
        """A ``%`` in the field means the character, not "match everything"."""
        params = _bound_params(search_catalog("100% _off"))
        assert params["exact"] == "100% _off"
        assert params["pattern"] == "%100\\% \\_off%"
        assert params["prefix"] == "100\\% \\_off%"
        assert "ESCAPE" in str(search_catalog("100%"))

    def test_the_query_is_trimmed_and_the_limit_is_carried(self) -> None:
        params = _bound_params(search_catalog("  imagine  ", limit=7))
        assert params["exact"] == "imagine"
        assert params["pattern"] == "%imagine%"
        assert params["limit"] == 7

    def test_ordering_is_match_then_kind_then_popularity_then_name(self) -> None:
        """The one rule the acceptance criterion names, in one place."""
        sql = " ".join(str(search_catalog("x")).split())
        assert (
            "ORDER BY match_rank, kind_rank, popularity DESC, sort_name, kind, id"
            in sql
        )
        # Every branch ranks its own name column, so no branch can out-rank another.
        assert sql.count("WHEN lower(") == len(SEARCH_KINDS) * 2


# =============================================================================
# The embedding: /api/search
# =============================================================================


class TestSearchEndpoint:
    @pytest.fixture()
    def client(self) -> TestClient:
        app = FastAPI()
        app.state.db_available = True
        app.include_router(analytics_router)

        from spotify_ai.db.session import get_db

        async def override_get_db():
            yield AsyncMock()

        app.dependency_overrides[get_db] = override_get_db
        return TestClient(app, raise_server_exceptions=False)

    def _row(self, kind: SearchKind, name: str, *, subtitle: str = "") -> SearchResult:
        return SearchResult(
            id=1,
            name=name,
            kind=kind,
            artist_name=subtitle,
            subtitle=subtitle,
            spotify_id="4cOdK2wGLETKBW3PvgPWqT",
            duration_ms=None if kind != "track" else 200000,
            display=f"{subtitle} -- {name}" if subtitle else name,
        )

    def test_the_endpoint_returns_every_kind_from_one_field(
        self, client: TestClient
    ) -> None:
        hits = [
            self._row("artist", "The Weeknd"),
            self._row("track", "Blinding Lights", subtitle="The Weeknd"),
            self._row("album", "After Hours"),
            self._row("playlist", "Late night"),
        ]
        with patch("spotify_ai.api.analytics_routes.AnalyticsService") as MockService:
            mock_service = MagicMock()
            mock_service.search_catalog = AsyncMock(return_value=hits)
            MockService.return_value = mock_service
            response = client.get("/api/search?q=weeknd&limit=20")

        assert response.status_code == 200
        payload = response.json()
        assert [row["kind"] for row in payload] == [
            "artist",
            "track",
            "album",
            "playlist",
        ]
        assert payload[1]["subtitle"] == "The Weeknd"
        assert payload[1]["spotify_id"] == "4cOdK2wGLETKBW3PvgPWqT"
        mock_service.search_catalog.assert_awaited_once_with(query="weeknd", limit=20)

    def test_the_endpoint_still_refuses_an_empty_query(
        self, client: TestClient
    ) -> None:
        with patch("spotify_ai.api.analytics_routes.AnalyticsService") as MockService:
            MockService.return_value = MagicMock()
            assert client.get("/api/search").status_code == 422

    def test_the_path_is_documented_as_the_four_catalogue_search(self) -> None:
        from spotify_ai.api.main import create_app

        document = create_app().openapi()
        search = document["paths"]["/api/search"]["get"]
        assert "artists" in search["summary"] and "playlists" in search["summary"]


# =============================================================================
# The service: rows in, results out
# =============================================================================


class TestServiceMapping:
    def test_every_kind_is_mapped_with_its_own_context(self) -> None:
        rows = [
            (
                "artist",
                7,
                "The Weeknd",
                "",
                None,
                "The Weeknd",
                "spotify:artist:1Xyo4u8uXC1ZmMpatF05PJ",
                0,
            ),
            (
                "track",
                8,
                "Blinding Lights",
                "The Weeknd",
                200040,
                "The Weeknd -- Blinding Lights",
                "spotify:track:0VjIjW4GlUZAMYd2vXMi3b",
                0,
            ),
            (
                "album",
                9,
                "After Hours",
                "",
                None,
                "After Hours",
                "spotify:album:4yP0hdKOZPNshxUOjY0cZj",
                1,
            ),
            (
                "playlist",
                10,
                "Late night",
                "",
                None,
                "Late night",
                "spotify:playlist:37i9dQZF1DXcBWIGoYBM5M",
                2,
            ),
        ]
        session = _make_session(SEARCH_COLUMNS, rows)

        results = _asyncio_run(AnalyticsService(session).search_catalog("weeknd"))

        assert [r.kind for r in results] == ["artist", "track", "album", "playlist"]
        assert results[0].artist_name == ""
        assert results[1].artist_name == "The Weeknd"
        assert results[1].subtitle == "The Weeknd"
        assert results[1].duration_ms == 200040
        assert results[3].duration_ms is None
        assert results[0].spotify_id == "1Xyo4u8uXC1ZmMpatF05PJ"

    def test_a_synthetic_uri_leaves_the_spotify_id_empty(self) -> None:
        """KI-027: a ``local:`` URI has no Spotify page to open."""
        rows = [
            (
                "artist",
                7,
                "Unknown Artist",
                "",
                None,
                "Unknown Artist",
                "local:artist:bc085ada39da3ed6",
                0,
            ),
            ("playlist", 9, "Imported", "", None, "Imported", None, 0),
        ]
        session = _make_session(SEARCH_COLUMNS, rows)

        results = _asyncio_run(AnalyticsService(session).search_catalog("unknown"))

        assert [r.spotify_id for r in results] == [None, None]

    def test_blank_queries_never_reach_the_database(self) -> None:
        session = _make_session(SEARCH_COLUMNS)
        service = AnalyticsService(session)
        assert _asyncio_run(service.search_catalog("")) == []
        assert _asyncio_run(service.search_catalog("   \t ")) == []
        session.execute.assert_not_called()

    def test_the_service_trims_the_query_and_passes_the_limit(self) -> None:
        session = _make_session(SEARCH_COLUMNS)
        _asyncio_run(AnalyticsService(session).search_catalog("  imagine  ", limit=5))

        stmt = session.execute.call_args[0][0]
        params = _bound_params(stmt)
        assert params["exact"] == "imagine"
        assert params["limit"] == 5

    def test_the_search_is_not_cached(self) -> None:
        """A search is a keystroke; caching every prefix would evict the dashboard."""
        session = _make_session(SEARCH_COLUMNS)
        service = AnalyticsService(session)
        _asyncio_run(service.search_catalog("the"))
        _asyncio_run(service.search_catalog("the"))
        assert session.execute.call_count == 2


class TestSearchEntityId:
    @pytest.mark.parametrize(
        ("uri", "expected"),
        [
            ("spotify:track:0VjIjW4GlUZAMYd2vXMi3b", "0VjIjW4GlUZAMYd2vXMi3b"),
            ("spotify:artist:1Xyo4u8uXC1ZmMpatF05PJ", "1Xyo4u8uXC1ZmMpatF05PJ"),
            ("spotify:album:4yP0hdKOZPNshxUOjY0cZj", "4yP0hdKOZPNshxUOjY0cZj"),
            ("spotify:playlist:37i9dQZF1DXcBWIGoYBM5M", "37i9dQZF1DXcBWIGoYBM5M"),
            (
                "https://open.spotify.com/track/0VjIjW4GlUZAMYd2vXMi3b",
                "0VjIjW4GlUZAMYd2vXMi3b",
            ),
            ("0VjIjW4GlUZAMYd2vXMi3b", "0VjIjW4GlUZAMYd2vXMi3b"),
            ("local:artist:bc085ada39da3ed6", None),
            ("local:playlist:87da80a05b385f40", None),
            ("", None),
            (None, None),
        ],
    )
    def test_spotify_ids_survive_and_synthetic_ones_do_not(
        self, uri: str | None, expected: str | None
    ) -> None:
        assert search_entity_id(uri) == expected


# =============================================================================
# The wiring the roadmap row is actually about
# =============================================================================


class TestTheEndpointIsWired:
    def test_the_path_is_a_page_surface(self) -> None:
        """The library header's fetch must not be 401'd by the key middleware."""
        assert is_page_surface("/api/search", "GET")

    def test_the_library_header_partial_carries_the_field(self) -> None:
        html = pages.templates.get_template("partials/_search_field.html").render()
        assert "data-catalog-search" in html
        assert 'id="catalog-search-input"' in html
        assert 'role="combobox"' in html
        assert 'aria-controls="catalog-search-results"' in html
        assert 'role="listbox"' in html
        assert "Search tracks, artists, albums, playlists" in html
        # The box and the dropdown are the existing component classes, so the
        # field cannot drift into its own look-alike styling.
        assert "search-input catalog-search-input" in html
        assert "search-results catalog-search-results" in html

    def test_the_insights_page_renders_the_field_and_its_script(self) -> None:
        app = FastAPI()
        app.include_router(pages.router)
        response = TestClient(app).get("/insights")

        assert response.status_code == 200
        assert "data-catalog-search" in response.text
        assert "/static/js/search.js" in response.text

    def test_the_field_is_keyboard_navigable(self) -> None:
        """Arrow keys, Enter and Escape are bound; the list is announced."""
        from pathlib import Path

        script = (
            Path(__file__).resolve().parents[1]
            / "src"
            / "spotify_ai"
            / "web"
            / "static"
            / "js"
            / "search.js"
        ).read_text()
        for key in ("ArrowDown", "ArrowUp", "Enter", "Escape", "Home", "End"):
            assert f'"{key}"' in script, key
        assert "aria-activedescendant" in script
        assert '"/api/search?q="' in script
        # A closed listbox is display:none (.search-results' contract), which is
        # what keeps it out of the accessibility tree as well as off the screen.
        assert 'classList.add("visible")' in script


# =============================================================================
# Against the real database (marked ``live``, like the other live suites)
# =============================================================================


def _prefix_pair(names: list[str]) -> tuple[str, str] | None:
    """The first ``(shorter, longer)`` pair in *names* where shorter is a prefix.

    Sorted order makes this a scan of neighbours: every string that starts with
    ``names[i]`` sits in a contiguous block that begins at ``names[i + 1]``.
    """
    for position in range(len(names) - 1):
        shorter, longer = names[position], names[position + 1]
        if longer != shorter and longer.startswith(shorter):
            return shorter, longer
    return None


async def _catalogue_names(session: Any, kind: str) -> str:
    """One distinctive real name from *kind*'s table, longest first."""
    queries = {
        "track": "SELECT name FROM tracks WHERE spotify_uri LIKE 'spotify:track:%' "
        "ORDER BY length(name) DESC LIMIT 1",
        "artist": "SELECT name FROM artists ORDER BY length(name) DESC LIMIT 1",
        "album": "SELECT name FROM albums ORDER BY length(name) DESC LIMIT 1",
        "playlist": "SELECT name FROM user_playlists ORDER BY length(name) DESC LIMIT 1",
    }
    return (await session.execute(text(queries[kind]))).scalar() or ""


def _live(call: Callable[[AnalyticsService, Any], Awaitable[Any]]) -> Any:
    """Run *call* against the real database on an event loop of its own.

    These live tests are synchronous — the same ``asyncio.run`` pattern the
    neighbouring analytics suites use — because the async engine is loop-bound
    and this module holds more than one live test: reusing the module-global
    engine across loops fails with "attached to a different loop", and disposing
    it from here instead leaks that failure into every file that runs later.
    """

    async def run() -> Any:
        from spotify_ai.db.session import async_engine

        # A throwaway engine with no pool: a connection belongs to the loop that
        # opened it, so the module-global engine would hand a later test's loop a
        # connection from this one.  Nothing is created outside this call.
        engine = create_async_engine(async_engine.url, poolclass=NullPool)
        try:
            async with AsyncSession(engine) as session:
                return await call(AnalyticsService(session), session)
        finally:
            await engine.dispose()

    return _asyncio_run(run())


@pytest.mark.live
class TestLiveSearch:
    """The one field, the ranking and the endpoint, against the real catalogue."""

    def test_one_field_finds_a_row_from_every_catalogue(self) -> None:
        """Four catalogues, one query string, four kinds of hit."""

        async def check(service: AnalyticsService, session: Any) -> list[str]:
            covered: list[str] = []
            for kind in SEARCH_KINDS:
                name = await _catalogue_names(session, kind)
                assert name, f"no {kind} row in the catalogue to search for"
                results = await service.search_catalog(name, limit=50)
                assert any(r.kind == kind and r.name == name for r in results), (
                    f"searching {name!r} did not return the {kind} row itself"
                )
                covered.append(kind)
            return covered

        assert _live(check) == list(SEARCH_KINDS)

    def test_ranking_puts_exact_titles_above_partial_ones(self) -> None:
        """The database supplies the pair; the ranking has to order it."""

        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            rows = await session.execute(
                text(
                    "SELECT DISTINCT lower(name) AS name FROM tracks "
                    "WHERE name ILIKE 'the %' OR name ILIKE '% the %'"
                )
            )
            names = sorted({row[0] for row in rows.fetchall() if row[0]})
            pair = _prefix_pair(names)
            if pair is None:
                pytest.skip("the catalogue's track names hold no prefix pair")
            exact, longer = pair
            results = await service.search_catalog(exact, limit=100)
            return {"exact": exact, "longer": longer, "results": results}

        report = _live(check)
        exact, longer, results = report["exact"], report["longer"], report["results"]
        assert results, f"no results for {exact!r}"

        def rank_of(name: str) -> int:
            lowered = name.lower()
            if lowered == exact:
                return 0
            return 1 if lowered.startswith(exact) else 2

        ranks = [rank_of(row.name) for row in results]
        names_seen = [row.name.lower() for row in results]
        assert ranks == sorted(ranks), (
            f"a partial match outranked an exact one: "
            f"{list(zip(ranks, names_seen))[:10]}"
        )
        assert ranks[0] == 0, (
            f"the exact title {exact!r} is not first: {names_seen[:5]}"
        )
        if longer not in names_seen:
            pytest.skip(
                f"{exact!r} is too common for a 100-row window to hold {longer!r}"
            )
        assert names_seen.index(exact) < names_seen.index(longer)

    def test_a_common_artist_name_returns_the_artist_first(self) -> None:
        async def check(service: AnalyticsService, session: Any) -> list[SearchResult]:
            return await service.search_catalog("the weeknd", limit=50)

        results = _live(check)

        assert results, "the field returned nothing for a common artist name"
        assert results[0].kind == "artist"
        assert results[0].name.lower() == "the weeknd"
        assert any(row.kind == "track" for row in results)


@pytest.mark.live
class TestLiveLatency:
    """E-9's speed target, measured where it can be measured from here."""

    @pytest.mark.xfail(
        reason=(
            "E-9 wants < 200 ms for a common artist name; measured 2026-09-28 the "
            "database executes this at 490-990 ms because none of the four name "
            "columns is indexed and pg_trgm is not installed (extensions: plpgsql, "
            "vector).  A migration adding a lower(name) gin_trgm_ops index, or a "
            "bigger instance, is the owner's half - then this xpasses."
        ),
        strict=False,
    )
    def test_the_database_executes_the_search_under_two_hundred_ms(self) -> None:
        """Server-side execution time, so the proxy's own latency is excluded.

        Measured with the sync engine, like the other live suites that read the
        real database: it has no event loop to outlive, and the number is the
        database's own clock, which is what the deployed check would be comparing.
        """
        measured = _server_side_execution_ms(
            str(
                search_catalog("the weeknd", limit=20).compile(
                    compile_kwargs={"literal_binds": True}
                )
            )
        )
        assert measured < 200.0, f"server-side execution: {measured:.1f} ms"


def _server_side_execution_ms(statement: str) -> float:
    """The database's own execution time for *statement*, in milliseconds."""
    from spotify_ai.db.session import sync_engine

    with sync_engine.connect() as connection:
        lines = [
            row[0] for row in connection.execute(text(f"EXPLAIN (ANALYZE) {statement}"))
        ]
    measured = [
        float(line.split("Execution Time:")[1].split("ms")[0].strip())
        for line in lines
        if "Execution Time:" in line
    ]
    assert measured, f"no execution time in the plan: {lines[-3:]}"
    return measured[0]
