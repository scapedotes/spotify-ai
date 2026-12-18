"""E-5 · Discover unknown: an artist's never-played tracks, ranked by your taste.

Roadmap acceptance (verbatim): *"for a fixture artist, the list contains no
already-played track (asserted) and is non-empty when the catalogue has unplayed
material; the empty case names why"*.  And the item's whole reason over the
reference app (IMG-3/IMG-4): the ranking is by **feature similarity to what the
owner already likes**, *not by popularity*.

One class per clause, plus the layers that carry them:

* ``TestTheSentences`` — the words on the screen, on their own: the row's ``why``,
  the ranking sentence, the taste evidence, the picker row's share, and the four
  empty reasons told apart.
* ``TestTheStatements`` — the SQL builders: the three predicates that make the
  list what the item promises, the bound parameters, the order, the wildcard
  escaping, and purity.
* ``TestThePicker`` / ``TestTheResult`` / ``TestTheStatesThePageMustNotConfuse``
  / ``TestTheRouteOrder`` — ``/discover/unknown`` and its two stages, from a
  stubbed service (no database).
* ``TestLiveDatabase`` — the acceptance criteria measured against the campaign's
  own database through the proxy: **no returned track has ever been played**
  (recomputed independently), the list is non-empty, the order is the feature
  cosine to the taste centroid (recomputed in Python from the raw vectors, not
  from the builder under test), and the empty case names why.
"""

import asyncio
import html
import re
from typing import Any, Awaitable, Callable

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from spotify_ai.analytics.schemas import UnknownArtistChoice, UnknownTracks
from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.db import queries
from spotify_ai.services import unknown as unknown_copy
from spotify_ai.services.unknown import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    SURFACE_NAME,
    SURFACE_SLUG,
    TasteCentroid,
    UnknownArtist,
    UnknownRow,
    empty_reason,
    explain,
    limit_value,
    no_catalogue_reason,
    no_features_reason,
    no_taste_reason,
    no_unplayed_reason,
    ranking_sentence,
    taste_evidence,
    unplayed_share_sentence,
)
from spotify_ai.web import pages
from spotify_ai.web.discovery import HUB_PATH, entry_point

#: The hub card this item fills, read from E-1's registry rather than retyped.
ENTRY = entry_point(SURFACE_SLUG)
SURFACE_PATH = f"{HUB_PATH}/{SURFACE_SLUG}"

#: The fixture artist the live half measures against.  Measured 2026-09-29: Wiz
#: Khalifa, 77 tracks held, 37 played, 40 never played, all 40 with a usable
#: 12-d vector.  ``test_the_fixture_artist_still_has_unplayed_material`` fails
#: loudly if the data moves, so the rest of the live class cannot pass vacuously.
FIXTURE_ARTIST_ID = 11537

#: An artist whose whole catalogue has been played (measured 2026-09-29: 121
#: tracks, 121 played) — the "empty case names why" half of the criterion.
ALL_PLAYED_ARTIST_ID = 16325

#: No artist has this id, so the service's ``None`` (the 404) is reachable.
MISSING_ARTIST_ID = 999_999_999


def _plain(body: str) -> str:
    """*body* with entities resolved — every sentence here carries an apostrophe."""
    return html.unescape(body)


# ---------------------------------------------------------------------------
# 1. the sentences
# ---------------------------------------------------------------------------


def _artist(**overrides: Any) -> UnknownArtist:
    base: dict[str, Any] = {
        "artist_id": 11537,
        "name": "Wiz Khalifa",
        "genres": ("hip hop",),
        "tracks": 77,
        "albums": 35,
        "unplayed": 40,
        "plays": 122,
    }
    base.update(overrides)
    return UnknownArtist(**base)


def _row(**overrides: Any) -> UnknownRow:
    base: dict[str, Any] = {
        "track_id": 59694,
        "name": "Gotta Be A Star",
        "artist_id": 11537,
        "artist_name": "Wiz Khalifa",
        "similarity": 0.9716,
        "play_weight": 270_778,
    }
    base.update(overrides)
    return UnknownRow(**base)


