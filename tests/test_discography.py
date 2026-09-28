"""E-3 · the artist discography: the list, its marks, its order and its gaps.

Roadmap acceptance (verbatim): *"The list comes from our own ``tracks``/``albums``
tables, not from N API calls; owned/played/liked state is marked per row;
ordering is by ``release_date`` with a documented tie-break; coverage gaps
(missing catalog) are stated, not hidden"*.

One class per clause, plus the states the page must not confuse:

* ``TestTheStatement`` — the SQL: every row and every mark comes from one of our
  own tables, the two orderings are implemented as one rule, and the limit is a
  real ceiling;
* ``TestTheOrderingRule`` — the sentence the page renders is a reading of the
  ``ORDER BY`` the statement used, and the branch this catalogue is *not* on is
  stated rather than hidden;
* ``TestTheMarksVocabulary`` / ``TestTheCoverageSentences`` — the words, so the
  labels and the gap statements have one home;
* ``TestThePickerPage`` / ``TestTheDiscographyPage`` — the rendered screens from
  a stubbed service (no database): the marks per row, the coverage sentences,
  the preview that creates nothing, and the three absences;
* ``TestTheGrouping`` — a property: grouping ordered rows into albums loses,
  duplicates and reorders nothing;
* ``TestLiveDatabase`` — all four clauses against the campaign's database,
  including the measured fact that no ``release_date`` column exists, so the
  fallback branch really is the live one.
"""

import asyncio
import html
import re
from datetime import UTC, datetime, timedelta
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

from spotify_ai.analytics.schemas import (
    Discography,
    DiscographyAlbum,
    DiscographyArtistChoice,
    DiscographyCoverage,
    DiscographyPlaylist,
    DiscographyPlaylistEntry,
    DiscographyTrackRow,
)
from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.db.queries import (
    ALBUM_RELEASE_DATE_AVAILABLE,
    DISCOGRAPHY_ARTIST_LIMIT_MAX,
    DISCOGRAPHY_ORDER_CATALOGUE,
    DISCOGRAPHY_ORDER_WITH_RELEASE_DATE,
    DISCOGRAPHY_TRACKS_LIMIT_DEFAULT,
    DISCOGRAPHY_TRACKS_LIMIT_MAX,
    discography_artists,
    discography_header,
    discography_order_clause,
    discography_order_keys,
    discography_tracks,
)
from spotify_ai.db.session import get_db
from spotify_ai.web import discography as copy
from spotify_ai.web import pages
from spotify_ai.web.discovery import entry_point

NOW = datetime(2026, 9, 28, 12, 0, tzinfo=UTC)
PICKER_PATH = "/discover/discography"


@pytest.fixture(autouse=True)
def _leave_the_telemetry_counters_as_found() -> Any:
    """Put the process-wide telemetry back after every test in this module.

    ``AnalyticsService._fetch_all`` records each query in ``global_telemetry``,
    and ``tests/test_analytics_service.py::TestTelemetryRecording`` asserts that
    nothing slow was recorded before it runs.  Same guard D-2's module uses.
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


def _sql(stmt: Any) -> str:
    """The statement's text with its whitespace collapsed."""
    return re.sub(r"\s+", " ", str(stmt))


# ---------------------------------------------------------------------------
# 1. The statements — clause one ("from our own tables, not from N API calls")
# ---------------------------------------------------------------------------


