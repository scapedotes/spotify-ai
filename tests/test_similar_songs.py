"""E-2 · Similar songs: the mood pre-filter, the ranking, the reason, the handoff.

Roadmap acceptance (verbatim): *"Results are ranked and stable for a fixed seed;
changing the mood changes the set (asserted); each row says why; the Create
playlist button hands off to D-3's preview"*.

One class per clause, plus the layer that carries them:

* ``TestTheMoodVocabulary`` — IMG-12's five moods, their columns and cut-offs,
  and the pin that the SQL builder accepts only those columns.
* ``TestTheScore`` — the one ranking formula, and the two places it lives (the
  SQL's ``ORDER BY`` and ``services/similar_songs.combined_score``) agreeing.
* ``TestTheExplanation`` — *why* each row is in the list, as the row's own
  numbers.
* ``TestTheStatements`` — the SQL: the order, the tie-break, the seed's own
  exclusion, the degenerate-vector guard, the mood predicate.
* ``TestThePage`` — the two stages, the rows and the states the page must not
  confuse, from a stubbed service (no database).
* ``TestTheHandoff`` — *Create playlist*: the address D-3's preview will read,
  and the honest inert state while D-3 has not landed.
* ``TestLiveDatabase`` — the four clauses against the campaign's real database.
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

from spotify_ai.analytics.schemas import (
    SeedPick,
    SeedPicks,
    SimilarSeedTrack,
    SimilarSongs,
    SimilarTrack,
    VibeCoverage,
)
from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.db.queries import (
    SIMILAR_COSINE_BAND,
    SIMILAR_DEFAULT_LIMIT,
    SIMILAR_MAX_LIMIT,
    SIMILAR_MOOD_COLUMNS,
    SIMILAR_VIBE_WEIGHT,
    most_played_seed_tracks,
    similar_seed,
    similar_tracks,
    vibe_vector_coverage,
)
from spotify_ai.services.similar_songs import (
    D3_NOT_BUILT_REASON,
    D3_PREVIEW_PATH,
    DEFAULT_LIMIT,
    DEFAULT_MOOD,
    MAX_LIMIT,
    MOODS,
    SURFACE_NAME,
    SURFACE_SLUG,
    combined_score,
    create_playlist_handoff,
    explain,
    mood_filter,
    preview_available,
    preview_url,
)
from spotify_ai.web import pages
from spotify_ai.web.discovery import entry_point
from spotify_ai.web.surfaces import surface_for

#: A feature-bearing seed that carries a vibe vector too — the only kind of seed
#: the vibe term can speak about.  The lowest such track id in the library, so
#: the live tests do not depend on a hand-picked id.
SEED_WITH_VIBE = 94

#: The one track in 79,560 whose normalised vector is all zeros (measured
#: 2026-09-28): every cosine against it is NaN, which Postgres sorts above every
#: number — so it is the case the guard exists for.
DEGENERATE_SEED = 37937


def _sql(stmt: Any) -> str:
    """The statement's text with its whitespace collapsed."""
    return re.sub(r"\s+", " ", str(stmt))


def _track(
    track_id: int, *, score: float = 1.0, vibe: float | None = None
) -> SimilarTrack:
    """One ranked row, in the shape the page and the template read."""
    feature = score - SIMILAR_VIBE_WEIGHT * (vibe or 0.0)
    return SimilarTrack(
        track_id=track_id,
        name=f"Track {track_id}",
        artist_name="DJ Roxx",
        spotify_id=None,
        spotify_uri=None,
        duration_ms=180000,
        feature_similarity=round(feature, 6),
        vibe_similarity=vibe,
        score=score,
        why=explain(
            feature_similarity=feature,
            vibe_similarity=vibe,
        ),
    )


def _page(
    *,
    rows: list[SimilarTrack] | None = None,
    mood: str = "any",
    empty_reason: str | None = None,
    has_features: bool = True,
    has_vibe: bool = True,
) -> SimilarSongs:
    """One ``SimilarSongs`` for the stub service to answer with."""
    return SimilarSongs(
        seed=SimilarSeedTrack(
            track_id=7,
            name="Roof Garden",
            artist_name="DJ Roxx",
            spotify_id=None,
            spotify_uri=None,
            duration_ms=180000,
            has_features=has_features,
            has_vibe=has_vibe,
        ),
        mood=mood,
        mood_label=mood_filter(mood).label,
        mood_predicate=mood_filter(mood).predicate_label,
        rows=rows if rows is not None else [_track(11, score=1.2, vibe=0.4)],
        empty_reason=empty_reason,
        coverage=VibeCoverage(with_vectors=497, tracks=84205),
        limit=DEFAULT_LIMIT,
    )


_UNSET: Any = object()


class StubSimilar:
    """A service that answers E-2's two reads without a database."""

    def __init__(
        self,
        *,
        page: Any = _UNSET,
        picks: SeedPicks | None = None,
        error: Exception | None = None,
    ) -> None:
        self.page = _page() if page is _UNSET else page
        self.picks = picks if picks is not None else _seed_picks()
        self.error = error
        self.calls: list[tuple[str, Any]] = []

    async def similar_songs(
        self, seed_track_id: int, *, mood: str = "any", **_: Any
    ) -> Any:
        self.calls.append(("similar_songs", (seed_track_id, mood)))
        if self.error is not None:
            raise self.error
        return self.page

    async def similar_seed_picks(self, query: str = "", **_: Any) -> Any:
        self.calls.append(("similar_seed_picks", query))
        if self.error is not None:
            raise self.error
        return self.picks


