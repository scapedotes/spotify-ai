"""E-4 · Explore genres: the genre menu, one genre's affinity, its playlist.

Roadmap acceptance (verbatim): *"Each genre shows the owner's play count in it; a
generated playlist weights toward the owner's top artists in that genre; artists
with no genre are excluded **and the exclusion count is shown**"*.

One class per clause, plus the layers that carry them:

* ``TestTheAllocation`` — the weighting rule on its own: proportional, largest
  remainder, deterministic, never more or fewer rows than asked for.
* ``TestThePlaylist`` — ``build_playlist``: the affinity order, each artist's own
  rows best-first, a short pool handing its slots on, determinism.
* ``TestTheExplanation`` — every sentence the surface prints, in the rows' own
  numbers.
* ``TestTheStatements`` — the SQL builders: the genre as a bound parameter, the
  affinity join, the genreless floor, the total orders, purity.
* ``TestThePicker`` / ``TestTheResult`` / ``TestTheStatesThePageMustNotConfuse``
  / ``TestTheRouteOrder`` — ``/discover/genres``, its two stages and its states,
  from a stubbed service (no database).
* ``TestLiveDatabase`` — E-4's three clauses measured against the campaign's own
  database through the proxy: the play counts recomputed independently, the
  weighting read back off the returned rows, and KI-011's exclusion count held
  against the second reader F-13 owns.
"""

import asyncio
import html
import json
import re
from urllib.parse import quote
from collections import Counter
from typing import Any, Awaitable, Callable

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from spotify_ai.analytics.schemas import (
    GenreAffinityArtist,
    GenreExclusion,
    GenreExplore,
    GenrePlayCount,
)
from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.db import queries
from spotify_ai.db.models import Artist
from spotify_ai.services.genre_explore import (
    DEFAULT_PLAYLIST_SIZE,
    GENRE_QUERY_NAME,
    MAX_PLAYLIST_SIZE,
    PLAYLIST_QUERY_NAME,
    SURFACE_NAME,
    SURFACE_SLUG,
    AffinityArtist,
    PlaylistCandidate,
    PlaylistRow,
    affine_artists,
    allocate_slots,
    allocation_sentence,
    build_playlist,
    candidates_from_rows,
    exclusion_sentence,
    explain,
    genre_menu_share,
    missing_genre_reason,
    no_genres_reason,
    playlist_size,
    top_artist_sentence,
)
from spotify_ai.services.genre_provenance_service import play_counts_subquery
from spotify_ai.web import pages
from spotify_ai.web.discovery import HUB_PATH, entry_point

#: The hub card this item fills, read from E-1's registry rather than retyped.
ENTRY = entry_point(SURFACE_SLUG)
SURFACE_PATH = f"{HUB_PATH}/{SURFACE_SLUG}"


def _plain(body: str) -> str:
    """*body* with entities resolved — every sentence here carries an apostrophe."""
    return html.unescape(body)


# ---------------------------------------------------------------------------
# 1. the weighting rule
# ---------------------------------------------------------------------------


class TestTheAllocation:
    """``allocate_slots``: proportional, largest remainder, exactly ``slots``."""

    def test_it_hands_out_exactly_the_slots_asked_for(self) -> None:
        weights = [2796, 1842, 1760, 1729, 1328, 1280, 1147, 1119, 1053, 1035]
        shares = allocate_slots(weights, 25)
        assert len(shares) == len(weights)
        assert sum(shares) == 25

    def test_the_share_is_the_share_its_plays_earned(self) -> None:
        """The top artist's rows are its quota, rounded by largest remainder."""
        weights = [2796, 400, 100]
        shares = allocate_slots(weights, 25)
        total = sum(weights)
        quota = [25 * weight / total for weight in weights]
        assert shares[0] == pytest.approx(quota[0], abs=1)
        assert sum(shares) == 25
        assert list(shares) == sorted(shares, reverse=True)

    def test_a_tie_is_broken_by_affinity_order(self) -> None:
        """Three equal artists, two slots: the first two in the ranking get them."""
        assert allocate_slots([1, 1, 1], 2) == (1, 1, 0)

    def test_a_zero_weight_earns_nothing(self) -> None:
        assert allocate_slots([0, 5], 3) == (0, 3)

    def test_nothing_to_apportion(self) -> None:
        assert allocate_slots([], 5) == ()
        assert allocate_slots([3, 4], 0) == (0, 0)
        assert allocate_slots([0, 0], 4) == (0, 0)
        assert allocate_slots([-1, -1], 4) == (0, 0)

    @given(
        weights=st.lists(st.integers(min_value=0, max_value=100_000), max_size=30),
        slots=st.integers(min_value=0, max_value=200),
    )
    @settings(max_examples=100)
    def test_any_weights_sum_to_the_slots_or_to_none(
        self, weights: list[int], slots: int
    ) -> None:
        shares = allocate_slots(weights, slots)
        assert len(shares) == len(weights)
        assert all(share >= 0 for share in shares)
        if slots == 0 or not weights or not any(weight > 0 for weight in weights):
            assert sum(shares) == 0
        else:
            assert sum(shares) == slots

    @given(
        weights=st.lists(
            st.integers(min_value=1, max_value=1000), min_size=1, max_size=12
        ),
        slots=st.integers(min_value=1, max_value=60),
    )
    @settings(max_examples=100)
    def test_the_ranking_never_inverts(self, weights: list[int], slots: int) -> None:
        """A heavier weight never gets fewer rows than a lighter one behind it."""
        shares = allocate_slots(weights, slots)
        for index in range(len(weights) - 1):
            if weights[index] >= weights[index + 1]:
                assert shares[index] >= shares[index + 1]


# ---------------------------------------------------------------------------
# 2. the generated playlist
# ---------------------------------------------------------------------------


def _artist(artist_id: int, plays: int, name: str = "") -> AffinityArtist:
    """One affinity artist, named after its id unless told otherwise."""
    return AffinityArtist(
        artist_id=artist_id, name=name or f"Artist {artist_id}", plays=plays
    )


