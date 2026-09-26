"""NLP-independent sentiment fallback using VADER and TextBlob.

Chains VADER -> TextBlob -> 0.0 (neutral default) as a fallback
when LLM-based sentiment analysis is unavailable or fails.

All scores are returned in [-1.0, 1.0] range for compatibility
with the lyrical_sentiment_score column.
"""

import logging

logger = logging.getLogger(__name__)


def sentiment_vader(text: str) -> float | None:
    """Compute VADER compound sentiment score.

    Args:
        text: Input text to analyze.

    Returns:
        Compound sentiment score in [-1.0, 1.0], or None if VADER
        is not available.
    """
    try:
        from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer

        analyzer = SentimentIntensityAnalyzer()
        scores = analyzer.polarity_scores(text)
        return scores["compound"]
    except ImportError:
        logger.warning("vaderSentiment not installed; skipping VADER fallback")
        return None


def sentiment_textblob(text: str) -> float | None:
    """Compute TextBlob polarity sentiment score.

    Args:
        text: Input text to analyze.

    Returns:
        Polarity score in [-1.0, 1.0], or None if TextBlob is not
        available.
    """
    try:
        from textblob import TextBlob

        return TextBlob(text).sentiment.polarity
    except ImportError:
        logger.warning("textblob not installed; skipping TextBlob fallback")
        return None


def compute_sentiment_fallback(lyrics: str) -> tuple[float, str]:
    """Compute sentiment using fallback NLP libraries.

    Chain: VADER -> TextBlob -> 0.0 (neutral default).

    Args:
        lyrics: The lyrics text to analyze.

    Returns:
        Tuple of ``(sentiment_score, source)`` where *source* is
        ``"vader"``, ``"textblob"``, or ``"neutral_default"``.
    """
    score = sentiment_vader(lyrics)
    if score is not None:
        return score, "vader"

    score = sentiment_textblob(lyrics)
    if score is not None:
        return score, "textblob"

    return 0.0, "neutral_default"
