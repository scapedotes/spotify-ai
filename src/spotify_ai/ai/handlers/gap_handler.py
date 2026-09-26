"""Handler for gap analysis — unfinished albums and neglected artists."""

from typing import Any

from sqlalchemy import text

from spotify_ai.ai.client import LLMClient
from spotify_ai.ai.handlers import HandlerBase, HandlerResult, Intent
from spotify_ai.db.session import async_session_factory


class GapAnalysisHandler(HandlerBase):
    """Handle queries about listening gaps.

    Finds albums where the user has not played all tracks and artists
    where only one track has been played (one-hit wonders).
    """

    def __init__(self, llm: LLMClient) -> None:
        super().__init__(llm)

    async def execute(self, params: dict[str, Any]) -> HandlerResult:
        """Analyse listening gaps.

        Args:
            params: May include ``question`` (str) for context.

        Returns:
            A HandlerResult with unfinished album and one-hit artist data.
        """
        question = params.get("question", "")

        unfinished_albums = await self._find_unfinished_albums()
        one_hit_wonders = await self._find_one_hit_artists()

        return HandlerResult(
            intent=Intent.GAP_ANALYSIS,
            context={
                "question": question,
                "unfinished_albums": unfinished_albums,
                "one_hit_wonders": one_hit_wonders,
            },
        )

    async def _find_unfinished_albums(self) -> list[dict[str, Any]]:
        """Find albums where the user played some but not all tracks."""
        sql = """
            SELECT
                al.name AS album_name,
                a.name AS artist_name,
                COUNT(DISTINCT t.id) AS total_tracks,
                COUNT(DISTINCT lh.track_id)
                    FILTER (WHERE lh.ms_played > 30000) AS played_tracks
            FROM albums al
            JOIN tracks t ON t.album_id = al.id
            JOIN artists a ON a.id = t.artist_id
            LEFT JOIN listening_history lh ON lh.track_id = t.id
            GROUP BY al.id, al.name, a.name
            HAVING
                COUNT(DISTINCT lh.track_id)
                    FILTER (WHERE lh.ms_played > 30000)
                    BETWEEN 1 AND COUNT(DISTINCT t.id) - 1
            ORDER BY played_tracks::FLOAT / total_tracks
            LIMIT 15
        """
        async with async_session_factory() as session:
            result = await session.execute(text(sql))
            columns = list(result.keys())
            return [dict(zip(columns, row, strict=False)) for row in result.fetchall()]

    async def _find_one_hit_artists(self) -> list[dict[str, Any]]:
        """Find artists where the user has played only one track."""
        sql = """
            SELECT
                a.name AS artist_name,
                COUNT(DISTINCT t.id) AS total_tracks,
                COUNT(DISTINCT lh.track_id) AS played_tracks
            FROM artists a
            JOIN tracks t ON t.artist_id = a.id
            LEFT JOIN listening_history lh ON lh.track_id = t.id
            GROUP BY a.id, a.name
            HAVING COUNT(DISTINCT lh.track_id) = 1
                AND COUNT(DISTINCT t.id) > 1
            ORDER BY a.name
            LIMIT 15
        """
        async with async_session_factory() as session:
            result = await session.execute(text(sql))
            columns = list(result.keys())
            return [dict(zip(columns, row, strict=False)) for row in result.fetchall()]