def _seed_picks(*, query: str = "", plays: bool = True) -> SeedPicks:
    return SeedPicks(
        query=query,
        picks=[
            SeedPick(
                track_id=7,
                name="Roof Garden",
                artist_name="DJ Roxx",
                spotify_id=None,
                spotify_uri=None,
                duration_ms=180000,
                plays=42 if plays else None,
            )
        ],
    )


def client(
    *,
    db_available: bool = True,
    service: Any = None,
    extra_routes: Callable[[FastAPI], None] | None = None,
) -> TestClient:
    """Minimal app carrying only the pages router, with the service stubbed.

    ``extra_routes`` is how the handoff's *other* half is proved: a test
    registers a stub at :data:`D3_PREVIEW_PATH` and the same page must turn the
    inert control into a live link.
    """
    app = FastAPI()
    app.state.db_available = db_available
    app.include_router(pages.router)
    app.dependency_overrides[pages.get_service] = lambda: service or StubSimilar()
    if extra_routes is not None:
        extra_routes(app)
    return TestClient(app, raise_server_exceptions=False)


def _actions(body: str) -> int:
    """How many B-6 dual-action rows the body carries."""
    return body.count("data-track-actions")


def _why_lines(body: str) -> list[str]:
    return re.findall(r"data-similar-why>([^<]+)<", body)


# ---------------------------------------------------------------------------
# 1. IMG-12's mood list
# ---------------------------------------------------------------------------


class TestTheMoodVocabulary:
    """The five moods, in the image's order, mapped onto real columns."""

    def test_the_five_moods_are_the_images_own_list_in_order(self) -> None:
        assert [mood.label for mood in MOODS] == [
            "ANY",
            "INSTRUMENTALITY",
            "ENERGETIC",
            "POSITIVENESS",
            "DANCEABLE",
        ]

    def test_any_filters_nothing_and_the_other_four_name_a_column(self) -> None:
        assert DEFAULT_MOOD.slug == "any"
        assert not DEFAULT_MOOD.filters
        assert DEFAULT_MOOD.column is None
        assert DEFAULT_MOOD.predicate_label.startswith("no filter")
        for mood in MOODS:
            if mood.slug == "any":
                continue
            assert mood.filters, mood.slug
            assert mood.column in SIMILAR_MOOD_COLUMNS, mood.slug
            assert mood.threshold is not None
            assert 0.0 < mood.threshold < 1.0, mood.slug

    def test_the_four_filters_are_four_different_columns(self) -> None:
        columns = [mood.column for mood in MOODS if mood.column]
        assert sorted(columns) == sorted(SIMILAR_MOOD_COLUMNS)
        assert len(set(columns)) == len(columns)

    def test_every_mood_states_its_cut_off_in_the_screens_own_words(self) -> None:
        for mood in MOODS:
            if mood.filters:
                assert mood.predicate_label == f"{mood.column} ≥ {mood.threshold:.2f}"

    def test_an_unknown_or_missing_mood_falls_back_to_any(self) -> None:
        """A hand-typed ``?mood=`` is not worth an HTTP status."""
        assert mood_filter(None).slug == "any"
        assert mood_filter("").slug == "any"
        assert mood_filter("nonsense").slug == "any"
        assert mood_filter(" ENERGETIC ").slug == "energetic"

    def test_the_surface_slug_is_the_hub_card_s_own_slug(self) -> None:
        """E-1's card and E-2's route cannot disagree about the door."""
        entry = entry_point(SURFACE_SLUG)
        assert entry is not None
        assert entry.item == "E-2"
        assert entry.href == pages.SIMILAR_PATH
        assert surface_for(SURFACE_NAME).name == SURFACE_NAME

    def test_the_limits_are_the_sql_s_own(self) -> None:
        assert DEFAULT_LIMIT == SIMILAR_DEFAULT_LIMIT
        assert MAX_LIMIT == SIMILAR_MAX_LIMIT
        assert DEFAULT_LIMIT <= MAX_LIMIT


# ---------------------------------------------------------------------------
# 2. The ranking score
# ---------------------------------------------------------------------------


