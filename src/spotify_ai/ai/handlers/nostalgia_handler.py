"""Handler for 'what was I listening to' time-series nostalgia queries."""

import re
from datetime import datetime
from typing import Any

from sqlalchemy import text

from spotify_ai.ai.client import LLMClient
from spotify_ai.ai.handlers import HandlerBase, HandlerResult, Intent
from spotify_ai.db.session import async_session_factory


class NostalgiaHandler(HandlerBase):
    """Handle time-series queries about past listening periods.

    Extracts a date period from the question (e.g. "3 years ago", "in 2020")
    and queries the listening history for that period.
    """

    def __init__(self, llm: LLMClient) -> None:
        super().__init__(llm)

    async def execute(self, params: dict[str, Any]) -> HandlerResult:
        """Retrieve listening history for a past period.

        Args:
            params: Must include ``question`` (str).

        Returns:
            A HandlerResult with listening history for the extracted period.
        """
        question = params.get("question", "")
        period = self._extract_period(question)

        rows = await self._query_period(period) if period else []

        return HandlerResult(
            intent=Intent.NOSTALGIA,
            context={
                "question": question,
                "period": period,
                "results": rows,
            },
        )

    def _extract_period(self, question: str) -> dict[str, str] | None:
        """Extract a ``{start, end}`` date range from the question.

        Supports patterns like "X years ago", "back in YYYY", "in YYYY".
        Returns ``None`` when no period can be parsed.
        """
        m = re.search(r"(\d+)\s+years?\s+ago", question, re.IGNORECASE)
        if m:
            years = int(m.group(1))
            year = datetime.now().year - years
            return {"start": f"{year}-01-01", "end": f"{year}-12-31"}

        m = re.search(r"(?:back in|in)\s+(\d{4})", question)
        if m:
            year = m.group(1)
            return {"start": f"{year}-01-01", "end": f"{year}-12-31"}

        return None

    async def _query_period(self, period: dict[str, str]) -> list[dict[str, Any]]:
        """Query listening_history for the given date range."""
        sql = """
            SELECT
                DATE(lh.ts) AS day,
                t.name AS track_name,
                a.name AS artist_name,
                COUNT(*) AS plays,
                SUM(lh.ms_played) / 3600000.0 AS hours
            FROM listening_history lh
            JOIN tracks t ON t.id = lh.track_id
            JOIN artists a ON a.id = t.artist_id
            WHERE DATE(lh.ts) BETWEEN :start AND :end
            GROUP BY day, t.name, a.name
            ORDER BY day DESC
            LIMIT 30
        """
        async with async_session_factory() as session:
            result = await session.execute(
                text(sql),
                {"start": period["start"], "end": period["end"]},
            )
            columns = list(result.keys())
            return [dict(zip(columns, row, strict=False)) for row in result.fetchall()]
