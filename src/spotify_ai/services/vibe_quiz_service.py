"""Interactive Music Vibe Quiz & Personal Listening Personality Profiler Service.

Maps 5-question scenario choices to a 12D Audio Feature target vector matching the
system-wide feature_vector format (danceability, energy, loudness, speechiness,
acousticness, instrumentalness, liveness, valence, tempo, key, mode, time_signature)
and assigns one of 6 Listening Personality Archetypes with DB-backed recommendations.
"""

import math
from dataclasses import dataclass
import logging
from typing import Any, Dict, List

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.db.models import Artist, Track, TrackFeatures


logger = logging.getLogger(__name__)

# 12D feature vector dimension index labels (for reference):
# [danceability, energy, loudness, speechiness, acousticness,
#  instrumentalness, liveness, valence, tempo, key, mode, time_signature]

# All archetype target_vectors are 12D with values normalised to [0,1] so that
# cosine similarity gives equal weight to every dimension.
ARCHETYPES = {
    "Neon Synth Dreamer": {
        "title": "Neon Synth Dreamer",
        "description": "Thrives on high energy, driving electronic rhythms, and atmospheric late-night synthscapes.",
        "badge_color": "#8b5cf6",
        "target_vector": [
            0.80,
            0.90,
            0.92,
            0.05,
            0.05,
            0.50,
            0.20,
            0.85,
            0.51,
            0.09,
            1.0,
            0.25,
        ],
    },
    "Acoustic Solitude Wanderer": {
        "title": "Acoustic Solitude Wanderer",
        "description": "Prefers organic instrumentation, warm acoustic textures, intimate vocals, and reflective tranquility.",
        "badge_color": "#38bdf8",
        "target_vector": [
            0.40,
            0.30,
            0.80,
            0.05,
            0.85,
            0.10,
            0.70,
            0.40,
            0.38,
            0.0,
            0.0,
            0.25,
        ],
    },
    "High-Energy Rhythm Dynamo": {
        "title": "High-Energy Rhythm Dynamo",
        "description": "Fueled by punchy basslines, explosive drum patterns, and unstoppable dance floor energy.",
        "badge_color": "#f43f5e",
        "target_vector": [
            0.92,
            0.95,
            0.95,
            0.08,
            0.02,
            0.05,
            0.30,
            0.90,
            0.54,
            0.64,
            1.0,
            0.25,
        ],
    },
    "Ambient Atmospheric Explorer": {
        "title": "Ambient Atmospheric Explorer",
        "description": "Seeks deep spatial soundscapes, drone pads, meditative textures, and immersive sound worlds.",
        "badge_color": "#a78bfa",
        "target_vector": [
            0.30,
            0.25,
            0.75,
            0.03,
            0.70,
            0.80,
            0.40,
            0.35,
            0.34,
            0.27,
            0.0,
            0.25,
        ],
    },
    "Melancholy Midnight Poet": {
        "title": "Melancholy Midnight Poet",
        "description": "Drawn to emotional depth, minor key harmonies, poetic lyrics, and rainy night introspection.",
        "badge_color": "#6366f1",
        "target_vector": [
            0.45,
            0.40,
            0.83,
            0.05,
            0.60,
            0.20,
            0.30,
            0.20,
            0.42,
            0.0,
            0.0,
            0.0,
        ],
    },
    "Eclectic Genre Nomad": {
        "title": "Eclectic Genre Nomad",
        "description": "Curious and genre-defying, constantly shifting between experimental soundscapes and global grooves.",
        "badge_color": "#1db954",
        "target_vector": [
            0.65,
            0.70,
            0.88,
            0.10,
            0.40,
            0.50,
            0.25,
            0.65,
            0.46,
            0.45,
            1.0,
            0.50,
        ],
    },
}

# ── Fallback recommendations (used when DB is unavailable) ─────────────────────

_FALLBACK_RECOMMENDATIONS: List[Dict[str, Any]] = [
    {"name": "Blinding Lights", "artist_name": "The Weeknd", "match_score": 96},
    {"name": "Midnight City", "artist_name": "M83", "match_score": 94},
    {"name": "Starburster", "artist_name": "Fontaines D.C.", "match_score": 91},
    {"name": "Espresso", "artist_name": "Sabrina Carpenter", "match_score": 89},
    {"name": "Good Luck, Babe!", "artist_name": "Chappell Roan", "match_score": 88},
]


