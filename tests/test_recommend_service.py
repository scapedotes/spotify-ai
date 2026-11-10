"""Tests for the taste-ranked recommendation service and its routes.

The ranking maths, the explanation composer and the two-lane merge are pure
functions over dicts, so they are tested directly; the service's SQL-backed
helpers are tested through a stub session that returns canned rows, and the
routes through a patched service so no database is required.
"""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.api.recommend_routes import router
from spotify_ai.services.recommend_service import (
    RecommendService,
    explain_candidate,
    matched_features,
    mood_of,
)
from spotify_ai.services.taste_engine import TasteEngine


class _StubResult:
    """Stand-in for a SQLAlchemy Result: only ``.all()`` is exercised."""

    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def all(self) -> list[Any]:
        return self._rows


class _StubSession:
    """Minimal sync session that hands out queued results in order."""

    def __init__(self, results: list[list[Any]]) -> None:
        self._results = list(results)

    def execute(self, *_args: Any, **_kwargs: Any) -> _StubResult:
        return _StubResult(self._results.pop(0))


def _profile(**overrides: Any) -> dict[str, Any]:
    """A small stored-profile shape with sensible defaults."""
    profile: dict[str, Any] = {
        "version": 4,
        "confidence": 0.99,
        "lookback_days": 730,
        "narrative": "42,950 plays across 5,130 artists.",
        "feature_prefs": {
            "energy": {"mean": 0.68, "std": 0.19, "normalised": 0.68},
            "valence": {"mean": 0.46, "std": 0.24, "normalised": 0.46},
            "tempo": {"mean": 126.5, "std": 27.7, "normalised": 0.506},
            "instrumentalness": {"mean": 0.25, "std": 0.36, "normalised": 0.25},
            "danceability": {"mean": 0.62, "std": 0.18, "normalised": 0.62},
            "acousticness": {"mean": 0.16, "std": 0.23, "normalised": 0.16},
        },
        "artist_affinity": [
            {"artist_id": 7, "name": "Aphex Twin", "score": 900.0},
            {"artist_id": 9, "name": "Gucci Mane", "score": 300.0},
        ],
        "genre_affinity": [
            {"genre": "idm", "score": 910.0},
            {"genre": "trap", "score": 450.0},
        ],
        "mood_mix": {
            "happy": 0.2,
            "calm": 0.05,
            "intense": 0.45,
            "melancholy": 0.3,
            "dominant": "intense",
        },
        "metrics": {"plays": 42950},
    }
    profile.update(overrides)
    return profile


def _candidate(**overrides: Any) -> dict[str, Any]:
    """A ranked-candidate shape with sensible defaults."""
    candidate: dict[str, Any] = {
        "track_id": 1,
        "spotify_uri": "spotify:track:1",
        "track": "Xtal",
        "artist": "Aphex Twin",
        "artist_id": 7,
        "genres": ["idm", "ambient"],
        "genre_hits": ["idm"],
        "acoustic_match": 0.9,
        "artist_affinity": 1.0,
        "genre_affinity": 1.0,
        "explicit_signal": 0.0,
        "affinity_score": 0.9,
        "lane": "new_ground",
        "reasons": [],
    }
    candidate.update(overrides)
    return candidate


def _features(**overrides: Any) -> dict[str, Any]:
    """Raw feature values for a candidate track."""
    features: dict[str, Any] = {
        "energy": 0.7,
        "valence": 0.45,
        "tempo": 128.0,
        "instrumentalness": 0.24,
        "danceability": 0.61,
        "acousticness": 0.17,
    }
    features.update(overrides)
    return features


class TestMoodQuadrants:
    """The quadrant names must match the mix the profile reports."""

    @pytest.mark.parametrize(
        ("energy", "valence", "expected"),
        [
            (0.8, 0.8, "happy"),
            (0.2, 0.8, "calm"),
            (0.8, 0.2, "intense"),
            (0.2, 0.2, "melancholy"),
            (0.5, 0.5, "happy"),
        ],
    )
    def test_quadrant(self, energy: float, valence: float, expected: str) -> None:
        assert mood_of(energy, valence) == expected

    def test_missing_values(self) -> None:
        assert mood_of(None, 0.4) is None
        assert mood_of(0.4, None) is None


