"""Handler for music recommendation requests."""

from typing import Any

from sqlalchemy import text

from spotify_ai.ai.client import LLMClient
from spotify_ai.ai.handlers import HandlerBase, HandlerResult, Intent
from spotify_ai.ai.recommender import HybridRecommender
from spotify_ai.ai.tolerance import compute_tolerance
from spotify_ai.db.session import async_session_factory


class RecommendHandler(HandlerBase):
    """Handle music recommendation requests.

    Resolves track references from the user's message and delegates to
    the existing ``HybridRecommender`` for pgvector + LLM re-rank.
    """

    def __init__(self, llm: LLMClient) -> None:
        super().__init__(llm)
        self._recommender = HybridRecommender(llm=llm)

    async def execute(self, params: dict[str, Any]) -> HandlerResult:
        """Generate music recommendations based on a reference track.

        Args:
            params: Must include ``track_name`` (str) or ``track_uri`` (str).
                May include ``top_n`` (int, default 10).

        Returns:
            A HandlerResult with recommendation data.
        """
        track_name = params.get("track_name", "")
        top_n = int(params.get("top_n", 10))
        session_id = params.get("session_id", "default")

        track_uri = params.get("track_uri") or await self._resolve_track(track_name)
        if not track_uri:
            return HandlerResult(
                intent=Intent.RECOMMEND,
                context={"error": f"Could not find track: {track_name}"},
            )

        tolerance, tolerance_debug = await compute_tolerance(session_id)
        recommendations = await self._recommender.recommend(
            track_uri,
            top_n=top_n,
            tolerance=tolerance,
        )

        return HandlerResult(
            intent=Intent.RECOMMEND,
            context={
                "track_uri": track_uri,
                "track_name": track_name,
                "recommendations": recommendations,
                "tolerance": tolerance,
                "tolerance_debug": tolerance_debug,
            },
        )

    async def _resolve_track(self, name: str) -> str | None:
        """Search the database for a track URI matching *name*.

        Args:
            name: A partial or full track name.

        Returns:
            The Spotify URI of the first match, or ``None``.
        """
        if not name:
            return None
        name = name.strip("\"'")
        sql = """
            SELECT spotify_uri FROM tracks
            WHERE name ILIKE :pattern
            LIMIT 1
        """
        async with async_session_factory() as session:
            result = await session.execute(text(sql), {"pattern": f"%{name}%"})
            row = result.fetchone()
            return row[0] if row else None
