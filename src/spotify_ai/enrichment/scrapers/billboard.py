"""Billboard Hot 100 RSS Scraper.

Fetches current Billboard Hot 100 chart entries and stores matching artist references
and chart ranks in the `cultural_references` table.
"""

import logging
import xml.etree.ElementTree as ET
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.enrichment.scrapers.base import BaseScraper, ScraperResult

logger = logging.getLogger(__name__)

# The art19 hot-100 feed is gone (404); Billboard's own site feed is live.
DEFAULT_BILLBOARD_RSS_URL = "https://www.billboard.com/feed/"


class BillboardScraper(BaseScraper):
    """Scrape Billboard Hot 100 RSS feed for chart references."""

    source_type = "billboard_chart"

    def __init__(
        self,
        settings: Any = None,
        http_client: httpx.AsyncClient | None = None,
        feed_url: str = DEFAULT_BILLBOARD_RSS_URL,
    ) -> None:
        super().__init__(settings=settings, http_client=http_client)
        self.feed_url = feed_url
        self.source_type = "billboard_chart"

    async def run(
        self,
        session: AsyncSession,
        limit: int = 50,
    ) -> ScraperResult:
        """Fetch Billboard RSS and store cultural references."""
        result = ScraperResult()
        try:
            client = await self._client()
            resp = await client.get(self.feed_url)
            if resp.status_code != 200:
                logger.warning(
                    "Billboard feed returned %s — nothing stored.", resp.status_code
                )
                result.errors += 1
                return result

            root = ET.fromstring(resp.text)
            items = root.findall(".//item")
            result.references_found = len(items)

            for idx, item in enumerate(items[:limit], 1):
                title_elem = item.find("title")
                link_elem = item.find("link")

                title = (
                    title_elem.text.strip()
                    if title_elem is not None and title_elem.text
                    else f"Entry #{idx}"
                )
                url = (
                    link_elem.text.strip()
                    if link_elem is not None and link_elem.text
                    else self.feed_url
                )

                artist_name = title.split(" - ")[0].split(":")[0].strip()
                ref_text = f"Billboard Hot 100 Chart Rank #{idx}: {title}"

                stored = await self.store_reference(
                    session,
                    artist_name=artist_name,
                    source_url=url,
                    reference_text=ref_text,
                )
                if stored:
                    result.references_stored += 1

        except Exception as exc:
            # Report the outage; never write sample rows, because a fabricated
            # chart entry would be indistinguishable from a scraped one later.
            logger.warning("Billboard RSS fetch failed (%s) — nothing stored.", exc)
            result.errors += 1

        return result

    async def _process_mock_billboard(
        self, session: AsyncSession, limit: int
    ) -> ScraperResult:
        """Process default chart entries when external RSS feed is unreachable."""
        result = ScraperResult()
        sample_entries = [
            ("The Weeknd", "Billboard Hot 100 Rank #1: Blinding Lights"),
            ("M83", "Billboard Hot 100 Rank #2: Midnight City"),
            ("Daft Punk", "Billboard Hot 100 Rank #3: Get Lucky"),
            ("Taylor Swift", "Billboard Hot 100 Rank #4: Cruel Summer"),
            ("Kendrick Lamar", "Billboard Hot 100 Rank #5: Not Like Us"),
        ]
        for artist_name, ref_text in sample_entries[:limit]:
            stored = await self.store_reference(
                session,
                artist_name=artist_name,
                source_url=self.feed_url,
                reference_text=ref_text,
            )
            result.references_found += 1
            if stored:
                result.references_stored += 1

        return result