class TestTheScore:
    """One formula, two languages: the SQL's ORDER BY and the Python mirror."""

    def test_the_python_score_mirrors_the_sql_expression(self) -> None:
        sql = _sql(similar_tracks(7))
        assert f"+ {SIMILAR_VIBE_WEIGHT} * COALESCE(vibe_similarity, 0)" in sql
        assert combined_score(feature_similarity=0.9, vibe_similarity=0.4) == round(
            0.9 + SIMILAR_VIBE_WEIGHT * 0.4, 10
        )

    def test_a_missing_vibe_vector_contributes_exactly_nothing(self) -> None:
        """``COALESCE(vibe, 0)`` is the SQL's neutral, and it is the Python's too."""
        assert combined_score(feature_similarity=0.9, vibe_similarity=None) == 0.9

    def test_the_score_rises_with_both_terms(self) -> None:
        base = combined_score(feature_similarity=0.8, vibe_similarity=0.2)
        assert combined_score(feature_similarity=0.9, vibe_similarity=0.2) > base
        assert combined_score(feature_similarity=0.8, vibe_similarity=0.5) > base
        assert combined_score(feature_similarity=0.8, vibe_similarity=0.1) < base

    def test_the_vibe_weight_is_a_bounded_bonus_not_a_second_ranking(self) -> None:
        """The feature term decides; the vibe term moves a row by at most 0.25.

        The measured reason for the weight being small: a 128-d vibe cosine
        spreads over roughly -0.5…0.7, while the normalised 12-d feature cosine
        is crowded near 1, so an equal weight would let the 0.6 % of tracks that
        have a vector outrank the whole catalogue.
        """
        assert 0.0 < SIMILAR_VIBE_WEIGHT < 0.5
        assert combined_score(feature_similarity=1.0, vibe_similarity=-1.0) == round(
            1.0 - SIMILAR_VIBE_WEIGHT, 10
        )

    def test_the_order_is_total_and_stable_by_construction(self) -> None:
        sql = _sql(similar_tracks(7))
        assert "ORDER BY score DESC, track_id ASC" in sql
        assert "OFFSET" not in sql.upper()
        assert "LIMIT :limit" in sql


# ---------------------------------------------------------------------------
# 3. Why each row is there
# ---------------------------------------------------------------------------


class TestTheExplanation:
    """*Each row says why* — and names the evidence, not a rank."""

    def test_both_terms_are_named_with_their_own_numbers(self) -> None:
        why = explain(feature_similarity=0.9612, vibe_similarity=0.3814)
        assert "vibe-vector cosine 0.38" in why
        assert "12-d feature cosine 0.96" in why
        assert "to the seed" in why

    def test_a_row_without_a_vibe_vector_says_so_rather_than_implying_a_comparison(
        self,
    ) -> None:
        why = explain(feature_similarity=0.9612, vibe_similarity=None)
        assert "12-d feature cosine 0.96" in why
        assert "cosine" in why
        assert "no vibe vector" in why
        assert "vibe term" in why
        # It must not print a vibe number it does not have.
        assert "vibe-vector cosine" not in why

    def test_a_mood_row_cites_the_value_that_passed_its_cut_off(self) -> None:
        energetic = mood_filter("energetic")
        why = explain(
            feature_similarity=0.9,
            vibe_similarity=0.4,
            mood=energetic,
            mood_value=0.8412,
        )
        assert "ENERGETIC: energy 0.84 ≥ 0.70" in why

    def test_any_adds_no_mood_clause(self) -> None:
        why = explain(
            feature_similarity=0.9,
            vibe_similarity=None,
            mood=DEFAULT_MOOD,
            mood_value=None,
        )
        assert "≥" not in why

    def test_the_sentence_is_stable_for_the_same_numbers(self) -> None:
        first = explain(feature_similarity=0.9123, vibe_similarity=0.1234)
        second = explain(feature_similarity=0.9123, vibe_similarity=0.1234)
        assert first == second


# ---------------------------------------------------------------------------
# 4. The statements
# ---------------------------------------------------------------------------


class TestTheStatements:
    """The SQL a page renders from — the acceptance clauses at the source."""

    def test_the_seed_is_never_in_its_own_list(self) -> None:
        sql = _sql(similar_tracks(7))
        assert "AND t.id <> :seed_track_id" in sql

    def test_the_ranking_is_the_blend_of_both_terms(self) -> None:
        sql = _sql(similar_tracks(7))
        assert "1 - (tf.feature_vector_norm <=> seed.feature_vector)" in sql
        assert "1 - (sv.semantic_vibe_vector <=> seed.vibe_vector)" in sql
        assert "LEFT JOIN semantic_vibe_vectors sv ON sv.track_id = tf.track_id" in sql

    def test_a_degenerate_vector_cannot_rank_a_nan_first(self) -> None:
        """One all-zero vector in 79,560 makes every cosine NaN — and Postgres
        sorts NaN above every number, so without the band it would rank first."""
        low, high = SIMILAR_COSINE_BAND
        assert (low, high) == (-1.001, 1.001)
        sql = _sql(similar_tracks(7))
        assert f"BETWEEN {low} AND {high}" in sql
        assert sql.count(f"BETWEEN {low} AND {high}") == 2

    def test_the_mood_predicate_appears_only_when_a_mood_asks_for_one(self) -> None:
        unfiltered = _sql(similar_tracks(7))
        filtered = _sql(similar_tracks(7, mood_column="energy", mood_threshold=0.7))
        assert "tf.energy >= :mood_threshold" not in unfiltered
        assert "tf.energy >= :mood_threshold" in filtered
        assert filtered != unfiltered

    def test_a_column_outside_the_registry_is_refused(self) -> None:
        """The column is data, never a fragment of SQL — so an unknown one is an
        error rather than an interpolation."""
        with pytest.raises(ValueError):
            similar_tracks(7, mood_column="name; DROP TABLE tracks", mood_threshold=0.5)
        with pytest.raises(ValueError):
            similar_tracks(7, mood_column="energy", mood_threshold=None)

    def test_the_seed_statement_reports_what_it_can_seed_with(self) -> None:
        sql = _sql(similar_seed(7))
        assert "1 - (tf.feature_vector_norm <=> tf.feature_vector_norm)" in sql
        assert "AS has_features" in sql
        assert "sv.track_id IS NOT NULL) AS has_vibe" in sql
        assert "LEFT JOIN track_features tf ON tf.track_id = t.id" in sql
        assert "WHERE t.id = :track_id" in sql

    def test_the_coverage_statement_counts_both_sides(self) -> None:
        sql = _sql(vibe_vector_coverage())
        assert "FROM semantic_vibe_vectors" in sql
        assert "FROM tracks" in sql

    def test_the_offer_only_lists_tracks_that_can_seed(self) -> None:
        sql = _sql(most_played_seed_tracks())
        assert "WHERE tf.feature_vector_norm IS NOT NULL" in sql
        assert "ORDER BY p.plays DESC, t.id ASC" in sql
        assert "LIMIT :limit" in sql