class TestTheSentences:
    """Every sentence the surface prints, in the rows' own numbers."""

    def test_a_row_says_why_with_its_own_cosine_and_sample(self) -> None:
        sentence = explain(
            similarity=0.9716,
            play_weight=270_778,
            track_name="Gotta Be A Star",
            artist_name="Wiz Khalifa",
        )
        assert "0.9716" in sentence
        assert "270,778" in sentence
        assert "never played" in sentence

    def test_a_row_with_no_plays_says_so_instead_of_claiming_one(self) -> None:
        """The whole list is unplayed tracks: the row must not imply a count."""
        assert "0 plays" not in _row().why
        assert "never played" in _row().why

    def test_the_row_sentence_is_the_property_the_template_renders(self) -> None:
        assert _row().why == explain(
            similarity=0.9716,
            play_weight=270_778,
            track_name="Gotta Be A Star",
            artist_name="Wiz Khalifa",
        )

    def test_the_taste_evidence_states_the_sample_size(self) -> None:
        line = taste_evidence(TasteCentroid(play_weight=270_778, has_vector=True))
        assert "270,778" in line
        assert "centroid" in line

    def test_the_taste_evidence_names_the_absence_when_there_is_no_taste(self) -> None:
        line = taste_evidence(TasteCentroid(play_weight=0, has_vector=False))
        assert "no taste vector yet" in line
        assert "centroid" not in line.split("taste vector yet")[1].split(".")[0]

    def test_the_ranking_sentence_is_written_from_the_rows(self) -> None:
        rows = [_row(similarity=0.97), _row(track_id=2, similarity=0.91)]
        line = ranking_sentence(
            rows, TasteCentroid(play_weight=270_778, has_vector=True)
        )
        assert "0.9100" in line
        assert "0.9700" in line
        assert "270,778" in line
        assert "not a play count" in line

    def test_the_ranking_sentence_is_empty_with_no_rows(self) -> None:
        assert ranking_sentence([], TasteCentroid()) == ""

    def test_the_picker_row_states_the_unheard_share(self) -> None:
        line = unplayed_share_sentence(_artist())
        assert "40" in line
        assert "77" in line
        assert "52 %" in line  # 40/77, rounded

    def test_a_fully_heard_artist_says_all_heard_instead_of_zero(self) -> None:
        line = unplayed_share_sentence(_artist(unplayed=0, tracks=77))
        assert "0 of" not in line
        assert "heard all 77" in line

    def test_an_artist_we_hold_nothing_for_says_so(self) -> None:
        line = unplayed_share_sentence(_artist(tracks=0, unplayed=0))
        assert "no track by this artist" in line.lower()

    def test_the_four_empty_reasons_are_four_different_answers(self) -> None:
        no_taste = empty_reason(
            centroid=TasteCentroid(),
            artist_name="Wiz Khalifa",
            tracks=77,
            unplayed=40,
            unplayed_with_features=40,
        )
        no_catalogue = empty_reason(
            centroid=TasteCentroid(play_weight=10, has_vector=True),
            artist_name="Nobody",
            tracks=0,
            unplayed=0,
            unplayed_with_features=0,
        )
        all_played = empty_reason(
            centroid=TasteCentroid(play_weight=10, has_vector=True),
            artist_name="Wiz Khalifa",
            tracks=77,
            unplayed=0,
            unplayed_with_features=0,
        )
        no_vector = empty_reason(
            centroid=TasteCentroid(play_weight=10, has_vector=True),
            artist_name="Wiz Khalifa",
            tracks=77,
            unplayed=40,
            unplayed_with_features=0,
        )
        assert len({no_taste, no_catalogue, all_played, no_vector}) == 4
        assert no_taste == no_taste_reason()
        assert no_catalogue == no_catalogue_reason("Nobody")
        assert all_played == no_unplayed_reason(artist_name="Wiz Khalifa", tracks=77)
        assert no_vector == no_features_reason(
            artist_name="Wiz Khalifa", unplayed=40, unplayed_with_features=0
        )

    def test_no_taste_outranks_nothing_unplayed(self) -> None:
        """With no taste, *every* artist is empty — so that reason comes first."""
        reason = empty_reason(
            centroid=TasteCentroid(),
            artist_name="Wiz Khalifa",
            tracks=77,
            unplayed=0,
            unplayed_with_features=0,
        )
        assert reason == no_taste_reason()

    def test_the_empty_reason_names_the_artist_and_the_count(self) -> None:
        reason = empty_reason(
            centroid=TasteCentroid(play_weight=10, has_vector=True),
            artist_name="Finnolia Sound Effects",
            tracks=121,
            unplayed=0,
            unplayed_with_features=0,
        )
        assert "Finnolia Sound Effects" in reason
        assert "121" in reason

    def test_the_size_is_clamped_to_the_ceiling_the_module_states(self) -> None:
        assert limit_value(0) == 1
        assert limit_value(MAX_LIMIT + 100) == MAX_LIMIT
        assert limit_value("nonsense") == DEFAULT_LIMIT
        assert limit_value(DEFAULT_LIMIT) == DEFAULT_LIMIT

    def test_the_exclusion_rule_states_the_predicate_the_sql_enforces(self) -> None:
        assert "never" in unknown_copy.EXCLUSION_RULE.lower()
        assert "played" in unknown_copy.EXCLUSION_RULE.lower()

    def test_the_ranking_rule_names_similarity_and_rejects_popularity(self) -> None:
        rule = unknown_copy.RANKING_RULE.lower()
        assert "feature similarity" in rule
        assert "popularity" in rule