class TestMatchedFeatures:
    """Feature matching is the evidence behind the prose."""

    def test_sorted_by_match_and_capped(self) -> None:
        matched = matched_features(_features(), _profile(), limit=3)
        assert len(matched) == 3
        scores = [item["match"] for item in matched]
        assert scores == sorted(scores, reverse=True)
        assert {item["feature"] for item in matched} <= set(_features())

    def test_unknown_profile_feature_is_skipped(self) -> None:
        profile = _profile(feature_prefs={"tempo": {"normalised": 0.5, "std": 27.7}})
        matched = matched_features(_features(), profile)
        assert [item["feature"] for item in matched] == ["tempo"]


class TestExplainCandidate:
    """Explanations must quote the evidence, not invent a story."""

    def test_fresh_track_is_marked_new_ground(self) -> None:
        explanation = explain_candidate(
            _candidate(), _profile(), plays=0, features=_features()
        )
        assert explanation["fresh"] is True
        assert "never played it" in explanation["why"]

    def test_familiar_lane_names_the_play_count(self) -> None:
        candidate = _candidate(lane="familiar")
        explanation = explain_candidate(
            candidate,
            _profile(),
            plays=84,
            features=_features(),
            exclude_recent_days=30,
        )
        assert "84 times" in explanation["why"]
        assert explanation["fresh"] is False

    def test_explicit_feedback_leads(self) -> None:
        candidate = _candidate(explicit_signal=0.8)
        explanation = explain_candidate(
            candidate, _profile(), plays=3, features=_features()
        )
        assert explanation["why"].startswith("You rated")

    def test_mood_shift_is_reported(self) -> None:
        # energy/valence 0.8/0.8 is the happy quadrant; the profile is intense.
        explanation = explain_candidate(
            _candidate(),
            _profile(),
            plays=0,
            features=_features(energy=0.8, valence=0.8),
        )
        assert explanation["mood"] == "happy"
        assert "intense into happy" in explanation["why"]

    def test_signals_expose_every_input(self) -> None:
        explanation = explain_candidate(
            _candidate(), _profile(), plays=1, features=_features()
        )
        signals = explanation["signals"]
        assert signals["explicit_feedback"] == 0.0
        assert signals["artist_affinity"] == 1.0
        assert signals["feature_match"]


class TestFeedbackPartiality:
    """Explicit signals must be normalised and dislikes excluded."""

    def test_scores_are_normalised_to_unit_range(self) -> None:
        stub = _StubSession(
            [
                [(7, 5.0), (9, -2.5), (11, 0.0)],
                [(101,), (102,)],
            ]
        )
        disliked, scores = TasteEngine._feedback_partiality(stub)
        assert disliked == {101, 102}
        assert scores[7] == pytest.approx(1.0)
        assert scores[9] == pytest.approx(-0.5)
        assert scores[11] == pytest.approx(0.0)

    def test_no_feedback_is_empty(self) -> None:
        disliked, scores = TasteEngine._feedback_partiality(_StubSession([[], []]))
        assert disliked == set()
        assert scores == {}