def _candidate(
    track_id: int, artist_id: int, track_plays: int = 0, name: str = ""
) -> PlaylistCandidate:
    """One candidate track of *artist_id*, with its own play count."""
    return PlaylistCandidate(
        track_id=track_id,
        name=name or f"Track {track_id}",
        artist_id=artist_id,
        artist_name=f"Artist {artist_id}",
        artist_plays=0,
        track_plays=track_plays,
    )


def _blocks(rows: list[Any]) -> list[int]:
    """The artist order the rows are laid out in — one entry per contiguous block."""
    order: list[int] = []
    for row in rows:
        if not order or order[-1] != row.artist_id:
            order.append(row.artist_id)
    return order


class TestThePlaylist:
    """``build_playlist``: the affinity order, the pools, the redistribution."""

    def test_the_rows_keep_the_affinity_order(self) -> None:
        artists = [_artist(1, 300), _artist(2, 100)]
        candidates = [_candidate(11, 1), _candidate(12, 1), _candidate(21, 2)]
        rows = build_playlist(artists, candidates, 3)
        assert _blocks(rows) == [1, 2]
        assert [row.artist_id for row in rows] == [1, 1, 2]

    def test_each_artists_rows_are_its_most_played_first(self) -> None:
        artists = [_artist(1, 300)]
        candidates = [
            _candidate(13, 1, track_plays=1),
            _candidate(11, 1, track_plays=40),
            _candidate(12, 1, track_plays=7),
        ]
        rows = build_playlist(artists, candidates, 3)
        assert [row.track_id for row in rows] == [11, 12, 13]

    def test_a_tie_on_plays_is_broken_by_track_id(self) -> None:
        artists = [_artist(1, 300)]
        candidates = [
            _candidate(12, 1, track_plays=5),
            _candidate(11, 1, track_plays=5),
        ]
        rows = build_playlist(artists, candidates, 2)
        assert [row.track_id for row in rows] == [11, 12]

    def test_a_short_pool_hands_its_slots_to_the_next_artists(self) -> None:
        """The top artist has one track but a share of three: the rest fill in."""
        artists = [_artist(1, 1000), _artist(2, 500), _artist(3, 500)]
        candidates = [
            _candidate(11, 1),
            _candidate(21, 2),
            _candidate(22, 2),
            _candidate(31, 3),
        ]
        rows = build_playlist(artists, candidates, 4)
        assert len(rows) == 4
        assert Counter(row.artist_id for row in rows) == {2: 2, 1: 1, 3: 1}

    def test_a_pool_smaller_than_the_size_yields_what_it_has(self) -> None:
        artists = [_artist(1, 1000)]
        rows = build_playlist(artists, [_candidate(11, 1), _candidate(12, 1)], 25)
        assert [row.track_id for row in rows] == [11, 12]

    def test_a_candidate_of_an_artist_outside_the_ranking_is_ignored(self) -> None:
        """The pool is the ranking's: a stray row cannot enter the playlist."""
        artists = [_artist(1, 10)]
        rows = build_playlist(artists, [_candidate(11, 1), _candidate(99, 42)], 5)
        assert [row.track_id for row in rows] == [11]

    def test_nothing_to_build_from(self) -> None:
        assert build_playlist([], [], 25) == []
        assert build_playlist([_artist(1, 10)], [], 25) == []

    def test_the_size_is_a_request_not_an_instruction(self) -> None:
        artists = [_artist(1, 10)]
        candidates = [_candidate(100 + index, 1) for index in range(60)]
        assert len(build_playlist(artists, candidates, 999)) == MAX_PLAYLIST_SIZE
        assert len(build_playlist(artists, candidates, 7)) == 7

    def test_the_top_artist_carries_the_most_rows(self) -> None:
        """E-4's second clause, stated as a property of the pure function."""
        artists = [_artist(1, 2796), _artist(2, 1842), _artist(3, 400), _artist(4, 100)]
        candidates = [
            _candidate(artist.artist_id * 100 + index, artist.artist_id)
            for artist in artists
            for index in range(20)
        ]
        rows = build_playlist(artists, candidates, 25)
        counts = Counter(row.artist_id for row in rows)
        assert counts[1] == max(counts.values())
        assert counts[1] > counts[4]

    def test_the_same_inputs_produce_the_same_list(self) -> None:
        artists = [_artist(1, 300), _artist(2, 200)]
        candidates = [_candidate(11, 1), _candidate(12, 1), _candidate(21, 2)]
        first = [
            (row.track_id, row.artist_id)
            for row in build_playlist(artists, candidates, 4)
        ]
        second = [
            (row.track_id, row.artist_id)
            for row in build_playlist(artists, candidates, 4)
        ]
        assert first == second

    def test_every_row_carries_the_numbers_it_was_drawn_by(self) -> None:
        artists = [_artist(1, 300)]
        candidate = PlaylistCandidate(
            track_id=11,
            name="SUNNY",
            artist_id=1,
            artist_name="BROCKHAMPTON",
            artist_plays=2796,
            track_plays=41,
            spotify_uri="spotify:track:abc",
            duration_ms=180_000,
        )
        row = build_playlist(artists, [candidate], 1)[0]
        assert isinstance(row, PlaylistRow)
        assert (row.artist_plays, row.track_plays) == (2796, 41)
        assert row.spotify_uri == "spotify:track:abc"
        assert row.duration_ms == 180_000


# ---------------------------------------------------------------------------
# 3. the sentences the surface prints
# ---------------------------------------------------------------------------


