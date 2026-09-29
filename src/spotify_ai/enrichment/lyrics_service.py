"""Lyrics enrichment with LLM + fallback sentiment (lyrics from LRCLIB, F-4).

Flow per track:
  1. Fetch the lyric — **LRCLIB**, the key-less provider the lyrics pane uses
     (roadmap F-4).  This module used to search the Genius API and scrape its
     HTML, then fell back to ``lyrics.ovh``; both are gone, and with them the
     ``GENIUS_API_KEY`` setting and the ``data-lyrics-container`` regex that
     KI-* recorded as fragile.  One provider, one shape: the client's
     ``User-Agent`` and its ``Retry-After`` handling are LRCLIB's terms and are
     asserted in ``tests/test_lyrics_lrclib.py``.
  2. Classify sentiment via LLMClient.invoke()
  3. If the LLM fails or is unparseable, chain VADER -> TextBlob -> 0.0
  4. Return (sentiment_score, lyrics_text)

The enrichment pass is also one of the two writers of the pane's cache: given a
session, the fetched lyric is written to ``lyrics.track_lyrics`` — provider and
``fetched_at`` included — so a track enriched here renders in the pane without a
second provider call.  Caching is optional because the CLI path may run without
a session; it is never faked.
"""

import logging
import re
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.ai.client import LLMClient, build_background_client
from spotify_ai.config.settings import Settings
from spotify_ai.db import lyrics_cache
from spotify_ai.enrichment.sentiment_fallback import compute_sentiment_fallback
from spotify_ai.lyrics.lrclib import STATUS_FOUND, LrclibClient, LrclibLookup
from spotify_ai.lyrics.pane import parse_synced

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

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
    """Fetch lyrics from LRCLIB (key-less) and classify sentiment via LLM."""

    def __init__(
        self,
        settings: Settings | None = None,
        http_client: httpx.AsyncClient | None = None,
        llm: LLMClient | None = None,
        client: LrclibClient | None = None,
    ) -> None:
        """Initialize the lyrics service.

        Args:
            settings: App settings (defaults to ``Settings()``).
            http_client: Optional shared httpx client, handed to the provider
                client (which sets the required ``User-Agent`` on every request
                itself, so an injected client cannot drop it).
            llm: Optional LLM client (defaults to ``build_background_client()``).
            client: Optional provider client (tests inject one).
        """
        self.settings = settings or Settings()
        self._llm = llm or build_background_client()
        self.client = client or LrclibClient(
            settings=self.settings, http_client=http_client
        )

    # ── Public API ────────────────────────────────────────────────────────

    async def enrich_track(
        self,
        track_id: int,
        track_name: str,
        artist_name: str,
        *,
        album_name: str | None = None,
        duration_seconds: int | None = None,
        session: AsyncSession | None = None,
    ) -> tuple[float | None, str | None]:
        """Fetch this track's lyric from LRCLIB and classify its sentiment.

        ``album_name``/``duration_seconds`` make the lookup an *exact signature*
        (LRCLIB matches within ±2 s) instead of a name search; both are optional
        because the caller may not have them.  ``session``, when given, is where
        the answer is cached — a fetch this pass makes is a fetch the pane never
        has to repeat.

        Returns:
            ``(sentiment_score, lyrics_text)`` or ``(None, None)`` when the
            provider has no lyric (or would not answer).
        """
        payload = await self.client.fetch(
            LrclibLookup(
                track_name=track_name,
                artist_name=artist_name,
                album_name=album_name,
                duration_seconds=duration_seconds,
            )
        )
        if session is not None:
            await lyrics_cache.write_lyrics(session, track_id, payload)
        if payload.status != STATUS_FOUND:
            logger.info(
                "No lyrics for %s - %s (LRCLIB said %s)",
                artist_name,
                track_name,
                payload.status,
            )
            return None, None

        lyrics = _lyrics_text(payload.plain_lyrics, payload.synced_lyrics)
        if not lyrics:
            logger.info(
                "LRCLIB answered for %s - %s with no words in it",
                artist_name,
                track_name,
            )
            return None, None

        score = await self._classify_sentiment(lyrics)
        return score, lyrics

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


def _lyrics_text(plain: str | None, synced: str | None) -> str | None:
    """The lyric as sentiment input: the plain text when there is one.

    LRCLIB returns both forms for most tracks; the plain text is what a
    sentiment model should read, and the timed form is only used when that is
    all there is — with its ``[mm:ss.xx]`` tags removed, because timestamps are
    not words and would otherwise be scored as if they were.
    """
    if plain and plain.strip():
        return plain.strip()
    timed = parse_synced(synced)
    if timed:
        return "\n".join(line.text for line in timed if line.text).strip() or None
    return None


def _parse_float(text: Any) -> float | None:
    """Extract the first float from *text*, or return None."""
    if not isinstance(text, str):
        return None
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
