"""D-3 · Create similar: the source, the two signals, the reason, the preview.

Roadmap acceptance (verbatim): *"The generated list is reproducible from its
inputs (same inputs → same list, asserted); each track carries a one-line reason
naming the evidence; a preview precedes creation"*.

One class per clause, plus the layers that carry them:

* ``TestTheVectors`` — the centroid, its literal, and the parsing around them:
  the arithmetic the reproducibility clause rests on.
* ``TestTheScore`` — the one ranking formula: E-2's two terms plus the taste
  model's bounded bonus, recomputed from the row's own fields.
* ``TestTheExplanation`` — *why* each row is in the proposed playlist, naming
  every term that put it there.
* ``TestThePlanner`` — ``rank_rows``: the total order, the truncation, and the
  property that the input's order cannot change the output's.
* ``TestTheRequest`` — the address: which source wins, and E-2's handoff parsing
  into a request rather than a 404.
* ``TestTheStatements`` — the SQL: the mood guard, the shared weights, the
  source's own exclusion, the total order.
* ``TestThePage`` — the two stages, the states the page must not confuse, and
  the creation control that must stay inert.
* ``TestLiveDatabase`` — the clauses against the campaign's real database.

No test in this module creates anything, in the app or on Spotify: the item's
product is the preview, and writing a playlist is D-9's job.
"""

import asyncio
import pathlib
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
    CreateSimilarPlan,
    CreateSimilarRow,
    CreateSimilarSource,
    VibeCoverage,
)
from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.db.queries import (
    SIMILAR_COSINE_BAND,
    SIMILAR_DEFAULT_LIMIT,
    SIMILAR_MAX_LIMIT,
    SIMILAR_MOOD_COLUMNS,
    SIMILAR_VIBE_WEIGHT,
    create_similar_candidates,
    create_similar_source_tracks,
)
from spotify_ai.services.create_similar import (
    DEFAULT_LIMIT,
    EMPTY_POOL_REASON,
    EMPTY_SOURCE_REASON,
    HANDED_NOTE,
    MAX_LIMIT,
    MIN_LIMIT,
    NO_PROFILE_NOTE,
    POOL_FACTOR,
    SEED_SUBJECT,
    SOURCE_PLAYLIST,
    SOURCE_SEED,
    SOURCE_TRACK_LIMIT,
    TASTE_WEIGHT,
    CreateSimilarRequest,
    centroid,
    create_similar_score,
    explain,
    has_direction,
    parse_track_ids,
    parse_vector,
    rank_rows,
    request_from_query,
    source_subject,
    taste_affinity,
    vector_text,
)
from spotify_ai.services.similar_songs import (
    D3_PREVIEW_PATH,
    DEFAULT_MOOD,
    MOODS,
    combined_score,
    mood_filter,
    preview_url,
)
from spotify_ai.services.taste_engine import TasteEngine
from spotify_ai.web import pages

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
PLAYLIST_TEMPLATE = (
    REPO_ROOT / "src" / "spotify_ai" / "web" / "templates" / "playlist.html"
)

#: A real seed with both vectors, so the vibe term is exercised.  The live class
#: looks one up rather than trusting this; the constant is the fallback.
SEED_WITH_VIBE = 7607


# ---------------------------------------------------------------------------
# 1. The vectors
# ---------------------------------------------------------------------------


class TestTheVectors:
    """The centroid and its literal — the arithmetic reproducibility rests on."""

    def test_the_mean_is_the_mean(self) -> None:
        assert centroid([[0.0, 1.0], [1.0, 0.0]]) == [0.5, 0.5]

    def test_the_summation_order_cannot_change_the_result(self) -> None:
        """Sorted summation: the *set* decides, not the order rows arrived in.

        This is the first half of "same inputs → same list".  A playlist's rows
        come back in playlist order, but the centroid must not depend on which
        order a caller happened to hand them over in — floating-point addition is
        not associative, so an unsorted sum would give a different literal.
        """
        vectors = [
            [0.1, 0.2, 0.3],
            [0.7, 0.0000001, 0.9],
            [0.3, 0.4, 0.5],
            [0.9, 0.8, 0.7],
        ]
        assert centroid(vectors) == centroid(list(reversed(vectors)))
        assert centroid(vectors) == centroid(
            [vectors[2], vectors[0], vectors[3], vectors[1]]
        )

    def test_nothing_to_average_is_none(self) -> None:
        assert centroid([]) is None
        assert centroid([[], []]) is None

    def test_a_vector_of_another_width_is_dropped(self) -> None:
        """A 128-d vector never silently shifts a 12-d slot."""
        assert centroid([[1.0, 1.0], [1.0, 1.0, 1.0]]) == [1.0, 1.0]

    def test_the_literal_is_four_decimals_and_round_trips(self) -> None:
        literal = vector_text([1 / 3, -0.00004, 2.0])
        assert literal == "[0.3333,-0.0000,2.0000]"
        assert parse_vector(literal) == [0.3333, -0.0, 2.0]

    def test_the_literal_is_what_the_query_casts(self) -> None:
        """The SQL casts a *text* literal, so the rendering is load-bearing."""
        sql = str(create_similar_candidates(vector_text([0.5] * 12)))
        assert "CAST(:feature_vector AS vector)" in sql

    @pytest.mark.parametrize(
        "raw",
        [None, "", "[]", "0.5", "[1,2", "1,2]", "[a,b]", "[1,2,,]"],
    )
    def test_a_value_that_is_not_a_literal_is_refused(self, raw: Any) -> None:
        assert parse_vector(raw) is None

    def test_an_all_zero_vector_has_no_direction(self) -> None:
        """The degenerate row is refused before it reaches a cosine."""
        assert not has_direction([0.0] * 12)
        assert not has_direction(None)
        assert has_direction([0.0] * 11 + [0.5])


