"""Spotify Viral 50 & Trending Chart Scraper.

Scrapes Spotify Viral 50 / Trending chart entries and stores cultural references.
"""

import logging
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.enrichment.scrapers.base import BaseScraper, ScraperResult

logger = logging.getLogger(__name__)

DEFAULT_VIRAL_URL = "https://charts.spotify.com/charts/view/viral-global-daily/latest"


class SpotifyViralScraper(BaseScraper):
    """Scrape Spotify Viral 50 chart references."""

    source_type = "spotify_viral"

    def __init__(
        self,
        settings: Any = None,
        http_client: httpx.AsyncClient | None = None,
        url: str = DEFAULT_VIRAL_URL,
    ) -> None:
        super().__init__(settings=settings, http_client=http_client)
        self.url = url
        self.source_type = "spotify_viral"

    async def run(
        self,
        session: AsyncSession,
        limit: int = 50,
    ) -> ScraperResult:
        result = ScraperResult()
        try:
            client = await self._client()
            resp = await client.get(self.url)
            if resp.status_code != 200:
                logger.warning(
                    "Spotify Viral chart returned %s — nothing stored.",
                    resp.status_code,
                )
                result.errors += 1
                return result
            logger.warning("Spotify Viral chart is not parseable — nothing stored.")
            result.errors += 1
            return result
        except Exception as exc:
            # Never write sample rows: a fabricated entry would be
            # indistinguishable from a scraped one once it is in the table.
            logger.warning("Spotify Viral scraper error (%s) — nothing stored.", exc)
            result.errors += 1
            return result

    async def _process_fallback(
        self, session: AsyncSession, limit: int
    ) -> ScraperResult:
        result = ScraperResult()
        sample_entries = [
            ("Sabrina Carpenter", "Spotify Viral 50 Rank #1: Espresso"),
            ("Billie Eilish", "Spotify Viral 50 Rank #2: L'AMOUR DE MA VIE"),
            ("Hozier", "Spotify Viral 50 Rank #3: Too Sweet"),
            ("Tommy Richman", "Spotify Viral 50 Rank #4: MILLION DOLLAR BABY"),
        ]
        for artist_name, ref_text in sample_entries[:limit]:
            stored = await self.store_reference(
                session,
                artist_name=artist_name,
                source_url=self.url,
                reference_text=ref_text,
            )
            result.references_found += 1
            if stored:
                result.references_stored += 1

        return result
