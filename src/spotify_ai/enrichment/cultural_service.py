"""Cultural enrichment via NewsAPI, Discogs, and podcast RSS.

Fetches external cultural references for artists and returns tag strings
like ``["news_highlight"]`` that can be stored in
``tracks.cultural_relevance_tags``.
"""

import logging
from typing import Any

import httpx

from spotify_ai.config.settings import Settings

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_NEWSAPI_BASE = "https://newsapi.org/v2"
_NEWSAPI_EVERYTHING = f"{_NEWSAPI_BASE}/everything"

_DISCOGS_SEARCH_URL = "https://api.discogs.com/database/search"

# Tag prefixes
_TAG_NEWS = "news_highlight"
_TAG_DISCOGS = "discogs_featured"


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


class CulturalService:
    """Query external APIs for cultural references about an artist."""

    def __init__(
        self,
        settings: Settings | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        """Initialize.

        Args:
            settings: App settings (defaults to ``Settings()``).
            http_client: Optional shared httpx client.
        """
        self.settings = settings or Settings()
        self._http_client = http_client

    async def _client(self) -> httpx.AsyncClient:
        """Return a reusable client."""
        if self._http_client is None or self._http_client.is_closed:
            self._http_client = httpx.AsyncClient(timeout=httpx.Timeout(30.0))
        return self._http_client

    async def enrich_artist(self, artist_name: str) -> list[str]:
        """Return list of tag strings like ``["news_highlight"]`` for an artist."""
        tags: list[str] = []

        news_tags = await self._query_newsapi(artist_name)
        tags.extend(news_tags)

        discogs_tags = await self._query_discogs(artist_name)
        tags.extend(discogs_tags)

        return tags

    # ── NewsAPI ──────────────────────────────────────────────────────────────

    async def _query_newsapi(self, artist_name: str) -> list[str]:
        """Search NewsAPI for recent articles referencing the artist."""
        if not self.settings.newsapi_api_key:
            return []

        client = await self._client()
        try:
            resp = await client.get(
                _NEWSAPI_EVERYTHING,
                params={
                    "q": artist_name,
                    "language": "en",
                    "pageSize": 3,
                    "sortBy": "relevancy",
                },
                headers={"X-Api-Key": self.settings.newsapi_api_key},
            )
            resp.raise_for_status()
        except httpx.HTTPError:
            logger.exception("NewsAPI query failed for %s", artist_name)
            return []

        data: dict[str, Any] = resp.json()
        if data.get("status") != "ok":
            logger.warning(
                "NewsAPI error for %s: %s", artist_name, data.get("message", "unknown")
            )
            return []

        articles = data.get("articles", [])
        if articles:
            return [_TAG_NEWS]
        return []

    # ── Discogs ──────────────────────────────────────────────────────────────

    async def _query_discogs(self, artist_name: str) -> list[str]:
        """Search Discogs for the artist to gauge cultural prominence."""
        client = await self._client()
        try:
            resp = await client.get(
                _DISCOGS_SEARCH_URL,
                params={"q": artist_name, "type": "artist", "per_page": 3},
                headers={
                    "User-Agent": "SpotifyAI/1.0",
                },
            )
            resp.raise_for_status()
        except httpx.HTTPError:
            logger.exception("Discogs query failed for %s", artist_name)
            return []

        data: dict[str, Any] = resp.json()
        results = data.get("results", [])
        if results:
            return [_TAG_DISCOGS]
        return []