class TestTheStatement:
    """Every list, mark and count comes from one of our own tables."""

    def test_the_row_statement_reads_our_own_tables(self) -> None:
        sql = _sql(discography_tracks(7))
        assert "FROM tracks t" in sql
        assert "LEFT JOIN albums al ON al.id = t.album_id" in sql

    def test_each_mark_is_a_different_table_s_fact(self) -> None:
        sql = _sql(discography_tracks(7))
        assert "LEFT JOIN saved_tracks st ON st.track_id = t.id" in sql  # liked
        assert "LEFT JOIN owned_tracks ot ON ot.track_id = t.id" in sql  # owned
        assert "FROM listening_history lh" in sql  # played
        assert "LEFT JOIN saved_albums sa ON sa.album_id = t.album_id" in sql

    def test_owned_is_the_classification_the_library_and_playlist_pages_use(
        self,
    ) -> None:
        """One definition of "owned" across D-1, D-2 and here — the shared CTEs."""
        sql = _sql(discography_tracks(7))
        assert "followed_playlists AS (" in sql
        assert "LEFT JOIN followed_playlists f ON f.playlist_id = pt.playlist_id" in sql

    def test_no_statement_in_the_item_reaches_a_spotify_endpoint(self) -> None:
        """ "not from N API calls" as a property of the SQL, not a promise."""
        for stmt in (
            discography_artists(),
            discography_artists(query="a"),
            discography_header(7),
            discography_tracks(7),
            discography_tracks(7, has_release_date=True),
        ):
            sql = _sql(stmt).lower()
            assert "http" not in sql, sql
            assert "open.spotify.com" not in sql, sql

    def test_the_ordering_is_one_rule_with_two_branches(self) -> None:
        """The documented pair, and the full rule it is the tail of."""
        assert discography_order_keys(False) == DISCOGRAPHY_ORDER_CATALOGUE
        assert discography_order_keys(True) == DISCOGRAPHY_ORDER_WITH_RELEASE_DATE
        # The fallback is the full rule with the key we do not have dropped —
        # so the tie-break cannot drift between the two branches.
        assert DISCOGRAPHY_ORDER_WITH_RELEASE_DATE[1:] == DISCOGRAPHY_ORDER_CATALOGUE

    def test_the_documented_tie_break_is_what_the_statement_orders_by(self) -> None:
        sql = _sql(discography_tracks(7))
        assert f"ORDER BY {discography_order_clause(False)}" in sql
        assert "al.name ASC, t.id ASC" in sql

    def test_the_release_date_key_leads_when_it_can(self) -> None:
        """Implemented for the day the column exists — oldest first, undated last."""
        assert (
            DISCOGRAPHY_ORDER_WITH_RELEASE_DATE[0] == "al.release_date ASC NULLS LAST"
        )
        sql = _sql(discography_tracks(7, has_release_date=True))
        assert "ORDER BY al.release_date ASC NULLS LAST, al.name ASC, t.id ASC" in sql

    def test_the_catalogue_this_item_was_built_against_has_no_release_dates(
        self,
    ) -> None:
        """The flag and the branch it selects are the same statement."""
        assert ALBUM_RELEASE_DATE_AVAILABLE is False
        assert discography_order_clause() == discography_order_clause(False)

    def test_the_pre_limit_count_travels_on_the_row(self) -> None:
        """A truncation can be stated without a second count."""
        assert "count(*) OVER () AS total_tracks" in _sql(discography_tracks(7))

    def test_the_limit_is_a_ceiling_not_a_hint(self) -> None:
        assert (
            discography_tracks(7, limit=10**9).compile().params["limit"]
            == DISCOGRAPHY_TRACKS_LIMIT_MAX
        )
        assert discography_tracks(7, limit=0).compile().params["limit"] == 1
        assert (
            discography_artists(limit=10**6).compile().params["limit"]
            == DISCOGRAPHY_ARTIST_LIMIT_MAX
        )
        assert DISCOGRAPHY_TRACKS_LIMIT_DEFAULT <= DISCOGRAPHY_TRACKS_LIMIT_MAX

    def test_the_picker_offers_only_artists_we_hold_a_track_for(self) -> None:
        sql = _sql(discography_artists())
        assert "JOIN catalogue cat ON cat.artist_id = a.id" in sql
        assert "ORDER BY COALESCE(heard.plays, 0) DESC, a.name ASC, a.id ASC" in sql

    def test_the_name_filter_is_escaped_like_every_other_like(self) -> None:
        """A typed ``%`` or ``_`` means itself, and the ESCAPE clause is declared."""
        stmt = discography_artists(query="100%_real")
        assert stmt.compile().params["pattern"] == "%100\\%\\_real%"
        assert "ESCAPE '\\'" in _sql(stmt)
        assert discography_artists(query="   ").compile().params.get("pattern") is None
        assert discography_artists().compile().params.get("pattern") is None


# ---------------------------------------------------------------------------
# 2. The ordering rule and its words — clause three
# ---------------------------------------------------------------------------


