"""Handler for lyrics search queries."""

from typing import Any

from sqlalchemy import text

from spotify_ai.ai.client import LLMClient
from spotify_ai.ai.handlers import HandlerBase, HandlerResult, Intent
from spotify_ai.db.session import async_session_factory


class LyricsSearchHandler(HandlerBase):
    """Handle song lyrics lookup requests.

    Currently returns track metadata as a placeholder — full lyrics
    enrichment is handled by Sub-Project 4.
    """

    def __init__(self, llm: LLMClient) -> None:
        super().__init__(llm)

    async def execute(self, params: dict[str, Any]) -> HandlerResult:
        """Look up a track and return available information for lyrics context.

        Args:
            params: Must include ``query`` (str) — a track or artist name.

        Returns:
            A HandlerResult with track metadata and a note about lyrics
            availability.
        """
        query = params.get("query", "")

        track_info = await self._find_track(query)

        return HandlerResult(
            intent=Intent.SEARCH_LYRICS,
            context={
                "query": query,
                "track": track_info,
                "note": "Lyrics enrichment requires Sub-Project 4 pipeline",
            },
        )

    async def _find_track(self, query: str) -> dict[str, Any] | None:
        """Find a track by name or artist name."""
        sql = """
            SELECT t.name, a.name AS artist_name
            FROM tracks t
            JOIN artists a ON a.id = t.artist_id
            WHERE t.name ILIKE :pattern OR a.name ILIKE :pattern
            LIMIT 1
        """
        async with async_session_factory() as session:
            result = await session.execute(
                text(sql),
                {"pattern": f"%{query}%"},
            )
            row = result.fetchone()
            if row:
                return {"track_name": row[0], "artist_name": row[1]}
            return None
