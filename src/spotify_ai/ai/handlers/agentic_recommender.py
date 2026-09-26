"""Handler for multi-agent playlist curation.

Two LLM agents debate a queue:
  1. Agent 1 (proposer) interprets the user's request into a mood/energy profile.
  2. Handler queries the database for tracks matching that profile.
  3. Agent 2 (critic) reviews each candidate against skip history and recency.
"""

import json
import logging
from typing import Any

from sqlalchemy import text

from spotify_ai.ai.client import LLMClient
from spotify_ai.ai.handlers import HandlerBase, HandlerResult, Intent
from spotify_ai.db.session import async_session_factory

logger = logging.getLogger(__name__)

_PROPOSER_SYSTEM_PROMPT = """You are a music mood interpreter. Given a user's request for a playlist or set of tracks, determine the ideal audio feature profile.

Respond with JSON only:
{
  "energy_range": [min, max],
  "valence_range": [min, max],
  "acousticness_range": [min, max],
  "target_count": <integer>,
  "vibe_description": "<short description of the mood>"
}

Feature ranges are 0.0 to 1.0. Default to broad ranges [0.0, 1.0] if uncertain but try to narrow based on the request.
For example:
- "chill dinner party" → low energy, medium valence, higher acousticness
- "workout pump-up" → high energy, high valence, low acousticness
- "late night study" → low energy, medium-low valence, high acousticness
- "road trip" → medium-high energy, high valence, medium acousticness"""

_CRITIC_SYSTEM_PROMPT = """You are a playlist curator critiquing candidate tracks. Review each track's metadata, skip ratio, and recency.

Return a JSON array of the tracks that should be included in the final playlist, with a one-sentence rationale for each. Sort by playlist order (best first).

Rules:
- Remove tracks with skip_ratio > 0.3 (users often skip these)
- Remove tracks already in the user's last 50 plays (too recent)
- Favor tracks with higher valence for upbeat moods, higher acousticness for chill moods
- Keep the playlist diverse — avoid the same artist appearing more than twice
- Aim for the target count but prefer quality over quantity

Response format:
[
  {"track_name": "...", "artist_name": "...", "spotify_uri": "spotify:track:...", "reason": "...", "playlist_position": 1},
  ...
]"""


