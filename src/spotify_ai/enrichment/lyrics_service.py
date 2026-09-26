"""Lyrics enrichment with LLM + fallback sentiment.

Flow per track:
  1. Fetch lyrics — Genius (needs an API key) when configured, otherwise the
     keyless lyrics.ovh endpoint, so sentiment still lands without a paid key
  2. Classify sentiment via LLMClient.invoke()
  3. If the LLM fails or is unparseable, chain VADER -> TextBlob -> 0.0
  4. Return (sentiment_score, lyrics_text)
"""

import logging
import re
from typing import Any
from urllib.parse import quote

import httpx

from spotify_ai.ai.client import LLMClient, build_background_client
from spotify_ai.config.settings import Settings
from spotify_ai.enrichment.sentiment_fallback import compute_sentiment_fallback

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_GENIUS_API_BASE = "https://api.genius.com"
_GENIUS_SEARCH_URL = f"{_GENIUS_API_BASE}/search"
_GENIUS_SONG_URL = f"{_GENIUS_API_BASE}/songs"
_GENIUS_WEB_BASE = "https://genius.com"
#: Keyless fallback source — no account, no token, plain JSON.
_LYRICS_OVH_URL = "https://api.lyrics.ovh/v1/{artist}/{title}"

_SENTIMENT_SYSTEM_PROMPT = (
    "You are a lyric sentiment classifier. "
    "Analyze the following song lyrics and respond with ONLY a single float "
    "between -1.0 (very negative/angry/sad) and 1.0 (very positive/joyful/uplifting). "
    "Do not include any other text, explanation, or formatting."
)


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