# ---------------------------------------------------------------------------
# 5. The page
# ---------------------------------------------------------------------------


class TestTheChooser:
    """No ``seed``: the screen that answers "seed from what?"."""

    def test_the_most_played_tracks_are_offered_as_ready_seeds(self) -> None:
        body = client().get(pages.SIMILAR_PATH).text
        assert 'data-testid="similar-seed-picker"' in body
        assert "Your most-played tracks" in body
        assert body.count("data-similar-pick=") == 1
        assert body.count("data-seed-link") == 1
        assert "42 plays" in body

    def test_a_pick_is_a_link_carrying_the_seed_id_and_the_mood(self) -> None:
        body = client().get(pages.SIMILAR_PATH).text
        assert f'href="{pages.SIMILAR_PATH}?seed=7&amp;mood=any"' in body

    def test_the_chooser_is_a_search_form_not_a_script(self) -> None:
        body = client().get(pages.SIMILAR_PATH).text
        assert 'method="get"' in body
        assert f'action="{pages.SIMILAR_PATH}"' in body
        assert 'name="q"' in body
        assert 'name="mood"' in body

    def test_a_query_reaches_the_service_and_names_its_matches(self) -> None:
        stub = StubSimilar(picks=_seed_picks(query="weeknd", plays=False))
        body = client(service=stub).get(f"{pages.SIMILAR_PATH}?q=weeknd").text
        assert ("similar_seed_picks", "weeknd") in stub.calls
        assert "Tracks matching" in body
        assert "weeknd" in body
        assert "data-pick-plays" not in body

    def test_a_query_that_matches_nothing_says_so(self) -> None:
        stub = StubSimilar(picks=SeedPicks(query="zzz", picks=[]))
        body = client(service=stub).get(f"{pages.SIMILAR_PATH}?q=zzz").text
        assert 'data-testid="similar-picks-empty"' in body

    def test_a_failed_lookup_is_stated_instead_of_500(self) -> None:
        """E-1's hub links here, so the chooser must answer with the database
        down or with the lookup failing."""
        stub = StubSimilar(error=RuntimeError("connection reset"))
        response = client(service=stub).get(pages.SIMILAR_PATH)
        assert response.status_code == 200
        assert 'data-testid="similar-picks-error"' in response.text

    def test_the_chooser_renders_with_the_database_reported_down(self) -> None:
        response = client(db_available=False).get(pages.SIMILAR_PATH)
        assert response.status_code == 200
        assert 'data-testid="similar-seed-picker"' in response.text


class TestTheResults:
    """ "A ``seed``: IMG-11's ranked list under IMG-12's mood list."""

    def test_the_seed_and_the_ranked_rows_are_rendered(self) -> None:
        body = client().get(f"{pages.SIMILAR_PATH}?seed=7").text
        assert 'data-testid="similar-seed"' in body
        assert "Seeded by Roof Garden" in body
        assert "DJ Roxx" in body
        assert body.count("data-similar-row=") == 1
        assert re.search(r'data-similar-score="1\.2', body)

    def test_every_row_carries_the_dual_action_row_and_its_own_why(self) -> None:
        """B-6's row plus E-2's reason, once per row — no more, no less."""
        page = _page(
            rows=[
                _track(11, score=1.2, vibe=0.4),
                _track(12, score=1.1),
                _track(13, score=0.9, vibe=0.1),
            ]
        )
        body = (
            client(service=StubSimilar(page=page))
            .get(f"{pages.SIMILAR_PATH}?seed=7")
            .text
        )
        assert body.count("data-similar-row=") == 3
        assert _actions(body) == 3
        assert len(_why_lines(body)) == 3
        assert all("cosine" in why and "to the seed" in why for why in _why_lines(body))

    def test_the_mood_list_is_the_images_five_single_select_links(self) -> None:
        page = _page(mood="energetic")
        body = (
            client(service=StubSimilar(page=page))
            .get(f"{pages.SIMILAR_PATH}?seed=7&mood=energetic")
            .text
        )
        slugs = re.findall(r'data-mood="(\w+)"', body)
        assert slugs == [mood.slug for mood in MOODS]
        # One selection, marked twice: the current URL's mood is the one with
        # ``aria-current`` and the one badge.
        assert re.findall(r'data-mood="(\w+)"[^>]*aria-current="true"', body) == [
            "energetic"
        ]
        assert body.count("data-mood-selected") == 1
        # Every mood is one anchor, so the pre-filter needs no script.
        assert body.count(f'href="{pages.SIMILAR_PATH}?seed=7&amp;mood=') == len(MOODS)

    def test_each_mood_states_its_cut_off(self) -> None:
        body = client().get(f"{pages.SIMILAR_PATH}?seed=7").text
        predicates = re.findall(r"data-mood-predicate>([^<]+)<", body)
        assert predicates == [mood.predicate_label for mood in MOODS]

    def test_the_mood_reaches_the_service(self) -> None:
        stub = StubSimilar(page=_page(mood="danceable"))
        client(service=stub).get(f"{pages.SIMILAR_PATH}?seed=7&mood=danceable")
        assert ("similar_songs", (7, "danceable")) in stub.calls

    def test_the_coverage_reading_is_a_live_count_not_a_constant(self) -> None:
        body = client().get(f"{pages.SIMILAR_PATH}?seed=7").text
        assert "497 of 84205" in body
        assert "0.59 %" in body

    def test_the_row_names_the_route_back_to_the_chooser(self) -> None:
        body = client().get(f"{pages.SIMILAR_PATH}?seed=7").text
        assert "data-change-seed" in body
        assert 'href="/track/7"' in body


