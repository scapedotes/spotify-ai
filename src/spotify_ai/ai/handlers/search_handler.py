"""Handler for artist and track search queries against the database."""

from typing import Any

from sqlalchemy import text

from spotify_ai.ai.client import LLMClient
from spotify_ai.ai.handlers import HandlerBase, HandlerResult, Intent
from spotify_ai.db.session import async_session_factory


class ArtistSearchHandler(HandlerBase):
    """Handle artist, album, and track database search queries.

    Searches the ``artists`` and ``tracks`` tables using ILIKE patterns.
    """

    def __init__(self, llm: LLMClient) -> None:
        super().__init__(llm)

    async def execute(self, params: dict[str, Any]) -> HandlerResult:
        """Search the database for artists and tracks matching *query*.

        Args:
            params: Must include ``query`` (str). May include
                ``limit`` (int, default 10).

        Returns:
            A HandlerResult with matching artists and tracks.
        """
        query = params.get("query", "")
        limit = int(params.get("limit", 10))

        artists = await self._search_artists(query, limit)
        tracks = await self._search_tracks(query, limit)

        return HandlerResult(
            intent=Intent.SEARCH_ARTIST,
            context={
                "query": query,
                "artists": artists,
                "tracks": tracks,
            },
        )

    async def _search_artists(self, query: str, limit: int) -> list[dict[str, Any]]:
        """Search artists table by name."""
        sql = """
            SELECT id, name, spotify_uri
            FROM artists
            WHERE name ILIKE :pattern
            LIMIT :lim
        """
        async with async_session_factory() as session:
            result = await session.execute(
                text(sql),
                {"pattern": f"%{query}%", "lim": limit},
            )
            columns = list(result.keys())
            return [dict(zip(columns, row, strict=False)) for row in result.fetchall()]

    async def _search_tracks(self, query: str, limit: int) -> list[dict[str, Any]]:
        """Search tracks table by name, joining artist name."""
        sql = """
            SELECT t.id, t.name, a.name AS artist_name, t.spotify_uri
            FROM tracks t
            JOIN artists a ON a.id = t.artist_id
            WHERE t.name ILIKE :pattern
            LIMIT :lim
        """
        async with async_session_factory() as session:
            result = await session.execute(
                text(sql),
                {"pattern": f"%{query}%", "lim": limit},
            )
            columns = list(result.keys())
            return [dict(zip(columns, row, strict=False)) for row in result.fetchall()]