class LyricsService:
    """Fetch lyrics via Genius and classify sentiment via LLM."""

    def __init__(
        self,
        settings: Settings | None = None,
        http_client: httpx.AsyncClient | None = None,
        llm: LLMClient | None = None,
    ) -> None:
        """Initialize the lyrics service.

        Args:
            settings: App settings (defaults to ``Settings()``).
            http_client: Optional shared httpx client.
            llm: Optional LLM client (defaults to ``LLMClient()``).
        """
        self.settings = settings or Settings()
        self._http_client = http_client
        self._llm = llm or build_background_client()

    # ── Internal: HTTP client ─────────────────────────────────────────────

    async def _client(self) -> httpx.AsyncClient:
        """Return a reusable ``httpx.AsyncClient``."""
        if self._http_client is None or self._http_client.is_closed:
            self._http_client = httpx.AsyncClient(timeout=httpx.Timeout(30.0))
        return self._http_client

    # ── Public API ────────────────────────────────────────────────────────

    async def enrich_track(
        self,
        track_id: int,
        track_name: str,
        artist_name: str,
    ) -> tuple[float | None, str | None]:
        """Search Genius for *track_name* by *artist_name* and classify sentiment.

        Returns:
            ``(sentiment_score, lyrics_text)`` or ``(None, None)`` if no
            lyrics were found.
        """
        lyrics = await self._fetch_lyrics(track_name, artist_name)
        if not lyrics:
            logger.info("No lyrics found for %s - %s", artist_name, track_name)
            return None, None

        score = await self._classify_sentiment(lyrics)
        return score, lyrics

    async def _fetch_lyrics(self, track_name: str, artist_name: str) -> str | None:
        """Return lyrics text from the best source available.

        Genius needs an API key; when none is configured — or it finds nothing —
        the keyless provider is tried, so lyric sentiment still lands for tracks
        the paid source cannot cover.
        """
        if self.settings.genius_api_key:
            song_id, lyrics_url = await self._search(track_name, artist_name)
            if song_id:
                lyrics = await self._scrape_lyrics(lyrics_url)
                if lyrics:
                    return lyrics
            else:
                logger.info("No Genius result for %s - %s", artist_name, track_name)
        return await self._fetch_keyless_lyrics(track_name, artist_name)

    async def _fetch_keyless_lyrics(
        self, track_name: str, artist_name: str
    ) -> str | None:
        """Fetch lyrics from the keyless provider, or None when it has none."""
        client = await self._client()
        url = _LYRICS_OVH_URL.format(
            artist=quote(artist_name), title=quote(track_name)
        )
        try:
            resp = await client.get(url, headers={"Accept": "application/json"})
            if resp.status_code == 404:
                return None
            resp.raise_for_status()
            payload: dict[str, Any] = resp.json()
        except (httpx.HTTPError, ValueError):
            logger.info(
                "Keyless lyrics lookup failed for %s - %s", artist_name, track_name
            )
            return None
        lyrics = (payload.get("lyrics") or "").strip()
        return lyrics or None

    # ── Genius Search ────────────────────────────────────────────────────

    async def _search(
        self, track_name: str, artist_name: str
    ) -> tuple[int | None, str | None]:
        """Search Genius for the track and return ``(song_id, lyrics_page_url)``."""
        client = await self._client()
        headers = (
            {"Authorization": f"Bearer {self.settings.genius_api_key}"}
            if self.settings.genius_api_key
            else {}
        )

        try:
            resp = await client.get(
                _GENIUS_SEARCH_URL,
                params={"q": f"{track_name} {artist_name}"},
                headers=headers,
            )
            resp.raise_for_status()
        except httpx.HTTPError:
            logger.exception(
                "Genius search failed for %s - %s", artist_name, track_name
            )
            return None, None

        data: dict[str, Any] = resp.json()
        hits = data.get("response", {}).get("hits", [])
        if not hits:
            return None, None

        result = hits[0].get("result", {})
        song_id: int | None = result.get("id")
        url: str | None = result.get("url")
        return song_id, url

    # ── Scraping ──────────────────────────────────────────────────────────

    async def _scrape_lyrics(self, url: str) -> str | None:
        """Fetch the Genius lyrics page and extract lyrics text."""
        if not url:
            return None

        client = await self._client()
        try:
            resp = await client.get(url, follow_redirects=True)
            resp.raise_for_status()
        except httpx.HTTPError:
            logger.exception("Failed to scrape lyrics page: %s", url)
            return None

        lyrics = _extract_lyrics_from_html(resp.text)
        return lyrics.strip() if lyrics else None

    # ── Sentiment Classification ─────────────────────────────────────────

    async def _classify_sentiment(self, lyrics: str) -> float:
        """Classify sentiment via LLM with NLP-independent fallback chain.

        Tries Claude first, then falls back to VADER -> TextBlob -> 0.0
        (neutral default) when the LLM is unavailable or returns an
        unparseable response.
        """
        truncated = lyrics[:4000]  # keep prompt short

        try:
            text = await self._llm.invoke(
                system_prompt=_SENTIMENT_SYSTEM_PROMPT,
                messages=[
                    {"role": "user", "content": f"Lyrics:\n{truncated}"},
                ],
                max_tokens=64,
                temperature=0.0,
            )
        except Exception:
            logger.exception("LLM sentiment failed, using fallback")
        else:
            score = _parse_float(text)
            if score is not None:
                return score
            logger.warning("LLM returned unparseable sentiment, using fallback")

        score, source = compute_sentiment_fallback(lyrics)
        logger.info("Fallback sentiment via %s: %.4f", source, score)
        return score


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_LYRICS_CONTAINER_RE = re.compile(
    r"<div[^>]*data-lyrics-container[^>]*true[^>]*>(.*?)</div>",
    re.DOTALL | re.IGNORECASE,
)

_BR_TAG_RE = re.compile(r"<br\s*/?>", re.DOTALL | re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _extract_lyrics_from_html(html: str) -> str:
    """Extract lyrics text from a Genius lyrics page HTML dump."""
    containers = _LYRICS_CONTAINER_RE.findall(html)
    if not containers:
        return ""

    parts: list[str] = []
    for container in containers:
        text = _BR_TAG_RE.sub("\n", container)
        text = _HTML_TAG_RE.sub("", text)
        text = text.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
        text = text.replace("&quot;", '"').replace("&#x27;", "'")
        parts.append(text.strip())

    return "\n\n".join(parts)


def _parse_float(text: str) -> float | None:
    """Extract the first float from *text*, or return None."""
    text = text.strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        # Try to find a float pattern in the text
        match = re.search(r"-?\d+\.?\d*", text)
        if match:
            try:
                val = float(match.group())
                if -1.0 <= val <= 1.0:
                    return val
            except ValueError:
                pass
        return None