# ---------------------------------------------------------------------------
# 2. The score
# ---------------------------------------------------------------------------


class TestTheScore:
    """One formula, three terms, two of them E-2's and one the taste model's."""

    def test_the_seed_half_is_e_2_s_own_expression(self) -> None:
        for feature, vibe in ((0.9, 0.4), (0.5, None), (None, 0.2), (0.0, 0.0)):
            assert create_similar_score(feature, vibe, 0.0) == pytest.approx(
                combined_score(feature_similarity=feature, vibe_similarity=vibe)
            )

    def test_the_taste_term_is_the_bounded_bonus_it_claims(self) -> None:
        base = create_similar_score(0.8, 0.4, 0.0)
        assert create_similar_score(0.8, 0.4, 1.0) == pytest.approx(base + TASTE_WEIGHT)
        assert create_similar_score(0.8, 0.4, 0.5) == pytest.approx(
            base + TASTE_WEIGHT * 0.5
        )

    def test_a_missing_taste_term_is_neutral(self) -> None:
        assert create_similar_score(0.8, 0.4, None) == create_similar_score(
            0.8, 0.4, 0.0
        )

    def test_a_negative_affinity_cannot_subtract(self) -> None:
        """The term is a bonus: a hostile profile does not push a row *down*."""
        assert create_similar_score(0.8, 0.4, -3.0) == create_similar_score(
            0.8, 0.4, 0.0
        )


class TestTheTasteAffinity:
    """The taste model's own number, not a second opinion about it."""

    def test_it_is_the_profiles_own_normalisation(self) -> None:
        """Pinned against ``TasteEngine._score_row``'s own division."""
        weights = TasteEngine._affinity_weights(
            {
                "artist_affinity": [
                    {"artist_id": 5, "score": 80.0},
                    {"artist_id": 9, "score": 20.0},
                ]
            }
        )
        scores, peak = weights["artist_scores"], weights["max_artist"]
        assert taste_affinity(5, scores, peak) == pytest.approx(80.0 / 80.0)
        assert taste_affinity(9, scores, peak) == pytest.approx(20.0 / 80.0)
        # A row with no artist, or an artist the profile never named, is 0 —
        # the term's neutral, not a penalty.
        assert taste_affinity(None, scores, peak) == 0.0
        assert taste_affinity(404, scores, peak) == 0.0

    def test_no_profile_means_no_term(self) -> None:
        assert taste_affinity(5, {}, 0.0) == 0.0
        assert taste_affinity(5, {5: 10.0}, 0.0) == 0.0

    def test_the_affinity_stays_inside_zero_and_one(self) -> None:
        assert taste_affinity(5, {5: 3.0}, 1.0) == 1.0
        assert taste_affinity("not-an-id", {5: 1.0}, 1.0) == 0.0


# ---------------------------------------------------------------------------
# 3. The explanation
# ---------------------------------------------------------------------------


class TestTheExplanation:
    """The second clause: each track carries a reason naming the evidence."""

    def test_it_names_both_cosines_and_the_subject(self) -> None:
        reason = explain(
            feature_similarity=0.97,
            vibe_similarity=0.41,
            taste=0.0,
            artist_name="DJ Roxx",
            subject="the seed",
        )
        assert "vibe-vector cosine 0.41 to the seed" in reason
        assert "12-d feature cosine 0.97 to the seed" in reason

    def test_a_playlist_seeded_row_does_not_claim_a_seed(self) -> None:
        """The subject is a parameter, so the sentence cannot lie about it."""
        reason = explain(
            feature_similarity=0.9,
            vibe_similarity=None,
            taste=0.0,
            artist_name="X",
            subject=source_subject(SOURCE_PLAYLIST, "MIAMI HIP HOP"),
        )
        assert 'the playlist "MIAMI HIP HOP"' in reason
        assert "to the seed" not in reason

    def test_the_absent_vibe_term_is_stated_rather_than_implied(self) -> None:
        reason = explain(
            feature_similarity=0.9,
            vibe_similarity=None,
            taste=0.0,
            artist_name="X",
        )
        assert "no vibe vector yet" in reason

    def test_the_taste_clause_names_the_artist_and_the_number(self) -> None:
        reason = explain(
            feature_similarity=0.9,
            vibe_similarity=None,
            taste=0.42,
            artist_name="DJ Roxx",
        )
        assert "Your taste model rates DJ Roxx 0.42" in reason

    def test_no_affinity_is_a_different_sentence_from_a_small_number(self) -> None:
        reason = explain(
            feature_similarity=0.9,
            vibe_similarity=None,
            taste=0.0,
            artist_name="Nobody",
        )
        assert "no artist affinity for Nobody" in reason
        assert "0.00" not in reason

    def test_a_mood_adds_its_own_value(self) -> None:
        mood = mood_filter("energetic")
        reason = explain(
            feature_similarity=0.9,
            vibe_similarity=0.3,
            taste=0.0,
            artist_name="X",
            mood=mood,
            mood_value=0.83,
        )
        assert "ENERGETIC: energy 0.83" in reason

    def test_the_subject_defaults_to_e_2_s_own_words(self) -> None:
        """E-2's rows keep their sentence, unchanged by this item's extension."""
        assert SEED_SUBJECT == "the seed"
        reason = explain(
            feature_similarity=0.5, vibe_similarity=0.5, taste=0.0, artist_name="X"
        )
        assert "to the seed" in reason