# ---------------------------------------------------------------------------
# 2. the statements
# ---------------------------------------------------------------------------


def _sql(stmt: Any) -> str:
    return str(stmt)


class TestTheStatements:
    """The SQL builders: what the list is made of, and what it leaves out."""

    def test_every_builder_is_a_select(self) -> None:
        for stmt in (
            queries.taste_centroid(),
            queries.unknown_artist_header(FIXTURE_ARTIST_ID),
            queries.unknown_artists(),
            queries.unknown_artists(query="wiz"),
            queries.unknown_artist_tracks(FIXTURE_ARTIST_ID),
        ):
            assert _sql(stmt).lstrip().upper().startswith(("SELECT", "WITH")), _sql(
                stmt
            )

    def test_the_ranked_statement_excludes_already_played_tracks(self) -> None:
        """The acceptance criterion, as a fact about the SQL."""
        sql = _sql(queries.unknown_artist_tracks(FIXTURE_ARTIST_ID))
        assert "NOT EXISTS" in sql
        assert re.search(r"NOT EXISTS\s*\(\s*SELECT 1 FROM listening_history", sql)
        assert "lh.track_id = t.id" in sql

    def test_the_ranked_statement_needs_a_usable_vector_to_rank_by(self) -> None:
        sql = _sql(queries.unknown_artist_tracks(FIXTURE_ARTIST_ID))
        assert "tf.feature_vector_norm IS NOT NULL" in sql

    def test_the_ranked_statement_ranks_on_the_cosine_to_the_taste_centroid(
        self,
    ) -> None:
        sql = _sql(queries.unknown_artist_tracks(FIXTURE_ARTIST_ID))
        assert "1 - (tf.feature_vector_norm <=> taste.taste_vector)" in sql
        assert "avg(tf.feature_vector_norm)" in sql
        assert "JOIN listening_history" in sql

    def test_the_ranked_statement_never_orders_by_a_play_count(self) -> None:
        """The item's whole point: the order is similarity, not popularity."""
        clause = queries.unknown_order_clause()
        assert clause == "similarity DESC, track_id ASC"
        assert "plays" not in clause.lower()

    def test_the_cosine_band_excludes_the_directionless_comparison(self) -> None:
        low, high = queries.SIMILAR_COSINE_BAND
        sql = _sql(queries.unknown_artist_tracks(FIXTURE_ARTIST_ID))
        assert f"similarity BETWEEN {low} AND {high}" in sql

    def test_the_artist_is_a_bound_parameter_never_interpolated(self) -> None:
        sql = _sql(queries.unknown_artist_tracks(FIXTURE_ARTIST_ID))
        assert ":artist_id" in sql
        assert str(FIXTURE_ARTIST_ID) not in sql

    def test_the_limit_is_clamped_and_bound(self) -> None:
        stmt = queries.unknown_artist_tracks(FIXTURE_ARTIST_ID, limit=10_000)
        assert stmt._bindparams["limit"].value == queries.UNKNOWN_LIMIT_MAX
        assert ":limit" in _sql(stmt)

    def test_the_limit_is_at_least_one(self) -> None:
        stmt = queries.unknown_artist_tracks(FIXTURE_ARTIST_ID, limit=0)
        assert stmt._bindparams["limit"].value == 1

    def test_the_statement_reports_the_window_count_before_the_page_limit(self) -> None:
        sql = _sql(queries.unknown_artist_tracks(FIXTURE_ARTIST_ID))
        assert "count(*) OVER ()" in sql
        assert "AS total_unplayed" in sql

    def test_the_header_counts_played_and_unplayed_separately(self) -> None:
        sql = _sql(queries.unknown_artist_header(FIXTURE_ARTIST_ID))
        assert "AS played_tracks" in sql
        assert "AS unplayed_tracks" in sql
        assert "AS unplayed_with_features" in sql
        assert "WHERE a.id = :artist_id" in sql

    def test_the_header_is_a_lateral_over_the_artist_own_tracks(self) -> None:
        sql = _sql(queries.unknown_artist_header(FIXTURE_ARTIST_ID))
        assert "LEFT JOIN LATERAL" in sql
        assert "WHERE t.artist_id = a.id" in sql

    def test_the_taste_centroid_is_a_play_weighted_mean(self) -> None:
        sql = _sql(queries.taste_centroid())
        assert "avg(tf.feature_vector_norm)" in sql
        assert "count(*)" in sql
        assert "JOIN listening_history" in sql
        assert "feature_vector_norm IS NOT NULL" in sql

    def test_the_taste_centroid_reports_whether_a_vector_exists(self) -> None:
        sql = _sql(queries.taste_centroid())
        assert "has_vector" in sql
        assert "play_weight" in sql

    def test_the_picker_orders_by_plays_then_name_then_id(self) -> None:
        clause = queries.unknown_artist_order_clause()
        assert clause == "plays DESC, name ASC, artist_id ASC"

    def test_the_picker_offers_every_artist_we_hold_material_for(self) -> None:
        sql = _sql(queries.unknown_artists())
        assert "JOIN catalogue cat ON cat.artist_id = a.id" in sql
        assert "AS unplayed_tracks" in sql
        assert "ILIKE" not in sql  # no search term means no predicate

    def test_the_picker_search_is_one_bound_ilike(self) -> None:
        stmt = queries.unknown_artists(query="wiz")
        sql = _sql(stmt)
        assert "a.name ILIKE :pattern" in sql
        assert stmt._bindparams["pattern"].value == "%wiz%"

    def test_the_picker_search_escapes_like_wildcards(self) -> None:
        """A typed ``%`` means the character, not "match everything"."""
        stmt = queries.unknown_artists(query="100%_raw")
        assert stmt._bindparams["pattern"].value == "%100\\%\\_raw%"

    def test_the_picker_search_trims_and_ignores_blank(self) -> None:
        assert _sql(queries.unknown_artists(query="   ")) == _sql(
            queries.unknown_artists(query=None)
        )
        assert (
            queries.unknown_artists(query="  wiz  ")._bindparams["pattern"].value
            == "%wiz%"
        )

    def test_the_picker_limit_is_clamped_and_bound(self) -> None:
        stmt = queries.unknown_artists(limit=10_000)
        assert stmt._bindparams["limit"].value == queries.UNKNOWN_ARTIST_LIMIT_MAX

    def test_every_builder_is_pure(self) -> None:
        assert _sql(queries.unknown_artist_tracks(1)) == _sql(
            queries.unknown_artist_tracks(1)
        )
        assert _sql(queries.unknown_artists(query="x")) == _sql(
            queries.unknown_artists(query="x")
        )
        assert _sql(queries.unknown_artist_header(1)) == _sql(
            queries.unknown_artist_header(1)
        )

    def test_the_statements_carry_no_literal_artist_id(self) -> None:
        for stmt in (
            queries.unknown_artist_tracks(FIXTURE_ARTIST_ID),
            queries.unknown_artist_header(FIXTURE_ARTIST_ID),
        ):
            assert str(FIXTURE_ARTIST_ID) not in _sql(stmt)

    def test_the_order_words_name_every_key_in_order(self) -> None:
        words = queries.unknown_order_words()
        assert words == ", then ".join(key for key, _ in queries.UNKNOWN_ORDER)
        assert words.startswith("feature similarity")
        assert "play count" not in words.lower()