class TestScoreRow:
    """One row's score is a fixed blend of the four signals."""

    def _row(self, **overrides: Any) -> dict[str, Any]:
        row: dict[str, Any] = {
            "track_id": 1,
            "spotify_uri": "spotify:track:1",
            "track": "Xtal",
            "artist_id": 7,
            "artist_name": "Aphex Twin",
            "genres": ["idm"],
            "danceability": 0.62,
            "energy": 0.68,
            "loudness": -8.0,
            "speechiness": 0.11,
            "acousticness": 0.16,
            "instrumentalness": 0.25,
            "liveness": 0.19,
            "valence": 0.46,
            "tempo": 126.5,
            "similarity": 0.98,
        }
        row.update(overrides)
        return row

    def test_blend_weights(self) -> None:
        profile = _profile()
        weights = TasteEngine._affinity_weights(profile)
        prefs = {k: v for k, v in profile["feature_prefs"].items()}
        item = TasteEngine._score_row(
            self._row(), prefs=prefs, weights=weights, feedback_scores={}
        )
        expected = (
            0.7 * item["acoustic_match"]
            + 0.2 * item["artist_affinity"]
            + 0.1 * item["genre_affinity"]
        )
        assert item["affinity_score"] == pytest.approx(expected, abs=1e-3)
        assert item["acoustic_match"] > 0.9  # the row mirrors the profile means
        assert item["genre_hits"] == ["idm"]

    def test_explicit_feedback_changes_the_ranking(self) -> None:
        profile = _profile()
        weights = TasteEngine._affinity_weights(profile)
        prefs = dict(profile["feature_prefs"])
        row = self._row()
        liked = TasteEngine._score_row(
            row, prefs=prefs, weights=weights, feedback_scores={7: 1.0}
        )
        disliked = TasteEngine._score_row(
            row, prefs=prefs, weights=weights, feedback_scores={7: -1.0}
        )
        assert liked["affinity_score"] > disliked["affinity_score"]
        assert any("positive" in reason for reason in liked["reasons"])
        assert any(
            "rated" in reason and "down" in reason for reason in disliked["reasons"]
        )

    def test_acoustic_match_is_spread_weighted(self) -> None:
        """A deviation on a feature the listener is picky about costs more."""
        picky = _profile(
            feature_prefs={
                "energy": {"normalised": 0.5, "std": 0.01},
                "valence": {"normalised": 0.5, "std": 0.5},
            }
        )
        row = self._row(
            energy=0.9, valence=0.5, artist_id=None, artist_name="n/a", genres=[]
        )
        weights = TasteEngine._affinity_weights(picky)
        tight = TasteEngine._score_row(
            row, prefs=dict(picky["feature_prefs"]), weights=weights, feedback_scores={}
        )
        loose = TasteEngine._score_row(
            row,
            prefs={
                "energy": {"normalised": 0.5, "std": 0.5},
                "valence": {"normalised": 0.5, "std": 0.5},
            },
            weights=weights,
            feedback_scores={},
        )
        assert tight["acoustic_match"] < loose["acoustic_match"]


class TestLaneMerging:
    """Deduplication and familiar-lane reservation."""

    def test_dedupe_drops_repeats_and_caps_artist(self) -> None:
        candidates = [
            _candidate(track_id=1, artist_id=7, artist="Aphex Twin", track="Xtal"),
            _candidate(track_id=2, artist_id=7, artist="Aphex Twin", track="Xtal"),
            _candidate(
                track_id=3, artist_id=7, artist="Aphex Twin", track="Ageispolis"
            ),
            _candidate(
                track_id=4, artist_id=7, artist="Aphex Twin", track="Pulsewidth"
            ),
            _candidate(track_id=5, artist_id=9, artist="Gucci Mane", track="Pillz"),
        ]
        kept = RecommendService._dedupe(candidates, per_artist_cap=2)
        ids = [item["track_id"] for item in kept]
        assert ids == [1, 3, 5]

    def test_merge_reserves_familiar_slots(self) -> None:
        fresh = [
            _candidate(
                track_id=i,
                artist_id=100 + i,
                track=f"fresh-{i}",
                affinity_score=0.9 - i / 100,
            )
            for i in range(1, 8)
        ]
        familiar = [
            _candidate(
                track_id=50,
                artist_id=7,
                track="Digits",
                lane="familiar",
                affinity_score=0.85,
            ),
            _candidate(
                track_id=51,
                artist_id=9,
                track="Best Friend",
                lane="familiar",
                affinity_score=0.84,
            ),
        ]
        merged = RecommendService._merge_lanes(
            fresh, familiar, limit=6, familiar_target=2
        )
        lanes = [item["lane"] for item in merged]
        assert lanes.count("familiar") == 2
        assert any(item["lane"] == "new_ground" for item in merged)
        assert len(merged) == 6
        scores = [item["affinity_score"] for item in merged]
        assert scores == sorted(scores, reverse=True)

    def test_merge_tops_up_when_a_lane_is_short(self) -> None:
        fresh = [
            _candidate(
                track_id=i, artist_id=100 + i, track=f"fresh-{i}", affinity_score=0.5
            )
            for i in range(1, 5)
        ]
        merged = RecommendService._merge_lanes(fresh, [], limit=4, familiar_target=2)
        assert len(merged) == 4