# ---------------------------------------------------------------------------
# 4. The planner
# ---------------------------------------------------------------------------


def _candidate(
    track_id: int,
    *,
    feature: float = 0.9,
    vibe: float | None = 0.3,
    artist_id: int = 1,
    artist_name: str = "DJ Roxx",
    duration_ms: int = 180_000,
) -> dict[str, Any]:
    """One row in the shape ``create_similar_candidates`` returns."""
    return {
        "track_id": track_id,
        "name": f"Track {track_id}",
        "artist_name": artist_name,
        "artist_id": artist_id,
        "spotify_uri": None,
        "duration_ms": duration_ms,
        "feature_similarity": feature,
        "vibe_similarity": vibe,
        "energy": 0.8,
        "valence": 0.6,
        "danceability": 0.7,
        "instrumentalness": 0.1,
        "seed_score": combined_score(feature_similarity=feature, vibe_similarity=vibe),
    }


def _rank(rows: list[dict[str, Any]], **kwargs: Any) -> list[dict[str, Any]]:
    return rank_rows(
        rows,
        subject=kwargs.pop("subject", "the seed"),
        mood=kwargs.pop("mood", DEFAULT_MOOD),
        artist_scores=kwargs.pop("artist_scores", {}),
        max_artist=kwargs.pop("max_artist", 0.0),
        limit=kwargs.pop("limit", DEFAULT_LIMIT),
    )


class TestThePlanner:
    """``rank_rows``: pure, total-ordered, and blind to its input's order."""

    def test_the_order_is_the_score_and_then_the_track_id(self) -> None:
        ranked = _rank(
            [
                _candidate(1, feature=0.5),
                _candidate(2, feature=0.9),
                _candidate(3, feature=0.9),
            ]
        )
        assert [row["track_id"] for row in ranked] == [2, 3, 1]

    def test_the_input_order_cannot_change_the_output(self) -> None:
        """The second half of "same inputs → same list": a total order."""
        rows = [_candidate(i, feature=0.9) for i in (5, 3, 9, 1, 7)]
        forward = [row["track_id"] for row in _rank(rows)]
        backward = [row["track_id"] for row in _rank(list(reversed(rows)))]
        assert forward == backward == [1, 3, 5, 7, 9]

    def test_it_truncates_to_the_size_asked_for(self) -> None:
        rows = [_candidate(i) for i in range(1, 30)]
        assert len(_rank(rows, limit=7)) == 7

    def test_every_row_carries_its_terms_and_its_reason(self) -> None:
        ranked = _rank(
            [_candidate(11, feature=0.91, vibe=0.44, artist_id=5)],
            artist_scores={5: 80.0},
            max_artist=100.0,
        )
        row = ranked[0]
        assert row["taste_affinity"] == pytest.approx(0.8)
        assert row["score"] == pytest.approx(create_similar_score(0.91, 0.44, 0.8))
        assert "to the seed" in row["why"]
        assert "Your taste model rates DJ Roxx 0.80" in row["why"]

    def test_the_score_is_recomputable_from_the_row_s_own_fields(self) -> None:
        """The third clause's arithmetic, checked on every row of a real list."""
        ranked = _rank(
            [_candidate(i, feature=0.9 - i / 100) for i in range(1, 12)],
            artist_scores={1: 50.0},
            max_artist=50.0,
        )
        for row in ranked:
            assert row["score"] == pytest.approx(
                create_similar_score(
                    row["feature_similarity"],
                    row["vibe_similarity"],
                    row["taste_affinity"],
                )
            )

    def test_the_taste_term_reorders_the_near_identical_plateau(self) -> None:
        """What the term is *for*: it breaks ties the feature cosine cannot."""
        ranked = _rank(
            [
                _candidate(1, feature=0.9999, artist_id=1),
                _candidate(2, feature=0.9998, artist_id=2),
            ],
            artist_scores={2: 100.0},
            max_artist=100.0,
        )
        assert [row["track_id"] for row in ranked] == [2, 1]

    def test_the_term_is_bounded_so_it_cannot_run_the_list(self) -> None:
        """A favourite artist cannot outrank a genuinely closer track."""
        ranked = _rank(
            [
                _candidate(1, feature=0.99, artist_id=2),
                _candidate(2, feature=0.50, artist_id=1),
            ],
            artist_scores={2: 100.0},
            max_artist=100.0,
        )
        assert [row["track_id"] for row in ranked] == [1, 2]

    def test_an_empty_pool_ranks_to_an_empty_list(self) -> None:
        assert _rank([]) == []


class TestTheSourceSubject:
    """What a row's reason calls its source."""

    def test_a_seed_is_the_seed(self) -> None:
        assert source_subject(SOURCE_SEED) == "the seed"

    def test_a_playlist_is_named(self) -> None:
        assert (
            source_subject(SOURCE_PLAYLIST, "Late Night") == 'the playlist "Late Night"'
        )

    def test_an_unresolved_playlist_name_falls_back(self) -> None:
        assert source_subject(SOURCE_PLAYLIST, None) == "the playlist"


# ---------------------------------------------------------------------------
# 5. The request
# ---------------------------------------------------------------------------


