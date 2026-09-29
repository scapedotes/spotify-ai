"""D-6 · Playlist insights: the playlist crossed with 17 years of play history.

Roadmap acceptance (verbatim): *"Computed from ``playlist_tracks`` ⋈
``listening_history`` on ``track_id`` (verified: ``listening_history`` carries no
playlist column, so the join is by track); every number traceable to a query; a
test asserts the "never played" list excludes played tracks"*.

One class per clause:

* ``TestTheStatements`` — the three clauses in SQL: the join is on ``track_id``
  and nothing else, every statement counts over the *same* member set, and the
  never-played list is literally the complement of the played set
  (``LEFT JOIN … WHERE p.track_id IS NULL``), which is what makes "excludes
  played tracks" structural rather than arithmetic.
* ``TestThePage`` — the rendered surface, from a stubbed service (no database):
  the counts, the four tempo buckets and four quadrants, the artist
  concentration, the first/last play per track, and the *View insights* link
  D-6 adds to the playlist page.
* ``TestLiveDatabase`` — the same clauses measured against the campaign's real
  database, each number re-derived by an independent query: if the page says
  "never played", the history is asked directly.
* ``TestTheNeverPlayedContract`` — the acceptance test itself, as a property of
  whatever the service returns: no track may appear in both the played and the
  never-played set, and the two together must be exactly the playlist.

The service's payload is built from a stub in the unit tests and from the real
database in the ``live`` ones, and the same assertions run over both.
"""

import asyncio
import html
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

from spotify_ai.analytics.schemas import (
    PlaylistArtistShare,
    PlaylistConcentration,
    PlaylistDetail,
    PlaylistFeatureAverages,
    PlaylistInsights,
    PlaylistMoodShare,
    PlaylistNeglectedTrack,
    PlaylistPlayCoverage,
    PlaylistTempoShare,
    PlaylistTrackPlay,
)
from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.db.queries import (
    MOOD_QUADRANTS,
    PLAYLIST_INSIGHTS_LIMIT_DEFAULT,
    PLAYLIST_INSIGHTS_LIMIT_MAX,
    TEMPO_EDGES,
    _PLAYLIST_MEMBER_CTE,
    _PLAYLIST_PLAYS_CTE,
    _QUADRANT_CASE,
    _TEMPO_CASE,
    playlist_artist_concentration,
    playlist_mood_distribution,
    playlist_never_played,
    playlist_play_coverage,
    playlist_tempo_distribution,
    playlist_track_plays,
)
from spotify_ai.db.session import get_db
from spotify_ai.web import pages