class TestTheExplanation:
    """Everything the page says, said from the numbers rather than beside them."""

    def test_a_row_says_why_with_its_own_two_numbers(self) -> None:
        line = explain(artist_name="BROCKHAMPTON", artist_plays=2796, track_plays=41)
        assert "BROCKHAMPTON" in line
        assert "2,796 plays in it" in line
        assert "you have played it 41 times" in line

    def test_a_track_never_played_says_so_instead_of_claiming_a_play(self) -> None:
        line = explain(artist_name="Outkast", artist_plays=1200, track_plays=0)
        assert "you have not played it yet" in line
        assert "0 times" not in line

    def test_a_genre_row_states_its_own_play_count(self) -> None:
        """E-4's first clause, in words: the count, its unit and its window."""
        line = genre_menu_share(
            GenrePlayCount(genre="hip hop", plays=28008, hours=637.9, artists=255)
        )
        assert "28,008 plays over your whole history" in line
        assert "255 artists" in line
        assert "637.9 h" in line

    def test_a_genre_row_with_one_artist_says_artist(self) -> None:
        line = genre_menu_share(
            GenrePlayCount(genre="polka", plays=1, hours=0.02, artists=1)
        )
        assert "from 1 artist " in line
        assert "from 1 artists" not in line

    def test_an_affinity_row_states_its_rank_and_its_plays(self) -> None:
        line = top_artist_sentence(
            GenreAffinityArtist(artist_id=1, name="A", plays=2796), rank=1
        )
        assert line.startswith("#1 in this genre")
        assert "2,796 of your plays are in it" in line

    def test_the_allocation_sentence_is_written_from_the_finished_rows(self) -> None:
        rows = [
            PlaylistRow(
                track_id=1,
                name="a",
                artist_id=1,
                artist_name="A",
                artist_plays=10,
                track_plays=1,
            ),
            PlaylistRow(
                track_id=2,
                name="b",
                artist_id=1,
                artist_name="A",
                artist_plays=10,
                track_plays=1,
            ),
            PlaylistRow(
                track_id=3,
                name="c",
                artist_id=2,
                artist_name="B",
                artist_plays=5,
                track_plays=1,
            ),
        ]
        line = allocation_sentence(rows)
        assert "3 tracks across 2 artists" in line
        assert "2 from A" in line
        assert "1 from B" in line
        assert allocation_sentence([]) == "No track was drawn for this genre."
        assert "across 1 artist" in allocation_sentence(rows[:1])

    def test_the_exclusion_sentence_shows_both_numbers_and_the_floor(self) -> None:
        """E-4's third clause: the count is *shown*, with its denominator."""
        line = exclusion_sentence(
            GenreExclusion(genreless_artists=1590, played_artists=4540, min_plays=5)
        )
        assert "1,590 of the 4,540 artists you have played at least 5 times" in line
        assert "35.02 %" in line
        assert "KI-011" in line
        assert "no genre playlist can include them" in line

    def test_the_exclusion_sentence_without_a_denominator_states_no_ratio(self) -> None:
        line = exclusion_sentence(GenreExclusion(genreless_artists=0, played_artists=0))
        assert "0 of the 0 artists" in line
        assert "(" not in line

    def test_the_share_is_the_share_of_the_play_floor_the_reader_applied(self) -> None:
        exclusion = GenreExclusion(genreless_artists=1, played_artists=4, min_plays=3)
        assert exclusion.percentage == 25.0
        assert "at least 3 times" in exclusion_sentence(exclusion)

    def test_a_genre_this_library_does_not_carry_says_so(self) -> None:
        line = missing_genre_reason("polka")
        assert "'polka'" in line
        assert "no plays to count and nothing to weight a playlist by" in line

    def test_a_library_with_no_tags_says_so(self) -> None:
        assert "F-13" in no_genres_reason()
        assert "KI-011" in no_genres_reason()

    def test_the_size_is_clamped_to_the_ceiling_the_module_states(self) -> None:
        assert playlist_size(7) == 7
        assert playlist_size("7") == 7
        assert playlist_size(0) == 1
        assert playlist_size(-5) == 1
        assert playlist_size(999) == MAX_PLAYLIST_SIZE
        assert playlist_size(DEFAULT_PLAYLIST_SIZE) == DEFAULT_PLAYLIST_SIZE


# ---------------------------------------------------------------------------
# 4. the statements
# ---------------------------------------------------------------------------


def _sql(stmt: Any) -> str:
    """The statement as one line of SQL, whitespace collapsed."""
    return re.sub(r"\s+", " ", str(stmt))