class TestTheRequest:
    """The address: which source wins, and what a hand-typed value means."""

    def test_a_seed_address_is_a_seed_request(self) -> None:
        request = request_from_query({"seed": "7", "mood": "energetic"})
        assert request is not None
        assert request.kind == SOURCE_SEED
        assert request.track_id == 7
        assert request.playlist_id is None
        assert request.mood_object.slug == "energetic"

    def test_a_playlist_address_is_a_playlist_request(self) -> None:
        request = request_from_query({"playlist": "1278"})
        assert request is not None
        assert request.kind == SOURCE_PLAYLIST
        assert request.playlist_id == 1278
        assert request.track_id is None

    def test_a_playlist_outranks_a_seed(self) -> None:
        request = request_from_query({"seed": "7", "playlist": "1278"})
        assert request is not None
        assert request.kind == SOURCE_PLAYLIST

    def test_no_source_is_the_entry_screen_not_an_error(self) -> None:
        assert request_from_query({}) is None
        assert request_from_query({"mood": "any", "tracks": "1,2"}) is None
        assert request_from_query({"seed": "0"}) is None
        assert request_from_query({"seed": "abc"}) is None

    def test_an_unknown_mood_falls_back_rather_than_404s(self) -> None:
        request = request_from_query({"seed": "7", "mood": "not-a-mood"})
        assert request is not None
        assert request.mood_object == DEFAULT_MOOD

    def test_e_2_s_handoff_parses_into_a_request(self) -> None:
        """The address E-2 publishes must not 404 on this route."""
        url = preview_url(
            seed_track_id=7, mood=mood_filter("danceable"), track_ids=[11, 12, 13]
        )
        query = dict(
            part.split("=", 1)
            for part in url.split("?", 1)[1].replace("%2C", ",").split("&")
        )
        request = request_from_query(query)
        assert request is not None
        assert request.kind == SOURCE_SEED
        assert request.track_id == 7
        assert request.mood_object.slug == "danceable"
        assert request.handed_tracks == (11, 12, 13)

    def test_the_handed_list_is_kept_in_its_ranked_order(self) -> None:
        request = request_from_query({"seed": "7", "tracks": "13,11,12"})
        assert request is not None
        assert request.handed_tracks == (13, 11, 12)

    @pytest.mark.parametrize(
        "raw,expected",
        [
            (None, ()),
            ("", ()),
            ("1,2,3", (1, 2, 3)),
            ("1, 2 ,3", (1, 2, 3)),
            ("1,1,2", (1, 2)),
            ("1,abc,2", (1, 2)),
            ("1,-2,0,3", (1, 3)),
            ("1,,2", (1, 2)),
        ],
    )
    def test_track_ids_are_parsed_leniently_and_deduplicated(
        self, raw: Any, expected: tuple[int, ...]
    ) -> None:
        assert parse_track_ids(raw) == expected

    def test_the_handed_list_is_capped(self) -> None:
        raw = ",".join(str(i) for i in range(1, SOURCE_TRACK_LIMIT + 50))
        assert len(parse_track_ids(raw)) == SOURCE_TRACK_LIMIT

    def test_the_size_is_clamped_to_the_items_own_ceiling(self) -> None:
        assert request_from_query({"seed": "7"}).size == DEFAULT_LIMIT
        assert request_from_query({"seed": "7", "limit": "9999"}).size == MAX_LIMIT
        assert request_from_query({"seed": "7", "limit": "1"}).size == MIN_LIMIT
        assert request_from_query({"seed": "7", "limit": "no"}).size == DEFAULT_LIMIT

    def test_the_pool_is_wider_than_the_list(self) -> None:
        """Or the taste term could be cut before it was ever applied."""
        request = request_from_query({"seed": "7", "limit": "10"})
        assert request is not None
        assert request.pool == max(10 * POOL_FACTOR, 10)

    def test_the_items_ceiling_is_e_2_s(self) -> None:
        """The new playlist is the size of the list the button was offering."""
        assert MAX_LIMIT == SIMILAR_MAX_LIMIT
        assert DEFAULT_LIMIT == SIMILAR_DEFAULT_LIMIT


# ---------------------------------------------------------------------------
# 6. The statements
# ---------------------------------------------------------------------------