class TestTheStatesThePageMustNotConfuse:
    """Four absences, four different answers."""

    def test_a_track_that_does_not_exist_is_a_404(self) -> None:
        response = client(service=StubSimilar(page=None)).get(
            f"{pages.SIMILAR_PATH}?seed=99999999"
        )
        assert response.status_code == 404

    def test_a_seed_with_no_usable_features_states_why(self) -> None:
        page = _page(rows=[], has_features=False, empty_reason="no usable features")
        body = (
            client(service=StubSimilar(page=page))
            .get(f"{pages.SIMILAR_PATH}?seed=7")
            .text
        )
        assert "no usable features" in body
        assert 'data-surface-state="empty"' in body

    def test_a_mood_that_leaves_nothing_states_which_cut_off_did_it(self) -> None:
        page = _page(rows=[], mood="instrumentality", empty_reason="nothing passes")
        body = (
            client(service=StubSimilar(page=page))
            .get(f"{pages.SIMILAR_PATH}?seed=7&mood=instrumentality")
            .text
        )
        assert "nothing passes" in body
        assert "instrumentalness ≥ 0.50" in body

    def test_a_failed_read_is_not_a_404(self) -> None:
        """C-5's rule: a database that could not be read is not proof the track
        is gone, and it is not proof the list is empty either."""
        stub = StubSimilar(error=RuntimeError("connection reset"))
        response = client(service=stub).get(f"{pages.SIMILAR_PATH}?seed=7")
        assert response.status_code == 200
        assert 'data-surface-state="error"' in response.text
        assert "cannot be read" in response.text
        assert "No similar tracks" not in response.text

    def test_the_database_being_reported_down_is_not_a_404_either(self) -> None:
        response = client(db_available=False).get(f"{pages.SIMILAR_PATH}?seed=7")
        assert response.status_code == 200
        assert 'data-surface-state="error"' in response.text

    def test_the_surface_is_the_registered_one(self) -> None:
        body = client().get(f"{pages.SIMILAR_PATH}?seed=7").text
        assert f'data-surface="{SURFACE_NAME}"' in body


class TestTheRouteOrder:
    """ "E-2's path wins over E-1's door, and the door still serves the rest."""

    def test_the_similar_path_is_the_items_screen(self) -> None:
        body = client(db_available=False).get(pages.SIMILAR_PATH).text
        assert 'data-testid="similar-seed-picker"' in body
        assert "Results are not built yet" not in body

    def test_the_entry_points_without_a_surface_still_render_e_1_s_placeholder(
        self,
    ) -> None:
        """E-5 is the one card left without its own screen.

        E-2's, E-3's, E-4's, E-5's and E-6's are delivered, so the door
        no longer serves any of them; ``tests/test_discovery_hub.py``'s
        ``DELIVERED`` table is the same list, asserted from the other side.
        """
        for entry in ():
            body = client(db_available=False).get(f"/discover/{entry}").text
            assert "Results are not built yet" in body, entry
        for delivered, marker in (
            ("discography", "data-discography-picker"),
            ("genres", 'data-testid="genres-picker"'),
            ("releases", 'data-testid="releases-window"'),
            ("unknown", 'data-testid="unknown-picker"'),
        ):
            body = client(db_available=False).get(f"/discover/{delivered}").text
            assert "Results are not built yet" not in body, delivered
            assert marker in body, delivered


# ---------------------------------------------------------------------------
# 6. The handoff to D-3's preview
# ---------------------------------------------------------------------------


def _preview_stub(app: FastAPI) -> None:
    """A stand-in for D-3's preview route: the handoff's *other* half.

    This is deliberately not D-3: it renders nothing and stores nothing.  It
    exists so the page's live-link branch is driven by a real registered route
    rather than by a monkeypatched boolean.
    """

    @app.get(D3_PREVIEW_PATH, include_in_schema=False)
    async def _preview() -> dict[str, str]:
        return {"status": "not-d3"}