@dataclass
class QuizQuestion:
    id: int
    question: str
    choices: List[Dict[str, Any]]


QUIZ_QUESTIONS: List[QuizQuestion] = [
    QuizQuestion(
        id=1,
        question="What is your ideal late-night atmosphere?",
        choices=[
            {
                "text": "Cruising through glowing city neon lights",
                "energy": 0.8,
                "valence": 0.7,
                "acoustic": 0.1,
                "dance": 0.8,
                "tempo": 0.70,
            },
            {
                "text": "Sitting by a crackling fireplace with a warm drink",
                "energy": 0.3,
                "valence": 0.5,
                "acoustic": 0.9,
                "dance": 0.3,
                "tempo": 0.30,
            },
            {
                "text": "In the middle of a packed, high-octane concert crowd",
                "energy": 0.95,
                "valence": 0.9,
                "acoustic": 0.0,
                "dance": 0.9,
                "tempo": 0.80,
            },
            {
                "text": "Stargazing under a quiet rural night sky",
                "energy": 0.2,
                "valence": 0.4,
                "acoustic": 0.7,
                "dance": 0.2,
                "tempo": 0.20,
            },
        ],
    ),
    QuizQuestion(
        id=2,
        question="Which sound texture moves you the most?",
        choices=[
            {
                "text": "Pulsing vintage synthesizers and analog drums",
                "energy": 0.85,
                "valence": 0.8,
                "acoustic": 0.1,
                "dance": 0.85,
                "tempo": 0.75,
            },
            {
                "text": "Fingerpicked acoustic guitars and soft piano keys",
                "energy": 0.35,
                "valence": 0.4,
                "acoustic": 0.85,
                "dance": 0.35,
                "tempo": 0.35,
            },
            {
                "text": "Heavy bass drops and infectious polyrhythmic beats",
                "energy": 0.9,
                "valence": 0.85,
                "acoustic": 0.05,
                "dance": 0.95,
                "tempo": 0.85,
            },
            {
                "text": "Reverberant ambient drone pads and field recordings",
                "energy": 0.25,
                "valence": 0.3,
                "acoustic": 0.65,
                "dance": 0.25,
                "tempo": 0.25,
            },
        ],
    ),
    QuizQuestion(
        id=3,
        question="What tempo matches your current focus or work style?",
        choices=[
            {
                "text": "Steadily driving & rhythmic (120-130 BPM)",
                "energy": 0.75,
                "valence": 0.7,
                "acoustic": 0.2,
                "dance": 0.75,
                "tempo": 0.50,
            },
            {
                "text": "Relaxed & unhurried (80-95 BPM)",
                "energy": 0.4,
                "valence": 0.5,
                "acoustic": 0.75,
                "dance": 0.4,
                "tempo": 0.35,
            },
            {
                "text": "Fast-paced & intense (135+ BPM)",
                "energy": 0.9,
                "valence": 0.8,
                "acoustic": 0.1,
                "dance": 0.85,
                "tempo": 0.60,
            },
            {
                "text": "Floating & tempo-free",
                "energy": 0.2,
                "valence": 0.35,
                "acoustic": 0.8,
                "dance": 0.2,
                "tempo": 0.20,
            },
        ],
    ),
    QuizQuestion(
        id=4,
        question="What emotional tone do you seek in music?",
        choices=[
            {
                "text": "Euphoric joy & uninhibited optimism",
                "energy": 0.85,
                "valence": 0.95,
                "acoustic": 0.3,
                "dance": 0.85,
                "tempo": 0.65,
            },
            {
                "text": "Deep, poetic melancholy and catharsis",
                "energy": 0.45,
                "valence": 0.15,
                "acoustic": 0.65,
                "dance": 0.4,
                "tempo": 0.35,
            },
            {
                "text": "Calm inner peace and mindfulness",
                "energy": 0.25,
                "valence": 0.5,
                "acoustic": 0.8,
                "dance": 0.3,
                "tempo": 0.25,
            },
            {
                "text": "Restless curiosity and experimental tension",
                "energy": 0.7,
                "valence": 0.5,
                "acoustic": 0.35,
                "dance": 0.65,
                "tempo": 0.55,
            },
        ],
    ),
    QuizQuestion(
        id=5,
        question="When discovering new music, what element grabs your attention first?",
        choices=[
            {
                "text": "An irresistible hook and danceable groove",
                "energy": 0.85,
                "valence": 0.85,
                "acoustic": 0.1,
                "dance": 0.9,
                "tempo": 0.70,
            },
            {
                "text": "Intricate, thoughtful lyrics and storytelling",
                "energy": 0.4,
                "valence": 0.45,
                "acoustic": 0.7,
                "dance": 0.4,
                "tempo": 0.38,
            },
            {
                "text": "Experimental sound design and spatial production",
                "energy": 0.65,
                "valence": 0.6,
                "acoustic": 0.4,
                "dance": 0.6,
                "tempo": 0.50,
            },
            {
                "text": "Raw emotional vulnerability and soulfulness",
                "energy": 0.5,
                "valence": 0.3,
                "acoustic": 0.75,
                "dance": 0.45,
                "tempo": 0.40,
            },
        ],
    ),
]