class TestTheStatements:
    """The two SQL reads: what they select, and what they refuse."""

    def test_the_source_read_keeps_a_track_with_no_vectors(self) -> None:
        """LEFT joins: a source row whose features are missing is still a row."""
        sql = str(create_similar_source_tracks([1, 2, 3]))
        assert "LEFT JOIN track_features" in sql
        assert "LEFT JOIN semantic_vibe_vectors" in sql
        assert "feature_vector_norm::text" in sql
        assert "semantic_vibe_vector::text" in sql
        assert "t.id = ANY(:track_ids)" in sql

    def test_the_candidates_read_orders_by_the_seed_term_then_the_id(self) -> None:
        sql = str(create_similar_candidates("[0.5,0.5]"))
        assert "ORDER BY seed_score DESC, track_id ASC" in sql
        # The taste bonus is applied over this shortlist in Python, so the SQL
        # column is the *seed* score and the SQL never claims the final rank.
        assert "AS seed_score" in sql
        assert "taste" not in sql.lower()

    def test_the_candidates_read_uses_e_2_s_weights_and_band(self) -> None:
        sql = str(create_similar_candidates("[0.5,0.5]"))
        assert ":vibe_weight" in sql
        assert "BETWEEN :band_low AND :band_high" in sql
        stmt = create_similar_candidates("[0.5,0.5]")
        assert stmt._bindparams["vibe_weight"].value == SIMILAR_VIBE_WEIGHT
        assert stmt._bindparams["band_low"].value == SIMILAR_COSINE_BAND[0]
        assert stmt._bindparams["band_high"].value == SIMILAR_COSINE_BAND[1]

    def test_the_candidates_read_excludes_the_source(self) -> None:
        sql = str(create_similar_candidates("[0.5,0.5]"))
        assert "NOT (t.id = ANY(:exclude_ids))" in sql

    def test_the_mood_predicate_is_a_column_from_the_items_own_tuple(self) -> None:
        sql = str(
            create_similar_candidates(
                "[0.5,0.5]", mood_column="energy", mood_threshold=0.7
            )
        )
        assert "tf.energy >= :mood_threshold" in sql
        assert "tf.energy" in sql

    @pytest.mark.parametrize("column", SIMILAR_MOOD_COLUMNS)
    def test_every_real_mood_column_is_accepted(self, column: str) -> None:
        sql = str(
            create_similar_candidates(
                "[0.5,0.5]", mood_column=column, mood_threshold=0.5
            )
        )
        assert f"tf.{column} >= :mood_threshold" in sql

    def test_an_unknown_mood_column_is_refused_not_interpolated(self) -> None:
        with pytest.raises(ValueError, match="unknown mood column"):
            create_similar_candidates(
                "[0.5,0.5]", mood_column="energy; DROP TABLE tracks", mood_threshold=0.5
            )

    def test_a_mood_column_without_a_threshold_is_refused(self) -> None:
        with pytest.raises(ValueError, match="needs a threshold"):
            create_similar_candidates("[0.5,0.5]", mood_column="energy")

    def test_a_source_with_no_vibe_vector_leaves_the_term_absent(self) -> None:
        """``NULL``, not 0: the row's reason can then say it did not apply."""
        sql = str(create_similar_candidates("[0.5,0.5]", vibe_vector=None))
        assert "CAST(:vibe_vector AS vector)" in sql
        assert "THEN 1 - (sv.semantic_vibe_vector <=> src.vibe_vector)" in sql


# ---------------------------------------------------------------------------
# 7. The page
# ---------------------------------------------------------------------------


def _plan(
    *,
    kind: str = SOURCE_SEED,
    rows: list[CreateSimilarRow] | None = None,
    empty_reason: str | None = None,
    truncated: bool = False,
    playlist_rows: int | None = None,
    handed: int = 0,
    profile_version: int | None = 20,
) -> CreateSimilarPlan:
    """One ``CreateSimilarPlan`` for the stub service to answer with."""
    return CreateSimilarPlan(
        source=CreateSimilarSource(
            kind=kind,
            name="Roof Garden" if kind == SOURCE_SEED else "Late Night",
            artist_name="DJ Roxx",
            track_id=7 if kind == SOURCE_SEED else None,
            playlist_id=None if kind == SOURCE_SEED else 1278,
            spotify_uri=None,
            duration_ms=180_000 if kind == SOURCE_SEED else None,
            track_count=1 if kind == SOURCE_SEED else 12,
            playlist_rows=playlist_rows,
            truncated=truncated,
            with_features=1 if kind == SOURCE_SEED else 12,
            with_vibe=1 if kind == SOURCE_SEED else 0,
            has_vibe=kind == SOURCE_SEED,
        ),
        mood="any",
        mood_label=DEFAULT_MOOD.label,
        mood_predicate=DEFAULT_MOOD.predicate_label,
        rows=rows if rows is not None else [_row(11)],
        empty_reason=empty_reason,
        coverage=VibeCoverage(with_vectors=497, tracks=84205),
        limit=DEFAULT_LIMIT,
        handed_tracks=handed,
        handed_note=HANDED_NOTE if handed else None,
        profile_version=profile_version,
        profile_note=None if profile_version is not None else NO_PROFILE_NOTE,
        taste_weight=TASTE_WEIGHT,
        source_track_limit=SOURCE_TRACK_LIMIT,
    )


_UNSET: Any = object()


def _row(track_id: int, *, score: float = 1.0212) -> CreateSimilarRow:
    return CreateSimilarRow(
        track_id=track_id,
        name="Roof Garden",
        artist_name="DJ Roxx",
        artist_id=3,
        spotify_id=None,
        spotify_uri=None,
        duration_ms=180_000,
        feature_similarity=0.97,
        vibe_similarity=None,
        taste_affinity=0.42,
        score=score,
        why=(
            "12-d feature cosine 0.97 to the seed; no vibe vector yet, so the "
            "vibe term does not apply. Your taste model rates DJ Roxx 0.42 of "
            "its strongest artist affinity."
        ),
        energy=0.8,
        valence=0.6,
        danceability=0.7,
        instrumentalness=0.1,
    )


class StubCreateSimilar:
    """A service that answers D-3's one read without a database."""

    def __init__(self, *, plan: Any = _UNSET, error: Exception | None = None) -> None:
        self.plan = _plan() if plan is _UNSET else plan
        self.error = error
        self.calls: list[CreateSimilarRequest] = []

    async def create_similar_preview(self, request: CreateSimilarRequest) -> Any:
        self.calls.append(request)
        if self.error is not None:
            raise self.error
        return self.plan