class TestTheStatements:
    """The four builders: what is bound, what is joined, what is ordered."""

    def test_every_builder_is_a_select(self) -> None:
        for stmt in (
            queries.genre_play_counts(),
            queries.genre_affinity_artists("hip hop"),
            queries.genre_playlist_candidates("hip hop"),
            queries.genreless_played_artists(),
        ):
            sql = str(stmt).lstrip().upper()
            assert sql.startswith(("SELECT", "WITH")), sql[:20]

    def test_the_genre_list_counts_each_tag_per_play(self) -> None:
        sql = _sql(queries.genre_play_counts())
        assert "jsonb_array_elements_text" in sql
        assert "GROUP BY g.genre" in sql
        # Total, so two identical requests cannot return two orders.
        assert "ORDER BY plays DESC, genre ASC" in sql
        # A blank tag is not a genre.
        assert "btrim(g.genre) <> ''" in sql

    def test_the_genre_list_limit_is_clamped_and_bound(self) -> None:
        assert (
            queries.genre_play_counts()._bindparams["limit"].value
            == queries.GENRE_LIST_LIMIT
        )
        assert (
            queries.genre_play_counts(999)._bindparams["limit"].value
            == queries.GENRE_LIST_LIMIT
        )
        assert queries.genre_play_counts(3)._bindparams["limit"].value == 3

    def test_the_genre_is_a_bound_parameter_never_interpolated(self) -> None:
        """A tag is caller-controlled text: it cannot reach the SQL as SQL."""
        hostile = "hip hop'; DROP TABLE listening_history; --"
        for builder in (
            queries.genre_affinity_artists,
            queries.genre_playlist_candidates,
        ):
            stmt = builder(hostile)
            assert "DROP TABLE" not in str(stmt)
            assert stmt._bindparams["genre"].value == hostile
            assert ":genre" in str(stmt)

    def test_the_tag_is_compared_case_insensitively_after_trimming(self) -> None:
        """Two sources write the tags; the match cannot depend on either's case."""
        sql = _sql(queries.genre_affinity_artists("Hip Hop"))
        assert "lower(btrim(g.genre)) = lower(btrim(:genre))" in sql
        assert (
            queries.genre_affinity_artists("Hip Hop")._bindparams["genre"].value
            == "Hip Hop"
        )

    def test_the_affinity_read_is_the_owners_own_plays_in_the_genre(self) -> None:
        stmt = queries.genre_affinity_artists("hip hop")
        sql = _sql(stmt)
        assert "count(*) AS plays" in sql
        assert "ORDER BY plays DESC, a.id" in sql
        assert "LIMIT :artist_limit" in sql
        assert stmt._bindparams["artist_limit"].value == queries.GENRE_ARTIST_LIMIT

    def test_the_candidate_pool_is_bounded_per_artist(self) -> None:
        stmt = queries.genre_playlist_candidates("hip hop")
        sql = _sql(stmt)
        assert "WHERE artist_rank <= :tracks_per_artist" in sql
        assert "PARTITION BY af.artist_id" in sql
        assert (
            stmt._bindparams["tracks_per_artist"].value
            == queries.GENRE_TRACKS_PER_ARTIST
        )
        assert stmt._bindparams["artist_limit"].value == queries.GENRE_ARTIST_LIMIT

    def test_the_candidate_order_is_total(self) -> None:
        """Determinism is the order, not luck: every tie has a key."""
        sql = _sql(queries.genre_playlist_candidates("hip hop"))
        assert (
            "ORDER BY artist_plays DESC, artist_id ASC, track_plays DESC, track_id ASC"
            in sql
        )

    def test_the_candidate_pool_holds_tracks_that_were_never_played(self) -> None:
        """The pool is what the library holds, not only what has been heard."""
        sql = _sql(queries.genre_playlist_candidates("hip hop"))
        assert "COALESCE(tp.plays, 0) AS track_plays" in sql
        assert "LEFT JOIN track_plays tp" in sql

    def test_the_genreless_floor_is_at_least_one(self) -> None:
        assert (
            queries.genreless_played_artists()._bindparams["min_plays"].value
            == queries.GENRE_MIN_PLAYS_DEFAULT
        )
        assert queries.genreless_played_artists(0)._bindparams["min_plays"].value == 1
        assert queries.genreless_played_artists(-4)._bindparams["min_plays"].value == 1

    def test_the_genreless_count_states_its_denominator(self) -> None:
        """Both numbers come from one read, so the ratio cannot disagree."""
        sql = _sql(queries.genreless_played_artists())
        assert "jsonb_array_length(a.genres), 0) = 0" in sql
        assert "genreless_artists" in sql
        assert "played_artists" in sql

    @given(genre=st.text(max_size=40))
    @settings(max_examples=50)
    def test_every_builder_is_pure_for_any_tag(self, genre: str) -> None:
        for builder in (
            queries.genre_affinity_artists,
            queries.genre_playlist_candidates,
        ):
            first = str(builder(genre))
            assert str(builder(genre)) == first, builder.__name__
        for builder in (queries.genre_play_counts, queries.genreless_played_artists):
            first = str(builder())
            assert str(builder()) == first, builder.__name__

    def test_the_rows_map_onto_the_rankings_keeping_the_sql_order(self) -> None:
        artists = affine_artists(
            [
                {"artist_id": 3, "artist_name": "C", "plays": 90},
                {"artist_id": 1, "artist_name": "A", "artist_plays": 30},
            ]
        )
        assert [(a.artist_id, a.plays) for a in artists] == [(3, 90), (1, 30)]
        candidates = candidates_from_rows(
            [
                {
                    "track_id": 9,
                    "name": "T",
                    "artist_id": 3,
                    "artist_name": "C",
                    "artist_plays": 90,
                    "track_plays": 0,
                    "spotify_uri": None,
                    "duration_ms": None,
                }
            ]
        )
        assert candidates[0].track_plays == 0
        assert candidates[0].duration_ms is None


# ---------------------------------------------------------------------------
# 5. the page
# ---------------------------------------------------------------------------

_UNSET: Any = object()

_MENU_ROWS: tuple[tuple[str, int], ...] = (
    ("hip hop", 28008),
    ("streaming trap", 20465),
    ("cloud rap", 15807),
)


def _menu() -> list[GenrePlayCount]:
    """The three genre rows the stub service answers with."""
    return [
        GenrePlayCount(
            genre=name, plays=plays, hours=round(plays / 44.0, 2), artists=12 + index
        )
        for index, (name, plays) in enumerate(_MENU_ROWS)
    ]


def _track_row(
    track_id: int,
    name: str,
    artist_id: int,
    artist_name: str,
    plays: int,
    track_plays: int,
) -> dict[str, Any]:
    """One playlist row as the service would hand it to the schema."""
    return {
        "track_id": track_id,
        "name": name,
        "artist_name": artist_name,
        "artist_id": artist_id,
        "spotify_id": None,
        "spotify_uri": None,
        "duration_ms": 180_000,
        "artist_plays": plays,
        "track_plays": track_plays,
        "why": explain(
            artist_name=artist_name, artist_plays=plays, track_plays=track_plays
        ),
    }


def _explore(
    *,
    genre: str | None = None,
    playlist: list[Any] | None = None,
    top_artists: list[Any] | None = None,
    empty_reason: str | None = None,
    exclusion: GenreExclusion | None = None,
    limit: int = DEFAULT_PLAYLIST_SIZE,
    genres: list[GenrePlayCount] | None = None,
) -> GenreExplore:
    """One ``GenreExplore`` for the stub service to answer with."""
    drawn = bool(genre)
    return GenreExplore(
        genre=genre,
        genres=_menu() if genres is None else genres,
        top_artists=(
            top_artists
            if top_artists is not None
            else (
                [
                    GenreAffinityArtist(artist_id=3, name="BROCKHAMPTON", plays=2796),
                    GenreAffinityArtist(artist_id=7, name="Denzel Curry", plays=1729),
                ]
                if drawn
                else []
            )
        ),
        playlist=(
            playlist
            if playlist is not None
            else (
                [
                    _track_row(11, "SUNNY", 3, "BROCKHAMPTON", 2796, 41),
                    _track_row(12, "ULT", 7, "Denzel Curry", 1729, 0),
                ]
                if drawn
                else []
            )
        ),
        exclusion=exclusion
        if exclusion is not None
        else GenreExclusion(genreless_artists=1590, played_artists=4540, min_plays=5),
        query=PLAYLIST_QUERY_NAME if drawn else GENRE_QUERY_NAME,
        empty_reason=empty_reason,
        limit=limit,
    )


