"""Handler for autonomous queue curation — context-aware track sequencing.

Uses enrichment data (vibe vectors, cultural references, skip statistics)
alongside audio features to generate queues tailored to the user's
mood, time context, and listening history.
"""

import json
import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.ai.client import LLMClient
from spotify_ai.ai.handlers import HandlerBase, HandlerResult, Intent
from spotify_ai.db.session import async_session_factory

logger = logging.getLogger(__name__)

_INTERPRETER_SYSTEM_PROMPT = """You are a music mood interpreter. Given a user's request for queue curation or "what to listen to next", determine the ideal vibe profile.

Respond with JSON only:
{
  "vibe_description": "<short description of the desired mood/vibe>",
  "target_count": <integer 5-20>,
  "use_vibe_vectors": <true|false>,
  "use_cultural_context": <true|false>,
  "energy_preference": "low|medium|high|any",
  "valence_preference": "low|medium|high|any"
}

Guidelines:
- "vibe_description" should capture the mood in 3-8 words, e.g. "upbeat summer afternoon", "late night ambient jazz", "high energy workout"
- "target_count" defaults to 10 but should match the request (e.g. "give me 5 songs" → 5)
- "use_vibe_vectors" defaults to true; set to false only for very general requests
- "use_cultural_context" defaults to true if the user mentions new/trending/discovery
- Energy and valence preferences map from the request's tone:
  * "chill", "relax", "lofi" → low energy
  * "party", "pump", "workout" → high energy
  * "happy", "upbeat" → high valence
  * "sad", "melancholy" → low valence"""

_CURATOR_SYSTEM_PROMPT = """You are a queue curator selecting tracks for a context-aware listening session. Given a vibe description, a pool of candidate tracks, and optionally cultural references, produce a final queue.

Return a JSON array of selected tracks, most appropriate first. Each entry:
{
  "track_name": "...",
  "artist_name": "...",
  "spotify_uri": "spotify:track:...",
  "selection_reason": "<one sentence why this track fits the vibe>",
  "queue_position": 1
}

Rules:
1. Prefer tracks with skip_ratio < 0.3 (low skip likelihood)
2. Avoid tracks in the user's last 50 plays
3. Maintain diversity — no more than 2 tracks from the same artist
4. Match audio features (energy/valence) to the vibe profile
5. Pick a mix of well-known and deeper cuts for a fresh experience
6. If cultural references are available, prioritize tracks for artists mentioned in recent cultural coverage
7. Aim for target_count but prefer quality over quantity"""