# ── Helpers ────────────────────────────────────────────────────────────────────


def _cosine_similarity(vec_a: List[float], vec_b: List[float]) -> float:
    """Cosine similarity between two equal-length vectors."""
    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


# Normalisation bounds for converting raw stored vectors to [0,1]
_LOUDNESS_MIN = -60.0
_LOUDNESS_MAX = 0.0
_TEMPO_MAX = 250.0
_KEY_MAX = 11.0
_TIME_SIG_MIN = 3.0
_TIME_SIG_MAX = 7.0


def _normalise_vector_12d(raw: List[float]) -> List[float]:
    """Convert a raw 12D feature_vector to normalised [0,1] range.

    Dimension order: [danceability, energy, loudness, speechiness, acousticness,
                      instrumentalness, liveness, valence, tempo, key, mode, time_sig]
    """
    norm = list(raw)
    norm[2] = max(
        0.0, min(1.0, (raw[2] - _LOUDNESS_MIN) / (_LOUDNESS_MAX - _LOUDNESS_MIN))
    )  # loudness
    norm[8] = max(0.0, min(1.0, raw[8] / _TEMPO_MAX))  # tempo
    norm[9] = max(0.0, min(1.0, raw[9] / _KEY_MAX))  # key
    norm[11] = max(
        0.0, min(1.0, (raw[11] - _TIME_SIG_MIN) / (_TIME_SIG_MAX - _TIME_SIG_MIN))
    )  # time_sig
    return norm


def _build_12d_user_vector(
    energy: float,
    valence: float,
    acousticness: float,
    danceability: float,
    tempo: float,
) -> List[float]:
    """Build a 12D normalised vector from the 5 quiz-choice dimensions.

    The remaining 7 dimensions are inferred from the user's choices using
    reasonable heuristics so the result can be compared against 12D archetype
    vectors or used to query the DB.
    """

    loudness = -20.0 + energy * 20.0
    return [
        danceability,  # 0 — danceability (from choice)
        energy,  # 1 — energy (from choice)
        (loudness + 60.0) / 60.0,  # 2 — loudness (derived)
        0.05,  # 3 — speechiness (default)
        acousticness,  # 4 — acousticness (from choice)
        acousticness * 0.3,  # 5 — instrumentalness (derived)
        0.20,  # 6 — liveness (default studio)
        valence,  # 7 — valence (from choice)
        tempo,  # 8 — tempo (from quiz choice)
        0.0,  # 9 — key (default C maj / A min)
        1.0 if valence > 0.5 else 0.0,  # 10 — mode (major if positive)
        0.25,  # 11 — time_signature (default 4/4)
    ]


# ── Service ────────────────────────────────────────────────────────────────────


