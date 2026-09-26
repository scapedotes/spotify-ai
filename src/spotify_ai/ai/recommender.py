"""Hybrid music recommendation engine.

Combines pgvector cosine similarity on audio features with an LLM re-rank
pass to produce personalised, contextualised track recommendations.

Pipeline:
  1. Fetch the 12D audio feature vector for the reference track.
  2. Cosine similarity search via pgvector ``<=>`` operator (top 50).
  3. Collect reference track metadata.
  4. LLM re-ranks the top 15 candidates with rationale.
  5. Fallback to raw pgvector ranking when the LLM call fails.

Usage::

    recommender = HybridRecommender()
    recs = await recommender.recommend("spotify:track:4iV5W9uYEdYUVa79Axb7Rh", top_n=10)
"""

import json
import logging
import re
from typing import Any

from sqlalchemy import text

from spotify_ai.ai.client import LLMClient
from spotify_ai.db.session import async_session_factory

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_RERANK_PROMPT = """You are a music recommendation specialist. Given a reference track and a set of candidates found by audio similarity, select and rank the best {top_n} recommendations.

For each candidate you see:
- Track name, artist name, album
- Audio similarity score (1 - cosine distance, higher = more similar)
- How many times the user has played this track

Ranking criteria:
1. Audio similarity to the reference track (already partially encoded)
2. Listening variety — surface tracks the user hasn't heard many times
3. Mood complement — recommend tracks that fit the same mood but add variety
4. Discovery — prefer interesting finds over obvious choices

Return ONLY a JSON array of objects with these exact fields: track_name, artist_name, reason (a one-sentence rationale).
No explanation, no markdown, no extra text."""

_PGVECTOR_LIMIT = 50
_RERANK_CANDIDATES = 15


# ---------------------------------------------------------------------------
# Recommender
# ---------------------------------------------------------------------------


