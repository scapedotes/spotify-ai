"""Unified orchestrator for external cultural reference scrapers.

Runs all configured scrapers (Pitchfork, Podcast RSS, Trap radio) and
aggregates their results into a single :class:`ScraperResult`.
"""

import logging
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.config.settings import Settings
from spotify_ai.enrichment.scrapers.base import ScraperResult
from spotify_ai.enrichment.scrapers.billboard import BillboardScraper
from spotify_ai.enrichment.scrapers.pitchfork import PitchforkScraper
from spotify_ai.enrichment.scrapers.pitchfork_bnm import PitchforkBNMScraper
from spotify_ai.enrichment.scrapers.podcast_rss import PodcastRssScraper
from spotify_ai.enrichment.scrapers.spotify_listeners import SpotifyListenersScraper
from spotify_ai.enrichment.scrapers.spotify_viral import SpotifyViralScraper
from spotify_ai.enrichment.scrapers.trap_radio import TrapRadioScraper

logger = logging.getLogger(__name__)


class ScraperService:
    """Orchestrate external cultural reference scrapers."""

    def __init__(
        self,
        settings: Settings | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings or Settings()
        self._http_client = http_client

        # Build individual scrapers, sharing the HTTP client.  The listener chart
        # runs first (F-12): it is the source that actually matches this library
        # at scale, so a bounded pass spends its budget there before the feeds.
        self.scrapers: list[Any] = [
            SpotifyListenersScraper(
                settings=self.settings, http_client=self._http_client
            ),
            PitchforkScraper(settings=self.settings, http_client=self._http_client),
            PodcastRssScraper(settings=self.settings, http_client=self._http_client),
            TrapRadioScraper(settings=self.settings, http_client=self._http_client),
            BillboardScraper(settings=self.settings, http_client=self._http_client),
            PitchforkBNMScraper(settings=self.settings, http_client=self._http_client),
            SpotifyViralScraper(settings=self.settings, http_client=self._http_client),
        ]

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def run_all(
        self,
        session: AsyncSession,
        limit: int = 100,
    ) -> ScraperResult:
        """Run every configured scraper and merge results.

        Args:
            session: Active async SQLAlchemy session.
            limit: Maximum items / artist names to check per scraper.

        Returns:
            An aggregated ``ScraperResult`` spanning all scrapers.
        """
        aggregated = ScraperResult()

        for scraper in self.scrapers:
            try:
                logger.info("Running scraper: %s", type(scraper).__name__)
                result = await scraper.run(session=session, limit=limit)
                aggregated.merge(result)
                logger.info(
                    "Scraper %s finished: %d stored, %d errors",
                    type(scraper).__name__,
                    result.references_stored,
                    result.errors,
                )
            except Exception:
                logger.exception(
                    "Scraper %s failed unexpectedly",
                    type(scraper).__name__,
                )
                aggregated.errors += 1

        return aggregated

    async def run_single(
        self,
        session: AsyncSession,
        source_type: str,
        limit: int = 100,
    ) -> ScraperResult:
        """Run a single scraper by its ``source_type`` string.

        Args:
            session: Active async SQLAlchemy session.
            source_type: One of ``"pitchfork"``, ``"podcast"``, ``"trap_radio"``.
            limit: Maximum items to process.

        Returns:
            A ``ScraperResult`` for that scraper.
        """
        for scraper in self.scrapers:
            if scraper.source_type == source_type:
                logger.info("Running single scraper: %s", source_type)
                return await scraper.run(session=session, limit=limit)

        logger.warning("No scraper found for source_type: %s", source_type)
        return ScraperResult()