class TestTheOrderingRule:
    def test_the_sentence_names_the_keys_the_statement_used(self) -> None:
        for flag in (False, True):
            sentence = copy.order_description(flag)
            words = [copy._ORDER_KEY_WORDS[key] for key in discography_order_keys(flag)]
            assert sentence == ", then ".join(words)
            for word in words:
                assert word in sentence

    def test_the_two_branches_describe_different_orders(self) -> None:
        assert "release date" in copy.order_description(True)
        assert "release date" not in copy.order_description(False)
        assert "album name" in copy.order_description(False)

    def test_a_key_without_words_raises_rather_than_being_dropped(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A silently shorter sentence would describe an order we are not using."""
        monkeypatch.setattr(copy, "_ORDER_KEY_WORDS", {})
        with pytest.raises(KeyError):
            copy.order_description(False)

    def test_the_fallback_reason_states_the_missing_column(self) -> None:
        assert "release_date" in copy.ORDER_FALLBACK_REASON
        assert "no table" in copy.ORDER_FALLBACK_REASON

    def test_the_rule_this_render_is_on_is_the_catalogue_s(self) -> None:
        assert copy.order_description() == copy.order_description(
            ALBUM_RELEASE_DATE_AVAILABLE
        )


class TestTheMarksVocabulary:
    def test_the_three_marks_are_named_and_defined(self) -> None:
        assert [key for key, _, _ in copy.MARKS] == ["owned", "liked", "played"]

    def test_the_keyed_vocabulary_is_derived_from_the_tuple(self) -> None:
        assert copy.MARK_LABELS == {key: label for key, label, _ in copy.MARKS}
        assert copy.MARK_DEFINITIONS == {
            key: definition for key, _, definition in copy.MARKS
        }

    def test_each_definition_names_where_its_fact_comes_from(self) -> None:
        assert "playlist" in copy.MARK_DEFINITIONS["owned"]
        assert "Liked Songs" in copy.MARK_DEFINITIONS["liked"]
        assert "listened" in copy.MARK_DEFINITIONS["played"]


class TestTheCoverageSentences:
    def test_the_catalogue_gap_names_the_artist_s_own_numbers(self) -> None:
        sentence = copy.catalogue_gap(tracks=117, albums=22)
        assert "22 albums" in sentence
        assert "117 tracks" in sentence
        assert "cannot appear" in sentence

    def test_the_catalogue_gap_agrees_with_its_numbers(self) -> None:
        assert "1 album we have at least one" in copy.catalogue_gap(tracks=9, albums=1)
        assert "1 albums" not in copy.catalogue_gap(tracks=9, albums=1)
        assert "1 track" in copy.catalogue_gap(tracks=1, albums=1)
        assert "1 tracks" not in copy.catalogue_gap(tracks=1, albums=1)

    def test_an_empty_catalogue_has_its_own_sentence(self) -> None:
        sentence = copy.catalogue_gap(tracks=0, albums=0)
        assert "no track" in sentence
        assert "no API calls" in sentence

    def test_the_truncation_states_both_numbers(self) -> None:
        sentence = copy.truncated_gap(listed=5, tracks=117)
        assert "first 5" in sentence
        assert "117" in sentence

    def test_the_spotify_gap_is_two_different_sentences(self) -> None:
        assert "All 4 tracks" in copy.spotify_id_gap(listed=4, with_spotify_id=4)
        partial = copy.spotify_id_gap(listed=4, with_spotify_id=3)
        assert "1 of the 4" in partial
        assert "3 of 4" in partial

    def test_the_playlist_gate_says_who_writes_it_and_that_nothing_was(self) -> None:
        assert "D-3" in copy.PLAYLIST_GATE
        assert "D-9" in copy.PLAYLIST_GATE
        assert "nothing has been created" in copy.PLAYLIST_GATE

    def test_the_scope_sentence_says_no_endpoint_is_called(self) -> None:
        assert "no Spotify endpoint" in copy.COVERAGE_SCOPE


# ---------------------------------------------------------------------------
# 3. The rendered pages (stubbed service — no database)
# ---------------------------------------------------------------------------


def _row(
    track_id: int,
    *,
    name: str = "Alpha",
    album_id: int | None = 1,
    album_name: str | None = "First Album",
    owned: bool = True,
    liked: bool = False,
    plays: int = 0,
    has_features: bool = True,
    no_spotify: bool = False,
    duration_ms: int | None = 200_000,
) -> DiscographyTrackRow:
    """One row of a discography.

    ``no_spotify=True`` gives the row the import's synthetic identity
    (``local:track:``, KI-027) instead of a real ``spotify:track:`` URI — the
    case the preview has to leave out and name.
    """
    spotify_id = None if no_spotify else f"{track_id:022d}"
    uri = (
        f"local:track:{track_id:016x}" if no_spotify else f"spotify:track:{spotify_id}"
    )
    return DiscographyTrackRow(
        track_id=track_id,
        name=name,
        artist_name="Dark Tranquillity",
        album_id=album_id,
        album_name=album_name,
        album_spotify_uri=f"local:album:{track_id:016x}",
        album_saved=album_id == 2,
        spotify_id=spotify_id,
        spotify_uri=uri,
        duration_ms=duration_ms,
        liked=liked,
        owned=owned,
        plays=plays,
        first_played_at=NOW - timedelta(days=30) if plays else None,
        last_played_at=NOW - timedelta(days=1) if plays else None,
        has_features=has_features,
    )


def _discography(
    *,
    rows: list[DiscographyTrackRow] | None = None,
    tracks: int = 3,
    albums: int = 2,
    limit: int = DISCOGRAPHY_TRACKS_LIMIT_DEFAULT,
    playlist: DiscographyPlaylist | None = None,
) -> Discography:
    rows = (
        rows
        if rows is not None
        else [
            _row(1, name="Alpha", album_id=1, album_name="First Album", plays=4),
            _row(2, name="Beta", album_id=1, album_name="First Album", liked=True),
            _row(3, name="Gamma", album_id=2, album_name="Second Album", plays=0),
        ]
    )
    entries = [
        DiscographyPlaylistEntry(
            position=position,
            track_id=row.track_id,
            name=row.name,
            artist_name=row.artist_name,
            spotify_id=row.spotify_id or "",
            spotify_uri=row.spotify_uri or "",
            duration_ms=row.duration_ms,
        )
        for position, row in enumerate([row for row in rows if row.spotify_id], start=1)
    ]
    albums_map: dict[int | None, list[DiscographyTrackRow]] = {}
    for row in rows:
        albums_map.setdefault(row.album_id, []).append(row)
    album_groups = [
        DiscographyAlbum(
            album_id=album_id,
            name=group[0].album_name,
            spotify_url=None,
            saved=group[0].album_saved,
            rows=group,
        )
        for album_id, group in albums_map.items()
    ]
    return Discography(
        artist_id=13825,
        name="BROCKHAMPTON",
        genres=["hip hop", "trap"],
        spotify_id="1Bl6wpkWCQ4KVgnASpvzzA",
        spotify_url="https://open.spotify.com/artist/1Bl6wpkWCQ4KVgnASpvzzA",
        first_played_at=NOW - timedelta(days=3000),
        last_played_at=NOW - timedelta(days=70),
        albums=album_groups,
        rows=rows,
        coverage=DiscographyCoverage(
            tracks=tracks,
            albums=albums,
            tracks_without_album=0,
            plays=sum(row.plays for row in rows),
            duration_ms=sum(row.duration_ms or 0 for row in rows),
            listed_tracks=len(rows),
            truncated=limit < tracks,
            release_date_available=ALBUM_RELEASE_DATE_AVAILABLE,
            order_keys=discography_order_keys(ALBUM_RELEASE_DATE_AVAILABLE),
            liked=sum(1 for row in rows if row.liked),
            owned=sum(1 for row in rows if row.owned),
            played=sum(1 for row in rows if row.played),
            with_features=sum(1 for row in rows if row.has_features),
            with_spotify_id=sum(1 for row in rows if row.spotify_id),
            albums_saved=sum(1 for group in album_groups if group.saved),
        ),
        playlist=playlist
        or DiscographyPlaylist(
            entries=entries,
            omitted=[row.name for row in rows if not row.spotify_id],
            total_duration_ms=sum(entry.duration_ms or 0 for entry in entries),
        ),
        limit=limit,
    )


class StubDiscography:
    """A service whose discography is the caller's own model, and nothing else."""

    def __init__(
        self,
        detail: Discography | None = None,
        *,
        artists: list[DiscographyArtistChoice] | None = None,
        error: Exception | None = None,
    ) -> None:
        self.detail = detail
        self.artists = artists if artists is not None else [_artist()]
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def discography_artists(
        self, query: str | None = None, limit: int = 20
    ) -> list[DiscographyArtistChoice]:
        self.calls.append({"call": "artists", "query": query, "limit": limit})
        if self.error is not None:
            raise self.error
        return self.artists

    async def discography(
        self, artist_id: int, limit: int = DISCOGRAPHY_TRACKS_LIMIT_DEFAULT
    ) -> Discography | None:
        self.calls.append(
            {"call": "discography", "artist_id": artist_id, "limit": limit}
        )
        if self.error is not None:
            raise self.error
        return self.detail


def _artist(**kw: Any) -> DiscographyArtistChoice:
    return DiscographyArtistChoice(
        artist_id=kw.get("artist_id", 13825),
        name=kw.get("name", "BROCKHAMPTON"),
        genres=kw.get("genres", ["hip hop"]),
        spotify_id=kw.get("spotify_id", "1Bl6wpkWCQ4KVgnASpvzzA"),
        track_count=kw.get("track_count", 117),
        album_count=kw.get("album_count", 22),
        plays=kw.get("plays", 2796),
        last_played_at=kw.get("last_played_at", NOW),
    )


def build_client(*, db_available: bool = True, service: Any = None) -> TestClient:
    """Minimal app carrying only the pages router, with the service stubbed."""
    app = FastAPI()
    app.state.db_available = db_available
    app.include_router(pages.router)
    app.dependency_overrides[pages.get_service] = lambda: (
        service or StubDiscography(_discography())
    )
    return TestClient(app, raise_server_exceptions=False)


def _form_tags(body: str) -> list[str]:
    """Every ``<form …>`` opening tag on the page, in order."""
    return re.findall(r"<form[^>]*>", body)


def _posting_forms(body: str) -> list[str]:
    """The forms on the page that POST, with their actions lower-cased."""
    return [tag.lower() for tag in _form_tags(body) if 'method="post"' in tag.lower()]


def _plain(body: str) -> str:
    """*body* with entities resolved — Jinja escapes ``'`` as ``&#39;``."""
    return html.unescape(body)


def _attr(body: str, attribute: str, occurrence: int = 0) -> str:
    """The value of *attribute* on its ``occurrence``-th element, entities resolved."""
    values = re.findall(rf'{attribute}="([^"]*)"', body)
    assert len(values) > occurrence, (attribute, len(values))
    return html.unescape(values[occurrence])


class TestThePickerPage:
    def test_every_artist_row_carries_its_catalogue_size_and_plays(self) -> None:
        body = build_client().get(PICKER_PATH).text
        assert body.count("data-discography-artist-link") == 1
        assert re.search(r"data-discography-artist-tracks>117 tracks<", body)
        assert re.search(r"data-discography-artist-albums>22 albums<", body)
        assert re.search(r"data-discography-artist-plays>2796 plays<", body)

    def test_the_picker_names_the_item_the_order_and_the_scope(self) -> None:
        body = _plain(build_client().get(PICKER_PATH).text)
        entry = entry_point("discography")
        assert entry is not None
        assert entry.label in body
        assert entry.summary in body
        assert entry.item in body
        assert copy.order_description() in body
        assert copy.COVERAGE_SCOPE in body

    def test_the_search_is_a_get_form_carrying_the_term(self) -> None:
        body = build_client().get(f"{PICKER_PATH}?q=brock").text
        assert re.search(rf'<form[^>]+method="get"[^>]+action="{PICKER_PATH}"', body)
        assert 'name="q"' in body
        assert 'value="brock"' in body
        assert "data-discography-picker=" in body

    def test_a_term_with_no_hits_says_so_rather_than_showing_nothing(self) -> None:
        client = build_client(service=StubDiscography(_discography(), artists=[]))
        body = _plain(client.get(f"{PICKER_PATH}?q=nothing").text)
        assert "No artist's name matches" in body
        assert "Database unavailable" not in body

    def test_the_picker_writes_nothing(self) -> None:
        """No write affordance on the surface that owns the list (E-3).

        The shell carries its own POST forms (sign out); the rule is that this
        *surface* adds none — nothing here can change a playlist or a library.
        """
        body = build_client().get(PICKER_PATH).text
        assert _posting_forms(body), "the shell's own POST forms should still be here"
        assert all("discography" not in tag for tag in _posting_forms(body))
        assert re.search(rf'<form[^>]+action="{PICKER_PATH}"', body), (
            "the picker's own search form is a GET back to itself"
        )

    def test_a_picker_that_could_not_read_degrades_rather_than_lies(self) -> None:
        response = build_client(db_available=False).get(PICKER_PATH)
        assert response.status_code == 200
        assert "Database unavailable" in response.text
        assert "data-discography-picker" in response.text
        assert "No artists to list" in response.text


class TestTheDiscographyPage:
    def test_every_row_carries_its_three_marks(self) -> None:
        body = build_client().get(f"{PICKER_PATH}/13825").text
        rows = re.findall(
            r"<li class=\"ranked-item discography-track\"(.*?)</li>", body, re.S
        )
        assert len(rows) == 3
        assert 'data-owned="true"' in rows[0]
        assert 'data-liked="false"' in rows[0]
        assert 'data-played="true"' in rows[0]
        assert 'data-liked="true"' in rows[1]
        assert 'data-played="false"' in rows[2]

    def test_a_row_that_was_never_played_says_so_instead_of_zero(self) -> None:
        body = _plain(build_client().get(f"{PICKER_PATH}/13825").text)
        assert "never played here" in body
        assert "0 plays" not in body
        assert re.search(r'data-discography-mark="played"[^>]*>4 plays<', body)

    def test_the_positions_run_across_the_albums_not_within_them(self) -> None:
        body = build_client().get(f"{PICKER_PATH}/13825").text
        assert re.findall(r'data-discography-position="(\d+)"', body) == ["1", "2", "3"]

    def test_the_albums_are_the_headings_and_keep_the_statement_s_order(self) -> None:
        body = _plain(build_client().get(f"{PICKER_PATH}/13825").text)
        assert re.findall(r'data-discography-album-name="([^"]*)"', body) == [
            "First Album",
            "Second Album",
        ]
        assert re.search(
            r'data-discography-album-name="Second Album"[^>]*>Second Album<', body
        )
        assert "Saved album" in body  # the second album is in saved_albums

    def test_the_album_less_group_gets_a_heading_not_an_invented_name(self) -> None:
        detail = _discography(
            rows=[
                _row(1, album_id=None, album_name=None, owned=False),
                _row(2, album_id=1, album_name="First Album"),
            ],
        )
        body = _plain(
            build_client(service=StubDiscography(detail)).get(f"{PICKER_PATH}/1").text
        )
        assert copy.ALBUM_LESS_HEADING in body
        assert re.search(r'data-discography-album="none"', body)

    def test_the_order_is_printed_with_the_reason_it_is_that_one(self) -> None:
        body = _plain(build_client().get(f"{PICKER_PATH}/13825").text)
        assert f"Ordered by {copy.order_description()}." in body
        assert copy.ORDER_FALLBACK_REASON in body
        assert "release_date" in copy.ORDER_FALLBACK_REASON

    def test_the_coverage_block_states_the_exhaustive_counts(self) -> None:
        body = build_client().get(f"{PICKER_PATH}/13825").text
        assert re.search(r"data-discography-held-tracks>3<", body)
        assert re.search(r"data-discography-held-albums>2<", body)
        assert re.search(r"data-discography-held-plays>4<", body)
        assert re.search(
            r'data-discography-mark-count="liked">\s*1\s*of 3 listed', body
        )

    def test_the_coverage_block_states_every_gap_it_has(self) -> None:
        detail = _discography(
            rows=[
                _row(1, name="Alpha"),
                _row(2, name="Beta", no_spotify=True),
                _row(3, name="Gamma", has_features=False),
            ],
            tracks=3,
            limit=2,
        )
        detail.coverage.listed_tracks = 3
        detail.coverage.truncated = True
        detail.coverage.with_spotify_id = 2
        detail.coverage.with_features = 2
        detail.playlist.omitted = ["Beta"]
        body = _plain(
            build_client(service=StubDiscography(detail)).get(f"{PICKER_PATH}/1").text
        )
        assert copy.catalogue_gap(tracks=3, albums=2) in body
        assert copy.truncated_gap(listed=3, tracks=3) in body
        assert copy.spotify_id_gap(listed=3, with_spotify_id=2) in body
        assert copy.features_gap(listed=3, with_features=2) in body
        assert 'data-discography-gap-kind="truncated"' in body
        assert 'data-discography-gap-kind="spotify"' in body
        assert 'data-discography-gap-kind="features"' in body

    def test_a_capped_list_states_the_cap(self) -> None:
        """A short list says it is short rather than looking like the catalogue."""
        detail = _discography(limit=2, tracks=3)
        body = _plain(
            build_client(service=StubDiscography(detail))
            .get(f"{PICKER_PATH}/13825")
            .text
        )
        assert copy.truncated_gap(listed=3, tracks=3) in body
        assert 'data-discography-gap-kind="truncated"' in body

    def test_the_limit_travels_from_the_url_to_the_service(self) -> None:
        stub = StubDiscography(_discography())
        build_client(service=stub).get(f"{PICKER_PATH}/13825?limit=7")
        calls = [call for call in stub.calls if call["call"] == "discography"]
        assert calls == [{"call": "discography", "artist_id": 13825, "limit": 7}]

    def test_a_nonsense_limit_is_refused_rather_than_guessed(self) -> None:
        assert build_client().get(f"{PICKER_PATH}/13825?limit=0").status_code == 422
        assert build_client().get(f"{PICKER_PATH}/13825?limit=abc").status_code == 422
        assert build_client().get(f"{PICKER_PATH}/not-a-number").status_code == 422

    def test_the_playlist_card_is_a_preview_that_creates_nothing(self) -> None:
        body = _plain(build_client().get(f"{PICKER_PATH}/13825").text)
        assert copy.PLAYLIST_GATE in body
        assert re.search(r"data-discography-playlist-tracks>3<", body)
        assert (
            f"data-discography-playlist-name>{copy.playlist_name('BROCKHAMPTON')}"
            in body
        )
        assert "nothing has been created" in body
        assert all("discography" not in tag for tag in _posting_forms(body))

    def test_the_preview_names_the_tracks_no_playlist_could_take(self) -> None:
        detail = _discography(
            rows=[
                _row(1, name="Alpha"),
                _row(2, name="Beta", no_spotify=True, album_id=None, album_name=None),
            ]
        )
        body = _plain(
            build_client(service=StubDiscography(detail)).get(f"{PICKER_PATH}/1").text
        )
        assert re.search(r"data-discography-playlist-tracks>1<", body)
        assert re.search(r"1 track in the list carry no real Spotify id", body)
        assert "Beta" in body

    def test_each_row_offers_the_track_page_and_the_dual_action_row(self) -> None:
        body = build_client().get(f"{PICKER_PATH}/13825").text
        assert "ui-track-actions" in body
        assert 'href="/track/1"' in body

    def test_an_artist_we_hold_nothing_for_is_a_page_that_says_so(self) -> None:
        detail = _discography(rows=[], tracks=0, albums=0)
        response = build_client(service=StubDiscography(detail)).get(f"{PICKER_PATH}/1")
        body = _plain(response.text)
        assert response.status_code == 200
        assert "We hold no track by this artist" in body
        assert "data-discography-playlist" not in body
        assert "No tracks to order" in body

    def test_an_unknown_artist_is_a_404_and_not_an_empty_page(self) -> None:
        client = build_client(service=StubDiscography(None))
        response = client.get(f"{PICKER_PATH}/999999999")
        assert response.status_code == 404
        assert "No such artist" in response.text

    def test_a_database_that_could_not_be_read_is_not_a_404(self) -> None:
        """ "We could not look" and "it is not there" are different answers."""
        response = build_client(db_available=False).get(f"{PICKER_PATH}/13825")
        assert response.status_code == 200
        assert "Database unavailable" in response.text
        assert "No such artist" not in response.text

    def test_a_failed_read_degrades_instead_of_500ing(self) -> None:
        """ "We could not look" is not "it is not there": no 404 on a failed read."""
        client = build_client(
            service=StubDiscography(_discography(), error=RuntimeError("down"))
        )
        response = client.get(f"{PICKER_PATH}/13825")
        assert response.status_code == 200
        body = _plain(response.text)
        assert "The discography could not be read" in body
        assert "No such artist" not in body

    def test_the_page_states_which_order_the_render_was_produced_under(self) -> None:
        body = build_client().get(f"{PICKER_PATH}/13825").text
        assert re.search(r"data-discography-order>", body)
        assert "data-discography-order-fallback" in body


# ---------------------------------------------------------------------------
# 4. The grouping — a property, not an example
# ---------------------------------------------------------------------------


class TestTheGrouping:
    @settings(max_examples=50)
    @given(st.lists(st.integers(min_value=0, max_value=4), max_size=12))
    def test_grouping_gathers_an_album_without_losing_or_duplicating_a_row(
        self, albums: list[int]
    ) -> None:
        """The groups are the same rows, each album's rows in the input's order.

        The grouping is a *gather* by ``album_id``, ordered by first appearance.
        The statement orders the whole row set by the ordering rule, so in
        production an album's rows arrive consecutively — which the second half
        of this test pins: a contiguous input comes back in exactly its own
        order.
        """
        rows = [
            _row(100 + index, album_id=album, album_name=f"Album {album}")
            for index, album in enumerate(albums)
        ]
        groups = AnalyticsService._discography_albums(rows)
        flattened = [row for group in groups for row in group.rows]
        # Nothing lost, nothing duplicated.
        assert sorted(row.track_id for row in flattened) == sorted(
            row.track_id for row in rows
        )
        # Each group is that album's rows, in the order the input held them.
        for group in groups:
            assert group.rows == [row for row in rows if row.album_id == group.album_id]
        # The albums come out in first-appearance order, not re-sorted here.
        assert [group.album_id for group in groups] == list(
            dict.fromkeys(row.album_id for row in rows)
        )
        assert sum(group.track_count for group in groups) == len(rows)
        seen: set[int] = set()
        contiguous = True
        for index, album in enumerate(albums):
            if index and album != albums[index - 1] and album in seen:
                contiguous = False
                break
            seen.add(album)
        if contiguous:
            # A run of consecutive rows per album — the statement's own shape.
            assert flattened == rows

    def test_a_contiguous_row_set_comes_back_in_its_own_order(self) -> None:
        """What the ordered statement produces, unchanged — the real case."""
        rows = [
            _row(1, album_id=1, album_name="First"),
            _row(2, album_id=1, album_name="First"),
            _row(3, album_id=2, album_name="Second"),
            _row(4, album_id=None, album_name=None),
        ]
        groups = AnalyticsService._discography_albums(rows)
        assert [row.track_id for row in groups[0].rows] == [1, 2]
        assert [group.album_id for group in groups] == [1, 2, None]
        assert [row for group in groups for row in group.rows] == rows

    def test_an_empty_row_set_groups_to_nothing(self) -> None:
        assert AnalyticsService._discography_albums([]) == []

    def test_a_group_s_length_is_the_sum_of_its_tracks(self) -> None:
        rows = [_row(1, duration_ms=1000), _row(2, duration_ms=2000, album_id=1)]
        group = AnalyticsService._discography_albums(rows)[0]
        assert group.track_count == 2
        assert group.total_duration_ms == 3000


# ---------------------------------------------------------------------------
# 5. The four clauses against the real database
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


async def _a_rich_artist(session: Any) -> int:
    """The artist with the most tracks in our catalogue — the widest list there is."""
    row = (
        await session.execute(
            text(
                """
                SELECT t.artist_id
                FROM tracks t
                WHERE t.artist_id IS NOT NULL
                GROUP BY 1
                ORDER BY count(*) DESC, t.artist_id ASC
                LIMIT 1
                """
            )
        )
    ).first()
    if row is None:
        pytest.skip("the database holds no tracks with an artist")
    return int(row[0])


@pytest.mark.live
class TestLiveDatabase:
    """E-3's four clauses, measured against the campaign's own data."""

    def test_the_list_is_our_own_catalogue_for_a_real_artist(self) -> None:
        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            artist_id = await _a_rich_artist(session)
            detail = await service.discography(artist_id)
            independent = (
                await session.execute(
                    text(
                        """
                        SELECT count(*), count(DISTINCT t.album_id)
                        FROM tracks t WHERE t.artist_id = :aid
                        """
                    ),
                    {"aid": artist_id},
                )
            ).one()
            ids = {
                int(row[0])
                for row in (
                    await session.execute(
                        text("SELECT id FROM tracks WHERE artist_id = :aid"),
                        {"aid": artist_id},
                    )
                ).all()
            }
            return {
                "detail": detail,
                "tracks": int(independent[0]),
                "albums": int(independent[1]),
                "ids": ids,
            }

        result = _live(check)
        detail = result["detail"]
        assert detail is not None
        # The list is the artist's whole catalogue, from our tables, counted twice.
        assert detail.coverage.tracks == result["tracks"]
        assert detail.coverage.albums == result["albums"]
        assert detail.coverage.listed_tracks == result["tracks"]
        assert all(row.track_id in result["ids"] for row in detail.rows)
        # And the albums the page draws are the same albums.
        assert len(detail.albums) == result["albums"]
        assert sum(album.track_count for album in detail.albums) == result["tracks"]

    def test_every_mark_matches_the_row_s_own_table(self) -> None:
        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            artist_id = await _a_rich_artist(session)
            detail = await service.discography(artist_id)
            assert detail is not None
            played = {
                int(row[0])
                for row in (
                    await session.execute(
                        text(
                            """
                            SELECT DISTINCT lh.track_id
                            FROM listening_history lh
                            JOIN tracks t ON t.id = lh.track_id
                            WHERE t.artist_id = :aid
                            """
                        ),
                        {"aid": artist_id},
                    )
                ).all()
            }
            liked = {
                int(row[0])
                for row in (
                    await session.execute(
                        text(
                            """
                            SELECT st.track_id FROM saved_tracks st
                            JOIN tracks t ON t.id = st.track_id
                            WHERE t.artist_id = :aid
                            """
                        ),
                        {"aid": artist_id},
                    )
                ).all()
            }
            in_a_playlist = {
                int(row[0])
                for row in (
                    await session.execute(
                        text(
                            """
                            SELECT DISTINCT pt.track_id FROM playlist_tracks pt
                            JOIN tracks t ON t.id = pt.track_id
                            WHERE t.artist_id = :aid AND pt.track_id IS NOT NULL
                            """
                        ),
                        {"aid": artist_id},
                    )
                ).all()
            }
            return {
                "detail": detail,
                "played": played,
                "liked": liked,
                "in_a_playlist": in_a_playlist,
            }

        result = _live(check)
        detail = result["detail"]
        marked_played = {row.track_id for row in detail.rows if row.played}
        marked_liked = {row.track_id for row in detail.rows if row.liked}
        marked_owned = {row.track_id for row in detail.rows if row.owned}
        assert marked_played == result["played"]
        assert marked_liked == result["liked"]
        # "Owned" is the account's own playlists (D-1's rule), so it can only be
        # a subset of "in some playlist" — and on this catalogue it is not empty.
        assert marked_owned <= result["in_a_playlist"]
        assert marked_owned, "no row of the widest discography is in an owned playlist"
        assert detail.coverage.played == len(marked_played)
        assert detail.coverage.liked == len(marked_liked)
        assert detail.coverage.owned == len(marked_owned)

    def test_the_order_is_the_documented_one_and_the_fallback_is_the_live_one(
        self,
    ) -> None:
        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            artist_id = await _a_rich_artist(session)
            detail = await service.discography(artist_id)
            independently_ordered = [
                (row[0], int(row[1]))
                for row in (
                    await session.execute(
                        text(
                            """
                            SELECT al.name, t.id
                            FROM tracks t LEFT JOIN albums al ON al.id = t.album_id
                            WHERE t.artist_id = :aid
                            ORDER BY al.name ASC, t.id ASC
                            """
                        ),
                        {"aid": artist_id},
                    )
                ).all()
            ]
            release_date_columns = (
                await session.execute(
                    text(
                        """
                        SELECT count(*) FROM information_schema.columns
                        WHERE column_name = 'release_date'
                        """
                    )
                )
            ).scalar_one()
            return {
                "detail": detail,
                "independent": independently_ordered,
                "release_date_columns": int(release_date_columns),
            }

        result = _live(check)
        detail = result["detail"]
        from_the_page = [(row.album_name, row.track_id) for row in detail.rows]
        assert from_the_page == result["independent"]
        # The criterion's own blocker, re-measured here: the column the rule
        # leads with does not exist anywhere in this database, so the fallback
        # is the branch in use — and the payload says which one that is.
        assert result["release_date_columns"] == 0
        assert detail.coverage.release_date_available is False
        assert detail.coverage.order_keys == DISCOGRAPHY_ORDER_CATALOGUE

    def test_a_capped_list_states_the_cap_and_the_rest_of_the_count(self) -> None:
        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            artist_id = await _a_rich_artist(session)
            full = await service.discography(artist_id)
            capped = await service.discography(artist_id, limit=5)
            absurd = await service.discography(artist_id, limit=10**9)
            return {"full": full, "capped": capped, "absurd": absurd}

        result = _live(check)
        full, capped, absurd = result["full"], result["capped"], result["absurd"]
        assert full is not None and capped is not None and absurd is not None
        assert capped.coverage.listed_tracks == 5
        assert capped.coverage.tracks == full.coverage.tracks
        assert capped.coverage.truncated is True
        assert full.coverage.truncated is False
        assert full.coverage.listed_tracks == full.coverage.tracks
        # The ceiling is applied, and the payload says which bound it used.
        assert absurd.limit == DISCOGRAPHY_TRACKS_LIMIT_MAX

    def test_the_page_states_the_cap_it_rendered_under(self) -> None:
        async def pick(service: AnalyticsService, session: Any) -> int:
            return await _a_rich_artist(session)

        artist_id = _live(pick)
        client = _live_app_client()
        capped = client.get(f"{PICKER_PATH}/{artist_id}?limit=5")
        assert capped.status_code == 200
        body = _plain(capped.text)
        assert "Showing the first 5 of" in body
        assert 'data-discography-gap-kind="truncated"' in body
        whole = _plain(client.get(f"{PICKER_PATH}/{artist_id}").text)
        assert "Showing the first" not in whole
        assert copy.ORDER_FALLBACK_REASON in whole

    def test_the_preview_is_the_ordered_list_and_the_page_writes_nothing(self) -> None:
        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            artist_id = await _a_rich_artist(session)
            detail = await service.discography(artist_id)
            playlists_before = (
                await session.execute(text("SELECT count(*) FROM user_playlists"))
            ).scalar_one()
            return {
                "artist_id": artist_id,
                "detail": detail,
                "playlists_before": int(playlists_before),
            }

        result = _live(check)
        detail = result["detail"]
        assert detail is not None
        addable = [row for row in detail.rows if row.spotify_id]
        assert [entry.track_id for entry in detail.playlist.entries] == [
            row.track_id for row in addable
        ]
        assert [entry.position for entry in detail.playlist.entries] == list(
            range(1, len(addable) + 1)
        )
        # A playlist cannot repeat a track: no duplicate id in the payload.
        assert len({entry.spotify_id for entry in detail.playlist.entries}) == len(
            detail.playlist.entries
        )
        assert detail.playlist.omitted == [
            row.name for row in detail.rows if not row.spotify_id
        ]

        async def after(service: AnalyticsService, session: Any) -> int:
            return int(
                (
                    await session.execute(text("SELECT count(*) FROM user_playlists"))
                ).scalar_one()
            )

        client = _live_app_client()
        rendered = client.get(f"{PICKER_PATH}/{result['artist_id']}")
        assert rendered.status_code == 200
        assert _live(after) == result["playlists_before"], "the page wrote a playlist"

    def test_the_picker_ranks_the_artists_we_hold_by_plays(self) -> None:
        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            artists = await service.discography_artists()
            top = artists[0] if artists else None
            independent = (
                await session.execute(
                    text(
                        """
                        SELECT count(*) FROM listening_history lh
                        JOIN tracks t ON t.id = lh.track_id
                        WHERE t.artist_id = :aid
                        """
                    ),
                    {"aid": top.artist_id if top else 0},
                )
            ).scalar_one()
            return {"artists": artists, "plays": int(independent)}

        result = _live(check)
        artists = result["artists"]
        assert artists, "the picker listed no artist"
        assert all(artist.track_count > 0 for artist in artists)
        assert artists[0].plays == result["plays"]
        assert [artist.plays for artist in artists] == sorted(
            (artist.plays for artist in artists), reverse=True
        )

    def test_the_door_E_1_built_now_serves_the_list(self) -> None:
        """The hub's discography card answers with the surface, not the placeholder."""
        client = _live_app_client()
        entry = entry_point("discography")
        assert entry is not None
        response = client.get(entry.href)
        assert response.status_code == 200
        body = _plain(response.text)
        assert "data-discography-picker" in body
        assert "Results are not built yet" not in body
        assert entry.summary in body
        assert entry.item in body