class HybridRecommender:
    """Hybrid recommendation engine using pgvector + LLM re-rank.

    Args:
        llm: An :class:`LLMClient` instance.  A default one is created when
            ``None``.
    """

    def __init__(self, llm: LLMClient | None = None) -> None:
        self.llm = llm or LLMClient()

    async def recommend(
        self,
        track_uri: str,
        top_n: int = 10,
        tolerance: float = 1.0,
    ) -> list[dict[str, Any]]:
        """Generate hybrid recommendations for a Spotify track URI.

        Args:
            track_uri: The Spotify URI of the reference track (e.g.
                ``"spotify:track:4iV5W9uYEdYUVa79Axb7Rh"``).
            top_n: Number of recommendations to return (default 10).
            tolerance: Exploration tolerance in ``[0.5, 1.5]``.  Lower values
                produce conservative picks (higher similarity); higher values
                favour discovery and variety.  Defaults to 1.0 (neutral).

        Returns:
            A list of dicts with keys ``track_name``, ``artist_name``,
            ``reason``, and optionally ``similarity`` (float).  Empty list
            when the track is not found or has no features.

        Raises:
            ValueError: When the track URI is not found or has no audio
                features.
        """
        # Step 1: Get the reference track's feature vector
        vec = await self._get_vector(track_uri)
        if vec is None:
            raise ValueError(
                f"Track not found or has no audio features: {track_uri}",
            )

        # Step 2: Get reference metadata
        ref_meta = await self._get_track_metadata(track_uri)
        ref_name = (
            f"{ref_meta['name']} by {ref_meta['artist_name']}"
            if ref_meta
            else "Unknown track"
        )

        # Step 3: pgvector similarity search — adjust pool size for tolerance
        # Picky user (low tolerance) → larger pool for stricter filtering
        # Open user (high tolerance) → smaller pool, accept more variety
        pool_limit = int(_PGVECTOR_LIMIT * (1.0 / max(tolerance, 0.5)))
        pool_limit = max(20, min(200, pool_limit))

        logger.info(
            "Finding similar tracks for %s (top %d, tolerance=%.2f)",
            track_uri,
            pool_limit,
            tolerance,
        )
        candidates = await self._find_similar(track_uri, limit=pool_limit)
        if not candidates:
            return []

        rerank_count = min(_RERANK_CANDIDATES, len(candidates))
        logger.info(
            "Found %d candidates, re-ranking top %d",
            len(candidates),
            rerank_count,
        )

        # Step 4: LLM re-rank (compact input)
        rerank_input = [
            {
                "track": c["track_name"],
                "artist": c["artist_name"],
                "plays": c.get("play_count", 0),
                "sim": round(c.get("similarity", 0.0), 3),
            }
            for c in candidates[:rerank_count]
        ]

        # Tolerance guidance for the LLM
        if tolerance < 0.8:
            tolerance_guidance = (
                "The user is picky — prioritise audio similarity and "
                "avoid risky discovery."
            )
        elif tolerance < 1.0:
            tolerance_guidance = (
                "The user is somewhat conservative — slightly favour "
                "similarity over exploration."
            )
        elif tolerance > 1.2:
            tolerance_guidance = (
                "The user is very open — favour interesting discoveries "
                "and variety over strict similarity."
            )
        elif tolerance > 1.0:
            tolerance_guidance = (
                "The user is open — lean toward exploration and variety."
            )
        else:
            tolerance_guidance = "Balance similarity and discovery evenly."

        prompt = (
            f"Reference track: {ref_name}\n\n"
            f"Candidate tracks:\n{json.dumps(rerank_input, indent=2)}\n\n"
            f"Select and rank the top {top_n} recommendations. "
            f"{tolerance_guidance}"
        )

        response = await self.llm.invoke(
            _RERANK_PROMPT.format(top_n=top_n),
            [{"role": "user", "content": prompt}],
            max_tokens=8192,
        )

        # Step 5: Parse JSON from LLM response
        recommendations = self._parse_json_response(response)

        if recommendations:
            return recommendations[:top_n]

        # Fallback: return raw pgvector ranking
        logger.warning(
            "LLM re-rank failed to parse JSON; falling back to pgvector ranking"
        )
        return [
            {
                "track_name": c["track_name"],
                "artist_name": c["artist_name"],
                "reason": f"Audio similarity: {c.get('similarity', 0.0):.1%}",
            }
            for c in candidates[:top_n]
        ]

    # ── Internal helpers ───────────────────────────────────────────────────

    async def _get_vector(self, track_uri: str) -> list[float] | None:
        """Retrieve the 12D audio feature vector for *track_uri*.

        Returns ``None`` if the track is not found or has no features.
        """
        sql = """
            SELECT tf.feature_vector::TEXT
            FROM tracks t
            JOIN track_features tf ON tf.track_id = t.id
            WHERE t.spotify_uri = :uri
        """
        async with async_session_factory() as session:
            result = await session.execute(text(sql), {"uri": track_uri})
            row = result.fetchone()
            if row is None:
                return None
            vec_str: str = row[0]  # e.g. "[0.1, 0.2, ...]"
        # Parse PostgreSQL vector text representation
        return [float(x) for x in vec_str.strip("[]").replace(" ", "").split(",") if x]

    async def _get_track_metadata(self, track_uri: str) -> dict[str, Any] | None:
        """Fetch reference track name and artist name."""
        sql = """
            SELECT t.name, a.name AS artist_name
            FROM tracks t
            JOIN artists a ON a.id = t.artist_id
            WHERE t.spotify_uri = :uri
            LIMIT 1
        """
        async with async_session_factory() as session:
            result = await session.execute(text(sql), {"uri": track_uri})
            row = result.fetchone()
            if row is None:
                return None
            return {"name": row[0], "artist_name": row[1]}

    async def _find_similar(
        self,
        track_uri: str,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Cosine similarity search via pgvector ``<=>`` operator.

        Returns a list of candidate dicts with track metadata, audio features,
        play count, and similarity score.
        """
        sql = """
            WITH target AS (
                SELECT tf.feature_vector AS vec
                FROM tracks t
                JOIN track_features tf ON tf.track_id = t.id
                WHERE t.spotify_uri = :uri
                LIMIT 1
            )
            SELECT
                t.spotify_uri,
                t.name                               AS track_name,
                a.name                               AS artist_name,
                al.name                              AS album_name,
                tf.danceability,
                tf.energy,
                tf.valence,
                tf.acousticness,
                tf.instrumentalness,
                tf.tempo,
                (
                    SELECT COUNT(*)
                    FROM listening_history lh
                    WHERE lh.track_id = t.id
                )                                    AS play_count,
                1 - (tf.feature_vector <=> target.vec) AS similarity
            FROM track_features tf
            JOIN tracks t        ON t.id = tf.track_id
            JOIN artists a       ON a.id = t.artist_id
            LEFT JOIN albums al  ON al.id = t.album_id
            CROSS JOIN target
            WHERE t.spotify_uri != :uri
            ORDER BY tf.feature_vector <=> target.vec
            LIMIT :limit
        """
        async with async_session_factory() as session:
            result = await session.execute(
                text(sql),
                {"uri": track_uri, "limit": limit},
            )
            columns = list(result.keys())
            return [dict(zip(columns, row, strict=False)) for row in result.fetchall()]

    # ── Response parsing ───────────────────────────────────────────────────

    @staticmethod
    def _parse_json_response(response: str) -> list[dict[str, Any]] | None:
        """Extract a JSON array from an LLM response string.

        Looks for the first ``[…]`` (possibly nested) in the response and
        attempts to parse it as JSON.  Returns ``None`` on failure.
        """
        match = re.search(r"(\[.*\])", response, re.DOTALL)
        if not match:
            return None
        try:
            parsed = json.loads(match.group(1))
            if isinstance(parsed, list):
                return parsed
        except json.JSONDecodeError:
            pass
        return None
