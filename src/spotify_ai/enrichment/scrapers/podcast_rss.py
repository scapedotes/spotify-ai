"""Podcast RSS feed scraper.

Fetches configured RSS feed URLs, parses episode entries, and cross-references
episode titles and descriptions against the local artist database.
"""

import logging
import xml.etree.ElementTree as ET
from typing import Any

import httpx

from spotify_ai.enrichment.scrapers.base import BaseScraper, ScraperResult

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Characters commonly used as delimiters between artist and track in
# episode titles (e.g. "Artist - Track" or "Artist: Track").
_ARTIST_DELIMITERS: tuple[str, ...] = (
    " - ",
    " \u2013 ",
    " \u2014 ",
    ": ",
    " / ",
    " | ",
)


def _extract_artists_from_text(
    text: str,
    known_artists: set[str],
) -> list[str]:
    """Find known artists mentioned in *text*.

    Args:
        text: Episode title or description to scan.
        known_artists: Set of lowercased artist names to match against.

    Returns:
        A list of matched artist names (original casing).
    """
    if not text:
        return []

    lower_text = text.lower()
    return [artist for artist in known_artists if artist.lower() in lower_text]


# ---------------------------------------------------------------------------
# Scraper
# ---------------------------------------------------------------------------


class PodcastRssScraper(BaseScraper):
    """Parse podcast RSS feeds for artist mentions.

    Usage::

        scraper = PodcastRssScraper()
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
            source_type="podcast",
        )
        raw_feed_urls: str = self.settings.scraper_podcast_feed_urls
        self._feed_urls: list[str] = (
            [u.strip() for u in raw_feed_urls.split(",") if u.strip()]
            if raw_feed_urls
            else []
        )
        self._lookback_days: int = self.settings.scraper_days_lookback

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def run(
        self,
        session: Any = None,
        limit: int = 100,
    ) -> ScraperResult:
        """Fetch each configured podcast RSS feed and store artist references.

        Args:
            session: Active async SQLAlchemy session.
            limit: Maximum items (episodes) to process per feed.

        Returns:
            A ``ScraperResult`` with action counts.
        """
        result = ScraperResult()
        if not self._feed_urls:
            logger.info("No podcast RSS feeds configured — skipping")
            return result

        # Fetch known artists once per run.
        known_artists = await self.get_artist_names(session, limit=limit)
        known_set: set[str] = set(known_artists)
        result.artists_checked = len(known_artists)

        for feed_url in self._feed_urls:
            items = await self._fetch_feed(feed_url, limit)
            if not items:
                continue

            for item in items:
                try:
                    stored = await self._process_item(session, item, known_set)
                    if stored:
                        result.references_stored += stored
                except Exception:
                    logger.exception(
                        "Error processing podcast item from %s: %s",
                        feed_url,
                        item.get("title", "?"),
                    )
                    result.errors += 1

        await session.commit()
        return result

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    async def _fetch_feed(self, feed_url: str, limit: int) -> list[dict[str, Any]]:
        """Fetch and parse a single RSS feed.

        Returns a list of item dicts with keys: title, description, link.
        """
        client = await self._client()
        try:
            resp = await client.get(feed_url, follow_redirects=True)
            resp.raise_for_status()
        except httpx.HTTPError:
            logger.exception("Failed to fetch podcast RSS feed: %s", feed_url)
            return []

        return self._parse_rss(resp.text, limit)

    def _parse_rss(self, raw_xml: str, limit: int) -> list[dict[str, Any]]:
        """Parse RSS XML into a list of item dicts."""
        try:
            root = ET.fromstring(raw_xml)
        except ET.ParseError:
            logger.exception("Failed to parse podcast RSS XML")
            return []

        items: list[dict[str, Any]] = []
        for item_elem in root.iter("item"):
            if len(items) >= limit:
                break

            title_el = item_elem.find("title")
            desc_el = item_elem.find("description")
            link_el = item_elem.find("link")

            title = (
                title_el.text.strip() if title_el is not None and title_el.text else ""
            )
            link = (
                link_el.text.strip() if link_el is not None and link_el.text else None
            )

            desc = ""
            if desc_el is not None and desc_el.text:
                # Strip HTML tags from description for cleaner matching.
                import re

                raw = desc_el.text
                desc = re.sub(r"<[^>]+>", " ", raw).strip()

            items.append(
                {
                    "title": title,
                    "description": desc,
                    "link": link,
                }
            )

        return items

    async def _process_item(
        self,
        session: Any,
        item: dict[str, Any],
        known_artists: set[str],
    ) -> int:
        """Check an episode for artist mentions and store references.

        Returns the number of references stored (0 or 1).
        """
        title = item.get("title", "")
        description = item.get("description", "")
        link = item.get("link")

        # Combine fields for matching.
        combined = f"{title} {description}"
        matched = _extract_artists_from_text(combined, known_artists)

        if not matched:
            return 0

        # Store one reference per artist.
        stored_count = 0
        for artist in matched:
            stored = await self.store_reference(
                session=session,
                artist_name=artist,
                source_url=link,
                reference_text=title if title else description[:200],
            )
            if stored:
                stored_count += 1
                logger.info(
                    "Podcast reference stored for %s from %s",
                    artist,
                    link or "?",
                )

        return stored_count