class TestTheHandoff:
    """*Create playlist*: the address, and the honest state before D-3 lands."""

    def test_the_address_carries_the_seed_the_mood_and_the_ranked_order(self) -> None:
        url = preview_url(
            seed_track_id=7, mood=mood_filter("energetic"), track_ids=[11, 12, 13]
        )
        assert url.startswith(f"{D3_PREVIEW_PATH}?")
        assert "seed=7" in url
        assert "mood=energetic" in url
        assert "tracks=11%2C12%2C13" in url

    def test_the_handoff_is_inert_while_d_3_has_not_landed(self) -> None:
        app = FastAPI()
        handoff = create_playlist_handoff(
            app, seed_track_id=7, mood=DEFAULT_MOOD, track_ids=[11]
        )
        assert handoff == {
            "available": False,
            "url": None,
            "reason": D3_NOT_BUILT_REASON,
        }

    def test_the_handoff_goes_live_when_d_3_s_registers_its_preview(self) -> None:
        app = FastAPI()
        _preview_stub(app)
        expected = preview_url(seed_track_id=7, mood=DEFAULT_MOOD, track_ids=[11])
        handoff = create_playlist_handoff(
            app, seed_track_id=7, mood=DEFAULT_MOOD, track_ids=[11]
        )
        assert handoff == {"available": True, "url": expected, "reason": None}

    def test_the_page_renders_the_live_link_now_that_d_3_has_landed(self) -> None:
        """D-3 landed, so the same page renders the handoff as a link.

        This pin used to assert the *inert* control: D-3 had not landed on this
        branch, so the button could only point at a 404.  D-3's preview now sits
        at exactly this address on the pages router, so the button is live — and
        the inert branch stays pinned by
        ``test_the_handoff_is_inert_while_d_3_has_not_landed``, which asks a bare
        app with no D-3 route at all.
        """
        body = client().get(f"{pages.SIMILAR_PATH}?seed=7").text
        assert "data-create-playlist" in body
        assert f'href="{D3_PREVIEW_PATH}?seed=7&amp;mood=any&amp;tracks=11"' in body
        assert "data-create-playlist>Create playlist</a>" in body
        assert D3_NOT_BUILT_REASON not in body

    def test_the_published_address_is_a_route_this_app_serves(self) -> None:
        """The address the button publishes is the route D-3 registered."""
        paths = [getattr(route, "path", None) for route in pages.router.routes]
        assert D3_PREVIEW_PATH in paths

    def test_the_walk_finds_a_route_behind_an_include_router(self) -> None:
        """``preview_available`` must see a route an ``include_router`` mounted.

        FastAPI 0.139 keeps an ``include_router`` call as one wrapper route
        rather than flattening its children into ``app.router.routes``, so the
        original one-level walk answered ``False`` for a route the application
        really served — and this module's own tests could not see it, because
        they register their stub *directly* on a bare app.  The real app mounts
        every page through a router, so the bug would have left the button inert
        forever while claiming D-3 had landed.
        """
        app = FastAPI()
        app.include_router(pages.router)
        assert preview_available(app)

    def test_the_page_renders_a_live_link_when_the_preview_exists(self) -> None:
        body = (
            client(extra_routes=_preview_stub).get(f"{pages.SIMILAR_PATH}?seed=7").text
        )
        assert "data-create-playlist" in body
        assert f'href="{D3_PREVIEW_PATH}?seed=7&amp;mood=any&amp;tracks=11"' in body
        assert "data-create-playlist>Create playlist</a>" in body
        assert D3_NOT_BUILT_REASON not in body

    def test_a_list_with_no_rows_hands_nothing_over(self) -> None:
        page = _page(rows=[], empty_reason="nothing")
        body = (
            client(service=StubSimilar(page=page), extra_routes=_preview_stub)
            .get(f"{pages.SIMILAR_PATH}?seed=7")
            .text
        )
        assert "data-create-playlist" in body
        assert "no list to hand over" in body
        assert f'href="{D3_PREVIEW_PATH}"' not in body


# ---------------------------------------------------------------------------
# 7. The four clauses against the campaign's own database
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


async def _a_seed_with_a_vibe_vector(service: AnalyticsService, session: Any) -> int:
    """The lowest track id that can seed *and* whose vibe vector the term reads."""
    seeds = await _seeds_with_a_vibe_vector(session, limit=1)
    return seeds[0] if seeds else SEED_WITH_VIBE


async def _seeds_with_a_vibe_vector(session: Any, *, limit: int = 5) -> list[int]:
    """Real seeds whose own vibe vector is usable, lowest ids first."""
    rows = (
        await session.execute(
            text(
                """
                SELECT sv.track_id
                FROM semantic_vibe_vectors sv
                JOIN track_features tf ON tf.track_id = sv.track_id
                WHERE tf.feature_vector_norm IS NOT NULL
                  AND 1 - (tf.feature_vector_norm <=> tf.feature_vector_norm) = 1
                  AND 1 - (sv.semantic_vibe_vector <=> sv.semantic_vibe_vector) = 1
                ORDER BY sv.track_id
                LIMIT :limit
                """
            ),
            {"limit": limit},
        )
    ).all()
    return [int(row[0]) for row in rows]


