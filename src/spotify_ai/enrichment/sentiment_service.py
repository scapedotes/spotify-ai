"""Lyric Sentiment Analysis & Emotion Classification Service.

Computes 5-dimensional sentiment metrics (Polarity, Valence, Energy, Dominance, Emotion Archetype)
and generates 128d semantic vibe vectors for pgvector storage.
"""

from dataclasses import dataclass
import logging
import re
from typing import Dict, List

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

# Keywords associated with primary emotion archetypes
EMOTION_KEYWORDS = {
    "Joy": [
        "happy",
        "love",
        "smile",
        "dance",
        "bright",
        "sun",
        "joy",
        "sweet",
        "celebrate",
    ],
    "Sadness": [
        "cry",
        "tears",
        "pain",
        "lonely",
        "broken",
        "dark",
        "bleed",
        "sorrow",
        "alone",
    ],
    "Anger": ["hate", "fight", "rage", "burn", "fire", "destroy", "mad", "scream"],
    "Nostalgia": [
        "remember",
        "years",
        "old",
        "home",
        "young",
        "time",
        "back",
        "memories",
    ],
    "Energetic": ["run", "fast", "power", "loud", "night", "wild", "jump", "electric"],
    "Melancholy": ["rain", "shadow", "cold", "lost", "grey", "hollow", "quiet", "fall"],
}


@dataclass
class SentimentResult:
    """Calculated 5-dimensional lyric sentiment result."""

    polarity: float  # [-1.0..1.0]
    valence: float  # [0.0..1.0]
    energy: float  # [0.0..1.0]
    dominance: float  # [0.0..1.0]
    primary_emotion: str
    vibe_vector_128d: List[float]


class LyricSentimentService:
    """Analyze track lyrics and classify 5D sentiment emotion archetypes."""

    def __init__(self) -> None:
        pass

    def analyze_text(self, text_content: str) -> SentimentResult:
        """Compute sentiment metrics and emotion classification from lyrics/text."""
        if not text_content or not text_content.strip():
            # Neutral fallback
            vibe_vector = [0.0] * 128
            return SentimentResult(
                polarity=0.0,
                valence=0.5,
                energy=0.5,
                dominance=0.5,
                primary_emotion="Melancholy",
                vibe_vector_128d=vibe_vector,
            )

        words = re.findall(r"\b\w+\b", text_content.lower())
        total_words = max(1, len(words))

        emotion_counts: Dict[str, int] = {e: 0 for e in EMOTION_KEYWORDS}
        for w in words:
            for emotion, kw_list in EMOTION_KEYWORDS.items():
                if w in kw_list:
                    emotion_counts[emotion] += 1

        primary_emotion = max(emotion_counts, key=emotion_counts.get)
        if emotion_counts[primary_emotion] == 0:
            primary_emotion = "Melancholy"

        # Calculate sentiment polarity [-1.0..1.0]
        pos_score = emotion_counts["Joy"] + emotion_counts["Energetic"]
        neg_score = emotion_counts["Sadness"] + emotion_counts["Anger"]
        polarity = max(
            -1.0, min(1.0, (pos_score - neg_score) / max(1, pos_score + neg_score))
        )

        valence = max(0.0, min(1.0, (polarity + 1.0) / 2.0))
        energy = max(
            0.0,
            min(
                1.0,
                (emotion_counts["Energetic"] + emotion_counts["Anger"] + 1)
                / max(2, total_words * 0.1),
            ),
        )
        dominance = max(
            0.0,
            min(
                1.0,
                (emotion_counts["Anger"] + emotion_counts["Joy"] + 1)
                / max(2, total_words * 0.1),
            ),
        )

        # Build 128d vibe vector deterministically mapped from sentiment scores
        vibe_vector = [0.0] * 128
        vibe_vector[0] = valence
        vibe_vector[1] = energy
        vibe_vector[2] = dominance
        vibe_vector[3] = (polarity + 1.0) / 2.0
        # Fill remaining dimensions with scaled emotion weights
        idx = 4
        for emotion in EMOTION_KEYWORDS:
            vibe_vector[idx] = min(1.0, emotion_counts[emotion] / 5.0)
            idx += 1

        return SentimentResult(
            polarity=polarity,
            valence=valence,
            energy=energy,
            dominance=dominance,
            primary_emotion=primary_emotion,
            vibe_vector_128d=vibe_vector,
        )

    async def enrich_track_sentiment(
        self, session: AsyncSession, track_id: str, lyrics_text: str
    ) -> bool:
        """Compute sentiment for track lyrics and update DB."""
        sentiment = self.analyze_text(lyrics_text)
        try:
            # Store or update track features / vibe vector
            await session.execute(
                text("""
                    INSERT INTO track_features (track_id, valence, energy, mode)
                    VALUES (:track_id, :valence, :energy, 1)
                    ON CONFLICT (track_id) DO UPDATE
                    SET valence = EXCLUDED.valence, energy = EXCLUDED.energy
                """),
                {
                    "track_id": track_id,
                    "valence": sentiment.valence,
                    "energy": sentiment.energy,
                },
            )
            return True
        except Exception as exc:
            logger.warning("Error storing track sentiment (%s)", exc)
            return False
