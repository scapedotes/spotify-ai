"""Pitchfork album review RSS scraper.

Fetches the Pitchfork ``/rss/reviews/albums/`` feed and cross-references
reviewed artist names against the local artist database, storing matches
in the ``cultural_references`` table.
"""

import logging
import re
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from typing import Any

import httpx

from spotify_ai.enrichment.scrapers.base import BaseScraper, ScraperResult

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_RSS_NAMESPACES = {
    "content": "http://purl.org/rss/1.0/modules/content/",
    "dc": "http://purl.org/dc/elements/1.1/",
}

# Common review title patterns:
#   "Artist Name: Album Title"
#   "Artist Name / Album Title"
#   "Artist Name - Album Title"
_TITLE_ARTIST_RE = re.compile(r"^(.+?)\s*[:/\u2013\u2014]\s*.+", re.UNICODE)


def _extract_artist_from_title(title: str) -> str | None:
    """Parse the artist name from a Pitchfork review title.

    Pitchfork review titles are usually formatted as
    ``"Artist: Album"`` or ``"Artist - Album"``.
    """
    match = _TITLE_ARTIST_RE.match(title.strip())
    if match:
        return match.group(1).strip()
    return None


def _parse_datetime(date_str: str | None) -> datetime | None:
    """Parse an RFC 822 / RFC 2822 datetime string."""
    if not date_str:
        return None
    try:
        return datetime.strptime(date_str, "%a, %d %b %Y %H:%M:%S %z")
    except ValueError:
        try:
            return datetime.strptime(date_str, "%Y-%m-%dT%H:%M:%S%z")
        except ValueError:
            return None


# ---------------------------------------------------------------------------
# Scraper
# ---------------------------------------------------------------------------


class PitchforkScraper(BaseScraper):
    """Scrape Pitchfork album review RSS for cultural references.

    Usage::

        scraper = PitchforkScraper()
        result = await scraper.run(session, limit=50)
    """

    def __init__(
        self,
        settings: Any = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__(
            settings=settings,
            http_client=http_client,
            source_type="pitchfork",
        )
        self._feed_url: str = self.settings.scraper_pitchfork_feed_url
        self._lookback_days: int = self.settings.scraper_days_lookback

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def run(
        self,
        session: Any = None,
        limit: int = 100,
    ) -> ScraperResult:
        """Fetch the Pitchfork RSS feed, parse reviews, and store references.

        Args:
            session: Active async SQLAlchemy session.
            limit: Maximum number of RSS items to process.

        Returns:
            A ``ScraperResult`` with action counts.
        """
        result = ScraperResult()
        items = await self._fetch_feed(limit)

        for item in items:
            try:
                row = await self._process_item(session, item, result)
                if row:
                    result.references_stored += row
            except Exception:
                logger.exception(
                    "Error processing Pitchfork item: %s", item.get("title", "?")
                )
                result.errors += 1

        await session.commit()
        return result

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    async def _fetch_feed(self, limit: int) -> list[dict[str, Any]]:
        """Fetch and parse the Pitchfork RSS feed.

        Returns a list of item dicts with keys: title, link, pubDate.
        """
        client = await self._client()
        try:
            resp = await client.get(self._feed_url, follow_redirects=True)
            resp.raise_for_status()
        except httpx.HTTPError:
            logger.exception("Failed to fetch Pitchfork RSS feed: %s", self._feed_url)
            return []

        return self._parse_rss(resp.text, limit)

    def _parse_rss(self, raw_xml: str, limit: int) -> list[dict[str, Any]]:
        """Parse RSS XML into a list of item dicts."""
        try:
            root = ET.fromstring(raw_xml)
        except ET.ParseError:
            logger.exception("Failed to parse Pitchfork RSS XML")
            return []

        items: list[dict[str, Any]] = []
        for item_elem in root.iter("item"):
            if len(items) >= limit:
                break

            title_el = item_elem.find("title")
            link_el = item_elem.find("link")
            pubdate_el = item_elem.find("pubDate")

            title = title_el.text if title_el is not None and title_el.text else ""
            link = link_el.text if link_el is not None and link_el.text else None
            pubdate = (
                pubdate_el.text if pubdate_el is not None and pubdate_el.text else None
            )

            item: dict[str, Any] = {
                "title": title,
                "link": link,
                "pubDate": pubdate,
            }
            items.append(item)

        return items

    async def _process_item(
        self,
        session: Any,
        item: dict[str, Any],
        result: ScraperResult,
    ) -> int:
        """Process a single RSS item.

        Returns 1 if a reference was stored, 0 otherwise.
        """
        title = item.get("title", "")
        if not title:
            return 0

        # Parse the artist name from the review title.
        artist = _extract_artist_from_title(title)
        if not artist:
            logger.debug("Could not extract artist from title: %s", title)
            return 0

        # Check whether this artist is in our database.
        if not await self.artist_exists(session, artist):
            return 0

        # Build reference text from the title.
        link = item.get("link")
        pubdate = item.get("pubDate", "")
        reference_text = title

        # Enforce lookback window.
        parsed_date = _parse_datetime(pubdate)
        if parsed_date is not None:
            age_days = (datetime.now(UTC) - parsed_date).days
            if age_days > self._lookback_days:
                return 0

        # Store.
        stored = await self.store_reference(
            session=session,
            artist_name=artist,
            source_url=link,
            reference_text=reference_text,
        )
        if stored:
            result.references_found += 1
            result.details.append(
                {
                    "artist_name": artist,
                    "source_type": self.source_type,
                    "source_url": link,
                    "reference_text": reference_text,
                }
            )
            logger.info("Pitchfork reference stored for %s: %s", artist, title)
            return 1

        return 0