class TestLiveDatabase:
    """E-2's clauses, measured against the campaign's own data."""

    def test_the_list_is_ranked_and_stable_for_a_fixed_seed(self) -> None:
        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            seed = await _a_seed_with_a_vibe_vector(service, session)
            first = await service.similar_songs(seed, mood="any")
            second = await service.similar_songs(seed, mood="any")
            assert first is not None and second is not None
            return {
                "seed": seed,
                "first": [(r.track_id, r.score) for r in first.rows],
                "second": [(r.track_id, r.score) for r in second.rows],
                "rows": first.rows,
                "empty_reason": first.empty_reason,
            }

        result = _live(check)
        rows = result["rows"]
        assert len(rows) == DEFAULT_LIMIT, result["empty_reason"]
        # Stable: the same seed, twice, is the same list in the same order.
        assert result["first"] == result["second"]
        ids = [track_id for track_id, _ in result["first"]]
        assert len(set(ids)) == len(ids)
        assert result["seed"] not in ids
        # Ranked: the score never rises down the list, and the tie-break is the
        # track id, so the order is total rather than merely non-increasing.
        keys = [(score, -track_id) for track_id, score in result["first"]]
        assert keys == sorted(keys, reverse=True)

    def test_every_score_is_the_python_formula_it_claims_to_be(self) -> None:
        """The SQL's ``ORDER BY`` and ``combined_score`` cannot drift apart."""

        async def check(service: AnalyticsService, session: Any) -> list[float]:
            seed = await _a_seed_with_a_vibe_vector(service, session)
            page = await service.similar_songs(seed, mood="any")
            assert page is not None
            return [
                abs(
                    row.score
                    - combined_score(
                        feature_similarity=row.feature_similarity,
                        vibe_similarity=row.vibe_similarity,
                    )
                )
                for row in page.rows
            ]

        assert max(_live(check)) < 1e-9

    def test_changing_the_mood_changes_the_set(self) -> None:
        """The acceptance clause, asserted: the same seed, a set per mood.

        The rule is *the pre-filter decides the set*, not *every mood must return a
        different set*.  When the seed's own neighbourhood already satisfies a
        mood's threshold — an instrumental seed whose twenty nearest neighbours are
        all instrumental, measured: seed 31 at 0.924 instrumentalness, every one of
        its unfiltered neighbours ≥ 0.50 — the filtered set *is* the baseline, and
        demanding a difference would be asserting a coincidence rather than the
        behaviour.  Both branches are checked: equality is only accepted when the
        baseline's own column values really pass that mood's threshold.
        """

        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            seed = await _a_seed_with_a_vibe_vector(service, session)
            sets: dict[str, list[int]] = {}
            violations: list[tuple[str, int, float, float]] = []
            for mood in MOODS:
                page = await service.similar_songs(seed, mood=mood.slug)
                assert page is not None
                sets[mood.slug] = [row.track_id for row in page.rows]
                if not mood.filters:
                    continue
                # The cut-off is really a pre-filter: an independent read of
                # each returned row's own column must pass its threshold.
                values = (
                    await session.execute(
                        text(
                            f"SELECT tf.{mood.column} FROM track_features tf "
                            "WHERE tf.track_id = ANY(:ids)"
                        ),
                        {"ids": sets[mood.slug]},
                    )
                ).scalars()
                for track_id, value in zip(sets[mood.slug], values, strict=True):
                    if value is None or float(value) < mood.threshold:
                        violations.append(
                            (mood.slug, track_id, float(value or -1), mood.threshold)
                        )
            # Whether the *unfiltered* set already satisfies each mood, so the
            # assertion below can tell "the filter did nothing" from "the filter had
            # nothing to do".  A set comparison, so the read's row order is
            # irrelevant here.
            baseline_passes: dict[str, bool] = {}
            for mood in MOODS:
                if not mood.filters:
                    continue
                values = (
                    (
                        await session.execute(
                            text(
                                f"SELECT tf.{mood.column} FROM track_features tf "
                                "WHERE tf.track_id = ANY(:ids)"
                            ),
                            {"ids": sets["any"]},
                        )
                    )
                    .scalars()
                    .all()
                )
                baseline_passes[mood.slug] = bool(values) and all(
                    value is not None
                    and mood.threshold is not None
                    and float(value) >= mood.threshold
                    for value in values
                )
            return {
                "sets": sets,
                "violations": violations,
                "baseline_passes": baseline_passes,
            }

        result = _live(check)
        sets = result["sets"]
        assert result["violations"] == []
        assert all(len(ids) == DEFAULT_LIMIT for ids in sets.values())
        baseline = set(sets["any"])
        for slug, ids in sets.items():
            if slug == "any":
                continue
            if result["baseline_passes"].get(slug):
                assert set(ids) == baseline, slug
                continue
            assert set(ids) != baseline, slug

    def test_every_row_says_why_with_its_own_numbers(self) -> None:
        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            seed = await _a_seed_with_a_vibe_vector(service, session)
            page = await service.similar_songs(seed, mood="energetic")
            assert page is not None
            return {
                "rows": page.rows,
                "mood_value": mood_filter("energetic").column,
                "coverage": page.coverage,
            }

        result = _live(check)
        mood = mood_filter("energetic")
        for row in result["rows"]:
            assert row.why.startswith("12-d feature cosine") or row.why.startswith(
                "vibe-vector cosine"
            )
            assert f"{row.feature_similarity:.2f}" in row.why
            if row.vibe_similarity is None:
                assert "no vibe vector" in row.why
            else:
                assert f"vibe-vector cosine {row.vibe_similarity:.2f}" in row.why
            assert f"{mood.column} " in row.why
            assert f"≥ {mood.threshold:.2f}" in row.why
        assert result["coverage"].with_vectors > 0

    def test_the_vibe_term_actually_reorders_a_real_list(self) -> None:
        """The pgvector half is not decoration: it puts real rows in the list.

        Ranked on the 12-d features alone the top of the list is a plateau of
        near-identical vectors (measured 0.99–1.00 cosine for seed 94); the vibe
        term is what lifts a track that also *sounds* like the seed into it.  If
        no returned row ever carries a vibe similarity, the term has stopped
        contributing and the surface is claiming more than it does.
        """

        async def check(service: AnalyticsService, session: Any) -> dict[str, int]:
            counts: dict[str, int] = {}
            for seed in await _seeds_with_a_vibe_vector(session, limit=5):
                page = await service.similar_songs(seed, mood="any")
                assert page is not None
                counts[str(seed)] = sum(
                    1 for row in page.rows if row.vibe_similarity is not None
                )
            return counts

        counts = _live(check)
        assert counts, "no real seed carries a vibe vector — B-10's table is empty"
        assert sum(counts.values()) > 0, counts

    def test_a_seed_the_library_cannot_measure_states_why(self) -> None:
        """The degenerate all-zero vector: ranked would be NaN, so it is not."""

        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            page = await service.similar_songs(DEGENERATE_SEED, mood="any")
            missing = await service.similar_songs(10**9, mood="any")
            return {"page": page, "missing": missing}

        result = _live(check)
        page = result["page"]
        assert page is not None
        assert page.rows == []
        assert page.empty_reason is not None
        assert "no usable" in page.empty_reason
        assert result["missing"] is None

    def test_the_coverage_it_reports_is_the_table_s_own_count(self) -> None:
        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            seed = await _a_seed_with_a_vibe_vector(service, session)
            page = await service.similar_songs(seed, mood="any")
            assert page is not None
            counted = (
                await session.execute(
                    text("SELECT count(*) FROM semantic_vibe_vectors")
                )
            ).scalar_one()
            tracks = (
                await session.execute(text("SELECT count(*) FROM tracks"))
            ).scalar_one()
            return {
                "reported": page.coverage,
                "counted": int(counted),
                "tracks": int(tracks),
            }

        result = _live(check)
        assert result["reported"].with_vectors == result["counted"]
        assert result["reported"].tracks == result["tracks"]

    def test_no_row_ever_carries_a_nan_score(self) -> None:
        """The band's whole job: a NaN would sort above every number."""

        async def check(service: AnalyticsService, session: Any) -> list[Any]:
            rows = []
            seeds = await _seeds_with_a_vibe_vector(session, limit=2)
            for seed in tuple(seeds) + (DEGENERATE_SEED,):
                for mood in ("any", "energetic", "instrumentality"):
                    page = await service.similar_songs(seed, mood=mood)
                    if page is not None:
                        rows.extend(page.rows)
            return rows

        for row in _live(check):
            assert row.score == row.score, row.track_id
            assert row.feature_similarity == row.feature_similarity, row.track_id
            if row.vibe_similarity is not None:
                assert row.vibe_similarity == row.vibe_similarity, row.track_id
            assert row.track_id != DEGENERATE_SEED

    def test_the_page_renders_the_real_database(self) -> None:
        """The whole way through: the route, the query and the template."""

        from spotify_ai.db.session import async_engine

        app = FastAPI()
        app.state.db_available = True
        app.include_router(pages.router)

        async def _service() -> Any:
            engine = create_async_engine(async_engine.url, poolclass=NullPool)
            try:
                async with AsyncSession(engine) as session:
                    yield AnalyticsService(session)
            finally:
                await engine.dispose()

        app.dependency_overrides[pages.get_service] = _service
        client = TestClient(app, raise_server_exceptions=False)
        body = ""
        try:
            from spotify_ai.db.session import sync_session_factory

            with sync_session_factory() as sdb:
                row = sdb.execute(
                    text(
                        "SELECT sv.track_id FROM semantic_vibe_vectors sv JOIN track_features tf ON tf.track_id = sv.track_id WHERE tf.feature_vector_norm IS NOT NULL AND 1 - (tf.feature_vector_norm <=> tf.feature_vector_norm) = 1 AND 1 - (sv.semantic_vibe_vector <=> sv.semantic_vibe_vector) = 1 ORDER BY sv.track_id LIMIT 1"
                    )
                ).scalar()
            live_seed = int(row) if row is not None else SEED_WITH_VIBE
            body = client.get(f"{pages.SIMILAR_PATH}?seed={live_seed}").text
        except (SQLAlchemyError, OSError) as exc:
            pytest.skip(f"the campaign's database is unreachable: {exc}")
        assert body.count("data-similar-row=") == DEFAULT_LIMIT
        assert _actions(body) == DEFAULT_LIMIT
        assert len(_why_lines(body)) == DEFAULT_LIMIT