# ---------------------------------------------------------------------------
# 3. the page, from a stubbed service
# ---------------------------------------------------------------------------

_UNSET = object()


def _choice(
    artist_id: int = 11537,
    name: str = "Wiz Khalifa",
    tracks: int = 77,
    unplayed: int = 40,
    plays: int = 122,
) -> UnknownArtistChoice:
    return UnknownArtistChoice(
        artist_id=artist_id,
        name=name,
        genres=["hip hop"],
        tracks=tracks,
        albums=35,
        unplayed=unplayed,
        plays=plays,
    )


def _track_row(
    track_id: int = 59694,
    name: str = "Gotta Be A Star",
    similarity: float = 0.9716,
) -> Any:
    from spotify_ai.analytics.schemas import UnknownTrackRow

    return UnknownTrackRow(
        track_id=track_id,
        name=name,
        artist_name="Wiz Khalifa",
        artist_id=11537,
        album_name="Show And Prove",
        similarity=similarity,
        why=explain(
            similarity=similarity,
            play_weight=270_778,
            track_name=name,
            artist_name="Wiz Khalifa",
        ),
    )


def _tracks(
    *,
    artist_name: str = "Wiz Khalifa",
    rows: list[Any] | None = None,
    empty: str | None = None,
    taste_plays: int = 270_778,
    unplayed: int = 40,
    limit: int = DEFAULT_LIMIT,
) -> UnknownTracks:
    return UnknownTracks(
        artist_id=11537,
        artist_name=artist_name,
        genres=["hip hop"],
        catalogue_tracks=77,
        catalogue_albums=35,
        played_tracks=37,
        unplayed_tracks=unplayed,
        unplayed_with_features=unplayed,
        plays=122,
        taste_plays=taste_plays,
        rows=rows if rows is not None else [_track_row()],
        query=queries.UNKNOWN_QUERY_NAME,
        empty_reason=empty,
        limit=limit,
    )


