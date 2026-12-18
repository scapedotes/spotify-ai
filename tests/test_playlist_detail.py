"""D-2 · Playlist detail: an ordered track list, the dual-action row, metadata.

Roadmap acceptance (verbatim): *"Renders from ``playlist_tracks`` with real
durations; paging is stable; the header states whether the playlist is owned
(writable) or followed"*.

One class per clause, plus the states the page must not confuse:

* ``TestTheStatement`` — the SQL: the order and the keyset, real durations (not
  the ``user_playlists.total_duration_ms`` column, which is 0 for every row), and
  the ownership rule shared with D-1's grid.
* ``TestTheCursor`` — the paging token: an opaque keyset pair, and one that a
  history cursor can never be mistaken for.
* ``TestThePage`` — the rendered header, the rows and the dual-action row, from a
  stubbed service (no database).
* ``TestLiveDatabase`` — the same three acceptance clauses against the campaign's
  real database, including walking every page of a real playlist.
"""

import asyncio
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Awaitable, Callable

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from spotify_ai.analytics.cursor import (
    CURSOR_PREFIX,
    PLAYLIST_CURSOR_PREFIX,
    InvalidCursor,
    decode_cursor,
    decode_playlist_cursor,
    encode_cursor,
    encode_playlist_cursor,
)
from spotify_ai.analytics.schemas import (
    PlaylistDetail,
    PlaylistFeatureAverages,
    PlaylistTrackRow,
)
from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.db.queries import (
    PLAYLIST_TRACKS_LIMIT_DEFAULT,
    PLAYLIST_TRACKS_LIMIT_MAX,
    playlist_feature_averages,
    playlist_header,
    playlist_tracks_page,
)
from spotify_ai.db.session import get_db
from spotify_ai.web import pages

