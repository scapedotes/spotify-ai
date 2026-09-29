"""Base class and data types for external cultural reference scrapers.

All scrapers inherit :class:`BaseScraper` which provides shared helpers
for querying artists from the database, storing deduplicated references,
and managing an ``httpx.AsyncClient``.
"""

import logging
from dataclasses import dataclass, field
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.config.settings import Settings

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Result type
# ---------------------------------------------------------------------------


@dataclass
class ScraperResult:
    """Aggregated result across one or more scrapers."""

    artists_checked: int = 0
    references_found: int = 0
    references_stored: int = 0
    errors: int = 0
    details: list[dict[str, Any]] = field(default_factory=list)

    def merge(self, other: ScraperResult) -> None:
        """Accumulate another ``ScraperResult`` into this one."""
        self.artists_checked += other.artists_checked
        self.references_found += other.references_found
        self.references_stored += other.references_stored
        self.errors += other.errors
        self.details.extend(other.details)


# ---------------------------------------------------------------------------
# Base scraper
# ---------------------------------------------------------------------------


class BaseScraper:
    """Shared foundation for external cultural reference scrapers.

    Subclasses must override :meth:`run` to implement source-specific
    fetching and parsing logic.
    """

    def __init__(
        self,
        settings: Settings | None = None,
        http_client: httpx.AsyncClient | None = None,
        source_type: str = "unknown",
    ) -> None:
        self.settings = settings or Settings()
        self._http_client = http_client
        self.source_type = source_type

    # -- HTTP client -------------------------------------------------------

    async def _client(self) -> httpx.AsyncClient:
        """Return a reusable ``httpx.AsyncClient`` (lazy-created)."""
        if self._http_client is None or self._http_client.is_closed:
            self._http_client = httpx.AsyncClient(timeout=httpx.Timeout(30.0))
        return self._http_client

    # -- DB helpers --------------------------------------------------------

    async def get_artist_names(
        self,
        session: AsyncSession,
        limit: int = 1000,
    ) -> list[str]:
        """Return distinct, non-null artist names from the tracks table.

        Args:
            session: Active async SQLAlchemy session.
            limit: Maximum number of artist names to return.

        Returns:
            Sorted list of distinct artist names.
        """
        result = await session.execute(
            text("""
                SELECT DISTINCT COALESCE(a.name, '(unknown)') AS artist_name
                FROM tracks t
                LEFT JOIN artists a ON a.id = t.artist_id
                WHERE a.name IS NOT NULL
                  AND a.name != '(unknown)'
                ORDER BY artist_name
                LIMIT :limit
            """).bindparams(limit=limit),
        )
        return [row[0] for row in result.fetchall()]

    async def artist_exists(
        self,
        session: AsyncSession,
        name: str,
    ) -> bool:
        """Return True if *name* exists (case-insensitive) in the artists table."""
        result = await session.execute(
            text("""
                SELECT 1 FROM artists
                WHERE LOWER(name) = LOWER(:name)
                LIMIT 1
            """),
            {"name": name},
        )
        return result.fetchone() is not None

    async def store_reference(
        self,
        session: AsyncSession,
        artist_name: str,
        source_url: str | None = None,
        reference_text: str | None = None,
    ) -> bool:
        """Insert a reference into ``cultural_references``.

        Args:
            session: Active async SQLAlchemy session.
            artist_name: The matched artist name.
            source_url: Optional URL pointing at the source.
            reference_text: Optional excerpt or summary.

        Returns:
            True if a new row was inserted; False if the reference already
            existed (deduplicated by artist + source_type + source_url).
        """
        if source_url:
            result = await session.execute(
                text("""
                    SELECT id FROM cultural_references
                    WHERE artist_name = :artist_name
                      AND source_type = :source_type
                      AND source_url = :source_url
                      AND active = TRUE
                    LIMIT 1
                """),
                {
                    "artist_name": artist_name,
                    "source_type": self.source_type,
                    "source_url": source_url,
                },
            )
            if result.fetchone() is not None:
                return False

        await session.execute(
            text("""
                INSERT INTO cultural_references
                    (artist_name, source_type, source_url, reference_text, active)
                VALUES (:artist_name, :source_type, :source_url, :reference_text, TRUE)
            """),
            {
                "artist_name": artist_name,
                "source_type": self.source_type,
                "source_url": source_url,
                "reference_text": reference_text,
            },
        )
        return True

    # -- Subclass hook -----------------------------------------------------

    async def run(
        self,
        session: AsyncSession,
        limit: int = 100,
    ) -> ScraperResult:
        """Fetch external content, find artist matches, and store references.

        Args:
            session: Active async SQLAlchemy session.
            limit: Maximum number of source items / artist names to check.

        Returns:
            A ``ScraperResult`` with action counts.
        """
        raise NotImplementedError