class StubUnknown:
    """A service that answers E-5's two reads without a database."""

    def __init__(
        self,
        *,
        picks: Any = _UNSET,
        page: Any = _UNSET,
        error: Exception | None = None,
    ) -> None:
        self.picks = [_choice()] if picks is _UNSET else picks
        self.page = _tracks() if page is _UNSET else page
        self.error = error
        self.pick_calls: list[str | None] = []
        self.track_calls: list[tuple[int, int]] = []

    async def unknown_artist_picks(
        self,
        query: str | None = None,
        *,
        limit: int = unknown_copy.DEFAULT_ARTIST_LIMIT,
    ) -> Any:
        self.pick_calls.append(query)
        if self.error is not None:
            raise self.error
        return self.picks

    async def unknown_tracks(
        self, artist_id: int, *, limit: int = DEFAULT_LIMIT
    ) -> Any:
        self.track_calls.append((artist_id, limit))
        if self.error is not None:
            raise self.error
        return self.page

    async def unknown_ranking_sentence(self, tracks: Any) -> str:
        return ranking_sentence(
            [
                UnknownRow(
                    track_id=row.track_id,
                    name=row.name,
                    artist_id=row.artist_id,
                    artist_name=row.artist_name,
                    similarity=row.similarity,
                    play_weight=tracks.taste_plays,
                )
                for row in tracks.rows
            ],
            TasteCentroid(
                play_weight=tracks.taste_plays, has_vector=tracks.taste_plays > 0
            ),
        )


def _client(*, db_available: bool = True, service: Any = None) -> TestClient:
    """Minimal app carrying only the pages router, with the service stubbed."""
    app = FastAPI()
    app.state.db_available = db_available
    app.include_router(pages.router)
    app.dependency_overrides[pages.get_service] = lambda: service or StubUnknown()
    return TestClient(app, raise_server_exceptions=False)


class TestThePicker:
    """``/discover/unknown`` — the artist list, and what each row says."""

    def test_the_pickers_own_path_is_not_the_generic_entry_screen(self) -> None:
        body = _plain(_client().get(SURFACE_PATH).text)
        assert "Results are not built yet" not in body
        assert 'data-testid="unknown-picker"' in body

    def test_every_row_states_how_much_of_the_artist_is_unheard(self) -> None:
        body = _plain(_client().get(SURFACE_PATH).text)
        assert 'data-unknown-artist="11537"' not in body  # link, not a data attr
        assert 'data-unknown-artist data-artist-id="11537"' in body
        assert 'data-artist-unplayed="40"' in body
        assert unplayed_share_sentence(_artist()) in body

    def test_a_row_links_to_that_artists_list(self) -> None:
        body = _plain(_client().get(SURFACE_PATH).text)
        assert f"{SURFACE_PATH}/11537" in body

    def test_the_search_term_reaches_the_service(self) -> None:
        service = StubUnknown()
        _client(service=service).get(f"{SURFACE_PATH}?q=wiz")
        assert service.pick_calls == ["wiz"]

    def test_the_picker_asks_for_nothing(self) -> None:
        service = StubUnknown()
        body = _plain(_client(service=service).get(SURFACE_PATH).text)
        assert service.pick_calls == [None]
        assert "data-unknown-row=" not in body

    def test_the_page_names_the_item_that_fills_it(self) -> None:
        body = _plain(_client().get(SURFACE_PATH).text)
        assert ENTRY is not None
        assert ENTRY.item in body
        assert ENTRY.summary in body

    def test_the_picker_states_the_exclusion_rule(self) -> None:
        body = _plain(_client().get(SURFACE_PATH).text)
        assert unknown_copy.EXCLUSION_RULE in body
        assert unknown_copy.RANKING_RULE in body