def client(
    *,
    db_available: bool = True,
    service: Any = None,
) -> TestClient:
    """Minimal app carrying only the pages router, with the service stubbed."""
    app = FastAPI()
    app.state.db_available = db_available
    app.include_router(pages.router)
    app.dependency_overrides[pages.get_service] = lambda: (
        service if service is not None else StubCreateSimilar()
    )
    return TestClient(app, raise_server_exceptions=False)


class TestThePage:
    """The preview: two stages, the states, and the control that stays inert."""

    def test_the_route_is_where_e_2_hands_off(self) -> None:
        paths = [getattr(route, "path", None) for route in pages.router.routes]
        assert D3_PREVIEW_PATH in paths

    def test_with_no_source_the_page_offers_the_two_ways_in(self) -> None:
        body = client().get(D3_PREVIEW_PATH).text
        assert 'data-testid="create-similar-picker"' in body
        assert 'data-testid="create-similar-from-track"' in body
        assert 'data-testid="create-similar-from-playlist"' in body
        assert pages.SIMILAR_PATH in body
        assert "D-3" in body

    def test_a_seed_renders_the_proposed_playlist(self) -> None:
        body = client().get(f"{D3_PREVIEW_PATH}?seed=7&mood=any").text
        assert 'data-testid="create-similar-source"' in body
        assert 'data-testid="create-similar-count"' in body
        assert 'data-create-similar-row="11"' in body
        assert "data-create-similar-why" in body
        assert "to the seed" in body

    def test_the_source_states_what_it_could_measure(self) -> None:
        body = client().get(f"{D3_PREVIEW_PATH}?seed=7").text
        assert 'data-testid="create-similar-source-facts"' in body
        assert "12-d feature vector" in body

    def test_a_playlist_source_names_the_playlist(self) -> None:
        service = StubCreateSimilar(plan=_plan(kind=SOURCE_PLAYLIST))
        body = client(service=service).get(f"{D3_PREVIEW_PATH}?playlist=1278").text
        assert "Late Night" in body
        assert "12 of this playlist's rows could be measured" in body

    def test_a_truncated_source_states_the_cap(self) -> None:
        plan = _plan(kind=SOURCE_PLAYLIST, truncated=True, playlist_rows=999)
        body = (
            client(service=StubCreateSimilar(plan=plan))
            .get(f"{D3_PREVIEW_PATH}?playlist=1278")
            .text
        )
        assert 'data-testid="create-similar-truncation"' in body
        assert "999" in body
        assert str(SOURCE_TRACK_LIMIT) in body

    def test_e_2_s_handoff_renders_and_discloses_the_list(self) -> None:
        """The handed list is stated, and the page says it does not copy it."""
        url = preview_url(
            seed_track_id=7, mood=mood_filter("any"), track_ids=[11, 12, 13]
        )
        body = client(service=StubCreateSimilar(plan=_plan(handed=3))).get(url).text
        assert 'data-testid="create-similar-handed"' in body
        assert "3 ranked tracks" in body
        assert "regenerates the list" in body

    def test_the_handoff_is_only_disclosed_when_it_carried_something(self) -> None:
        body = client().get(f"{D3_PREVIEW_PATH}?seed=7").text
        assert 'data-testid="create-similar-handed"' not in body

    def test_the_page_publishes_the_taste_term_and_its_profile(self) -> None:
        body = client().get(f"{D3_PREVIEW_PATH}?seed=7").text
        assert 'data-testid="create-similar-taste"' in body
        assert "taste profile version 20" in body
        assert str(TASTE_WEIGHT) in body

    def test_a_missing_profile_is_stated_rather_than_left_to_guess(self) -> None:
        plan = _plan(profile_version=None)
        body = (
            client(service=StubCreateSimilar(plan=plan))
            .get(f"{D3_PREVIEW_PATH}?seed=7")
            .text
        )
        assert "no stored profile" in body
        # The note is HTML-escaped on the way out, so the assertions are on the
        # clauses that carry no apostrophe.
        assert "No taste profile is stored yet" in body
        assert "Compute a profile to bring the second term in" in body
        assert NO_PROFILE_NOTE.split("'")[0] in body

    def test_the_creation_control_is_inert_and_says_whose_job_it_is(self) -> None:
        """The third clause: a preview precedes creation — and this *is* it."""
        body = client().get(f"{D3_PREVIEW_PATH}?seed=7").text
        assert "disabled" in body
        assert "data-create-similar-playlist" in body
        assert 'data-testid="create-similar-create-blocked"' in body
        assert "D-9" in body

    def test_the_mood_list_is_single_select_links_carrying_the_source(self) -> None:
        body = client().get(f"{D3_PREVIEW_PATH}?seed=7").text
        assert 'data-testid="create-similar-moods"' in body
        for mood in MOODS:
            assert f"{D3_PREVIEW_PATH}?seed=7&amp;mood={mood.slug}" in body
        assert 'aria-current="true"' in body

    def test_a_missing_source_is_a_404_and_says_which_id(self) -> None:
        response = client(service=StubCreateSimilar(plan=None)).get(
            f"{D3_PREVIEW_PATH}?playlist=999999999"
        )
        assert response.status_code == 404
        assert 'data-testid="create-similar-missing"' in response.text
        assert "999999999" in response.text

    def test_a_failed_read_is_not_an_empty_list(self) -> None:
        """The surface must say it could not look, not that nothing is close."""
        service = StubCreateSimilar(error=RuntimeError("proxy wedged"))
        body = client(service=service).get(f"{D3_PREVIEW_PATH}?seed=7").text
        assert 'data-surface-state="error"' in body
        assert "cannot be read" in body
        assert 'data-testid="create-similar-count"' not in body

    def test_an_unreadable_database_renders_the_degraded_page(self) -> None:
        body = client(db_available=False).get(f"{D3_PREVIEW_PATH}?seed=7").text
        assert 'data-surface-state="error"' in body
        assert "cannot be read" in body
        assert 'data-testid="create-similar-count"' not in body

    def test_the_surface_state_is_ready_with_rows(self) -> None:
        body = client().get(f"{D3_PREVIEW_PATH}?seed=7").text
        assert 'data-surface-state="ready"' in body

    def test_an_empty_plan_states_its_own_reason(self) -> None:
        plan = _plan(rows=[], empty_reason=EMPTY_SOURCE_REASON)
        body = (
            client(service=StubCreateSimilar(plan=plan))
            .get(f"{D3_PREVIEW_PATH}?seed=7")
            .text
        )
        assert 'data-surface-state="empty"' in body
        assert "none of its tracks carries a usable" in body

    def test_the_route_is_read_only(self) -> None:
        """The preview is the product: no write path exists on this route.

        Creating the playlist on Spotify is D-9's job behind A-11's scope check,
        so D-3's route must be a ``GET`` and nothing else — a ``POST`` here would
        be a write affordance this item is explicitly not allowed to offer.
        """
        route = next(
            route
            for route in pages.router.routes
            if getattr(route, "path", None) == D3_PREVIEW_PATH
        )
        assert route.methods == {"GET"}


