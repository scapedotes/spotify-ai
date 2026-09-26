"""Sentiment scorer for conversation memories.

Computes sentiment scores (0.0-1.0) and mood tags for memory entries
using the VADER/TextBlob fallback chain for NLP-independent scoring.
"""

import logging

from spotify_ai.enrichment.sentiment_fallback import compute_sentiment_fallback

logger = logging.getLogger(__name__)

# Mood categories derived from VADER compound score in [-1.0, 1.0].
# Each entry: (lower_bound, upper_bound, mood_label)
_MOOD_BANDS: list[tuple[float, float, str]] = [
    (-1.0, -0.6, "sad"),
    (-0.6, -0.2, "frustrated"),
    (-0.2, 0.2, "neutral"),
    (0.2, 0.6, "happy"),
    (0.6, 1.0, "excited"),
]


def _compound_to_mood(compound: float) -> str:
    """Map a VADER compound score [-1, 1] to a mood label."""
    for lower, upper, mood in _MOOD_BANDS:
        if lower <= compound < upper:
            return mood
    return "neutral"


def _normalize(compound: float) -> float:
    """Normalise [-1.0, 1.0] -> [0.0, 1.0] with clamping."""
    return max(0.0, min(1.0, (compound + 1.0) / 2.0))


def score_memory_text(text: str) -> tuple[float, str]:
    """Compute sentiment score and mood tag for memory text.

    Args:
        text: The memory text to analyse (e.g. "User loves jazz").

    Returns:
        Tuple of ``(sentiment_score, mood_tag)`` where *score* is in
        [0.0, 1.0] (0 = negative, 0.5 = neutral, 1.0 = positive).
    """
    compound, _source = compute_sentiment_fallback(text)
    score = _normalize(compound)
    mood = _compound_to_mood(compound)
    return score, mood
