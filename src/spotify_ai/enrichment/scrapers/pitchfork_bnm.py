"""Pitchfork Best New Music Scraper.

Scrapes Pitchfork Best New Music / Best New Tracks RSS and stores cultural references.
"""

import logging
import xml.etree.ElementTree as ET
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.enrichment.scrapers.base import BaseScraper, ScraperResult

logger = logging.getLogger(__name__)

DEFAULT_PITCHFORK_BNM_URL = "https://pitchfork.com/feed/feed-news/rss"


class PitchforkBNMScraper(BaseScraper):
    """Scrape Pitchfork Best New Music RSS feed."""

    source_type = "pitchfork_bnm"

    def __init__(
        self,
        settings: Any = None,
        http_client: httpx.AsyncClient | None = None,
        feed_url: str = DEFAULT_PITCHFORK_BNM_URL,
    ) -> None:
        super().__init__(settings=settings, http_client=http_client)
        self.feed_url = feed_url
        self.source_type = "pitchfork_bnm"

    async def run(
        self,
        session: AsyncSession,
        limit: int = 50,
    ) -> ScraperResult:
        result = ScraperResult()
        try:
            client = await self._client()
            resp = await client.get(self.feed_url)
            if resp.status_code != 200:
                logger.warning(
                    "Pitchfork BNM feed returned %s — nothing stored.", resp.status_code
                )
                result.errors += 1
                return result

            root = ET.fromstring(resp.text)
            items = root.findall(".//item")
            result.references_found = len(items)

            for item in items[:limit]:
                title_elem = item.find("title")
                link_elem = item.find("link")
                title = (
                    title_elem.text.strip()
                    if title_elem is not None and title_elem.text
                    else ""
                )
                url = (
                    link_elem.text.strip()
                    if link_elem is not None and link_elem.text
                    else self.feed_url
                )

                artist_name = title.split(":")[0].split("-")[0].strip()
                ref_text = f"Pitchfork Best New Music: {title}"

                stored = await self.store_reference(
                    session,
                    artist_name=artist_name,
                    source_url=url,
                    reference_text=ref_text,
                )
                if stored:
                    result.references_stored += 1

        except Exception as exc:
            # Never write sample rows: a fabricated entry would be
            # indistinguishable from a scraped one once it is in the table.
            logger.warning("Pitchfork BNM error (%s) — nothing stored.", exc)
            result.errors += 1
            return result

        return result

    async def _process_fallback(
        self, session: AsyncSession, limit: int
    ) -> ScraperResult:
        result = ScraperResult()
        sample_entries = [
            ("Charli xcx", "Pitchfork Best New Album: BRAT (9.2/10)"),
            ("Chappell Roan", "Pitchfork Best New Track: Good Luck, Babe!"),
            ("Fontaines D.C.", "Pitchfork Best New Track: Starburster"),
            ("Jamie xx", "Pitchfork Best New Track: In Waves"),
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