class TestRecommendRoutes:
    """Route contracts for the for-you read path."""

    @pytest.fixture()
    def client(self) -> TestClient:
        app = FastAPI()
        app.state.db_available = True
        app.include_router(router)
        return TestClient(app, raise_server_exceptions=False)

    def test_for_you_returns_picks(self, client: TestClient) -> None:
        payload = {
            "status": "ok",
            "items": [_candidate()],
            "lanes": {"new_ground": 1, "familiar": 0},
            "loop": {"artists_rated": 1},
        }
        with patch.object(RecommendService, "for_you", return_value=payload) as mocked:
            resp = client.get("/api/recommend/for-you?limit=5")
        assert resp.status_code == 200
        assert resp.json()["items"][0]["track"] == "Xtal"
        assert mocked.call_args.kwargs["limit"] == 5

    def test_for_you_narrates_on_request(self, client: TestClient) -> None:
        payload = {"status": "ok", "items": [_candidate()], "lanes": {}, "loop": {}}
        with (
            patch.object(RecommendService, "for_you", return_value=payload),
            patch.object(
                RecommendService, "narrate", return_value="Because you like idm."
            ),
        ):
            resp = client.get("/api/recommend/for-you?narrate=true")
        assert resp.json()["narration"] == "Because you like idm."

    def test_loop_state_route(self, client: TestClient) -> None:
        with patch.object(
            RecommendService, "loop_state", return_value={"artists_rated": 3}
        ):
            resp = client.get("/api/recommend/loop-state")
        assert resp.status_code == 200
        assert resp.json()["artists_rated"] == 3


class TestFeedbackEffect:
    """The write side reports what the stored signal did."""

    def test_effect_reports_demotion(self) -> None:
        db = AsyncMock()
        result = MagicMock()
        result.mappings.return_value.first.return_value = {
            "artist_id": 7,
            "artist_name": "Aphex Twin",
            "score": -1.0,
            "signals": 1,
        }
        db.execute = AsyncMock(return_value=result)
        effect = __import__("asyncio").run(
            RecommendService.feedback_effect(
                db, track_uri="spotify:track:1", signal="dislike"
            )
        )
        assert effect["effect"] == "demoted"
        assert effect["applied"] is True

    def test_unknown_track_is_reported(self) -> None:
        db = AsyncMock()
        result = MagicMock()
        result.mappings.return_value.first.return_value = None
        db.execute = AsyncMock(return_value=result)
        effect = __import__("asyncio").run(
            RecommendService.feedback_effect(
                db, track_uri="spotify:track:missing", signal="like"
            )
        )
        assert effect["applied"] is False


class TestDiscoverSlidersTemplate:
    def test_for_you_sliders_alignment_and_debounced_reranking(self) -> None:
        """Novelty and Diversity sliders are vertically grouped with labels above sliders and debounced re-ranking."""
        from types import SimpleNamespace

        from spotify_ai.web.pages import _jinja_env

        html = _jinja_env.get_template("recommend.html").render(
            user=None,
            db_offline=False,
            request=SimpleNamespace(
                url=SimpleNamespace(path="/recommend"),
                query_params={},
                cookies={},
                app=SimpleNamespace(
                    state=SimpleNamespace(queue_playback_enabled=False)
                ),
            ),
        )
        # Vertical control groups
        assert 'class="fy-control-group"' in html
        assert 'class="fy-control-label"' in html
        assert 'for="fy-novelty"' in html
        assert 'for="fy-diversity"' in html
        assert 'id="fy-novelty"' in html
        assert 'id="fy-diversity"' in html
        # Labels sit directly above sliders in their group
        assert html.find('for="fy-novelty"') < html.find('id="fy-novelty"')
        assert html.find('for="fy-diversity"') < html.find('id="fy-diversity"')
        # Debounced re-ranking without screen wipe
        assert "forYouDebounceTimer" in html
        assert "loadForYou(false)" in html