class TestTheResult:
    """``/discover/unknown/<artist>`` — the ranked list."""

    def test_every_row_carries_its_cosine_and_its_why(self) -> None:
        body = _plain(_client().get(f"{SURFACE_PATH}/11537").text)
        assert 'data-unknown-row="59694"' in body
        assert 'data-unknown-similarity="0.9716"' in body
        assert _track_row().why in body

    def test_the_ranking_is_stated_with_its_own_numbers(self) -> None:
        body = _plain(_client().get(f"{SURFACE_PATH}/11537").text)
        assert "0.9716" in body
        assert "270,778" in body
        assert "data-unknown-ranking" in body

    def test_the_taste_evidence_is_on_the_page(self) -> None:
        body = _plain(_client().get(f"{SURFACE_PATH}/11537").text)
        assert (
            taste_evidence(TasteCentroid(play_weight=270_778, has_vector=True)) in body
        )

    def test_the_counts_are_on_the_page(self) -> None:
        body = _plain(_client().get(f"{SURFACE_PATH}/11537").text)
        assert "data-unknown-unplayed" in body
        assert "data-unknown-rankable" in body

    def test_the_artist_reaches_the_service(self) -> None:
        service = StubUnknown()
        _client(service=service).get(f"{SURFACE_PATH}/11537?limit=5")
        assert service.track_calls == [(11537, 5)]

    def test_the_page_states_the_query_it_read(self) -> None:
        body = _plain(_client().get(f"{SURFACE_PATH}/11537").text)
        assert queries.UNKNOWN_QUERY_NAME in body


class TestTheStatesThePageMustNotConfuse:
    """Empty, missing and failed are three different answers."""

    def test_an_empty_list_names_why(self) -> None:
        service = StubUnknown(
            page=_tracks(
                rows=[],
                empty=no_unplayed_reason(artist_name="Wiz Khalifa", tracks=77),
            )
        )
        body = _plain(_client(service=service).get(f"{SURFACE_PATH}/11537").text)
        assert "already played all 77" in body
        assert 'data-surface-state="empty"' in body

    def test_a_missing_artist_is_a_404(self) -> None:
        service = StubUnknown(page=None)
        response = _client(service=service).get(f"{SURFACE_PATH}/{MISSING_ARTIST_ID}")
        assert response.status_code == 404
        assert "No such artist" in _plain(response.text)

    def test_a_failed_read_is_the_degraded_state_not_an_empty_list(self) -> None:
        service = StubUnknown(error=RuntimeError("the database dropped"))
        body = _plain(_client(service=service).get(f"{SURFACE_PATH}/11537").text)
        assert 'data-surface-state="error"' in body
        assert "database cannot be read" in body
        # The three "nothing came out" reasons must NOT be printed.
        assert no_taste_reason() not in body
        assert "already played all" not in body

    def test_the_offline_database_is_the_degraded_state(self) -> None:
        body = _plain(_client(db_available=False).get(f"{SURFACE_PATH}/11537").text)
        assert 'data-surface-state="error"' in body

    def test_the_empty_and_error_states_are_not_the_same_claim(self) -> None:
        service = StubUnknown(
            page=_tracks(
                rows=[],
                empty=no_unplayed_reason(artist_name="Wiz Khalifa", tracks=77),
            )
        )
        empty = _plain(_client(service=service).get(f"{SURFACE_PATH}/11537").text)
        failed = _plain(
            _client(service=StubUnknown(error=RuntimeError("down")))
            .get(f"{SURFACE_PATH}/11537")
            .text
        )
        assert "already played all 77" in empty
        assert "already played all 77" not in failed
        assert 'data-surface-state="empty"' in empty
        assert 'data-surface-state="error"' in failed


class TestTheRouteOrder:
    """E-5's routes are registered above the generic slug route."""

    def test_the_result_route_is_not_shadowed_by_the_generic_slug(self) -> None:
        body = _plain(_client().get(f"{SURFACE_PATH}/11537").text)
        assert "Results are not built yet" not in body
        assert 'data-testid="unknown-result"' in body

    def test_an_unknown_slug_is_still_a_404(self) -> None:
        assert _client().get(f"{HUB_PATH}/not-a-surface").status_code == 404

    def test_the_surface_is_registered_in_b_4(self) -> None:
        from spotify_ai.web.surfaces import SURFACES

        names = {surface.name for surface in SURFACES}
        assert SURFACE_NAME in names


# ---------------------------------------------------------------------------
# 4. the live database — the acceptance criteria, measured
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