class StubGenreExplore:
    """A service that answers E-4's one read without a database."""

    def __init__(self, *, page: Any = _UNSET, error: Exception | None = None) -> None:
        # ``None`` means "answer for whatever genre is asked for" (see below);
        # ``page`` is how a test pins one exact payload instead.
        self.page = None if page is _UNSET else page
        self.error = error
        self.calls: list[tuple[str | None, int]] = []

    async def genre_explore(
        self, genre: str | None = None, *, limit: int = DEFAULT_PLAYLIST_SIZE
    ) -> Any:
        """Answer like the service: a menu with no genre, or that genre's payload.

        The size comes back clamped, exactly as
        :meth:`AnalyticsService.genre_explore` clamps it, so the page renders the
        size that was actually applied rather than the one that was asked for.
        """
        self.calls.append((genre, limit))
        if self.error is not None:
            raise self.error
        if self.page is not None:
            return self.page
        return _explore(genre=genre, limit=playlist_size(limit))


def _client(*, db_available: bool = True, service: Any = None) -> TestClient:
    """Minimal app carrying only the pages router, with the service stubbed."""
    app = FastAPI()
    app.state.db_available = db_available
    app.include_router(pages.router)
    app.dependency_overrides[pages.get_service] = lambda: service or StubGenreExplore()
    return TestClient(app, raise_server_exceptions=False)


class TestThePicker:
    """``/discover/genres`` with no genre picked — the menu and the exclusion."""

    def test_the_pickers_own_path_is_not_the_generic_entry_screen(self) -> None:
        body = _plain(_client().get(SURFACE_PATH).text)
        assert "Results are not built yet" not in body
        assert 'data-testid="genres-picker"' in body

    def test_every_genre_row_shows_the_owners_play_count_in_it(self) -> None:
        body = _plain(_client().get(SURFACE_PATH).text)
        for row in _menu():
            assert f'data-genre="{row.genre}"' in body
            assert f'data-genre-plays="{row.plays}"' in body
            assert genre_menu_share(row) in body

    def test_a_genre_row_links_to_that_genre(self) -> None:
        body = _plain(_client().get(SURFACE_PATH).text)
        assert f"{SURFACE_PATH}?genre=hip+hop" in body

    def test_the_exclusion_count_is_shown_before_anything_is_picked(self) -> None:
        """E-4's third clause: the count is on the page, not just in the code."""
        body = _plain(_client().get(SURFACE_PATH).text)
        assert (
            exclusion_sentence(
                GenreExclusion(genreless_artists=1590, played_artists=4540, min_plays=5)
            )
            in body
        )
        assert 'data-genreless-artists="1590"' in body
        assert 'data-played-artists="4540"' in body

    def test_the_picker_asks_for_nothing(self) -> None:
        """No genre yet: the page is the menu, and it renders without a seed."""
        service = StubGenreExplore(page=_explore())
        body = _plain(_client(service=service).get(SURFACE_PATH).text)
        assert service.calls == [(None, DEFAULT_PLAYLIST_SIZE)]
        assert "data-genre-track=" not in body

    def test_the_page_names_the_item_that_fills_it(self) -> None:
        body = _plain(_client().get(SURFACE_PATH).text)
        assert ENTRY is not None
        assert ENTRY.item in body
        assert ENTRY.summary in body

    def test_the_list_says_it_is_bounded(self) -> None:
        body = _plain(_client().get(SURFACE_PATH).text)
        assert 'data-testid="genre-menu-bound"' in body
        assert f"{len(_menu())} genres with plays" in body


class TestTheResult:
    """``?genre=<tag>`` — the affinity ranking and the weighted playlist."""

    def test_the_affinity_ranking_is_named_with_its_own_numbers(self) -> None:
        body = _plain(_client().get(f"{SURFACE_PATH}?genre=hip+hop").text)
        assert "Your top artists in hip hop" in body
        assert 'data-affinity-artist="3"' in body
        assert "2,796 of your plays are in it" in body

    def test_the_playlist_rows_carry_their_evidence(self) -> None:
        body = _plain(_client().get(f"{SURFACE_PATH}?genre=hip+hop").text)
        assert 'data-genre-track="11"' in body
        assert 'data-artist-plays="2796"' in body
        assert 'data-track-plays="41"' in body
        assert (
            explain(artist_name="BROCKHAMPTON", artist_plays=2796, track_plays=41)
            in body
        )
        assert (
            explain(artist_name="Denzel Curry", artist_plays=1729, track_plays=0)
            in body
        )

    def test_the_allocation_is_stated(self) -> None:
        body = _plain(_client().get(f"{SURFACE_PATH}?genre=hip+hop").text)
        assert "2 tracks across 2 artists" in body
        assert "1 from BROCKHAMPTON" in body

    def test_the_genre_reaches_the_service(self) -> None:
        service = StubGenreExplore(page=_explore(genre="hip hop"))
        _client(service=service).get(f"{SURFACE_PATH}?genre=hip+hop")
        assert service.calls == [("hip hop", DEFAULT_PLAYLIST_SIZE)]

    def test_the_size_is_clamped_before_it_is_displayed(self) -> None:
        """A page size is a request: the module's ceiling is what the screen shows."""
        service = StubGenreExplore(
            page=_explore(genre="hip hop", limit=MAX_PLAYLIST_SIZE)
        )
        body = _plain(
            _client(service=service).get(f"{SURFACE_PATH}?genre=hip+hop&limit=999").text
        )
        assert service.calls == [("hip hop", 999)]
        assert f'data-genre-limit="{MAX_PLAYLIST_SIZE}"' in body
        assert "asked for 50" in body

    def test_the_playlist_names_the_builder_it_was_read_from(self) -> None:
        body = _plain(_client().get(f"{SURFACE_PATH}?genre=hip+hop").text)
        assert PLAYLIST_QUERY_NAME in body

    def test_the_exclusion_count_follows_the_genre(self) -> None:
        body = _plain(_client().get(f"{SURFACE_PATH}?genre=hip+hop").text)
        assert 'data-genreless-artists="1590"' in body


