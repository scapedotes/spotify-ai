"""Handler for artist and track search queries against the database."""

from typing import Any

from sqlalchemy import text

from spotify_ai.ai.client import LLMClient
from spotify_ai.ai.handlers import HandlerBase, HandlerResult, Intent
from spotify_ai.db.session import async_session_factory


def normalize_quotes(text_val: str) -> str:
    """Normalize typographic quotes and apostrophes (`'`, `’`, `"`, `` ` ``, `‘`, `“`, `”`) to standard ASCII."""
    if not text_val:
        return ""
    table = str.maketrans(
        {
            "’": "'",
            "‘": "'",
            "`": "'",
            "“": '"',
            "”": '"',
            "′": "'",
            "´": "'",
        }
    )
    return text_val.translate(table)


def strip_quotes(text_val: str) -> str:
    """Strip quotes and apostrophes for fuzzy ILIKE matching."""
    if not text_val:
        return ""
    normalized = normalize_quotes(text_val)
    for ch in ("'", '"', "`", "′", "´"):
        normalized = normalized.replace(ch, "")
    return " ".join(normalized.split()).lower()


class ArtistSearchHandler(HandlerBase):
    """Handle artist, album, and track database search queries.

    Searches the ``artists`` and ``tracks`` tables using ILIKE patterns with
    quote normalization and simultaneous track+artist matching.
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
        """Search artists table by name with quote normalization."""
        norm = normalize_quotes(query).strip()
        stripped = strip_quotes(query)
        sql = """
            SELECT id, name, spotify_uri
            FROM artists
            WHERE name ILIKE :pattern
               OR REPLACE(REPLACE(REPLACE(REPLACE(name, '''', ''), '’', ''), '`', ''), '"', '') ILIKE :stripped
            LIMIT :lim
        """
        async with async_session_factory() as session:
            result = await session.execute(
                text(sql),
                {"pattern": f"%{norm}%", "stripped": f"%{stripped}%", "lim": limit},
            )
            columns = list(result.keys())
            return [dict(zip(columns, row, strict=False)) for row in result.fetchall()]

    async def _search_tracks(self, query: str, limit: int) -> list[dict[str, Any]]:
        """Search tracks table by name, joining artist name, searching both simultaneously."""
        norm = normalize_quotes(query).strip()
        stripped = strip_quotes(query)

        # Check for "track by artist" structure
        if " by " in norm.lower():
            parts = norm.split(" by ", 1)
            t_part = parts[0].strip()
            a_part = parts[1].strip()
            sql_by = """
                SELECT t.id, t.name, a.name AS artist_name, t.spotify_uri
                FROM tracks t
                JOIN artists a ON a.id = t.artist_id
                WHERE (t.name ILIKE :t_pattern OR REPLACE(REPLACE(REPLACE(REPLACE(t.name, '''', ''), '’', ''), '`', ''), '"', '') ILIKE :t_stripped)
                  AND (a.name ILIKE :a_pattern OR REPLACE(REPLACE(REPLACE(REPLACE(a.name, '''', ''), '’', ''), '`', ''), '"', '') ILIKE :a_stripped)
                ORDER BY t.name
                LIMIT :lim
            """
            async with async_session_factory() as session:
                res_by = await session.execute(
                    text(sql_by),
                    {
                        "t_pattern": f"%{t_part}%",
                        "t_stripped": f"%{strip_quotes(t_part)}%",
                        "a_pattern": f"%{a_part}%",
                        "a_stripped": f"%{strip_quotes(a_part)}%",
                        "lim": limit,
                    },
                )
                cols_by = list(res_by.keys())
                rows_by = [
                    dict(zip(cols_by, r, strict=False)) for r in res_by.fetchall()
                ]
                if rows_by:
                    return rows_by

        sql = """
            SELECT t.id, t.name, a.name AS artist_name, t.spotify_uri
            FROM tracks t
            JOIN artists a ON a.id = t.artist_id
            WHERE t.name ILIKE :pattern
               OR a.name ILIKE :pattern
               OR REPLACE(REPLACE(REPLACE(REPLACE(t.name, '''', ''), '’', ''), '`', ''), '"', '') ILIKE :stripped
               OR REPLACE(REPLACE(REPLACE(REPLACE(a.name, '''', ''), '’', ''), '`', ''), '"', '') ILIKE :stripped
            ORDER BY
                CASE WHEN t.name ILIKE :pattern THEN 0 ELSE 1 END,
                t.name
            LIMIT :lim
        """
        async with async_session_factory() as session:
            result = await session.execute(
                text(sql),
                {"pattern": f"%{norm}%", "stripped": f"%{stripped}%", "lim": limit},
            )
            columns = list(result.keys())
            return [dict(zip(columns, row, strict=False)) for row in result.fetchall()]