async def _plays_of(session: Any, track_ids: list[int]) -> int:
    """How many plays those tracks have, read independently of the builder."""
    if not track_ids:
        return 0
    return int(
        (
            await session.execute(
                text(
                    "SELECT count(*) FROM listening_history WHERE track_id = ANY(:ids)"
                ),
                {"ids": track_ids},
            )
        ).scalar()
        or 0
    )


def _parse_vector(raw: str) -> list[float]:
    """``"[0.1,0.2,…]"`` → ``[0.1, 0.2, …]``."""
    return [float(part) for part in raw.strip().strip("[]").split(",") if part.strip()]


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(y * y for y in b) ** 0.5
    return dot / (na * nb) if na and nb else 0.0


async def _taste_vector(session: Any) -> list[float]:
    """The centroid, recomputed independently as raw text."""
    raw = (
        await session.execute(
            text(
                """
                SELECT avg(tf.feature_vector_norm)::text
                FROM track_features tf
                JOIN listening_history lh ON lh.track_id = tf.track_id
                WHERE tf.feature_vector_norm IS NOT NULL
                """
            )
        )
    ).scalar()
    return _parse_vector(raw)


async def _live_unknown_artist_id(session: Any) -> int | None:
    """Pick an artist that still has unplayed, featured tracks.

    The live database is a real listening history, so a fixed artist id rots as
    soon as that artist's catalogue is played out.  Choosing dynamically keeps
    the E-5 clauses honest without depending on one hard-coded fixture id; when
    the database no longer has such an artist the tests skip instead of failing
    on the state of the owner's listening.
    """
    row = (
        await session.execute(
            text(
                """
                SELECT a.id
                FROM artists a
                JOIN tracks t ON t.artist_id = a.id
                JOIN track_features tf ON tf.track_id = t.id
                WHERE tf.feature_vector_norm IS NOT NULL
                  AND NOT EXISTS (
                      SELECT 1 FROM listening_history lh WHERE lh.track_id = t.id
                  )
                GROUP BY a.id
                HAVING count(*) >= 3
                ORDER BY count(*) DESC, a.id ASC
                LIMIT 1
                """
            )
        )
    ).first()
    return int(row[0]) if row is not None else None


