"""Tests for the lyrics enrichment service using httpx.MockTransport."""

from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from spotify_ai.enrichment.lyrics_service import LyricsService


@pytest.fixture
def mock_genius_search() -> httpx.MockTransport:
    """Return a MockTransport that responds to Genius search API."""

    def handler(request: httpx.Request) -> httpx.Response:
        if "api.genius.com/search" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "response": {
                        "hits": [
                            {
                                "result": {
                                    "id": 12345,
                                    "full_title": "Bohemian Rhapsody by Queen",
                                    "url": "https://genius.com/Queen-bohemian-rhapsody-lyrics",
                                    "title": "Bohemian Rhapsody",
                                    "primary_artist": {"name": "Queen"},
                                }
                            }
                        ]
                    }
                },
            )
        if "genius.com/Queen-bohemian-rhapsody-lyrics" in str(request.url):
            return httpx.Response(
                200,
                text="""<html>
<body>
  <div data-lyrics-container="true" class="lyrics">
    Is this the real life?<br>
    Is this just fantasy?<br>
    Caught in a landslide<br>
    No escape from reality
  </div>
</body>
</html>""",
            )
        msg = f"Unexpected request: {request.url}"
        raise httpx.TimeoutException(msg)

    return httpx.MockTransport(handler)


@pytest.fixture
def mock_genius_search_no_results() -> httpx.MockTransport:
    """Return a MockTransport that finds no Genius results."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"response": {"hits": []}},
        )

    return httpx.MockTransport(handler)


@pytest.fixture
def mock_genius_rate_limited() -> httpx.MockTransport:
    """Return a MockTransport simulating Genius 429 rate limiting."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, text="Too Many Requests")

    return httpx.MockTransport(handler)


@pytest.fixture
def mock_llm_sentiment() -> MagicMock:
    """Return a MagicMock that simulates LLMClient.invoke returning a score."""
    mock = AsyncMock()
    mock.invoke = AsyncMock(return_value="-0.42")
    return mock


@pytest.fixture
def mock_llm_sentiment_no_score() -> MagicMock:
    """Return a MagicMock that simulates LLM returning unparseable sentiment."""
    mock = AsyncMock()
    mock.invoke = AsyncMock(return_value="")
    return mock


class TestLyricsService:
    """Verify LyricsService searches Genius, scrapes lyrics, and classifies sentiment."""

    @pytest.mark.anyio
    async def test_enrich_track_found_and_sentiment(
        self,
        mock_genius_search: httpx.MockTransport,
        mock_llm_sentiment: MagicMock,
    ) -> None:
        """Full flow: search -> scrape -> classify."""
        async with httpx.AsyncClient(transport=mock_genius_search) as client:
            service = LyricsService(
                settings=MagicMock(genius_api_key="test_key"),
                http_client=client,
                llm=mock_llm_sentiment,
            )
            score, lyrics = await service.enrich_track(
                track_id=1, track_name="Bohemian Rhapsody", artist_name="Queen"
            )

        assert score == -0.42
        assert lyrics is not None
        assert "Is this the real life" in lyrics
        mock_llm_sentiment.invoke.assert_awaited_once()

    @pytest.mark.anyio
    async def test_enrich_track_no_results(
        self,
        mock_genius_search_no_results: httpx.MockTransport,
        mock_llm_sentiment: MagicMock,
    ) -> None:
        """No genius results -> return (None, None)."""
        async with httpx.AsyncClient(transport=mock_genius_search_no_results) as client:
            service = LyricsService(
                settings=MagicMock(genius_api_key="test_key"),
                http_client=client,
                llm=mock_llm_sentiment,
            )
            score, lyrics = await service.enrich_track(
                track_id=2, track_name="Unknown Track", artist_name="Unknown"
            )

        assert score is None
        assert lyrics is None
        mock_llm_sentiment.invoke.assert_not_called()

    @pytest.mark.anyio
    async def test_enrich_track_genius_rate_limited(
        self,
        mock_genius_rate_limited: httpx.MockTransport,
        mock_llm_sentiment: MagicMock,
    ) -> None:
        """Genius 429 -> return (None, None) gracefully."""
        async with httpx.AsyncClient(transport=mock_genius_rate_limited) as client:
            service = LyricsService(
                settings=MagicMock(genius_api_key="test_key"),
                http_client=client,
                llm=mock_llm_sentiment,
            )
            score, lyrics = await service.enrich_track(
                track_id=3, track_name="Any", artist_name="Any"
            )

        assert score is None
        assert lyrics is None

    @pytest.mark.anyio
    async def test_enrich_track_sentiment_unparseable(
        self,
        mock_genius_search: httpx.MockTransport,
        mock_llm_sentiment_no_score: MagicMock,
    ) -> None:
        """LLM returns unparseable text -> falls back to VADER, lyrics still returned."""
        async with httpx.AsyncClient(transport=mock_genius_search) as client:
            service = LyricsService(
                settings=MagicMock(genius_api_key="test_key"),
                http_client=client,
                llm=mock_llm_sentiment_no_score,
            )
            score, lyrics = await service.enrich_track(
                track_id=4, track_name="Bohemian Rhapsody", artist_name="Queen"
            )

        assert score is not None
        assert -1.0 <= score <= 1.0
        assert lyrics is not None
