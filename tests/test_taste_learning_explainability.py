"""TASK-011 · taste learning is explainable and actionable.

Acceptance clauses:
* explicit feedback changes the ranking (a dislike demotes, a like boosts);
* explanations cite a supporting signal from the measured evidence vocabulary;
* the recommendation surface exposes the explanation and the feedback controls
  that let the owner correct the system.
"""

from pathlib import Path

from spotify_ai.services.feedback_service import SIGNAL_WEIGHTS
from spotify_ai.services.recommend_service import (
    EXPLANATION_SOURCES,
    explain_candidate,
)
from spotify_ai.services.taste_engine import TasteEngine

WEB = Path(__file__).resolve().parents[1] / "src" / "spotify_ai" / "web"


def _profile() -> dict:
    return {
        "version": 4,
        "confidence": 0.99,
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
    }


def _row(**overrides) -> dict:
    row = {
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


class TestFeedbackChangesRanking:
    def test_like_boosts_and_dislike_demotes_the_same_artist(self) -> None:
        profile = _profile()
        weights = TasteEngine._affinity_weights(profile)
        prefs = dict(profile["feature_prefs"])
        liked = TasteEngine._score_row(
            _row(), prefs=prefs, weights=weights, feedback_scores={7: 1.0}
        )
        disliked = TasteEngine._score_row(
            _row(), prefs=prefs, weights=weights, feedback_scores={7: -1.0}
        )
        assert liked["affinity_score"] > disliked["affinity_score"]
        assert liked["explicit_signal"] > 0
        assert disliked["explicit_signal"] < 0

    def test_feedback_flips_the_order_of_two_candidates(self) -> None:
        profile = _profile()
        weights = TasteEngine._affinity_weights(profile)
        prefs = dict(profile["feature_prefs"])
        first = _row(track_id=1, artist_id=7, artist_name="Aphex Twin", genres=["idm"])
        second = _row(
            track_id=2,
            artist_id=9,
            artist_name="Gucci Mane",
            genres=["trap"],
            energy=0.6,
        )

        def ranked(feedback: dict[int, float]) -> list[int]:
            scored = [
                TasteEngine._score_row(
                    row, prefs=prefs, weights=weights, feedback_scores=feedback
                )
                for row in (first, second)
            ]
            scored.sort(key=lambda item: item["affinity_score"], reverse=True)
            return [item["track_id"] for item in scored]

        assert ranked({7: 1.0, 9: -1.0})[0] == 1
        assert ranked({7: -1.0, 9: 1.0})[0] == 2

    def test_signal_table_is_signed_for_explanation(self) -> None:
        assert SIGNAL_WEIGHTS["like"] > 0
        assert SIGNAL_WEIGHTS["dislike"] < 0
        assert SIGNAL_WEIGHTS["dont_show"] < 0


class TestExplanationsCiteSignals:
    def test_explicit_feedback_explanation_cites_app_feedback_evidence(self) -> None:
        explanation = explain_candidate(
            {
                "track_id": 1,
                "track": "Xtal",
                "artist": "Aphex Twin",
                "artist_id": 7,
                "genres": ["idm"],
                "genre_hits": ["idm"],
                "explicit_signal": 0.75,
                "artist_affinity": 0.8,
                "genre_affinity": 0.8,
                "acoustic_match": 0.9,
                "lane": "new_ground",
            },
            _profile(),
            plays=4,
            features={"energy": 0.7, "valence": 0.45, "tempo": 128.0},
        )
        sources = {item["source"] for item in explanation["evidence"]}
        assert "app_feedback" in sources
        assert "taste_profiles.feature_prefs" in sources
        assert sources <= set(EXPLANATION_SOURCES)
        assert "explicit score" in explanation["why"]
        assert explanation["signals"]["explicit_feedback"] == 0.75

    def test_every_evidence_source_is_in_the_named_vocabulary(self) -> None:
        explanation = explain_candidate(
            {
                "track_id": 2,
                "track": "Some Track",
                "artist": "Aphex Twin",
                "artist_id": 7,
                "genre_hits": ["idm"],
                "artist_affinity": 0.9,
                "genre_affinity": 0.9,
                "similarity": 0.87,
                "acoustic_match": 0.81,
                "lane": "new_ground",
            },
            _profile(),
            plays=10,
            features={"energy": 0.7, "valence": 0.45, "tempo": 128.0},
        )
        assert explanation["evidence"]
        assert {item["source"] for item in explanation["evidence"]} <= set(
            EXPLANATION_SOURCES
        )
        assert any(
            item["source"] in {"taste_profiles.artist_affinity", "app_feedback"}
            for item in explanation["evidence"]
        )


class TestActionableSurface:
    def test_recommend_page_shows_why_and_feedback_controls(self) -> None:
        template = (WEB / "templates" / "recommend.html").read_text(encoding="utf-8")
        assert "fy-why" in template
        assert "item.explanation" in template
        assert "/api/recommend/feedback" in template
        assert "for-you-loop" in template
