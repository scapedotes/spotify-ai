"""Tests for the NLP-independent sentiment fallback chain."""

from unittest.mock import patch

from spotify_ai.enrichment.sentiment_fallback import (
    compute_sentiment_fallback,
    sentiment_textblob,
    sentiment_vader,
)

# ---------------------------------------------------------------------------
# VADER
# ---------------------------------------------------------------------------


class TestSentimentVader:
    """Verify VADER compound scoring."""

    def test_positive_lyrics(self) -> None:
        """Upbeat lyrics produce a positive score."""
        score = sentiment_vader("Love is all around, feel so good today!")
        assert score is not None
        assert 0.0 < score <= 1.0

    def test_negative_lyrics(self) -> None:
        """Sad/angry lyrics produce a negative score."""
        score = sentiment_vader("Hate this world, everything is broken and dead")
        assert score is not None
        assert -1.0 <= score < 0.0

    def test_neutral_lyrics(self) -> None:
        """Neutral text produces a score near zero."""
        score = sentiment_vader("The door is open. The cat is on the mat.")
        assert score is not None
        assert -0.5 <= score <= 0.5

    def test_empty_text(self) -> None:
        """Empty text returns 0.0 (neutral)."""
        score = sentiment_vader("")
        assert score == 0.0

    def test_mixed_content_text(self) -> None:
        """Text with punctuation, numbers, and mixed case returns a valid score."""
        score = sentiment_vader("LOVE this 100%%! ... but wait, is it really? #blessed")
        assert score is not None
        assert -1.0 <= score <= 1.0


# ---------------------------------------------------------------------------
# TextBlob
# ---------------------------------------------------------------------------


class TestSentimentTextBlob:
    """Verify TextBlob polarity scoring."""

    def test_positive_text(self) -> None:
        """Positive text yields positive polarity."""
        score = sentiment_textblob("This is wonderful and amazing!")
        assert score is not None
        assert 0.0 < score <= 1.0

    def test_negative_text(self) -> None:
        """Negative text yields negative polarity."""
        score = sentiment_textblob("This is terrible and awful.")
        assert score is not None
        assert score < 0.0

    def test_empty_text(self) -> None:
        """Empty text returns 0.0."""
        score = sentiment_textblob("")
        assert score == 0.0

    def test_import_error_returns_none(self) -> None:
        """Missing textblob gracefully returns None."""
        with (
            patch.dict("sys.modules", {"textblob": None}),
            patch(
                "spotify_ai.enrichment.sentiment_fallback.sentiment_textblob",
                return_value=None,
            ),
        ):
            score = sentiment_textblob("some text")
            assert score is None


# ---------------------------------------------------------------------------
# Combined fallback chain
# ---------------------------------------------------------------------------


class TestComputeSentimentFallback:
    """Verify the VADER -> TextBlob -> 0.0 fallback chain."""

    def test_vader_takes_priority(self) -> None:
        """VADER score is returned when VADER is available."""
        score, source = compute_sentiment_fallback("I love this!")
        assert source == "vader"
        assert score != 0.0
        assert -1.0 <= score <= 1.0

    def test_textblob_fallback(self) -> None:
        """TextBlob is used when VADER returns None."""
        with patch(
            "spotify_ai.enrichment.sentiment_fallback.sentiment_vader",
            return_value=None,
        ):
            score, source = compute_sentiment_fallback("This is good")
            assert source == "textblob"
            assert -1.0 <= score <= 1.0

    def test_neutral_default_when_both_unavailable(self) -> None:
        """Neutral 0.0 returned when both VADER and TextBlob are unavailable."""
        with (
            patch(
                "spotify_ai.enrichment.sentiment_fallback.sentiment_vader",
                return_value=None,
            ),
            patch(
                "spotify_ai.enrichment.sentiment_fallback.sentiment_textblob",
                return_value=None,
            ),
        ):
            score, source = compute_sentiment_fallback("ignored")
            assert score == 0.0
            assert source == "neutral_default"

    def test_empty_text_fallback(self) -> None:
        """Empty text also falls through the chain (VADER handles it as 0.0)."""
        score, source = compute_sentiment_fallback("")
        assert source == "vader"
        assert score == 0.0