WEB_DIR = Path(__file__).resolve().parents[1] / "src" / "spotify_ai" / "web"
TEMPLATE = WEB_DIR / "templates" / "playlist_insights.html"
PLAYLIST_TEMPLATE = WEB_DIR / "templates" / "playlist.html"
NOW = datetime(2026, 9, 28, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _leave_the_telemetry_counters_as_found() -> Any:
    """Put the process-wide telemetry back after every test in this module.

    ``AnalyticsService._fetch_all`` records each query in ``global_telemetry``,
    and ``tests/test_analytics_service.py::TestTelemetryRecording`` asserts that
    nothing slow was recorded before it runs.  Same guard D-1's and D-2's
    modules use.
    """
    from spotify_ai.analytics.telemetry import global_telemetry

    before = (
        global_telemetry.db.total_queries,
        global_telemetry.db.total_duration_ms,
        global_telemetry.db.slow_queries_count,
    )
    yield
    global_telemetry.db.total_queries = before[0]
    global_telemetry.db.total_duration_ms = before[1]
    global_telemetry.db.slow_queries_count = before[2]


def _sql(stmt: Any) -> str:
    """The statement's SQL text, whitespace-normalised for matching."""
    return " ".join(str(stmt).split())


# ---------------------------------------------------------------------------
# 1. The statements
# ---------------------------------------------------------------------------


class TestTheStatements:
    """``playlist_tracks`` ⋈ ``listening_history`` on ``track_id``, and nothing else."""

    ALL_INSIGHT_STATEMENTS = [
        "coverage",
        "track_plays",
        "never_played",
        "tempo",
        "mood",
        "artists",
    ]

    @staticmethod
    def _statements(playlist_id: int = 1199) -> dict[str, str]:
        return {
            "coverage": _sql(playlist_play_coverage(playlist_id)),
            "track_plays": _sql(playlist_track_plays(playlist_id, limit=5)),
            "never_played": _sql(playlist_never_played(playlist_id, limit=5)),
            "tempo": _sql(playlist_tempo_distribution(playlist_id)),
            "mood": _sql(playlist_mood_distribution(playlist_id)),
            "artists": _sql(playlist_artist_concentration(playlist_id, limit=5)),
        }

    #: The three statements that read the play history — coverage, the per-track
    #: plays and the neglected list.  The other three (tempo, mood, artists) are
    #: playlist-internal: they must *not* pretend to a history they do not read.
    HISTORY_STATEMENTS = ["coverage", "track_plays", "never_played"]

    def test_the_history_statements_join_on_track_id(self) -> None:
        """The join is by track — the history has no playlist column to join on."""
        for name in self.HISTORY_STATEMENTS:
            sql = self._statements()[name]
            assert "FROM listening_history lh" in sql, name
            assert "lh.track_id" in sql, name
            # ... and the only place the playlist id is filtered is the member
            # set: the history is reached *through* those tracks, never by a
            # playlist column of its own.
            assert sql.count("pt.playlist_id = :playlist_id") == 1, name
            assert "listening_history" not in sql.split("FROM listening_history")[0], (
                name
            )

    def test_the_playlist_internal_statements_read_no_history(self) -> None:
        """Tempo, mood and artists are playlist-internal gadgets — and say so."""
        for name in ("tempo", "mood", "artists"):
            sql = self._statements()[name]
            assert "listening_history" not in sql, name
            assert "lh." not in sql, name

    def test_every_statement_counts_over_the_same_member_set(self) -> None:
        """One definition of "this playlist's tracks", shared by every figure."""
        member = " ".join(_PLAYLIST_MEMBER_CTE.split())
        assert "pt.track_id AS track_id" in member
        assert "JOIN tracks t ON t.id = pt.track_id" in member
        for name, sql in self._statements().items():
            assert member in sql, name

    def test_every_statement_reads_the_same_played_set(self) -> None:
        """Coverage, the per-track plays and the neglected list share one join."""
        plays = " ".join(_PLAYLIST_PLAYS_CTE.split())
        assert "JOIN member_rows m ON m.track_id = lh.track_id" in plays
        assert "min(lh.ts) AS first_play_at" in plays
        assert "max(lh.ts) AS last_play_at" in plays
        statements = self._statements()
        for name in ("coverage", "track_plays", "never_played"):
            assert plays in statements[name], name

    def test_the_never_played_list_is_the_complement_of_the_played_set(self) -> None:
        """``LEFT JOIN … WHERE p.track_id IS NULL``: played rows cannot be in it."""
        sql = self._statements()["never_played"]
        assert "LEFT JOIN playlist_plays p ON p.track_id = m.track_id" in sql
        assert "WHERE p.track_id IS NULL" in sql
        # No positive join to the played set could ever appear here: were it
        # there, the statement would be selecting played tracks.
        assert "JOIN playlist_plays p ON p.track_id = m.track_id" not in sql.replace(
            "LEFT JOIN playlist_plays p ON p.track_id = m.track_id", ""
        )
        assert "WHERE p.track_id IS NULL" in sql

    def test_the_coverage_counts_played_and_never_played_over_one_denominator(
        self,
    ) -> None:
        """The two counts are one query's columns, so they cannot disagree."""
        sql = self._statements()["coverage"]
        assert "(SELECT count(*) FROM distinct_tracks) AS distinct_tracks" in sql
        assert "(SELECT count(*) FROM played) AS played_tracks" in sql
        # The neglected count is the same two sub-selects subtracted: one
        # denominator, so "played + never played == distinct tracks" holds by
        # construction rather than by two queries agreeing.
        assert (
            "(SELECT count(*) FROM distinct_tracks) - (SELECT count(*) FROM played)"
            " AS never_played_tracks" in sql
        )
        # The share is selected, not divided in Python: every number on the page
        # is a column of one of these statements.
        assert "AS played_share" in sql
        assert "AS plays_per_played_track" in sql
        assert "AS total_ms_played" in sql
        assert "AS first_play_at" in sql and "AS last_play_at" in sql

    def test_the_tempo_buckets_are_the_shared_edges(self) -> None:
        """The four buckets, their edges and their labels come from TEMPO_EDGES."""
        sql = self._statements()["tempo"]
        assert sql.count(_TEMPO_CASE) == 1
        for name, _label, low, high in TEMPO_EDGES:
            assert f"bucket = '{name}'" in sql, name
            if low is None:
                expected = f"WHEN tf.tempo < {high} THEN '{name}'"
            elif high is None:
                expected = f"ELSE '{name}'"
            else:
                expected = f"WHEN tf.tempo >= {low} AND tf.tempo < {high} THEN '{name}'"
            assert expected in _TEMPO_CASE, name
        # A track with no (or a non-positive) tempo is excluded from the
        # denominator rather than defaulted into a bucket.
        assert "WHERE tf.tempo IS NOT NULL AND tf.tempo > 0" in sql
        # The denominator and each bucket's share are selected columns.
        assert "AS tracks_with_tempo" in sql
        assert all(
            f"AS {name.lower()}_share" in sql for name, _l, _lo, _hi in TEMPO_EDGES
        )

    def test_the_mood_quadrants_are_the_shared_cut(self) -> None:
        """C-3's one definition of Happy/Angry/Sad/Chill, reused verbatim."""
        sql = self._statements()["mood"]
        assert sql.count(_QUADRANT_CASE) == 1
        assert _QUADRANT_CASE.startswith("CASE WHEN tf.valence >= 0.5")
        for name in MOOD_QUADRANTS:
            assert f"quadrant = '{name}'" in sql, name
            assert f"AS {name.lower()}_share" in sql, name
        # Both axes filtered NOT NULL, so nothing falls through to the ELSE by
        # way of a missing feature row.
        assert "WHERE tf.valence IS NOT NULL AND tf.energy IS NOT NULL" in sql
        assert "AS tracks_with_mood" in sql

    def test_the_artist_concentration_is_summed_from_the_same_grouped_rows(
        self,
    ) -> None:
        """The index, the top artist and the list all come from one GROUP BY."""
        sql = self._statements()["artists"]
        assert "COALESCE(a.name, '(unknown)') AS artist_name" in sql
        assert "GROUP BY 1" in sql
        # Herfindahl: sum(share²) over every artist, SQL-computed.
        assert "power(b.tracks::numeric / NULLIF(t.tracks, 0), 2)" in sql
        assert "AS herfindahl" in sql
        assert "AS top_artist" in sql and "AS top_share" in sql
        assert "AS distinct_artists" in sql and "AS total_tracks" in sql
        # The artist list itself is bounded by :limit; the totals are not.
        assert "LIMIT :limit" in sql

    def test_the_lists_are_bounded_and_the_counts_are_not(self) -> None:
        """``:limit`` sizes the lists; the coverage counts the whole playlist."""
        for name in ("track_plays", "never_played", "artists"):
            assert "LIMIT :limit" in self._statements()[name], name
        for name in ("coverage", "tempo", "mood"):
            assert "LIMIT :limit" not in self._statements()[name], name

    @given(playlist_id=st.integers(min_value=1, max_value=10**9))
    @settings(max_examples=25, deadline=None)
    def test_any_playlist_id_is_bound_as_a_parameter(self, playlist_id: int) -> None:
        """The id is a bind parameter everywhere — never interpolated into SQL."""
        for stmt in (
            playlist_play_coverage(playlist_id),
            playlist_track_plays(playlist_id, limit=5),
            playlist_never_played(playlist_id, limit=5),
            playlist_tempo_distribution(playlist_id),
            playlist_mood_distribution(playlist_id),
            playlist_artist_concentration(playlist_id, limit=5),
        ):
            params = stmt.compile().params
            assert params["playlist_id"] == playlist_id
            assert ":playlist_id" in _sql(stmt)


# ---------------------------------------------------------------------------
# 2. The page, from a stubbed service
# ---------------------------------------------------------------------------


def _track_spotify_id(index: int) -> str:
    """A genuine-looking 22-character base62 id (the shape the deep link needs)."""
    return f"{'b' * 20}{index:02d}"


def _played(
    index: int,
    name: str,
    plays: int,
    first: datetime | None,
    last: datetime | None,
    **kw: Any,
) -> PlaylistTrackPlay:
    spotify_id = _track_spotify_id(index)
    return PlaylistTrackPlay(
        track_id=700 + index,
        position=index,
        name=name,
        artist_name="Dark Tranquillity",
        spotify_id=spotify_id,
        spotify_uri=f"spotify:track:{spotify_id}",
        duration_ms=210_000,
        play_count=plays,
        ms_played=plays * 180_000,
        first_play_at=first,
        last_play_at=last,
        **kw,
    )


def _neglected(index: int, name: str) -> PlaylistNeglectedTrack:
    spotify_id = _track_spotify_id(index)
    return PlaylistNeglectedTrack(
        track_id=900 + index,
        position=index,
        name=name,
        artist_name="Boards of Canada",
        spotify_id=spotify_id,
        spotify_uri=f"spotify:track:{spotify_id}",
        duration_ms=198_000,
    )


_UNSET: Any = object()
"""Sentinel for "the caller did not pass this block" — distinct from ``None``."""


def _default_features(tracks_with_features: int) -> PlaylistFeatureAverages:
    """The stubbed mean-feature block the real statement would return."""
    return PlaylistFeatureAverages(
        tracks_with_features=tracks_with_features,
        danceability=0.61,
        energy=0.87,
        loudness=-6.4,
        speechiness=0.05,
        acousticness=0.02,
        instrumentalness=0.31,
        liveness=0.19,
        valence=0.44,
        tempo=139.65,
    )


def _insights(
    *,
    tracks: int = 4,
    distinct_tracks: int = 4,
    played_tracks: int = 3,
    never_played_tracks: int = 1,
    never_played_rows: list[PlaylistNeglectedTrack] | None = None,
    most_played: list[PlaylistTrackPlay] | None = None,
    tempo: Any = _UNSET,
    mood: Any = _UNSET,
    tracks_with_tempo: int = 4,
    tracks_with_mood: int = 2,
    artists: Any = _UNSET,
    concentration: Any = _UNSET,
    features: Any = _UNSET,
    limit: int = PLAYLIST_INSIGHTS_LIMIT_DEFAULT,
) -> PlaylistInsights:
    """One stubbed insights payload, with the shape the real one has."""
    played_rows = most_played or [
        _played(
            0,
            "Alpha Track",
            120,
            NOW - timedelta(days=5000),
            NOW - timedelta(days=30),
        ),
        _played(
            1,
            "Beta Track",
            7,
            NOW - timedelta(days=900),
            NOW - timedelta(days=3),
        ),
    ]
    neglected_rows = (
        never_played_rows
        if never_played_rows is not None
        else [_neglected(2, "Gamma Track — never played")]
    )
    return PlaylistInsights(
        playlist_id=7,
        name="Rock & Roll",
        coverage=PlaylistPlayCoverage(
            tracks=tracks,
            distinct_tracks=distinct_tracks,
            played_tracks=played_tracks,
            never_played_tracks=never_played_tracks,
            total_plays=127,
            total_ms_played=22_860_000,
            first_play_at=NOW - timedelta(days=5000),
            last_play_at=NOW - timedelta(days=30),
            plays_per_played_track=42.33,
            played_share=round(played_tracks / distinct_tracks, 4)
            if distinct_tracks
            else 0.0,
        ),
        feature_averages=(
            _default_features(tracks) if features is _UNSET else features
        ),
        tempo=(
            [
                PlaylistTempoShare(bucket=name, label=label, track_count=1, share=0.25)
                for name, label, _low, _high in TEMPO_EDGES
            ]
            if tempo is _UNSET
            else tempo
        ),
        tracks_with_tempo=tracks_with_tempo,
        mood=(
            [
                PlaylistMoodShare(quadrant="Happy", track_count=1, share=0.5),
                PlaylistMoodShare(quadrant="Angry", track_count=1, share=0.5),
                PlaylistMoodShare(quadrant="Sad", track_count=0, share=0.0),
                PlaylistMoodShare(quadrant="Chill", track_count=0, share=0.0),
            ]
            if mood is _UNSET
            else mood
        ),
        tracks_with_mood=tracks_with_mood,
        artists=(
            [
                PlaylistArtistShare(
                    artist_name="Dark Tranquillity", tracks=2, share=0.5
                ),
                PlaylistArtistShare(
                    artist_name="Boards of Canada", tracks=1, share=0.25
                ),
            ]
            if artists is _UNSET
            else artists
        ),
        concentration=(
            PlaylistConcentration(
                distinct_artists=3,
                tracks=tracks,
                top_artist="Dark Tranquillity",
                top_tracks=2,
                top_share=0.5,
                herfindahl=0.375,
            )
            if concentration is _UNSET
            else concentration
        ),
        most_played=played_rows,
        neglected=neglected_rows,
        limit=limit,
    )


class StubInsights:
    """A service whose one playlist answers with the caller's own payload."""

    def __init__(
        self, insights: PlaylistInsights | None = None, error: Exception | None = None
    ) -> None:
        self.insights = insights
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def playlist_insights(
        self, playlist_id: int, limit: int = PLAYLIST_INSIGHTS_LIMIT_DEFAULT
    ) -> PlaylistInsights | None:
        self.calls.append({"playlist_id": playlist_id, "limit": limit})
        if self.error is not None:
            raise self.error
        return self.insights

    async def playlist_detail(
        self, playlist_id: int, **_: Any
    ) -> PlaylistDetail | None:
        return PlaylistDetail(id=playlist_id, name="Rock & Roll", limit=1)


def build_client(*, db_available: bool = True, service: Any = None) -> TestClient:
    """Minimal app carrying only the pages router, with the service stubbed."""
    app = FastAPI()
    app.state.db_available = db_available
    app.include_router(pages.router)
    app.dependency_overrides[pages.get_service] = lambda: (
        service or StubInsights(_insights())
    )
    return TestClient(app, raise_server_exceptions=False)


class TestThePage:
    """The rendered surface: coverage, distributions, concentration, never-played."""

    def test_the_coverage_block_states_every_count_the_query_returned(self) -> None:
        body = build_client().get("/playlist/7/insights").text
        assert 'data-testid="playlist-played-tracks">3<' in body
        assert 'data-testid="playlist-never-played-count">1<' in body
        assert 'data-testid="playlist-total-plays">127<' in body
        assert 'data-testid="playlist-plays-per-track">42.33<' in body
        assert 'data-testid="playlist-coverage-share">75%' in body
        assert 'data-testid="playlist-first-play"' in body
        assert 'data-testid="playlist-last-play"' in body

    def test_the_page_names_the_join_it_is_computed_from(self) -> None:
        body = build_client().get("/playlist/7/insights").text
        assert "listening_history" in body
        assert "track_id" in body
        assert "no playlist column" in body

    def test_the_tempo_distribution_renders_all_four_buckets(self) -> None:
        # ``html.unescape`` because the labels carry "< 90 BPM" and "> 150 BPM",
        # which the template escapes — the rendered page shows the real label.
        body = html.unescape(build_client().get("/playlist/7/insights").text)
        for name, label, _low, _high in TEMPO_EDGES:
            assert f'data-tempo-bucket="{name}"' in body, name
            assert label in body, name
        assert 'data-testid="playlist-tempo-coverage"' in body
        assert "over 4 of 4 tracks with a measured tempo" in body
        assert body.count('data-testid="tempo-bucket-count"') == len(TEMPO_EDGES)

    def test_the_mood_distribution_renders_all_four_quadrants(self) -> None:
        body = build_client().get("/playlist/7/insights").text
        for name in MOOD_QUADRANTS:
            assert f'data-mood-quadrant="{name}"' in body, name
        assert body.count('data-testid="mood-quadrant-count"') == len(MOOD_QUADRANTS)
        assert "over 2 of 4 tracks with measured valence and energy" in body

    def test_the_artist_concentration_states_the_index_and_the_top_artist(self) -> None:
        body = build_client().get("/playlist/7/insights").text
        assert "Dark Tranquillity" in body
        assert 'data-testid="playlist-artist-summary"' in body
        assert "3 artists" in body
        assert "HHI 0.375" in body
        assert body.count('data-testid="artist-track-count"') == 2

    def test_the_first_and_last_play_of_each_track_are_rendered(self) -> None:
        body = build_client().get("/playlist/7/insights").text
        assert body.count('data-testid="most-played-first-play"') == 2
        assert body.count('data-testid="most-played-last-play"') == 2
        assert 'data-testid="most-played-count">120 plays<' in body
        assert 'data-testid="most-played-count">7 plays<' in body
        assert "Bad Track" not in body

    def test_the_neglected_list_renders_the_never_played_tracks(self) -> None:
        body = build_client().get("/playlist/7/insights").text
        assert 'data-testid="playlist-neglected-note"' in body
        assert "Gamma Track — never played" in body
        assert 'data-testid="neglected-flag">never played<' in body
        assert 'data-testid="playlist-neglected-summary">showing 1 of 1<' in body

    def test_a_fully_played_playlist_states_that_instead_of_an_empty_list(self) -> None:
        """The two absences are different sentences: none vs unmeasured."""
        insights = _insights(
            played_tracks=4,
            never_played_tracks=0,
            never_played_rows=[],
        )
        body = (
            build_client(service=StubInsights(insights))
            .get("/playlist/7/insights")
            .text
        )
        assert 'data-testid="playlist-neglected-empty"' in body
        assert "Every track in this playlist has been played at least once." in body
        assert "data-neglected-row" not in body

    def test_a_playlist_with_no_features_says_so_rather_than_drawing_a_zero(
        self,
    ) -> None:
        insights = _insights(
            tracks_with_tempo=0,
            tracks_with_mood=0,
            tempo=[],
            mood=[],
            features=None,
            concentration=PlaylistConcentration(distinct_artists=0, tracks=0),
            artists=[],
        )
        body = (
            build_client(service=StubInsights(insights))
            .get("/playlist/7/insights")
            .text
        )
        assert 'data-testid="playlist-tempo-empty"' in body
        assert 'data-testid="playlist-mood-empty"' in body
        assert 'data-testid="playlist-artists-empty"' in body
        assert 'data-testid="playlist-insights-feature-coverage"' not in body
        assert "data-tempo-bucket" not in body

    def test_the_insights_link_sits_on_the_playlist_page(self) -> None:
        """*View insights* is an affordance of the playlist it belongs to."""
        body = build_client().get("/playlist/7").text
        assert 'data-testid="playlist-insights-link"' in body
        assert 'href="/playlist/7/insights"' in body
        assert "View insights" in body

    def test_the_page_links_back_to_the_playlist_it_describes(self) -> None:
        body = build_client().get("/playlist/7/insights").text
        assert 'data-testid="playlist-insights-back" href="/playlist/7"' in body

    def test_a_missing_playlist_is_a_404_and_not_a_degraded_page(self) -> None:
        client = build_client(service=StubInsights(None))
        response = client.get("/playlist/7/insights")
        assert response.status_code == 404
        assert "No such playlist" in response.text
        assert "degraded-banner" not in response.text

    def test_a_failed_read_degrades_instead_of_claiming_zero(self) -> None:
        client = build_client(service=StubInsights(error=RuntimeError("boom")))
        response = client.get("/playlist/7/insights")
        assert response.status_code == 200
        assert "degraded-banner" in response.text
        assert "No such playlist" not in response.text
        assert "could not be computed" in response.text

    def test_an_offline_database_degrades_without_calling_the_service(self) -> None:
        stub = StubInsights(_insights())
        response = build_client(db_available=False, service=stub).get(
            "/playlist/7/insights"
        )
        assert response.status_code == 200
        assert "degraded-banner" in response.text
        assert stub.calls == []

    def test_the_limit_reaches_the_service_and_is_bounded_by_the_route(self) -> None:
        stub = StubInsights(_insights())
        client = build_client(service=stub)
        assert client.get("/playlist/7/insights?limit=5").status_code == 200
        assert stub.calls[-1]["limit"] == 5
        # The route refuses a page size the query would clamp anyway: a silent
        # clamp hides a caller's mistake, a 422 states it.
        assert client.get("/playlist/7/insights?limit=0").status_code == 422
        assert (
            client.get(f"/playlist/7/insights?limit={PLAYLIST_INSIGHTS_LIMIT_MAX + 1}")
        ).status_code == 422
        assert (
            client.get(f"/playlist/7/insights?limit={PLAYLIST_INSIGHTS_LIMIT_MAX}")
        ).status_code == 200

    def test_the_playlist_id_reaches_the_service(self) -> None:
        stub = StubInsights(_insights())
        build_client(service=stub).get("/playlist/1234/insights")
        assert stub.calls == [
            {"playlist_id": 1234, "limit": PLAYLIST_INSIGHTS_LIMIT_DEFAULT}
        ]


# ---------------------------------------------------------------------------
# 3. The acceptance clause, on any payload the service hands out
# ---------------------------------------------------------------------------

_ROW_TRACK_ID = re.compile(r'data-track-id="(\d+)"')


def _never_played_track_ids(body: str) -> set[int]:
    """The track ids in the rendered neglected section.

    Read row by row — each neglected ``<li>`` carries ``data-neglected-row`` and
    stops at its own ``</li>`` — so a later section's rows on the same page (the
    most-played list, whose track ids overlap the neglected ones by design when
    the neglected ones are also listed there with zero plays) cannot leak into
    the set being asserted.
    """
    neglected: set[int] = set()
    for row in body.split("data-neglected-row")[1:]:
        row = row.split("</li>", 1)[0]
        track = _ROW_TRACK_ID.search(row)
        if track:
            neglected.add(int(track.group(1)))
    assert neglected or "data-playlist-neglected" in body
    return neglected


def _played_track_ids(body: str) -> set[int]:
    """The track ids the rendered most-played rows carry a play count for."""
    played = set()
    for row in body.split("data-most-played-row")[1:]:
        row = row.split("</li>", 1)[0]
        count = re.search(r'data-play-count="(\d+)"', row)
        track = _ROW_TRACK_ID.search(row)
        if count and track and int(count.group(1)) > 0:
            played.add(int(track.group(1)))
    return played


class TestTheNeverPlayedContract:
    """The roadmap's clause: the "never played" list excludes played tracks."""

    def test_the_two_sets_are_disjoint_on_a_stubbed_payload(self) -> None:
        body = build_client().get("/playlist/7/insights").text
        assert _never_played_track_ids(body) & _played_track_ids(body) == set()
        assert _never_played_track_ids(body)
        assert _played_track_ids(body)

    def test_the_contract_holds_whatever_the_payload_says(self) -> None:
        """Redrawn with played and neglected rows deliberately overlapping ids.

        The page cannot repair a payload that contradicts itself; what this pins
        is that it renders the neglected list from ``neglected`` alone and the
        play counts from ``most_played`` alone — so a played track can only ever
        reach the never-played list if the *query* put it there, which is what
        the SQL complement test above forbids.
        """
        both = _neglected(0, "Overlapping Track")
        insights = _insights(
            never_played_rows=[_neglected(1, "Truly Neglected"), both],
            most_played=[
                _played(
                    0,
                    "Alpha Track",
                    5,
                    NOW - timedelta(days=10),
                    NOW - timedelta(days=1),
                )
            ],
        )
        body = (
            build_client(service=StubInsights(insights))
            .get("/playlist/7/insights")
            .text
        )
        assert _never_played_track_ids(body) == {900, 901}
        assert _played_track_ids(body) == {700}
        assert _never_played_track_ids(body) & _played_track_ids(body) == set()


def assert_never_played_excludes_played(insights: PlaylistInsights) -> None:
    """The acceptance clause, stated over one payload (used by the live tests)."""
    played = {t.track_id for t in insights.most_played if t.play_count > 0}
    never = {t.track_id for t in insights.neglected}
    assert never & played == set(), "a played track appeared in the never-played list"
    assert len(never) == len(insights.neglected), "the neglected list repeats a track"


# ---------------------------------------------------------------------------
# 4. The same clauses against the real database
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


async def _a_playlist_with_tracks(
    service: AnalyticsService, session: Any, *, lo: int = 40, hi: int = 120
) -> int:
    """The smallest real playlist whose track count sits in *lo*..*hi*."""
    row = (
        await session.execute(
            text(
                """
                SELECT pt.playlist_id
                FROM playlist_tracks pt
                JOIN tracks t ON t.id = pt.track_id
                GROUP BY pt.playlist_id
                HAVING count(*) BETWEEN :lo AND :hi
                ORDER BY count(*) ASC, pt.playlist_id ASC
                LIMIT 1
                """
            ),
            {"lo": lo, "hi": hi},
        )
    ).first()
    if row is None:
        pytest.skip("the database has no playlist in that size range")
    return int(row[0])


@pytest.mark.live
class TestLiveDatabase:
    """D-6's three clauses, measured against the campaign's own data."""

    def test_the_never_played_list_excludes_played_tracks(self) -> None:
        """The acceptance test: the complement, asked of the history directly."""

        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            playlist_id = await _a_playlist_with_tracks(service, session)
            insights = await service.playlist_insights(
                playlist_id, limit=PLAYLIST_INSIGHTS_LIMIT_MAX
            )
            assert insights is not None
            playlist_tracks = {
                int(r[0])
                for r in (
                    await session.execute(
                        text(
                            """
                            SELECT DISTINCT pt.track_id
                            FROM playlist_tracks pt JOIN tracks t ON t.id = pt.track_id
                            WHERE pt.playlist_id = :pid
                            """
                        ),
                        {"pid": playlist_id},
                    )
                )
            }
            played = {
                int(r[0])
                for r in (
                    await session.execute(
                        text(
                            """
                            SELECT DISTINCT lh.track_id
                            FROM listening_history lh
                            WHERE lh.track_id = ANY(:ids)
                            """
                        ),
                        {"ids": list(playlist_tracks)},
                    )
                )
            }
            return {
                "playlist_id": playlist_id,
                "insights": insights,
                "playlist_tracks": playlist_tracks,
                "played": played,
                "never": {t.track_id for t in insights.neglected},
            }

        result = _live(check)
        insights = result["insights"]
        assert_never_played_excludes_played(insights)
        # The history's own answer, independent of the query under test.
        assert result["played"] <= result["playlist_tracks"]
        assert result["never"] & result["played"] == set()
        assert result["never"] <= result["playlist_tracks"]
        assert result["played"] | result["never"] == result["playlist_tracks"]
        assert insights.coverage.played_tracks == len(result["played"])
        assert insights.coverage.never_played_tracks == len(
            result["playlist_tracks"] - result["played"]
        )
        # Every neglected row is one no play event names.
        for track in insights.neglected:
            assert track.track_id not in result["played"]

    def test_every_number_is_traceable_to_a_query(self) -> None:
        """Each figure re-derived by an independent statement, and compared."""

        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            playlist_id = await _a_playlist_with_tracks(service, session)
            insights = await service.playlist_insights(playlist_id, limit=10)
            assert insights is not None
            independent = (
                await session.execute(
                    text(
                        """
                        WITH member AS (
                            SELECT DISTINCT pt.track_id AS track_id
                            FROM playlist_tracks pt JOIN tracks t ON t.id = pt.track_id
                            WHERE pt.playlist_id = :pid
                        ),
                        plays AS (
                            SELECT lh.track_id, count(*) AS n, sum(lh.ms_played) AS ms,
                                   min(lh.ts) AS first_at, max(lh.ts) AS last_at
                            FROM listening_history lh JOIN member m ON m.track_id = lh.track_id
                            GROUP BY lh.track_id
                        )
                        SELECT
                            (SELECT count(*) FROM member) AS distinct_tracks,
                            (SELECT count(*) FROM plays) AS played_tracks,
                            (SELECT COALESCE(sum(n), 0) FROM plays) AS plays,
                            (SELECT COALESCE(sum(ms), 0) FROM plays) AS ms_played,
                            (SELECT min(first_at) FROM plays) AS first_at,
                            (SELECT max(last_at) FROM plays) AS last_at
                        """
                    ),
                    {"pid": playlist_id},
                )
            ).one()
            return {
                "insights": insights,
                "distinct_tracks": int(independent[0]),
                "played_tracks": int(independent[1]),
                "plays": int(independent[2]),
                "ms_played": int(independent[3]),
                "first_at": independent[4],
                "last_at": independent[5],
            }

        result = _live(check)
        coverage = result["insights"].coverage
        assert coverage.distinct_tracks == result["distinct_tracks"]
        assert coverage.played_tracks == result["played_tracks"]
        assert coverage.never_played_tracks == (
            result["distinct_tracks"] - result["played_tracks"]
        )
        assert coverage.total_plays == result["plays"]
        assert coverage.total_ms_played == result["ms_played"]
        assert coverage.first_play_at == result["first_at"]
        assert coverage.last_play_at == result["last_at"]
        if result["played_tracks"]:
            expected = round(result["plays"] / result["played_tracks"], 2)
            assert abs(coverage.plays_per_played_track - expected) < 0.01
            expected_share = round(
                result["played_tracks"] / result["distinct_tracks"], 4
            )
            assert abs(coverage.played_share - expected_share) < 0.001

    def test_the_distributions_sum_to_their_own_denominators(self) -> None:
        """Tempo buckets and mood quadrants tile the tracks they claim to cover."""

        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            playlist_id = await _a_playlist_with_tracks(service, session)
            insights = await service.playlist_insights(playlist_id, limit=5)
            assert insights is not None
            denominated = (
                await session.execute(
                    text(
                        """
                        WITH member AS (
                            SELECT pt.track_id AS track_id
                            FROM playlist_tracks pt JOIN tracks t ON t.id = pt.track_id
                            WHERE pt.playlist_id = :pid
                        )
                        SELECT
                            count(*) FILTER (WHERE tf.tempo IS NOT NULL AND tf.tempo > 0)
                                AS with_tempo,
                            count(*) FILTER (WHERE tf.valence IS NOT NULL
                                               AND tf.energy IS NOT NULL) AS with_mood
                        FROM member m
                        JOIN track_features tf ON tf.track_id = m.track_id
                        """
                    ),
                    {"pid": playlist_id},
                )
            ).one()
            return {
                "insights": insights,
                "with_tempo": int(denominated[0]),
                "with_mood": int(denominated[1]),
            }

        result = _live(check)
        insights = result["insights"]
        assert [b.bucket for b in insights.tempo] == [
            n for n, _l, _lo, _hi in TEMPO_EDGES
        ]
        assert [b.quadrant for b in insights.mood] == list(MOOD_QUADRANTS)
        assert insights.tracks_with_tempo == result["with_tempo"]
        assert insights.tracks_with_mood == result["with_mood"]
        assert sum(b.track_count for b in insights.tempo) == insights.tracks_with_tempo
        assert sum(b.track_count for b in insights.mood) == insights.tracks_with_mood
        for bucket in insights.tempo:
            if insights.tracks_with_tempo:
                expected = bucket.track_count / insights.tracks_with_tempo
                assert abs(bucket.share - expected) < 0.001
        for quadrant in insights.mood:
            if insights.tracks_with_mood:
                expected = quadrant.track_count / insights.tracks_with_mood
                assert abs(quadrant.share - expected) < 0.001

    def test_the_artist_concentration_matches_its_own_grouping(self) -> None:
        """The share, the top artist and the Herfindahl come from one GROUP BY."""

        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            playlist_id = await _a_playlist_with_tracks(service, session)
            insights = await service.playlist_insights(
                playlist_id, limit=PLAYLIST_INSIGHTS_LIMIT_MAX
            )
            assert insights is not None
            grouped = (
                await session.execute(
                    text(
                        """
                        SELECT COALESCE(a.name, '(unknown)') AS artist_name, count(*) AS n
                        FROM playlist_tracks pt
                        JOIN tracks t ON t.id = pt.track_id
                        LEFT JOIN artists a ON a.id = t.artist_id
                        WHERE pt.playlist_id = :pid
                        GROUP BY 1
                        ORDER BY n DESC, artist_name
                        """
                    ),
                    {"pid": playlist_id},
                )
            ).all()
            return {
                "insights": insights,
                "grouped": [(str(r[0]), int(r[1])) for r in grouped],
            }

        result = _live(check)
        insights = result["insights"]
        grouped = result["grouped"]
        total = sum(n for _name, n in grouped)
        assert insights.concentration.tracks == total
        assert insights.concentration.distinct_artists == len(grouped)
        assert insights.concentration.top_artist == grouped[0][0]
        assert insights.concentration.top_tracks == grouped[0][1]
        assert [a.artist_name for a in insights.artists] == [
            name for name, _n in grouped[: insights.limit]
        ]
        assert [a.tracks for a in insights.artists] == [
            n for _name, n in grouped[: insights.limit]
        ]
        # The shares sum to 1 over the whole playlist, not over the page of it.
        assert abs(sum(n / total for _name, n in grouped) - 1.0) < 1e-6
        assert abs(insights.concentration.top_share - grouped[0][1] / total) < 0.001
        expected_hhi = round(sum((n / total) ** 2 for _name, n in grouped), 4)
        assert abs(insights.concentration.herfindahl - expected_hhi) < 0.001
        assert (
            insights.concentration.herfindahl <= insights.concentration.top_share + 1e-9
        )

    def test_the_per_track_plays_carry_the_first_and_last_play(self) -> None:
        """Most-played first, and each row's moments match the history's own."""

        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            playlist_id = await _a_playlist_with_tracks(service, session)
            insights = await service.playlist_insights(playlist_id, limit=10)
            assert insights is not None
            rows = (
                await session.execute(
                    text(
                        """
                        WITH member AS (
                            SELECT DISTINCT pt.track_id AS track_id
                            FROM playlist_tracks pt JOIN tracks t ON t.id = pt.track_id
                            WHERE pt.playlist_id = :pid
                        )
                        SELECT lh.track_id, count(*), min(lh.ts), max(lh.ts)
                        FROM listening_history lh JOIN member m ON m.track_id = lh.track_id
                        GROUP BY lh.track_id
                        ORDER BY count(*) DESC, max(lh.ts) DESC NULLS LAST
                        LIMIT 10
                        """
                    ),
                    {"pid": playlist_id},
                )
            ).all()
            return {
                "insights": insights,
                "expected": [(int(r[0]), int(r[1]), r[2], r[3]) for r in rows],
            }

        result = _live(check)
        top = result["insights"].most_played
        assert [t.track_id for t in top[: len(result["expected"])]] == [
            track_id for track_id, _n, _f, _l in result["expected"]
        ]
        for row, (track_id, plays, first_at, last_at) in zip(
            top, result["expected"], strict=False
        ):
            assert row.track_id == track_id
            assert row.play_count == plays
            assert row.first_play_at == first_at
            assert row.last_play_at == last_at
        # Sorted by plays, descending, over the rows that were returned.
        counts = [t.play_count for t in top]
        assert counts == sorted(counts, reverse=True)
        # A row with plays always carries both moments; a row with none carries
        # neither — never a fabricated timestamp.
        for track in top:
            assert (track.play_count == 0) == (track.first_play_at is None)
            assert (track.play_count == 0) == (track.last_play_at is None)

    def test_the_neglected_list_is_playlist_order_and_never_played(self) -> None:
        """A track with a play cannot be missing from the played set it came from."""

        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            playlist_id = await _a_playlist_with_tracks(service, session)
            insights = await service.playlist_insights(
                playlist_id, limit=PLAYLIST_INSIGHTS_LIMIT_MAX
            )
            assert insights is not None
            played = (
                await session.execute(
                    text(
                        """
                        SELECT DISTINCT lh.track_id
                        FROM listening_history lh
                        WHERE lh.track_id IN (
                            SELECT pt.track_id FROM playlist_tracks pt
                            WHERE pt.playlist_id = :pid
                        )
                        """
                    ),
                    {"pid": playlist_id},
                )
            ).all()
            positions = (
                await session.execute(
                    text(
                        "SELECT track_id, min(position) FROM playlist_tracks "
                        "WHERE playlist_id = :pid GROUP BY track_id"
                    ),
                    {"pid": playlist_id},
                )
            ).all()
            return {
                "insights": insights,
                "played": {int(r[0]) for r in played},
                "positions": {int(r[0]): int(r[1]) for r in positions},
            }

        result = _live(check)
        insights = result["insights"]
        assert_never_played_excludes_played(insights)
        positions = [t.position for t in insights.neglected]
        assert positions == sorted(positions)
        for track in insights.neglected:
            assert track.track_id not in result["played"]
            assert track.position == result["positions"][track.track_id]
        # The list is the query's limit or the whole neglected set, whichever is
        # smaller: a short list is the end of the list, not a truncated one.
        assert len(insights.neglected) == min(
            insights.coverage.never_played_tracks, insights.limit
        )

    def test_the_coverage_count_is_the_playlist_count_d2_counts(self) -> None:
        """Two statements over the same join must not disagree about the playlist."""

        async def check(service: AnalyticsService, session: Any) -> list[Any]:
            playlist_id = await _a_playlist_with_tracks(service, session)
            insights = await service.playlist_insights(playlist_id, limit=5)
            detail = await service.playlist_detail(playlist_id, limit=5)
            assert insights is not None and detail is not None
            return [insights.coverage.tracks, detail.track_count]

        counts = _live(check)
        assert counts[0] == counts[1] > 0

    def test_the_limit_is_clamped_to_the_maximum(self) -> None:
        """A caller asking for more than the cap gets the cap, not a huge scan."""

        async def check(service: AnalyticsService, session: Any) -> PlaylistInsights:
            playlist_id = await _a_playlist_with_tracks(service, session)
            insights = await service.playlist_insights(playlist_id, limit=10_000)
            assert insights is not None
            return insights

        insights = _live(check)
        assert insights.limit == PLAYLIST_INSIGHTS_LIMIT_MAX

    def test_a_playlist_the_catalogue_lacks_is_none_and_a_404(self) -> None:
        """Absence is not a failed read, on the service and on the page."""

        async def check(service: AnalyticsService, session: Any) -> Any:
            return await service.playlist_insights(10**9)

        assert _live(check) is None
        response = _live_app_client().get("/playlist/999999999/insights")
        assert response.status_code == 404
        assert "No such playlist" in response.text

    def test_the_page_renders_a_real_playlist_from_the_real_database(self) -> None:
        """End to end: the route, the eight statements, the rendered page."""

        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            playlist_id = await _a_playlist_with_tracks(service, session)
            insights = await service.playlist_insights(playlist_id, limit=5)
            assert insights is not None
            return {
                "playlist_id": playlist_id,
                "insights": insights,
            }

        result = _live(check)
        insights = result["insights"]
        response = _live_app_client().get(
            f"/playlist/{result['playlist_id']}/insights?limit=5"
        )
        assert response.status_code == 200
        body = response.text
        assert (
            f'data-testid="playlist-never-played-count">{insights.coverage.never_played_tracks:,}<'
            in body
        )
        assert (
            f'data-testid="playlist-played-tracks">{insights.coverage.played_tracks:,}<'
            in body
        )
        assert body.count('data-testid="tempo-bucket-count"') == len(TEMPO_EDGES)
        assert body.count('data-testid="mood-quadrant-count"') == len(MOOD_QUADRANTS)
        assert _never_played_track_ids(body) == {t.track_id for t in insights.neglected}
        assert _never_played_track_ids(body) & _played_track_ids(body) == set()


def test_the_templates_exist_and_extend_the_base() -> None:
    """The two templates D-6 touches are shipped, and both extend base.html."""
    for path in (TEMPLATE, PLAYLIST_TEMPLATE):
        assert path.exists(), path
        assert '{% extends "base.html" %}' in path.read_text(encoding="utf-8"), path
    assert "playlist-insights-link" in PLAYLIST_TEMPLATE.read_text(encoding="utf-8")