WEB_DIR = Path(__file__).resolve().parents[1] / "src" / "spotify_ai" / "web"
TEMPLATE = WEB_DIR / "templates" / "playlist.html"
ROWS_PARTIAL = WEB_DIR / "templates" / "partials" / "_playlist_rows.html"
NOW = datetime(2026, 9, 28, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _leave_the_telemetry_counters_as_found() -> Any:
    """Put the process-wide telemetry back after every test in this module.

    ``AnalyticsService._fetch_all`` records each query in ``global_telemetry``,
    and ``tests/test_analytics_service.py::TestTelemetryRecording`` asserts that
    nothing slow was recorded before it runs.  Same guard D-1's module uses.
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


# ---------------------------------------------------------------------------
# 1. The statements
# ---------------------------------------------------------------------------


def _sql(stmt: Any) -> str:
    """The statement's text with its whitespace collapsed."""
    return re.sub(r"\s+", " ", str(stmt))


class TestTheStatement:
    """The SQL a page renders from — the acceptance clauses at the source."""

    def test_the_track_list_is_the_playlist_s_own_order(self) -> None:
        sql = _sql(playlist_tracks_page(7))
        assert "ORDER BY pt.position, pt.id" in sql

    def test_paging_is_a_keyset_on_the_ordered_pair_not_an_offset(self) -> None:
        sql = _sql(playlist_tracks_page(7))
        assert "OFFSET" not in sql.upper()
        assert (
            "(pt.position, pt.id) > ( CAST(:after_position AS integer),"
            " CAST(:after_id AS bigint) )" in sql
        )

    def test_no_parameter_is_bound_without_a_cast(self) -> None:
        """A castless ``:p IS NULL`` reaches asyncpg without a type (D-1's bug)."""
        sql = _sql(playlist_tracks_page(7))
        assert "CAST(:after_position AS integer) IS NULL" in sql
        assert ":after_position IS NULL" not in sql

    def test_the_projection_is_what_the_dual_action_row_reads(self) -> None:
        sql = _sql(playlist_tracks_page(7))
        for column in (
            "t.name AS name",
            "COALESCE(a.name, '(unknown)') AS artist_name",
            "t.spotify_uri AS spotify_uri",
            "t.id AS track_id",
        ):
            assert column in sql, column

    def test_the_list_joins_tracks_so_every_row_can_render(self) -> None:
        """A membership row with no track is not a row (the FK can null it)."""
        sql = _sql(playlist_tracks_page(7))
        assert "JOIN tracks t ON t.id = pt.track_id" in sql

    def test_the_total_duration_is_summed_from_the_tracks(self) -> None:
        """The stored column is 0 for all 1,739 rows; the sum is the real length."""
        sql = _sql(playlist_header(7))
        assert "COALESCE(sum(t.duration_ms), 0)" in sql
        assert "p.total_duration_ms" not in sql

    def test_the_header_classifies_ownership_with_the_library_s_own_rule(self) -> None:
        sql = _sql(playlist_header(7))
        for fragment in (
            "FROM playlist_tracks pt",
            "GROUP BY 1, 2",
            "ORDER BY sum(pair.additions) DESC, pair.added_by",
            "CASE WHEN followed.playlist_id IS NULL THEN 'owned' ELSE 'followed' END",
        ):
            assert fragment in sql, fragment

    def test_the_header_carries_every_field_the_roadmap_names(self) -> None:
        sql = _sql(playlist_header(7))
        for alias in (
            "AS ownership",
            "AS account",
            "AS owner",
            "AS track_count",
            "AS total_duration_ms",
            "AS first_added_at",
            "AS last_added_at",
        ):
            assert alias in sql, alias
        # The count and the pages use the same join, so they cannot disagree.
        assert sql.count("JOIN tracks t ON t.id = pt.track_id") == 2

    def test_the_feature_averages_only_cover_measured_tracks(self) -> None:
        sql = _sql(playlist_feature_averages(7))
        assert "JOIN track_features tf ON tf.track_id = pt.track_id" in sql
        assert "count(*) AS tracks_with_features" in sql
        for feature in ("danceability", "energy", "valence", "tempo", "loudness"):
            assert f"avg(tf.{feature})" in sql, feature

    def test_the_page_size_ceiling_is_at_least_the_default(self) -> None:
        assert PLAYLIST_TRACKS_LIMIT_DEFAULT <= PLAYLIST_TRACKS_LIMIT_MAX
        assert PLAYLIST_TRACKS_LIMIT_DEFAULT >= 1


# ---------------------------------------------------------------------------
# 2. The paging cursor
# ---------------------------------------------------------------------------


class TestTheCursor:
    """The keyset token: opaque, round-tripping, and not a history cursor."""

    def test_it_round_trips_a_position_and_a_row_id(self) -> None:
        token = encode_playlist_cursor(12, 4242)
        assert decode_playlist_cursor(token) == (12, 4242)

    def test_the_token_is_opaque_and_names_its_own_format(self) -> None:
        token = encode_playlist_cursor(3, 4)
        assert PLAYLIST_CURSOR_PREFIX not in token
        assert re.fullmatch(r"[A-Za-z0-9_-]+", token), token
        assert encode_playlist_cursor(3, 4) == encode_playlist_cursor(3, 4)

    def test_no_cursor_is_the_first_page_not_an_error(self) -> None:
        assert decode_playlist_cursor(None) is None
        assert decode_playlist_cursor("") is None
        assert decode_playlist_cursor("   ") is None

    @pytest.mark.parametrize(
        "token",
        ["not base64 !!", "aGVsbG8", "h1%7C1%7C2", "p1%7Cnope%7C2", "p1%7C1%7Cnope"],
    )
    def test_a_token_this_module_did_not_mint_is_refused(self, token: str) -> None:
        with pytest.raises(InvalidCursor):
            decode_playlist_cursor(token)

    def test_a_history_cursor_is_refused_by_the_playlist_decoder(self) -> None:
        history = encode_cursor(NOW, 99)
        with pytest.raises(InvalidCursor):
            decode_playlist_cursor(history)

    def test_a_playlist_cursor_is_refused_by_the_history_decoder(self) -> None:
        with pytest.raises(InvalidCursor):
            decode_cursor(encode_playlist_cursor(1, 2))

    def test_the_prefixes_are_distinct(self) -> None:
        assert CURSOR_PREFIX != PLAYLIST_CURSOR_PREFIX

    @given(
        st.integers(min_value=0, max_value=10**9),
        st.integers(min_value=0, max_value=10**15),
    )
    @settings(max_examples=50)
    def test_every_position_and_row_id_round_trips(
        self, position: int, row_id: int
    ) -> None:
        token = encode_playlist_cursor(position, row_id)
        assert decode_playlist_cursor(token) == (position, row_id)

    @given(st.integers(), st.integers())
    @settings(max_examples=50)
    def test_a_playlist_cursor_never_decodes_as_a_history_cursor(
        self, position: int, row_id: int
    ) -> None:
        token = encode_playlist_cursor(position, row_id)
        with pytest.raises(InvalidCursor):
            decode_cursor(token)


# ---------------------------------------------------------------------------
# 3. The page (no database)
# ---------------------------------------------------------------------------


def _track_spotify_id(position: int) -> str:
    """A genuine-looking 22-character base62 id (the shape the deep link needs)."""
    return f"{'a' * 20}{position:02d}"


def _row(
    position: int, name: str, duration_ms: int | None = 225_000, **kw: Any
) -> PlaylistTrackRow:
    spotify_id = _track_spotify_id(position)
    return PlaylistTrackRow(
        playlist_track_id=1000 + position,
        position=position,
        track_id=500 + position,
        name=name,
        artist_name="Dark Tranquillity",
        genre="death metal",
        duration_ms=duration_ms,
        added_at=NOW - timedelta(days=30 + position),
        added_at_label=f"{30 + position} days ago",
        added_by="willexmen",
        spotify_id=spotify_id,
        spotify_uri=f"spotify:track:{spotify_id}",
        **kw,
    )


def _detail(
    *,
    ownership: str = "owned",
    rows: list[PlaylistTrackRow] | None = None,
    next_cursor: str | None = None,
    track_count: int = 3,
    total_duration_ms: int = 3_600_000,
) -> PlaylistDetail:
    return PlaylistDetail(
        id=7,
        name="Rock & Roll",
        description="a description",
        spotify_id="abc",
        spotify_url="https://open.spotify.com/playlist/abc",
        ownership=ownership,
        owner="willexmen",
        account="willexmen",
        track_count=track_count,
        total_duration_ms=total_duration_ms,
        first_added_at=NOW - timedelta(days=900),
        last_added_at=NOW - timedelta(days=2),
        feature_averages=PlaylistFeatureAverages(
            tracks_with_features=2,
            danceability=0.61,
            energy=0.87,
            loudness=-6.4,
            speechiness=0.05,
            acousticness=0.02,
            instrumentalness=0.31,
            liveness=0.19,
            valence=0.44,
            tempo=139.65,
        ),
        rows=rows
        if rows is not None
        else [_row(0, "Alpha Track"), _row(1, "Beta Track")],
        next_cursor=next_cursor,
        limit=2,
    )


class StubPlaylist:
    """A service whose one playlist is the caller's own model."""

    def __init__(
        self, detail: PlaylistDetail | None = None, error: Exception | None = None
    ) -> None:
        self.detail = detail
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def playlist_detail(
        self,
        playlist_id: int,
        limit: int = PLAYLIST_TRACKS_LIMIT_DEFAULT,
        cursor: str | None = None,
        filters: Any = None,
    ) -> PlaylistDetail | None:
        # ``filters`` is D-4's set; D-2's page is asserted here without one, and
        # the filtered playlist page has its own module (``test_track_filters``).
        call: dict[str, Any] = {
            "playlist_id": playlist_id,
            "limit": limit,
            "cursor": cursor,
        }
        if filters is not None:
            call["filters"] = filters
        self.calls.append(call)
        if self.error is not None:
            raise self.error
        return self.detail


def build_client(*, db_available: bool = True, service: Any = None) -> TestClient:
    """Minimal app carrying only the pages router, with the service stubbed."""
    app = FastAPI()
    app.state.db_available = db_available
    app.include_router(pages.router)
    app.dependency_overrides[pages.get_service] = lambda: (
        service or StubPlaylist(_detail())
    )
    return TestClient(app, raise_server_exceptions=False)


class TestTheHeader:
    """The metadata block — "owner, track count, total duration, first/last added"."""

    def test_an_owned_playlist_says_owned_and_writable(self) -> None:
        body = build_client().get("/playlist/7").text
        assert 'data-testid="playlist-ownership"' in body
        assert 'data-ownership="owned"' in body
        assert 'data-writability="writable"' in body
        assert "Owned · writable" in body

    def test_a_followed_playlist_says_followed_and_read_only(self) -> None:
        client = build_client(service=StubPlaylist(_detail(ownership="followed")))
        body = client.get("/playlist/7").text
        assert 'data-ownership="followed"' in body
        assert 'data-writability="read-only"' in body
        assert "Followed" in body
        assert "curated by someone else" in body

    def test_the_header_carries_owner_count_duration_and_the_added_window(self) -> None:
        body = build_client().get("/playlist/7").text
        assert re.search(r'data-testid="playlist-owner">willexmen', body)
        assert re.search(r'data-testid="playlist-header-tracks">3<', body)
        assert re.search(r'data-testid="playlist-first-added">\d{4}-\d{2}-\d{2}<', body)
        assert re.search(r'data-testid="playlist-last-added">\d{4}-\d{2}-\d{2}<', body)

    def test_the_total_duration_is_the_real_one_not_the_zeroed_column(self) -> None:
        """3,600,000 ms renders as "1 h 0 min" — a length, not the stored 0."""
        body = build_client().get("/playlist/7").text
        assert re.search(r'data-testid="playlist-total-duration">1 h 0 min<', body)
        assert pages.library_duration(0) == ""
        assert "unknown" not in re.search(
            r'data-testid="playlist-total-duration">([^<]*)<', body
        ).group(1)

    def test_a_playlist_with_no_addition_moments_says_unknown(self) -> None:
        detail = _detail()
        detail.first_added_at = None
        detail.last_added_at = None
        body = build_client(service=StubPlaylist(detail)).get("/playlist/7").text
        assert re.search(r'data-testid="playlist-first-added">—<', body)
        assert re.search(r'data-testid="playlist-last-added">—<', body)

    def test_the_feature_averages_state_what_they_cover(self) -> None:
        body = build_client().get("/playlist/7").text
        assert "Average features" in body
        assert re.search(
            r'data-testid="playlist-feature-coverage">over 2 of 3 tracks', body
        )
        assert re.search(r'data-testid="playlist-feature">0\.87<', body)
        assert re.search(r'data-testid="playlist-feature-tempo">139\.7<', body)

    def test_a_playlist_with_no_feature_rows_omits_the_section(self) -> None:
        detail = _detail()
        detail.feature_averages = None
        body = build_client(service=StubPlaylist(detail)).get("/playlist/7").text
        assert "Average features" not in body


class TestTheTrackList:
    """The ordered rows and the dual-action row (B-6)."""

    def test_every_row_renders_the_shared_dual_action_row(self) -> None:
        body = build_client().get("/playlist/7").text
        assert body.count("data-track-actions") == 2
        assert body.count('data-track-action="spotify"') == 2
        assert body.count('data-track-action="context"') == 2
        # *Open context* is the track page wherever a track id is known.
        assert 'href="/track/500"' in body
        assert 'href="/track/501"' in body
        assert f'href="https://open.spotify.com/track/{_track_spotify_id(0)}"' in body
        # One Save button + one Open-on-Spotify link per row.
        assert body.count('data-spotify-uri="spotify:track:') == 4

    def test_a_row_with_a_synthetic_id_falls_back_to_spotify_search(self) -> None:
        """KI-027: a ``local:`` identity has no page to open, only a search."""
        row = _row(0, "Imported Only")
        row.spotify_id = None
        row.spotify_uri = "local:track:9f3"
        body = (
            build_client(service=StubPlaylist(_detail(rows=[row])))
            .get("/playlist/7")
            .text
        )
        assert (
            'href="https://open.spotify.com/search/Imported%20Only%20Dark%20Tranquillity"'
            in body
        )
        assert "data-spotify-uri" not in re.search(
            r'<a class="[^"]*ui-track-action-spotify[^"]*"[^>]*>', body
        ).group(0)

    def test_the_rows_are_in_the_playlist_s_order_with_the_position_shown(self) -> None:
        body = build_client().get("/playlist/7").text
        positions = re.findall(r'data-testid="playlist-row-position"[^>]*>(\d+)<', body)
        assert positions == ["0", "1"]
        assert body.index("Alpha Track") < body.index("Beta Track")

    def test_every_row_shows_a_real_duration(self) -> None:
        body = build_client().get("/playlist/7").text
        durations = re.findall(
            r'data-testid="playlist-row-duration"[^>]*>([^<]+)<', body
        )
        assert durations == ["3:45", "3:45"]
        assert pages.track_duration(225_000) == "3:45"
        assert pages.track_duration(None) == ""

    def test_a_row_with_no_duration_renders_no_claim(self) -> None:
        detail = _detail(rows=[_row(0, "Unknown length", duration_ms=None)])
        body = build_client(service=StubPlaylist(detail)).get("/playlist/7").text
        assert 'data-testid="playlist-row-duration"' not in body
        # No clock element anywhere — "0:00" would be a length it does not have.
        assert not re.search(r">\d{1,2}:\d{2}<", body)
        assert pages.track_duration(0) == ""

    def test_the_rows_carry_the_genre_and_the_addition_phrase(self) -> None:
        body = build_client().get("/playlist/7").text
        assert 'data-testid="playlist-row-genre"' in body
        assert re.search(
            r'data-testid="playlist-row-added"[^>]*>added 30 days ago<', body
        )


class TestThePaging:
    """The list pages by cursor, and the page says which page it is showing."""

    def test_a_full_page_offers_the_cursor_it_produced(self) -> None:
        cursor = encode_playlist_cursor(1, 1001)
        body = (
            build_client(service=StubPlaylist(_detail(next_cursor=cursor)))
            .get("/playlist/7")
            .text
        )
        assert 'hx-get="/playlist/7/rows?cursor=' in body
        assert cursor in body
        assert "Load more tracks" in body
        assert 'hx-target="#playlist-more"' in body

    def test_the_last_page_says_it_is_the_last(self) -> None:
        body = build_client().get("/playlist/7").text
        assert "Load more tracks" not in body
        assert "That is every track in this playlist." in body

    def test_the_fragment_renders_only_the_rows_and_forwards_the_cursor(self) -> None:
        cursor = encode_playlist_cursor(9, 1009)
        stub = StubPlaylist(_detail(next_cursor=None, rows=[_row(9, "Later")]))
        body = (
            build_client(service=stub)
            .get(f"/playlist/7/rows?cursor={cursor}&limit=2")
            .text
        )
        assert "<html" not in body.lower()
        assert "data-playlist-row" in body
        assert "Later" in body
        assert stub.calls == [{"playlist_id": 7, "limit": 2, "cursor": cursor}]

    def test_a_page_size_beyond_the_ceiling_is_refused(self) -> None:
        response = build_client().get(
            f"/playlist/7?limit={PLAYLIST_TRACKS_LIMIT_MAX + 1}"
        )
        assert response.status_code == 422


class TestTheEmptyAndDegradedStates:
    """Three different absences, three different answers."""

    def test_a_playlist_with_no_tracks_renders_the_empty_state(self) -> None:
        detail = _detail(rows=[], track_count=0)
        body = build_client(service=StubPlaylist(detail)).get("/playlist/7").text
        assert 'data-testid="playlist-empty"' in body
        assert "No tracks to show" in body

    def test_a_playlist_that_does_not_exist_is_a_404(self) -> None:
        response = build_client(service=StubPlaylist(None)).get("/playlist/987654")
        assert response.status_code == 404
        assert "No such playlist" in response.text

    def test_an_unreachable_database_renders_the_degraded_banner(self) -> None:
        response = build_client(
            db_available=False, service=StubPlaylist(_detail())
        ).get("/playlist/7")
        assert response.status_code == 200
        assert "Database unavailable" in response.text
        assert 'data-testid="playlist-ownership"' not in response.text

    def test_a_failed_read_is_not_a_404(self) -> None:
        """A database that could not be read is not proof the playlist is gone."""
        stub = StubPlaylist(error=RuntimeError("connection reset"))
        response = build_client(service=stub).get("/playlist/7")
        assert response.status_code == 200
        assert "Database unavailable" in response.text
        assert "No such playlist" not in response.text

    def test_the_fragment_of_a_failed_read_is_not_a_404_either(self) -> None:
        stub = StubPlaylist(error=RuntimeError("connection reset"))
        response = build_client(service=stub).get("/playlist/7/rows")
        assert response.status_code == 200
        assert "could not be read" in response.text

    def test_the_fragment_of_a_missing_playlist_is_a_404(self) -> None:
        response = build_client(service=StubPlaylist(None)).get("/playlist/987654/rows")
        assert response.status_code == 404


class TestTheWiring:
    """The page exists in the web tree and the library reaches it."""

    def test_the_templates_are_part_of_the_web_tree(self) -> None:
        assert TEMPLATE.is_file()
        assert ROWS_PARTIAL.is_file()

    def test_the_page_is_not_in_the_json_schema(self) -> None:
        route = next(
            route
            for route in pages.router.routes
            if getattr(route, "path", None) == "/playlist/{playlist_id}"
            and "GET" in route.methods
        )
        assert route.include_in_schema is False

    def test_a_library_card_names_the_playlist_detail_it_opens(self) -> None:
        """D-1 deferred the in-app link to D-2; the card's name is where it lands."""
        from spotify_ai.analytics.schemas import (
            LibraryCounts,
            LibraryGrid,
            LibraryPlaylist,
        )

        class StubLibrary:
            async def library_grid(self, **kw: Any) -> LibraryGrid:
                return LibraryGrid(
                    cards=[
                        LibraryPlaylist(id=4, name="A playlist", ownership="owned"),
                        LibraryPlaylist(
                            id=5,
                            name="A followed one",
                            ownership="followed",
                            spotify_url="https://open.spotify.com/playlist/xyz",
                        ),
                    ],
                    counts=LibraryCounts(total=2, owned=1, followed=1),
                )

        app = FastAPI()
        app.state.db_available = True
        app.include_router(pages.router)
        app.dependency_overrides[pages.get_service] = lambda: StubLibrary()
        body = TestClient(app, raise_server_exceptions=False).get("/library").text
        assert 'href="/playlist/4"' in body
        assert 'href="/playlist/5"' in body
        # The external destination is still offered, only demoted to the meta line:
        # one card carries a real id, and it keeps its cover tap and its meta link.
        assert body.count("https://open.spotify.com/playlist/") == 2


# ---------------------------------------------------------------------------
# 4. The page against the real database
# ---------------------------------------------------------------------------


def _live(call: Callable[[AnalyticsService, Any], Awaitable[Any]]) -> Any:
    """Run *call* against the real database on an event loop of its own."""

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
        pytest.skip(f"the campaign's database is unreachable: {exc}")


def _live_app_client() -> TestClient:
    """A client whose service is bound to the real database, per request."""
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
    app.dependency_overrides[get_db] = _session
    return TestClient(app, raise_server_exceptions=False)


async def _a_playlist_with_tracks(service: AnalyticsService, session: Any) -> int:
    """The smallest real playlist id that has at least one track."""
    row = (
        await session.execute(
            text(
                """
                SELECT pt.playlist_id
                FROM playlist_tracks pt
                JOIN tracks t ON t.id = pt.track_id
                GROUP BY pt.playlist_id
                ORDER BY count(*) ASC, pt.playlist_id ASC
                LIMIT 1
                """
            )
        )
    ).first()
    if row is None:
        pytest.skip("the database has no playlist tracks")
    return int(row[0])


@pytest.mark.live
class TestLiveDatabase:
    """D-2's three clauses, measured against the campaign's own data."""

    def test_the_total_duration_is_summed_from_the_tracks_not_the_stored_zero(
        self,
    ) -> None:
        """The stored column is 0; the header must still carry a real length."""

        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            playlist_id = await _a_playlist_with_tracks(service, session)
            detail = await service.playlist_detail(playlist_id)
            independent = (
                await session.execute(
                    text(
                        """
                        SELECT COALESCE(sum(t.duration_ms), 0), count(*),
                               count(*) FILTER (WHERE pt.added_at IS NOT NULL)
                        FROM playlist_tracks pt JOIN tracks t ON t.id = pt.track_id
                        WHERE pt.playlist_id = :pid
                        """
                    ),
                    {"pid": playlist_id},
                )
            ).one()
            stored = (
                await session.execute(
                    text(
                        "SELECT total_duration_ms FROM user_playlists WHERE id = :pid"
                    ),
                    {"pid": playlist_id},
                )
            ).scalar_one()
            return {
                "derived": detail.total_duration_ms,
                "independent": int(independent[0]),
                "count": detail.track_count,
                "count_independent": int(independent[1]),
                "stored": int(stored or 0),
                "detail": detail,
            }

        result = _live(check)
        # Real durations: derived from the rows, equal to an independent sum.
        assert result["derived"] == result["independent"]
        assert result["derived"] > 0
        # The stored column is the zeroed one D-2 has to work around.
        assert result["stored"] == 0
        # The count and the pages use the same join, so they agree.
        assert result["count"] == result["count_independent"]
        # The header states an owner (or honestly has none) and a window.
        assert result["detail"].ownership in ("owned", "followed")
        assert result["detail"].owner is None or isinstance(result["detail"].owner, str)

    def test_the_header_ownership_is_the_classification_the_grid_shows(self) -> None:
        """The header and the grid must not call one playlist two things."""

        async def check(
            service: AnalyticsService, session: Any
        ) -> list[tuple[int, str, str]]:
            grid = await service.library_grid(ownership="all")
            mismatches = []
            for card in grid.cards[:8]:
                detail = await service.playlist_detail(card.id, limit=1)
                assert detail is not None
                if detail.ownership != card.ownership:
                    mismatches.append((card.id, card.ownership, detail.ownership))
            return mismatches

        assert _live(check) == []

    def test_paging_walks_the_whole_playlist_once_and_in_order(self) -> None:
        """Keyset paging: every row once, positions non-decreasing, no gaps."""

        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            row = (
                await session.execute(
                    text(
                        """
                        SELECT playlist_id FROM playlist_tracks
                        GROUP BY playlist_id
                        HAVING count(*) BETWEEN 120 AND 400
                        ORDER BY playlist_id LIMIT 1
                        """
                    )
                )
            ).first()
            if row is None:
                pytest.skip("no playlist with 120-400 tracks to page")
            playlist_id = int(row[0])

            positions: list[int] = []
            row_ids: list[int] = []
            cursor: str | None = None
            pages = 0
            while True:
                page = await service.playlist_detail(
                    playlist_id, limit=97, cursor=cursor
                )
                assert page is not None
                pages += 1
                positions.extend(r.position for r in page.rows)
                row_ids.extend(r.playlist_track_id for r in page.rows)
                cursor = page.next_cursor
                if cursor is None:
                    break
                assert pages < 50, "paging did not terminate"
            total = (
                await session.execute(
                    text(
                        """
                        SELECT count(*) FROM playlist_tracks pt
                        JOIN tracks t ON t.id = pt.track_id
                        WHERE pt.playlist_id = :pid
                        """
                    ),
                    {"pid": playlist_id},
                )
            ).scalar_one()
            return {
                "pages": pages,
                "rows": len(row_ids),
                "unique": len(set(row_ids)),
                "positions": positions,
                "expected": int(total),
            }

        result = _live(check)
        assert result["pages"] >= 2, "the sample must need more than one page"
        assert result["rows"] == result["expected"]
        assert result["unique"] == result["rows"], "a row was delivered twice"
        assert result["positions"] == sorted(result["positions"]), (
            "not in playlist order"
        )

    def test_a_cursor_past_the_end_yields_no_rows_rather_than_a_loop(self) -> None:
        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            playlist_id = await _a_playlist_with_tracks(service, session)
            last_position = (
                await session.execute(
                    text(
                        "SELECT max(position) FROM playlist_tracks WHERE playlist_id = :pid"
                    ),
                    {"pid": playlist_id},
                )
            ).scalar_one()
            beyond = encode_playlist_cursor(int(last_position) + 10_000, 0)
            page = await service.playlist_detail(playlist_id, limit=5, cursor=beyond)
            assert page is not None
            return {"rows": len(page.rows), "next": page.next_cursor}

        result = _live(check)
        assert result["rows"] == 0
        assert result["next"] is None

    def test_the_rendered_page_shows_real_durations_and_the_dual_action_row(
        self,
    ) -> None:
        """The whole thing through the app the owner uses, against the real DB."""

        async def pick(service: AnalyticsService, session: Any) -> int:
            return await _a_playlist_with_tracks(service, session)

        playlist_id = _live(pick)
        client = _live_app_client()
        response = client.get(f"/playlist/{playlist_id}?limit=3")
        assert response.status_code == 200, response.text
        body = response.text
        assert 'data-testid="playlist-name"' in body
        assert re.search(r'data-ownership="(owned|followed)"', body)
        assert re.search(r'data-writability="(writable|read-only)"', body)
        # Real durations, from playlist_tracks: the header states a length.
        assert not re.search(r'data-testid="playlist-total-duration">unknown<', body)
        # Every rendered row carries the shared dual-action row.
        rows = re.findall(r"data-playlist-row\b", body)
        assert len(rows) == body.count("data-track-actions")
        assert len(rows) >= 1

    def test_a_playlist_that_is_not_there_is_a_404_from_the_real_app(self) -> None:
        client = _live_app_client()
        response = client.get("/playlist/99999999")
        assert response.status_code == 404
        assert "No such playlist" in response.text