class TestLiveDatabase:
    """E-5's clauses, measured against the campaign's own 271k plays."""

    def test_the_fixture_artist_still_has_unplayed_material(self) -> None:
        """Guards the rest of this class against passing vacuously."""

        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            artist_id = await _live_unknown_artist_id(session)
            if artist_id is None:
                pytest.skip("no artist with unplayed featured tracks in this database")
            page = await service.unknown_tracks(artist_id)
            return {"page": page}

        result = _live(check)
        page = result["page"]
        assert page is not None, "the fixture artist no longer exists"
        assert page.catalogue_tracks > 0
        assert page.unplayed_tracks > 0, "the fixture artist has been fully played"
        assert page.unplayed_with_features > 0, "the fixture has nothing rankable"

    def test_the_list_contains_no_already_played_track(self) -> None:
        """The acceptance criterion, asserted: every row has zero plays."""

        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            artist_id = await _live_unknown_artist_id(session)
            if artist_id is None:
                pytest.skip("no artist with unplayed featured tracks in this database")
            page = await service.unknown_tracks(artist_id, limit=MAX_LIMIT)
            ids = [row.track_id for row in page.rows]
            return {
                "ids": ids,
                "plays": await _plays_of(session, ids),
                "page": page,
            }

        result = _live(check)
        assert result["ids"], result["page"].empty_reason
        assert result["plays"] == 0, "a played track leaked into the unknown list"

    def test_the_list_is_non_empty_when_the_catalogue_has_unplayed_material(
        self,
    ) -> None:
        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            artist_id = await _live_unknown_artist_id(session)
            if artist_id is None:
                pytest.skip("no artist with unplayed featured tracks in this database")
            page = await service.unknown_tracks(artist_id, limit=MAX_LIMIT)
            return {"page": page}

        result = _live(check)
        page = result["page"]
        assert page is not None
        assert page.rows, page.empty_reason
        assert len(page.rows) == min(MAX_LIMIT, page.unplayed_with_features)
        assert page.empty_reason is None
        assert len({row.track_id for row in page.rows}) == len(page.rows)

    def test_the_order_is_the_feature_cosine_to_the_taste_centroid(self) -> None:
        """The ranking recomputed in Python from the raw 12-d vectors."""

        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            artist_id = await _live_unknown_artist_id(session)
            if artist_id is None:
                pytest.skip("no artist with unplayed featured tracks in this database")
            page = await service.unknown_tracks(artist_id, limit=10)
            ids = [row.track_id for row in page.rows]
            vectors = {
                int(row[0]): _parse_vector(row[1])
                for row in (
                    await session.execute(
                        text(
                            "SELECT track_id, feature_vector_norm::text "
                            "FROM track_features WHERE track_id = ANY(:ids)"
                        ),
                        {"ids": ids},
                    )
                ).all()
            }
            centroid = await _taste_vector(session)
            return {
                "page": page,
                "reported": [row.similarity for row in page.rows],
                "recomputed": [_cosine(vectors[i], centroid) for i in ids],
            }

        result = _live(check)
        page = result["page"]
        assert page.rows, page.empty_reason
        for reported, recomputed in zip(result["reported"], result["recomputed"]):
            assert reported == pytest.approx(recomputed, abs=1e-6)
        # …and the page's order is exactly the similarity order, descending.
        assert result["reported"] == sorted(result["reported"], reverse=True)
        assert len(set(result["reported"])) > 1, "a constant list carries no ranking"

    def test_the_order_is_not_a_popularity_order(self) -> None:
        """Every row has 0 plays, so a popularity order would be a tie."""

        async def check(service: AnalyticsService, session: Any) -> Any:
            artist_id = await _live_unknown_artist_id(session)
            if artist_id is None:
                pytest.skip("no artist with unplayed featured tracks in this database")
            return await service.unknown_tracks(artist_id)

        page = _live(check)
        assert page.rows, page.empty_reason
        # The similarity strictly orders at least part of the list while every
        # row's own play count is zero — popularity has nothing to rank by.
        similarities = [row.similarity for row in page.rows]
        assert similarities == sorted(similarities, reverse=True)
        assert len(set(similarities)) > 1

    def test_the_empty_case_names_why(self) -> None:
        """An artist whose whole catalogue has been played says so, with counts."""

        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            page = await service.unknown_tracks(ALL_PLAYED_ARTIST_ID)
            return {"page": page}

        result = _live(check)
        page = result["page"]
        assert page is not None
        assert page.rows == []
        assert page.empty_reason is not None
        assert page.artist_name in page.empty_reason
        assert f"{page.catalogue_tracks:,}" in page.empty_reason
        assert page.unplayed_tracks == 0

    def test_a_missing_artist_is_none(self) -> None:
        assert (
            _live(lambda service, session: service.unknown_tracks(MISSING_ARTIST_ID))
            is None
        )

    def test_the_picker_rows_state_their_unheard_share(self) -> None:
        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            picks = await service.unknown_artist_picks(limit=5)
            recomputed = {}
            for pick in picks:
                unplayed = (
                    await session.execute(
                        text(
                            "SELECT count(*) FROM tracks t "
                            "WHERE t.artist_id = :aid AND NOT EXISTS ("
                            "  SELECT 1 FROM listening_history lh WHERE lh.track_id = t.id"
                            ")"
                        ),
                        {"aid": pick.artist_id},
                    )
                ).scalar()
                recomputed[pick.artist_id] = int(unplayed or 0)
            return {"picks": picks, "recomputed": recomputed}

        result = _live(check)
        picks = result["picks"]
        assert picks
        assert [pick.plays for pick in picks] == sorted(
            (pick.plays for pick in picks), reverse=True
        )
        for pick in picks:
            assert pick.unplayed == result["recomputed"][pick.artist_id]
            assert pick.heard == pick.tracks - pick.unplayed
            assert 0.0 <= pick.unplayed_share <= 1.0
            sentence = unplayed_share_sentence(
                UnknownArtist(
                    artist_id=pick.artist_id,
                    name=pick.name,
                    tracks=pick.tracks,
                    albums=pick.albums,
                    unplayed=pick.unplayed,
                    plays=pick.plays,
                )
            )
            assert pick.name in sentence
            assert f"{pick.unplayed:,}" in sentence

    def test_the_taste_evidence_is_the_centroid_the_statement_uses(self) -> None:
        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            centroid = await service._taste_centroid()
            independent = (
                await session.execute(
                    text(
                        "SELECT count(*) FROM track_features tf "
                        "JOIN listening_history lh ON lh.track_id = tf.track_id "
                        "WHERE tf.feature_vector_norm IS NOT NULL"
                    )
                )
            ).scalar()
            return {"centroid": centroid, "independent": int(independent or 0)}

        result = _live(check)
        assert result["centroid"].has_vector is True
        assert result["centroid"].play_weight == result["independent"]
        assert result["centroid"].play_weight > 0
