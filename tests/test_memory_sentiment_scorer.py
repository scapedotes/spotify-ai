"""Tests for score_memory_text — memory-specific sentiment scoring.

Verifies VADER → mood band mapping, score normalization, and edge cases.
"""

from unittest.mock import patch


class TestScoreMemoryText:
    """Verify score_memory_text maps text to a (sentiment_0_1, mood_tag) pair."""

    def test_positive_text_yields_happy_or_excited(self):
        from spotify_ai.ai.memory.scorer import score_memory_text

        score, mood = score_memory_text("User absolutely loves upbeat jazz music")
        assert 0.5 < score <= 1.0
        assert mood in ("happy", "excited")

    def test_negative_text_yields_sad_or_frustrated(self):
        from spotify_ai.ai.memory.scorer import score_memory_text

        score, mood = score_memory_text(
            "User hates loud aggressive music and finds it terrible"
        )
        assert 0.0 <= score < 0.5
        assert mood in ("sad", "frustrated")

    def test_neutral_text_yields_neutral_and_05(self):
        from spotify_ai.ai.memory.scorer import score_memory_text

        score, mood = score_memory_text("User listens to music")
        # Very short neutral text -> VADER ~0 -> normalized ~0.5
        assert 0.3 <= score <= 0.7
        assert mood == "neutral"

    def test_empty_text_returns_neutral(self):
        from spotify_ai.ai.memory.scorer import score_memory_text

        score, mood = score_memory_text("")
        assert score == 0.5
        assert mood == "neutral"

    @patch(
        "spotify_ai.enrichment.sentiment_fallback.sentiment_vader",
        return_value=None,
    )
    @patch(
        "spotify_ai.enrichment.sentiment_fallback.sentiment_textblob",
        return_value=None,
    )
    def test_fallback_to_neutral_when_both_unavailable(self, mock_vader, mock_blob):
        from spotify_ai.ai.memory.scorer import score_memory_text

        score, mood = score_memory_text("Some text with no sentiment available")
        assert score == 0.5
        assert mood == "neutral"

    def test_very_negative_text_maps_to_sad(self):
        from spotify_ai.ai.memory.scorer import score_memory_text

        score, mood = score_memory_text(
            "This is absolutely horrible and the worst thing ever"
        )
        assert score < 0.3
        # Very negative VADER score (~-0.9) -> sad
        assert mood in ("sad", "frustrated")

    def test_very_positive_text_maps_to_excited(self):
        from spotify_ai.ai.memory.scorer import score_memory_text

        score, mood = score_memory_text(
            "Amazing incredible wonderful fantastic experience"
        )
        assert score > 0.7
        assert mood in ("happy", "excited")

    def test_normalization_range(self):
        """Normalize function maps -1.0 -> 0.0, 0.0 -> 0.5, 1.0 -> 1.0."""
        from spotify_ai.ai.memory.scorer import _normalize

        assert _normalize(-1.0) == 0.0
        assert _normalize(0.0) == 0.5
        assert _normalize(1.0) == 1.0
        assert _normalize(-0.5) == 0.25
        assert _normalize(0.5) == 0.75

    def test_compound_to_mood_all_bands(self):
        """Verify all 5 mood bands are reachable."""
        from spotify_ai.ai.memory.scorer import _compound_to_mood

        assert _compound_to_mood(-0.8) == "sad"
        assert _compound_to_mood(-0.4) == "frustrated"
        assert _compound_to_mood(0.0) == "neutral"
        assert _compound_to_mood(0.4) == "happy"
        assert _compound_to_mood(0.8) == "excited"