class TestTheStatesThePageMustNotConfuse:
    """A genre with nothing behind it, a library with no tags, a failed read."""

    def test_a_genre_with_no_plays_says_so_and_is_not_a_404(self) -> None:
        """E-4's own requirement: it must *say* so, not return an empty page."""
        reason = missing_genre_reason("polka")
        service = StubGenreExplore(
            page=_explore(
                genre="polka", playlist=[], top_artists=[], empty_reason=reason
            )
        )
        response = _client(service=service).get(f"{SURFACE_PATH}?genre=polka")
        assert response.status_code == 200
        assert reason in _plain(response.text)
        # The menu is still there: the owner can pick a tag that does exist.
        assert 'data-genre="hip hop"' in response.text

    def test_a_library_with_no_tags_renders_the_services_own_reason(self) -> None:
        service = StubGenreExplore(
            page=_explore(
                empty_reason=no_genres_reason(), genres=[], exclusion=GenreExclusion()
            )
        )
        body = _plain(_client(service=service).get(SURFACE_PATH).text)
        assert no_genres_reason() in body
        # The playlist surface states the absence it was handed, not a blank:
        # the service's own reason is what it prints when it has one.
        assert 'data-surface-state="empty"' in body

    def test_a_failed_read_renders_the_degraded_state_not_an_empty_genre(self) -> None:
        service = StubGenreExplore(error=RuntimeError("connection reset"))
        response = _client(service=service).get(f"{SURFACE_PATH}?genre=hip+hop")
        assert response.status_code == 200
        assert "database" in response.text
        assert missing_genre_reason("hip hop") not in response.text
        assert 'data-surface-state="error"' in response.text

    def test_a_database_reported_offline_still_renders_the_picker(self) -> None:
        body = _plain(_client(db_available=False).get(SURFACE_PATH).text)
        assert 'data-testid="genres-picker"' in body
        assert "database is unavailable" in body
        assert 'data-surface-state="error"' in body

    def test_the_empty_and_error_states_are_different_answers(self) -> None:
        empty = _plain(
            _client(
                service=StubGenreExplore(
                    page=_explore(
                        genre="polka",
                        playlist=[],
                        top_artists=[],
                        empty_reason=missing_genre_reason("polka"),
                    )
                )
            )
            .get(f"{SURFACE_PATH}?genre=polka")
            .text
        )
        error = (
            _client(service=StubGenreExplore(error=RuntimeError("boom")))
            .get(f"{SURFACE_PATH}?genre=polka")
            .text
        )
        assert empty != error
        assert missing_genre_reason("polka") in empty
        assert "database" in error


class TestTheRouteOrder:
    """The delivered surface must not be shadowed by E-1's generic screen."""

    def test_the_specific_path_is_registered_before_the_slug_pattern(self) -> None:
        paths = [getattr(route, "path", None) for route in pages.router.routes]
        assert paths.index(SURFACE_PATH) < paths.index(f"{HUB_PATH}/{{slug}}")

    def test_the_route_is_a_page_not_an_api_endpoint(self) -> None:
        route = next(
            route
            for route in pages.router.routes
            if getattr(route, "path", None) == SURFACE_PATH and "GET" in route.methods
        )
        assert route.include_in_schema is False

    def test_the_hub_card_and_the_surface_name_agree(self) -> None:
        assert ENTRY is not None
        assert ENTRY.href == SURFACE_PATH
        assert ENTRY.item == "E-4"
        assert SURFACE_NAME == "genre-explore"


# ---------------------------------------------------------------------------
# 6. E-4's three clauses against the campaign's own database
# ---------------------------------------------------------------------------


def _live(call: Callable[[AnalyticsService, Any], Awaitable[Any]]) -> Any:
    """Run *call* against the real database on an event loop of its own."""
    from spotify_ai.db.session import async_engine

    async def run() -> Any:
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


async def _plays_in_genre(session: Any, genre: str) -> int:
    """The genre's play count, read independently of the builder under test."""
    return int(
        (
            await session.execute(
                text(
                    """
                    SELECT count(*)
                    FROM listening_history lh
                    JOIN tracks t ON t.id = lh.track_id
                    JOIN artists a ON a.id = t.artist_id
                    WHERE EXISTS (
                        SELECT 1 FROM jsonb_array_elements_text(a.genres) AS g(genre)
                        WHERE lower(btrim(g.genre)) = lower(btrim(:genre))
                    )
                    """
                ),
                {"genre": genre},
            )
        ).scalar()
        or 0
    )


async def _artist_tags(session: Any, artist_id: int) -> list[str]:
    """One artist's genre tags, decoded whether the driver hands back JSON or text."""
    raw = (
        await session.execute(
            text("SELECT genres::text FROM artists WHERE id = :artist_id"),
            {"artist_id": artist_id},
        )
    ).scalar()
    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(tag) for tag in raw]
    return [str(tag) for tag in json.loads(raw)]


async def _top_genre(service: AnalyticsService) -> str:
    """The genre with the owner's most plays — the one every live test works on."""
    return (await service.genre_explore()).genres[0].genre


