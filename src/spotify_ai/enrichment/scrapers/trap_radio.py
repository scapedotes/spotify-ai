"""Trap radio playlist scraper.

Fetches a configured trap radio playlist URL and extracts artist names
to cross-reference against the local artist database.
"""

import logging
import re
from typing import Any

import httpx

from spotify_ai.enrichment.scrapers.base import BaseScraper, ScraperResult

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Common HTML patterns for playlist entries.
# Pattern 1: "Artist - Track" or "Artist - Track" in text nodes.
_PLAYLIST_ENTRY_RE = re.compile(
    r"([A-Za-z0-9&.'À-ɏ]+(?: [A-Za-z0-9&.'À-ɏ]+){0,4})"
    r"\s*[\u2013\u2014-]\s*"
    r"([A-Za-z0-9&.'À-ɏ ]+)?",
)

# Look for common CSS class patterns in trap radio sites.
_ARTIST_SPAN_RE = re.compile(
    r'<(?:span|div|td)[^>]*class="[^"]*(?:artist|singer|performer)[^"]*"[^>]*>'
    r"\s*(.*?)\s*</(?:span|div|td)>",
    re.IGNORECASE | re.DOTALL,
)

_TRACK_ROW_RE = re.compile(
    r'<(?:tr|div)[^>]*class="[^"]*(?:track|song|row|entry)[^"]*"[^>]*>'
    r"(.*?)</(?:tr|div)>",
    re.IGNORECASE | re.DOTALL,
)

# Cleanup: strip leftover HTML tags.
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _extract_artist_from_line(line: str) -> str | None:
    """Attempt to extract an artist name from a text line.

    Tries heuristic patterns in order:
    1. ``"Artist - Track"`` split
    2. Leading text before ``:`` or ``|``
    3. The whole string if it looks like a proper name.
    """
    line = line.strip()
    if not line:
        return None

    # Match "Artist - Track" or "Artist - Track".
    match = _PLAYLIST_ENTRY_RE.match(line)
    if match:
        return match.group(1).strip()

    # Leading text before ":" or "|".
    for delim in (":", "|"):
        if delim in line:
            parts = [p.strip() for p in line.split(delim, 1)]
            if len(parts) == 2 and parts[0]:
                return parts[0]

    return None


def _extract_artists_from_html(html: str) -> list[str]:
    """Parse artist names from trap radio HTML content.

    Uses multiple extraction strategies and returns deduplicated results.
    """
    found: list[str] = []

    # Strategy 1: Look for spans/divs with artist-like class names.
    for match in _ARTIST_SPAN_RE.finditer(html):
        raw = _HTML_TAG_RE.sub("", match.group(1)).strip()
        if raw:
            found.append(raw)

    # Strategy 2: Look in track row containers.
    for row_match in _TRACK_ROW_RE.finditer(html):
        row_html = row_match.group(1)
        # Within each row, try to find artist-like spans.
        for span_match in re.finditer(
            r'<(?:span|td)[^>]*class="[^"]*(?:artist|performer|name)[^"]*"[^>]*>(.*?)</(?:span|td)>',
            row_html,
            re.IGNORECASE | re.DOTALL,
        ):
            raw = _HTML_TAG_RE.sub("", span_match.group(1)).strip()
            if raw:
                found.append(raw)

    # Strategy 3: Fall back to text lines that look like "Artist - Track".
    if not found:
        for line in html.split("\n"):
            extracted = _extract_artist_from_line(line)
            if extracted:
                found.append(extracted)

    # Deduplicate (case-insensitive).
    seen: set[str] = set()
    deduped: list[str] = []
    for name in found:
        key = name.strip().lower()
        if key and key not in seen:
            seen.add(key)
            deduped.append(name.strip())

    return deduped


# ---------------------------------------------------------------------------
# Scraper
# ---------------------------------------------------------------------------


class TrapRadioScraper(BaseScraper):
    """Scrape trap radio playlists for artist references.

    Usage::

        scraper = TrapRadioScraper()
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
            source_type="trap_radio",
        )
        self._url: str = self.settings.scraper_trap_radio_url
        self._lookback_days: int = self.settings.scraper_days_lookback

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def run(
        self,
        session: Any = None,
        limit: int = 100,
    ) -> ScraperResult:
        """Fetch the trap radio playlist page and store artist references.

        Args:
            session: Active async SQLAlchemy session.
            limit: Maximum artist names to check against the database.

        Returns:
            A ``ScraperResult`` with action counts.
        """
        result = ScraperResult()

        if not self._url:
            logger.info("No trap radio URL configured — skipping")
            return result

        html = await self._fetch_page()
        if not html:
            return result

        candidates = _extract_artists_from_html(html)
        if not candidates:
            logger.info("No artist candidates found on trap radio page")
            return result

        # Check each candidate against the database.
        for candidate in candidates:
            try:
                if candidate.lower() in ("ad", "promo", "sponsored", ""):
                    continue

                matched = await self.artist_exists(session, candidate)
                if matched:
                    stored = await self.store_reference(
                        session=session,
                        artist_name=candidate,
                        source_url=self._url,
                        reference_text=f"Mentioned in trap radio playlist: {candidate}",
                    )
                    if stored:
                        result.references_found += 1
                        result.references_stored += 1
                        result.details.append(
                            {
                                "artist_name": candidate,
                                "source_type": self.source_type,
                                "source_url": self._url,
                            }
                        )
                        logger.info("Trap radio reference stored for %s", candidate)
                else:
                    result.artists_checked += 1
            except Exception:
                logger.exception("Error checking artist %s in DB", candidate)
                result.errors += 1

        await session.commit()
        return result

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    async def _fetch_page(self) -> str | None:
        """Fetch the trap radio page HTML."""
        client = await self._client()
        try:
            resp = await client.get(self._url, follow_redirects=True)
            resp.raise_for_status()
        except httpx.HTTPError:
            logger.exception("Failed to fetch trap radio page: %s", self._url)
            return None

        return resp.text