class QueueCurationHandler(HandlerBase):
    """Autonomous queue curator — context-aware track sequencing.

    Interprets the user's request into a vibe profile, queries tracks
    via vibe vectors, cultural references, and audio features, then
    curates a final queue with an LLM critic.
    """

    def __init__(self, llm: LLMClient) -> None:
        super().__init__(llm)

    async def execute(self, params: dict[str, Any]) -> HandlerResult:
        """Build a context-aware queue from a natural-language request.

        Args:
            params: Must include ``question`` (str). May include
                ``session_id`` (str).

        Returns:
            A HandlerResult with the curated queue and vibe metadata.
        """
        question = params.get("question", "")
        if not question:
            return HandlerResult(
                intent=Intent.QUEUE_CURATE,
                context={"queue": [], "message": "No request provided."},
            )

        # Step 1: Interpret the request into a vibe profile
        profile = await self._interpreter(question)
        vibe = profile.get("vibe_description", "")

        # Step 2: Gather candidate tracks from all enrichment sources
        async with async_session_factory() as session:
            candidates = await self._gather_candidates(session, profile)

        if not candidates:
            return HandlerResult(
                intent=Intent.QUEUE_CURATE,
                context={
                    "queue": [],
                    "vibe": vibe,
                    "message": "No matching tracks found in your library.",
                },
            )

        # Step 3: Curate the final queue
        queue = await self._curator(candidates, profile)

        return HandlerResult(
            intent=Intent.QUEUE_CURATE,
            context={
                "queue": queue,
                "vibe": vibe,
                "total_candidates": len(candidates),
                "energy_preference": profile.get("energy_preference", "any"),
                "valence_preference": profile.get("valence_preference", "any"),
            },
        )

    async def _interpreter(self, question: str) -> dict[str, Any]:
        """Interpret the user's request into a structured vibe profile.

        Args:
            question: The user's natural-language queue request.

        Returns:
            A dict with vibe_description, target_count, and preferences.
        """
        try:
            response = await self.llm.invoke(
                _INTERPRETER_SYSTEM_PROMPT,
                [{"role": "user", "content": question}],
                max_tokens=512,
            )
            profile: dict[str, Any] = json.loads(response)
            return {
                "vibe_description": str(profile.get("vibe_description", "")),
                "target_count": int(profile.get("target_count", 10)),
                "use_vibe_vectors": bool(profile.get("use_vibe_vectors", True)),
                "use_cultural_context": bool(profile.get("use_cultural_context", True)),
                "energy_preference": str(profile.get("energy_preference", "any")),
                "valence_preference": str(profile.get("valence_preference", "any")),
            }
        except (json.JSONDecodeError, ValueError, TypeError) as exc:
            logger.warning("Interpreter LLM failed: %s", exc)
            return {
                "vibe_description": "",
                "target_count": 10,
                "use_vibe_vectors": True,
                "use_cultural_context": True,
                "energy_preference": "any",
                "valence_preference": "any",
            }

    async def _gather_candidates(
        self,
        session: AsyncSession,
        profile: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """Gather candidate tracks from vibe vectors, cultural references,
        and audio feature matching.

        Args:
            session: Active async SQLAlchemy session.
            profile: Vibe profile from the interpreter.

        Returns:
            A deduplicated list of candidate track dicts.
        """
        candidates: dict[str, dict[str, Any]] = {}

        # Source 1: Vibe vector similarity (semantic mood matching)
        if profile.get("use_vibe_vectors", True) and profile.get("vibe_description"):
            vibe_candidates = await self._query_vibe_vectors(
                session, profile["vibe_description"], 20
            )
            for c in vibe_candidates:
                candidates[c["spotify_uri"]] = c

        # Source 2: Cultural references (trending, new releases)
        if profile.get("use_cultural_context", True):
            cultural_candidates = await self._query_cultural_references(session, 15)
            for c in cultural_candidates:
                if c["spotify_uri"] not in candidates:
                    candidates[c["spotify_uri"]] = c

        # Source 3: Audio feature matching (energy/valence)
        feature_candidates = await self._query_by_features(session, profile, 20)
        for c in feature_candidates:
            if c["spotify_uri"] not in candidates:
                candidates[c["spotify_uri"]] = c

        return list(candidates.values())

    async def _query_vibe_vectors(
        self,
        session: AsyncSession,
        vibe_description: str,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Query tracks using vibe vector similarity.

        Uses the LLM to generate a vibe embedding, then finds the nearest
        tracks by cosine similarity in pgvector.
        """
        # Generate a vibe vector for the description
        vector = await self._generate_vibe_vector(vibe_description)
        if vector is None:
            return []

        vector_str = "[" + ",".join(str(v) for v in vector) + "]"

        sql = """
            SELECT
                t.spotify_uri,
                t.name                              AS track_name,
                a.name                              AS artist_name,
                1 - (svv.semantic_vibe_vector <=> CAST(:vector AS vector(128)))
                                                    AS vibe_similarity,
                COALESCE(t.historical_skip_ratio, 0.0) AS skip_ratio
            FROM semantic_vibe_vectors svv
            JOIN tracks t ON t.id = svv.track_id
            JOIN artists a ON a.id = t.artist_id
            ORDER BY svv.semantic_vibe_vector <=> CAST(:vector AS vector(128))
            LIMIT :limit
        """
        result = await session.execute(
            text(sql),
            {"vector": vector_str, "limit": limit},
        )
        columns = list(result.keys())
        return [dict(zip(columns, row, strict=False)) for row in result.fetchall()]

    async def _generate_vibe_vector(self, text_description: str) -> list[float] | None:
        """Generate a vibe embedding for a text description using the LLM."""
        prompt = (
            "You are a semantic vibe embedding model. "
            "Given a mood/vibe description, output a JSON array of 128 floats "
            "representing that vibe. "
            "Return ONLY the JSON array, no other text.\n\n"
            f"Vibe: {text_description}"
        )
        try:
            raw = await self.llm.invoke(
                "",
                [{"role": "user", "content": prompt}],
                max_tokens=4096,
                temperature=0.0,
            )
            parsed: Any = json.loads(raw)
            if not isinstance(parsed, list) or len(parsed) != 128:
                logger.warning(
                    "Expected 128-dim vector, got %d dims",
                    len(parsed) if isinstance(parsed, list) else -1,
                )
                return None
            return [float(v) for v in parsed]
        except (json.JSONDecodeError, ValueError, TypeError) as exc:
            logger.warning("Failed to generate vibe vector: %s", exc)
            return None

    async def _query_cultural_references(
        self,
        session: AsyncSession,
        limit: int = 15,
    ) -> list[dict[str, Any]]:
        """Query tracks whose artists have recent cultural references."""
        sql = """
            SELECT DISTINCT ON (t.spotify_uri)
                t.spotify_uri,
                t.name                              AS track_name,
                a.name                              AS artist_name,
                cr.source_type                      AS cultural_source,
                cr.reference_text                   AS cultural_reference,
                COALESCE(t.historical_skip_ratio, 0.0) AS skip_ratio,
                1.0                                 AS relevance_score
            FROM cultural_references cr
            JOIN artists a ON LOWER(a.name) = LOWER(cr.artist_name)
            JOIN tracks t ON t.artist_id = a.id
            WHERE cr.active = TRUE
            ORDER BY t.spotify_uri, cr.created_at DESC
            LIMIT :limit
        """
        result = await session.execute(text(sql), {"limit": limit})
        columns = list(result.keys())
        return [dict(zip(columns, row, strict=False)) for row in result.fetchall()]

    async def _query_by_features(
        self,
        session: AsyncSession,
        profile: dict[str, Any],
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Query tracks by audio feature ranges with skip filtering."""
        energy = profile.get("energy_preference", "any")
        valence = profile.get("valence_preference", "any")

        energy_range = self._pref_to_range(energy)
        valence_range = self._pref_to_range(valence)

        sql = """
            WITH last_50 AS (
                SELECT lh.track_id
                FROM listening_history lh
                GROUP BY lh.track_id
                ORDER BY MAX(lh.ts) DESC
                LIMIT 50
            )
            SELECT
                t.spotify_uri,
                t.name                              AS track_name,
                a.name                              AS artist_name,
                tf.energy,
                tf.valence,
                tf.acousticness,
                COALESCE(t.historical_skip_ratio, 0.0) AS skip_ratio,
                CASE WHEN l50.track_id IS NOT NULL THEN true ELSE false END AS in_last_50
            FROM tracks t
            JOIN artists a ON a.id = t.artist_id
            JOIN track_features tf ON tf.track_id = t.id
            LEFT JOIN last_50 l50 ON l50.track_id = t.id
            WHERE tf.energy BETWEEN :energy_min AND :energy_max
              AND tf.valence BETWEEN :valence_min AND :valence_max
              AND COALESCE(t.historical_skip_ratio, 0.0) < 0.5
            ORDER BY RANDOM()
            LIMIT :limit
        """
        result = await session.execute(
            text(sql),
            {
                "energy_min": energy_range[0],
                "energy_max": energy_range[1],
                "valence_min": valence_range[0],
                "valence_max": valence_range[1],
                "limit": limit,
            },
        )
        columns = list(result.keys())
        return [dict(zip(columns, row, strict=False)) for row in result.fetchall()]

    async def _curator(
        self,
        candidates: list[dict[str, Any]],
        profile: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """Curate the final queue from candidate tracks.

        Args:
            candidates: List of candidate track dicts.
            profile: Vibe profile with target count and preferences.

        Returns:
            A curated list of queue items with selection reasons.
        """
        if not candidates:
            return []

        candidate_summary = [
            {
                "track_name": c.get("track_name", ""),
                "artist_name": c.get("artist_name", ""),
                "spotify_uri": c.get("spotify_uri", ""),
                "skip_ratio": round(float(c.get("skip_ratio", 0.0)), 2),
                "vibe_similarity": round(float(c.get("vibe_similarity", 0.0)), 3)
                if c.get("vibe_similarity") is not None
                else None,
                "cultural_source": c.get("cultural_source"),
            }
            for c in candidates
        ]

        target_count = profile.get("target_count", 10)
        vibe = profile.get("vibe_description", "")
        energy_pref = profile.get("energy_preference", "any")
        valence_pref = profile.get("valence_preference", "any")

        prompt = (
            f"Vibe: {vibe}\n"
            f"Target queue size: {target_count} tracks\n"
            f"Energy preference: {energy_pref}\n"
            f"Valence preference: {valence_pref}\n\n"
            f"Candidate tracks:\n{json.dumps(candidate_summary, indent=2)}\n\n"
            f"Select and order the best tracks for this queue. "
            f"Return a JSON array of selected tracks."
        )

        try:
            response = await self.llm.invoke(
                _CURATOR_SYSTEM_PROMPT,
                [{"role": "user", "content": prompt}],
                max_tokens=4096,
            )
            queue = json.loads(response)
            if isinstance(queue, list):
                return queue
            return []
        except (json.JSONDecodeError, ValueError, TypeError) as exc:
            logger.warning("Curator LLM failed: %s", exc)
            return [
                {
                    "track_name": c.get("track_name", ""),
                    "artist_name": c.get("artist_name", ""),
                    "spotify_uri": c.get("spotify_uri", ""),
                    "selection_reason": "Fallback — low skip rate",
                    "queue_position": i + 1,
                }
                for i, c in enumerate(
                    sorted(
                        candidates,
                        key=lambda c: float(c.get("skip_ratio", 1.0)),
                    )[:target_count]
                )
            ]

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _pref_to_range(pref: str) -> list[float]:
        """Convert a text preference ('low', 'medium', 'high', 'any') to
        a numeric range [min, max]."""
        mapping: dict[str, list[float]] = {
            "low": [0.0, 0.4],
            "medium": [0.3, 0.7],
            "high": [0.6, 1.0],
            "any": [0.0, 1.0],
        }
        return mapping.get(pref, [0.0, 1.0])