class VibeQuizService:
    """Orchestrate interactive vibe quiz choices, 12D vector calculations, and personality archetypes."""

    def get_questions(self) -> List[Dict[str, Any]]:
        """Return 5 quiz scenario questions."""
        return [
            {
                "id": q.id,
                "question": q.question,
                "choices": q.choices,
            }
            for q in QUIZ_QUESTIONS
        ]

    async def _query_db_recommendations(
        self, user_vector_12d: List[float], session: AsyncSession, limit: int = 10
    ) -> List[Dict[str, Any]]:
        """Query the database for tracks whose feature_vector best matches *user_vector_12d*.

        Returns up to *limit* recommendations sorted by cosine similarity (descending).
        Both the query vector and stored vectors are normalised to [0,1] before comparison
        so that dimensions with different raw scales contribute equally.
        """
        stmt = (
            select(Track, TrackFeatures, Artist)
            .join(TrackFeatures, Track.id == TrackFeatures.track_id)
            .join(Artist, Artist.id == Track.artist_id)
            .where(TrackFeatures.feature_vector.isnot(None))
            .limit(limit * 5)  # fetch enough for ranking after skips
        )
        result = await session.execute(stmt)
        rows = result.all()

        if not rows:
            return list(_FALLBACK_RECOMMENDATIONS)

        user_norm = _normalise_vector_12d(user_vector_12d)
        scored: List[tuple[float, str, str]] = []
        for track, features, artist in rows:
            raw_vec = features.feature_vector
            if raw_vec is None:
                continue
            raw_list = list(raw_vec)
            if len(raw_list) != 12:
                continue
            track_norm = _normalise_vector_12d(raw_list)
            sim = _cosine_similarity(user_norm, track_norm)
            scored.append((sim, track.name, artist.name))

        scored.sort(key=lambda x: x[0], reverse=True)
        return [
            {
                "name": name,
                "artist_name": artist_name,
                "match_score": max(0, min(100, round(sim * 100))),
            }
            for sim, name, artist_name in scored[:limit]
        ]

    async def evaluate_quiz(
        self, choice_indices: List[int], session: AsyncSession | None = None
    ) -> Dict[str, Any]:
        """Compute target feature vector and assign personality archetype based on selected choices.

        When *session* is provided and the database contains track features, the
        recommendations are pulled from the DB (tracks whose feature_vector is
        nearest the user's 12D vector).  Otherwise a static fallback list is used.
        """
        if not choice_indices or len(choice_indices) < 5:
            choice_indices = [0, 0, 0, 0, 0]

        total_energy = 0.0
        total_valence = 0.0
        total_acoustic = 0.0
        total_dance = 0.0
        total_tempo = 0.0

        for q_idx, c_idx in enumerate(choice_indices[:5]):
            q = QUIZ_QUESTIONS[q_idx]
            safe_c_idx = max(0, min(c_idx, len(q.choices) - 1))
            choice = q.choices[safe_c_idx]

            total_energy += choice["energy"]
            total_valence += choice["valence"]
            total_acoustic += choice["acoustic"]
            total_dance += choice["dance"]
            total_tempo += choice["tempo"]

        avg_energy = round(total_energy / 5.0, 2)
        avg_valence = round(total_valence / 5.0, 2)
        avg_acoustic = round(total_acoustic / 5.0, 2)
        avg_dance = round(total_dance / 5.0, 2)
        avg_tempo = round(total_tempo / 5.0, 2)

        # Build 12D normalised user vector and match against 12D archetype
        # vectors using cosine similarity.
        user_vector = _build_12d_user_vector(
            energy=avg_energy,
            valence=avg_valence,
            acousticness=avg_acoustic,
            danceability=avg_dance,
            tempo=avg_tempo,
        )

        best_archetype = max(
            ARCHETYPES.keys(),
            key=lambda key: _cosine_similarity(
                user_vector, ARCHETYPES[key]["target_vector"]
            ),
        )

        assigned_arch = ARCHETYPES[best_archetype]

        # Fetch recommendations from DB or fallback
        if session is not None:
            try:
                recommendations = await self._query_db_recommendations(
                    user_vector, session
                )
            except Exception:
                logger.warning(
                    "DB query failed for quiz recommendations — using fallback.",
                    exc_info=True,
                )
                recommendations = list(_FALLBACK_RECOMMENDATIONS)
        else:
            recommendations = list(_FALLBACK_RECOMMENDATIONS)

        return {
            "archetype": assigned_arch["title"],
            "description": assigned_arch["description"],
            "badge_color": assigned_arch["badge_color"],
            "audio_features": {
                "energy": avg_energy,
                "valence": avg_valence,
                "acousticness": avg_acoustic,
                "danceability": avg_dance,
                "tempo": avg_tempo,
            },
            "recommendations": recommendations,
        }