class TestLiveDatabase:
    """E-4's clauses, measured against the campaign's own 271k plays."""

    def test_each_genre_shows_the_owners_own_play_count(self) -> None:
        """Clause 1: every row's count is the owner's, recomputed independently."""

        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            page = await service.genre_explore()
            counts = {row.genre: row.plays for row in page.genres[:3]}
            independent = {
                genre: await _plays_in_genre(session, genre) for genre in counts
            }
            return {
                "menu": page.genres,
                "counts": counts,
                "independent": independent,
                "query": page.query,
            }

        result = _live(check)
        menu = result["menu"]
        assert len(menu) == queries.GENRE_LIST_LIMIT  # bounded, and full
        assert result["counts"] == result["independent"]
        assert result["query"] == GENRE_QUERY_NAME
        plays = [row.plays for row in menu]
        assert plays == sorted(plays, reverse=True)
        assert plays[0] > 0
        # A play counts once per tag its artist carries, so the counts overlap by
        # construction and the schema states no share of a total.
        assert sum(plays) > plays[0]

    def test_the_menu_is_deterministic_for_a_fixed_library(self) -> None:
        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            first = await service.genre_explore()
            second = await service.genre_explore()
            return {
                "first": [
                    (row.genre, row.plays, row.artists, row.hours)
                    for row in first.genres
                ],
                "second": [
                    (row.genre, row.plays, row.artists, row.hours)
                    for row in second.genres
                ],
            }

        result = _live(check)
        assert result["first"] == result["second"]

    def test_the_playlist_is_weighted_toward_the_top_artists_in_the_genre(self) -> None:
        """Clause 2, measured: the rows, the artists and the shares they earned."""

        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            genre = await _top_genre(service)
            page = await service.genre_explore(genre)
            again = await service.genre_explore(genre)
            ids = [row.track_id for row in page.playlist]
            owners = (
                await session.execute(
                    text("SELECT id, artist_id FROM tracks WHERE id = ANY(:ids)"),
                    {"ids": ids},
                )
            ).all()
            top = page.top_artists[0].artist_id
            pool = (
                await session.execute(
                    text("SELECT count(*) FROM tracks WHERE artist_id = :artist_id"),
                    {"artist_id": top},
                )
            ).scalar()
            return {
                "genre": genre,
                "page": page,
                "again": again,
                "ids": ids,
                "owners": {int(row[0]): int(row[1]) for row in owners},
                "affinity": {
                    artist.artist_id: artist.plays for artist in page.top_artists
                },
                "top_pool": min(int(pool or 0), queries.GENRE_TRACKS_PER_ARTIST),
                "top": top,
            }

        result = _live(check)
        page = result["page"]
        assert page.genre == result["genre"]
        assert len(page.playlist) == DEFAULT_PLAYLIST_SIZE, page.empty_reason
        # Deterministic: the same genre twice is the same list in the same order.
        assert result["ids"] == [row.track_id for row in result["again"].playlist]
        assert len(set(result["ids"])) == len(result["ids"])
        # Every row belongs to an artist of the affinity ranking…
        assert set(result["owners"]) == set(result["ids"])
        assert set(result["owners"].values()) <= set(result["affinity"])
        # …laid out in the affinity order, one contiguous block per artist…
        blocks = _blocks(page.playlist)
        assert blocks == [
            artist_id for artist_id in result["affinity"] if artist_id in set(blocks)
        ]
        # …and weighted by it: the top artist carries the most rows, or its own
        # candidate pool (bounded per artist by the query) was the only limit.
        counts = Counter(result["owners"].values())
        capped = counts[result["top"]] == result["top_pool"]
        assert counts[result["top"]] == max(counts.values()) or capped
        assert (
            counts[result["top"]] >= len(page.playlist) / len(result["affinity"])
            or capped
        )
        # The rows' own numbers are the artist's plays in the genre, and the row
        # says so in its own words.
        for row in page.playlist:
            assert row.artist_plays == result["affinity"][row.artist_id]
            assert row.why == explain(
                artist_name=row.artist_name,
                artist_plays=row.artist_plays,
                track_plays=row.track_plays,
            )

    def test_every_playlist_artist_actually_carries_the_genre(self) -> None:
        """The affinity ranking is *in this genre*, not the artist's lifetime."""

        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            genre = await _top_genre(service)
            page = await service.genre_explore(genre)
            return {
                "genre": genre,
                "artist_ids": [artist.artist_id for artist in page.top_artists],
                "tags": {
                    artist_id: await _artist_tags(session, artist_id)
                    for artist_id in [a.artist_id for a in page.top_artists]
                },
            }

        result = _live(check)
        assert result["artist_ids"], "the top genre has no artists"
        wanted = result["genre"].lower().strip()
        for artist_id in result["artist_ids"]:
            written = [tag.lower().strip() for tag in result["tags"][artist_id]]
            assert wanted in written, (artist_id, written)

    def test_the_affinity_number_is_the_owners_plays_in_the_genre(self) -> None:
        """``plays`` is plays *in this genre* — for a tagged artist, its lifetime."""

        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            genre = await _top_genre(service)
            page = await service.genre_explore(genre)
            top = page.top_artists[0]
            lifetime = (
                await session.execute(
                    text(
                        "SELECT count(*) FROM listening_history lh "
                        "JOIN tracks t ON t.id = lh.track_id "
                        "WHERE t.artist_id = :artist_id"
                    ),
                    {"artist_id": top.artist_id},
                )
            ).scalar()
            return {
                "reported": top.plays,
                "lifetime": int(lifetime or 0),
                "ranked": [artist.plays for artist in page.top_artists],
                "names": [artist.name for artist in page.top_artists],
            }

        result = _live(check)
        # The artist carries the genre, so every one of their plays is in it.
        assert result["reported"] == result["lifetime"] > 0
        # The ranking is by those plays, most first.
        assert result["ranked"] == sorted(result["ranked"], reverse=True)
        assert all(result["names"])

    def test_artists_with_no_genre_are_excluded_and_the_count_is_shown(self) -> None:
        """Clause 3 measured three ways: the playlist, the count, the other reader."""

        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            genre = await _top_genre(service)
            page = await service.genre_explore(genre)
            # F-13's own count, built from its own subquery: the number the screen
            # shows is KI-011's number, so the two readers must agree.
            plays = play_counts_subquery(queries.GENRE_MIN_PLAYS_DEFAULT)
            f13 = int(
                (
                    await session.execute(
                        select(func.count(Artist.id))
                        .join(plays, plays.c.artist_id == Artist.id)
                        .where(
                            func.coalesce(func.jsonb_array_length(Artist.genres), 0)
                            == 0
                        )
                    )
                ).scalar()
                or 0
            )
            genreless_artist, genreless_tracks = (
                await session.execute(
                    text(
                        """
                        SELECT a.id, COALESCE(array_agg(DISTINCT t.id), '{}')
                        FROM artists a
                        JOIN tracks t ON t.artist_id = a.id
                        JOIN listening_history lh ON lh.track_id = t.id
                        WHERE COALESCE(jsonb_array_length(a.genres), 0) = 0
                        GROUP BY a.id
                        HAVING count(*) >= :floor
                        ORDER BY count(*) DESC, a.id
                        LIMIT 1
                        """
                    ),
                    {"floor": queries.GENRE_MIN_PLAYS_DEFAULT},
                )
            ).one()
            return {
                "page": page,
                "genre": genre,
                "f13": f13,
                "genreless_artist": int(genreless_artist),
                "genreless_tracks": [int(track_id) for track_id in genreless_tracks],
                "genreless_exclusion": GenreExclusion(
                    genreless_artists=f13, played_artists=page.exclusion.played_artists
                ),
            }

        result = _live(check)
        exclusion = result["page"].exclusion
        assert exclusion.min_plays == queries.GENRE_MIN_PLAYS_DEFAULT
        assert exclusion.played_artists > exclusion.genreless_artists > 0
        # The count the screen shows is the count F-13's reader reports.
        assert exclusion.genreless_artists == result["f13"]
        assert f"{exclusion.genreless_artists:,} of the" in exclusion_sentence(
            exclusion
        )
        # The exclusion is structural: a genreless artist can never be in a genre
        # playlist — not because a filter dropped it, but because it carries no
        # tag for the affinity read to join on.
        assert result["genreless_artist"] not in {
            artist.artist_id for artist in result["page"].top_artists
        }
        chosen = {row.track_id for row in result["page"].playlist}
        assert chosen.isdisjoint(set(result["genreless_tracks"]))

    def test_a_genre_with_no_plays_in_this_library_says_so(self) -> None:
        """A genre the library does not carry is stated, not rendered blank."""

        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            page = await service.genre_explore("zzz-no-such-genre-e4")
            return {
                "page": page,
                "genres": len(page.genres),
                "playlist": len(page.playlist),
            }

        result = _live(check)
        page = result["page"]
        assert page is not None, "a miss must be an answer, not None"
        assert result["playlist"] == 0
        assert page.empty_reason == missing_genre_reason("zzz-no-such-genre-e4")
        assert result["genres"] > 0  # the menu is still offered
        assert page.exclusion.played_artists > 0

    def test_the_same_pool_is_produced_for_the_same_genre(self) -> None:
        """Determinism at the data layer: two lists, identical, row for row."""

        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            genre = await _top_genre(service)
            first = await service.genre_explore(genre)
            second = await service.genre_explore(genre.upper())
            return {
                "first": [
                    (row.track_id, row.artist_id, row.artist_plays, row.track_plays)
                    for row in first.playlist
                ],
                "second": [
                    (row.track_id, row.artist_id, row.artist_plays, row.track_plays)
                    for row in second.playlist
                ],
                "genre": first.genre,
                "canonical": second.genre,
            }

        result = _live(check)
        assert result["first"] == result["second"]
        # The case-insensitive match resolves to the data's own spelling.
        assert result["canonical"] == result["genre"]

    def test_the_page_renders_the_live_genre(self) -> None:
        """The whole path: the route, the real service, the live rows, the HTML.

        The page tests above use a stub so their states are exact; this one asks
        the *application* for the top genre's screen with the real service behind
        it, so the rendered rows are the ones the database answered with.  The
        client is a context manager on purpose: the app's lifespan owns the
        connection pool, and leaving it open past the portal's loop is exactly
        what makes the *next* live module fail with "attached to a different
        loop" — measured, and avoided here the way ``tests/test_digest_page.py``
        avoids it.
        """

        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            genre = await _top_genre(service)
            page = await service.genre_explore(genre)
            return {
                "genre": genre,
                "exclusion": page.exclusion,
                "playlist": [row.track_id for row in page.playlist],
                "why": page.playlist[0].why,
            }

        from spotify_ai.api.main import create_app

        result = _live(check)
        try:
            # The application itself, not a router-only stand-in (the weekly
            # digest's live round trip does the same): its lifespan disposes the
            # shared pool on the way in and on the way out, so the loop this
            # portal opened does not leave the next live module a pool it cannot
            # use.  A bare app here measurably did: see this item's report.
            with TestClient(create_app()) as client:
                response = client.get(f"{SURFACE_PATH}?genre={quote(result['genre'])}")
        except (SQLAlchemyError, OSError) as exc:
            pytest.skip(f"the campaign's database is unreachable: {exc}")
        assert response.status_code == 200
        body = html.unescape(response.text)
        assert 'data-surface-state="ready"' in body
        assert [
            int(track) for track in re.findall(r'data-genre-track="(\d+)"', body)
        ] == (result["playlist"])
        assert result["why"] in body
        assert "apportioned by your plays in the genre" in body
        assert (
            f'data-genreless-artists="{result["exclusion"].genreless_artists}"' in body
        )
        assert f'data-played-artists="{result["exclusion"].played_artists}"' in body
        assert f'data-genre="{result["genre"]}"' in body

    def test_every_rows_play_count_is_the_databases_own(self) -> None:
        """The pool is the library's, and the numbers on the rows are real."""

        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            genre = await _top_genre(service)
            page = await service.genre_explore(genre, limit=MAX_PLAYLIST_SIZE)
            ids = [row.track_id for row in page.playlist]
            counts = dict(
                (
                    await session.execute(
                        text(
                            "SELECT track_id, count(*) FROM listening_history "
                            "WHERE track_id = ANY(:ids) GROUP BY track_id"
                        ),
                        {"ids": ids},
                    )
                ).all()
            )
            return {
                "page": page,
                "counts": {int(key): int(value) for key, value in counts.items()},
            }

        result = _live(check)
        page = result["page"]
        assert len(page.playlist) == MAX_PLAYLIST_SIZE
        for row in page.playlist:
            assert row.track_plays == result["counts"].get(row.track_id, 0)