class TestThePlaylistPageLink:
    """D-2's page is how "from a playlist" is reached."""

    def test_the_playlist_page_carries_the_link(self) -> None:
        template = PLAYLIST_TEMPLATE.read_text(encoding="utf-8")
        assert 'data-testid="playlist-create-similar-link"' in template
        assert f'href="{D3_PREVIEW_PATH}?playlist=' in template


# ---------------------------------------------------------------------------
# 8. The clauses against the campaign's own database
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


async def _a_seed_with_both_vectors(session: Any) -> int:
    """The lowest track id whose own 12-d *and* 128-d vectors are usable."""
    row = (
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
                LIMIT 1
                """
            )
        )
    ).first()
    return int(row[0]) if row else SEED_WITH_VIBE


async def _a_playlist_with_features(session: Any) -> tuple[int, int]:
    """``(playlist id, rows)`` for a playlist whose tracks carry features."""
    row = (
        await session.execute(
            text(
                """
                SELECT p.id, count(*) AS rows
                FROM user_playlists p
                JOIN playlist_tracks pt ON pt.playlist_id = p.id
                JOIN track_features tf ON tf.track_id = pt.track_id
                WHERE tf.feature_vector_norm IS NOT NULL
                GROUP BY p.id
                HAVING count(*) BETWEEN 20 AND 200
                ORDER BY count(*) DESC, p.id
                LIMIT 1
                """
            )
        )
    ).first()
    assert row is not None, "the campaign's database holds no usable playlist"
    return int(row[0]), int(row[1])


class TestLiveDatabase:
    """D-3's three clauses, measured against the campaign's own data."""

    def test_the_list_is_reproducible_from_its_inputs(self) -> None:
        """Clause one: same inputs → same list, from two independent requests."""

        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            seed = await _a_seed_with_both_vectors(session)
            first = await service.create_similar_preview(
                request_from_query({"seed": str(seed), "mood": "any"})
            )
            second = await service.create_similar_preview(
                request_from_query({"seed": str(seed), "mood": "any"})
            )
            assert first is not None and second is not None
            return {
                "seed": seed,
                "first": [(r.track_id, r.score, r.why) for r in first.rows],
                "second": [(r.track_id, r.score, r.why) for r in second.rows],
                "rows": first.rows,
                "empty_reason": first.empty_reason,
            }

        result = _live(check)
        assert len(result["rows"]) == DEFAULT_LIMIT, result["empty_reason"]
        # Same list, same order, same scores, same sentences.
        assert result["first"] == result["second"]
        ids = [row[0] for row in result["first"]]
        assert len(set(ids)) == len(ids)
        assert result["seed"] not in ids

    def test_the_order_is_total_and_the_score_is_the_formula(self) -> None:
        """Clause one, cont'd: nothing is left to the database's row order."""

        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            seed = await _a_seed_with_both_vectors(session)
            plan = await service.create_similar_preview(
                request_from_query({"seed": str(seed), "mood": "any", "limit": "20"})
            )
            assert plan is not None
            return {"rows": plan.rows}

        rows = _live(check)["rows"]
        assert rows
        keys = [(-row.score, row.track_id) for row in rows]
        assert keys == sorted(keys)
        for row in rows:
            assert row.score == pytest.approx(
                create_similar_score(
                    row.feature_similarity, row.vibe_similarity, row.taste_affinity
                )
            )

    def test_every_row_carries_a_reason_naming_its_evidence(self) -> None:
        """Clause two: a one-line reason per track, naming what ranked it."""

        async def check(service: AnalyticsService, session: Any) -> Any:
            seed = await _a_seed_with_both_vectors(session)
            return await service.create_similar_preview(
                request_from_query({"seed": str(seed), "mood": "any"})
            )

        plan = _live(check)
        assert plan is not None and plan.rows
        for row in plan.rows:
            assert "12-d feature cosine" in row.why
            assert "to the seed" in row.why
            assert "Your taste model" in row.why
            assert row.why.endswith(".")
            assert "\n" not in row.why

    def test_a_playlist_seeded_list_measures_against_the_playlist(self) -> None:
        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            playlist_id, rows = await _a_playlist_with_features(session)
            plan = await service.create_similar_preview(
                request_from_query({"playlist": str(playlist_id), "mood": "any"})
            )
            assert plan is not None
            members = (
                await session.execute(
                    text(
                        "SELECT track_id FROM playlist_tracks "
                        "WHERE playlist_id = :playlist_id AND track_id IS NOT NULL"
                    ),
                    {"playlist_id": playlist_id},
                )
            ).scalars()
            return {
                "plan": plan,
                "rows": rows,
                "members": {int(value) for value in members},
            }

        result = _live(check)
        plan = result["plan"]
        assert plan.source.kind == SOURCE_PLAYLIST
        assert plan.source.playlist_id is not None
        assert plan.source.track_count > 1
        assert plan.rows, plan.empty_reason
        # The playlist's own tracks are not proposed back into its successor.
        proposed = {row.track_id for row in plan.rows}
        assert not (proposed & result["members"])
        assert 'to the playlist "' in plan.rows[0].why

    def test_changing_the_mood_changes_the_set(self) -> None:
        """E-2's own clause, carried into the generated playlist."""

        async def check(service: AnalyticsService, session: Any) -> dict[str, Any]:
            seed = await _a_seed_with_both_vectors(session)
            sets: dict[str, list[int]] = {}
            values: dict[str, list[float]] = {}
            for mood in MOODS:
                plan = await service.create_similar_preview(
                    request_from_query({"seed": str(seed), "mood": mood.slug})
                )
                assert plan is not None
                sets[mood.slug] = [row.track_id for row in plan.rows]
                if not mood.filters:
                    continue
                values[mood.slug] = list(
                    (
                        await session.execute(
                            text(
                                f"SELECT tf.{mood.column} FROM track_features tf "
                                "WHERE tf.track_id = ANY(:ids)"
                            ),
                            {"ids": sets[mood.slug]},
                        )
                    ).scalars()
                )
            return {"sets": sets, "values": values, "moods": MOODS}

        result = _live(check)
        sets = result["sets"]
        assert len({tuple(ids) for ids in sets.values()}) > 1, sets
        for mood in result["moods"]:
            if not mood.filters:
                continue
            for value in result["values"][mood.slug]:
                assert value is not None and float(value) >= mood.threshold, mood.slug

    def test_a_missing_source_is_none_and_only_that(self) -> None:
        async def check(service: AnalyticsService, session: Any) -> tuple[Any, Any]:
            return (
                await service.create_similar_preview(
                    request_from_query({"seed": "999999999"})
                ),
                await service.create_similar_preview(
                    request_from_query({"playlist": "999999999"})
                ),
            )

        seed, playlist = _live(check)
        assert seed is None
        assert playlist is None

    def test_a_source_with_no_usable_vector_is_an_empty_plan_with_a_reason(
        self,
    ) -> None:
        async def check(service: AnalyticsService, session: Any) -> tuple[Any, Any]:
            row = (
                await session.execute(
                    text(
                        """
                        SELECT t.id FROM tracks t
                        LEFT JOIN track_features tf ON tf.track_id = t.id
                        WHERE tf.feature_vector_norm IS NULL
                        ORDER BY t.id
                        LIMIT 1
                        """
                    )
                )
            ).first()
            assert row is not None, "every track carries a feature vector"
            track_id = int(row[0])
            return (
                track_id,
                await service.create_similar_preview(
                    request_from_query({"seed": str(track_id)})
                ),
            )

        track_id, plan = _live(check)
        assert plan is not None, track_id
        assert plan.rows == []
        assert plan.empty_reason == EMPTY_SOURCE_REASON

    def test_the_taste_term_is_read_from_a_real_profile(self) -> None:
        """The third signal is a live number, or honestly reported absent."""

        async def check(service: AnalyticsService, session: Any) -> Any:
            seed = await _a_seed_with_both_vectors(session)
            return await service.create_similar_preview(
                request_from_query({"seed": str(seed), "mood": "any"})
            )

        plan = _live(check)
        assert plan is not None and plan.rows
        if plan.profile_version is None:
            assert plan.profile_note == NO_PROFILE_NOTE
            assert all(row.taste_affinity == 0.0 for row in plan.rows)
        else:
            assert plan.profile_note is None
            assert any(row.taste_affinity > 0.0 for row in plan.rows)

    def test_the_coverage_is_a_live_count(self) -> None:
        async def check(service: AnalyticsService, session: Any) -> tuple[Any, int]:
            seed = await _a_seed_with_both_vectors(session)
            plan = await service.create_similar_preview(
                request_from_query({"seed": str(seed), "mood": "any"})
            )
            counted = (
                await session.execute(
                    text("SELECT count(*) FROM semantic_vibe_vectors")
                )
            ).scalar()
            return plan, int(counted)

        plan, counted = _live(check)
        assert plan is not None
        assert plan.coverage.with_vectors == counted
        assert plan.coverage.tracks > 0

    def test_the_empty_pool_reason_is_reachable(self) -> None:
        """A measurable source can still rank nothing — and says which it is."""
        assert EMPTY_POOL_REASON != EMPTY_SOURCE_REASON
        assert re.search(r"mood", EMPTY_POOL_REASON)