class AgenticRecommender(HandlerBase):
    """Multi-agent playlist curator.

    Uses two LLM agents — a proposer and a critic — to build curated,
    skip-resistant playlists from the user's natural-language request.
    """

    def __init__(self, llm: LLMClient) -> None:
        super().__init__(llm)

    async def execute(self, params: dict[str, Any]) -> HandlerResult:
        """Build a curated playlist based on a natural-language request.

        Args:
            params: Must include ``question`` (str) — the user's playlist
                request. May include ``session_id`` (str).

        Returns:
            A HandlerResult with a ``playlist`` key containing the curated
            list and a ``vibe`` key with the interpreted mood description.
        """
        question = params.get("question", "")
        if not question:
            return HandlerResult(
                intent=Intent.AGENTIC_RECOMMEND,
                context={"playlist": [], "message": "No request provided."},
            )

        # Step 1: Agent 1 — interpret mood
        profile = await self._run_proposer(question)
        target_count = profile.get("target_count", 10)

        # Step 2: Query candidate tracks from DB
        candidates = await self._fetch_candidates(profile)

        if not candidates:
            return HandlerResult(
                intent=Intent.AGENTIC_RECOMMEND,
                context={
                    "playlist": [],
                    "vibe": profile.get("vibe_description", ""),
                    "message": "No matching tracks found in your library.",
                },
            )

        # Step 3: Agent 2 — critique and curate
        playlist = await self._run_critic(candidates, target_count)

        return HandlerResult(
            intent=Intent.AGENTIC_RECOMMEND,
            context={
                "playlist": playlist,
                "vibe": profile.get("vibe_description", ""),
                "total_candidates": len(candidates),
            },
        )

    async def _run_proposer(self, question: str) -> dict[str, Any]:
        """Agent 1: Interpret the user's request into a mood profile.

        Args:
            question: The user's natural-language playlist request.

        Returns:
            A dict with energy_range, valence_range, acousticness_range,
            target_count, and vibe_description.
        """
        try:
            response = await self.llm.invoke(
                _PROPOSER_SYSTEM_PROMPT,
                [{"role": "user", "content": question}],
                max_tokens=512,
            )
            profile = json.loads(response)
            # Ensure all required keys exist with defaults
            return {
                "energy_range": profile.get("energy_range", [0.0, 1.0]),
                "valence_range": profile.get("valence_range", [0.0, 1.0]),
                "acousticness_range": profile.get("acousticness_range", [0.0, 1.0]),
                "target_count": int(profile.get("target_count", 10)),
                "vibe_description": profile.get("vibe_description", ""),
            }
        except (json.JSONDecodeError, ValueError, TypeError) as exc:
            logger.warning("Proposer LLM failed to return valid profile: %s", exc)
            return {
                "energy_range": [0.0, 1.0],
                "valence_range": [0.0, 1.0],
                "acousticness_range": [0.0, 1.0],
                "target_count": 10,
                "vibe_description": "",
            }

    async def _fetch_candidates(self, profile: dict[str, Any]) -> list[dict[str, Any]]:
        """Query the database for tracks matching the mood profile.

        Args:
            profile: Dict with energy_range, valence_range, acousticness_range.

        Returns:
            A list of candidate track dicts with metadata, features, skip
            ratios, and recency flags.
        """
        energy_min, energy_max = profile.get("energy_range", [0.0, 1.0])
        valence_min, valence_max = profile.get("valence_range", [0.0, 1.0])
        acoustic_min, acoustic_max = profile.get("acousticness_range", [0.0, 1.0])

        sql = """
            WITH last_50 AS (
                SELECT lh.track_id
                FROM listening_history lh
                GROUP BY lh.track_id
                ORDER BY MAX(lh.played_at) DESC
                LIMIT 50
            )
            SELECT
                t.spotify_uri,
                t.name                              AS track_name,
                a.name                              AS artist_name,
                tf.energy,
                tf.valence,
                tf.acousticness,
                COALESCE(skip_stats.skip_ratio, 0.0) AS skip_ratio,
                COALESCE(skip_stats.play_count, 0)   AS play_count,
                CASE WHEN l50.track_id IS NOT NULL THEN true ELSE false END AS in_last_50
            FROM tracks t
            JOIN artists a ON a.id = t.artist_id
            JOIN track_features tf ON tf.track_id = t.id
            LEFT JOIN (
                SELECT
                    lh.track_id,
                    COUNT(*)                                                AS play_count,
                    COUNT(*) FILTER (WHERE lh.reason_end = 'fwdbtn')::FLOAT
                        / NULLIF(COUNT(*), 0)                               AS skip_ratio
                FROM listening_history lh
                GROUP BY lh.track_id
            ) skip_stats ON skip_stats.track_id = t.id
            LEFT JOIN last_50 l50 ON l50.track_id = t.id
            WHERE tf.energy BETWEEN :energy_min AND :energy_max
              AND tf.valence BETWEEN :valence_min AND :valence_max
              AND tf.acousticness BETWEEN :acoustic_min AND :acoustic_max
            ORDER BY RANDOM()
            LIMIT :limit
        """

        async with async_session_factory() as session:
            result = await session.execute(
                text(sql),
                {
                    "energy_min": energy_min,
                    "energy_max": energy_max,
                    "valence_min": valence_min,
                    "valence_max": valence_max,
                    "acoustic_min": acoustic_min,
                    "acoustic_max": acoustic_max,
                    "limit": 30,
                },
            )
            columns = list(result.keys())
            return [dict(zip(columns, row, strict=False)) for row in result.fetchall()]

    async def _run_critic(
        self,
        candidates: list[dict[str, Any]],
        target_count: int,
    ) -> list[dict[str, Any]]:
        """Agent 2: Critique and curate the candidate tracks.

        Args:
            candidates: List of candidate track dicts.
            target_count: Target number of tracks for the playlist.

        Returns:
            A curated list of track dicts with reasons.
        """
        if not candidates:
            return []

        # Compact candidate data for the LLM
        candidate_summary = [
            {
                "track_name": c["track_name"],
                "artist_name": c["artist_name"],
                "spotify_uri": c["spotify_uri"],
                "energy": round(c.get("energy", 0.5), 2),
                "valence": round(c.get("valence", 0.5), 2),
                "acousticness": round(c.get("acousticness", 0.5), 2),
                "skip_ratio": round(c.get("skip_ratio", 0.0), 2),
                "play_count": c.get("play_count", 0),
                "in_last_50": c.get("in_last_50", False),
            }
            for c in candidates
        ]

        prompt = (
            f"Target playlist size: {target_count} tracks.\n\n"
            f"Candidate tracks:\n{json.dumps(candidate_summary, indent=2)}\n\n"
            f"Select and rank the best tracks for this playlist. "
            f"Return a JSON array of selected tracks with your rationale."
        )

        try:
            response = await self.llm.invoke(
                _CRITIC_SYSTEM_PROMPT,
                [{"role": "user", "content": prompt}],
                max_tokens=4096,
            )
            playlist = json.loads(response)
            if isinstance(playlist, list):
                return playlist
            return []
        except (json.JSONDecodeError, ValueError, TypeError) as exc:
            logger.warning("Critic LLM failed to return valid playlist: %s", exc)
            # Fallback: return top candidates sorted by skip_ratio ascending
            sorted_candidates = sorted(
                candidates, key=lambda c: c.get("skip_ratio", 0.0)
            )
            return [
                {
                    "track_name": c["track_name"],
                    "artist_name": c["artist_name"],
                    "spotify_uri": c["spotify_uri"],
                    "reason": f"Low skip rate ({c.get('skip_ratio', 0.0):.0%})",
                }
                for c in sorted_candidates[:target_count]
            ]
