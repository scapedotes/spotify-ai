"""Tests for the cultural enrichment service."""

from unittest.mock import MagicMock

import httpx
import pytest
from spotify_ai.enrichment.cultural_service import CulturalService


@pytest.fixture
def mock_newsapi_hits() -> httpx.MockTransport:
    """Mock transport: NewsAPI returns articles for Queen."""

    def handler(request: httpx.Request) -> httpx.Response:
        if "newsapi.org/v2/everything" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "totalResults": 2,
                    "articles": [
                        {
                            "title": "Queen musical We Will Rock You returns",
                            "source": {"name": "BBC News"},
                            "url": "https://bbc.com/entertainment/queen",
                        },
                        {
                            "title": "Queen biopic wins award",
                            "source": {"name": "Variety"},
                            "url": "https://variety.com/queen",
                        },
                    ],
                },
            )
        msg = f"Unexpected request: {request.url}"
        raise httpx.TimeoutException(msg)

    return httpx.MockTransport(handler)


@pytest.fixture
def mock_newsapi_no_results() -> httpx.MockTransport:
    """Mock transport: NewsAPI returns zero articles."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"status": "ok", "totalResults": 0, "articles": []},
        )

    return httpx.MockTransport(handler)


@pytest.fixture
def mock_newsapi_error() -> httpx.MockTransport:
    """Mock transport: NewsAPI returns error status."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": "error",
                "code": "apiKeyInvalid",
                "message": "Invalid API key",
            },
        )

    return httpx.MockTransport(handler)


class TestCulturalService:
    """Verify CulturalService queries NewsAPI and returns tags."""

    @pytest.mark.anyio
    async def test_enrich_artist_with_results(
        self, mock_newsapi_hits: httpx.MockTransport
    ) -> None:
        """Artist with news articles -> returns tag list."""
        async with httpx.AsyncClient(transport=mock_newsapi_hits) as client:
            service = CulturalService(
                settings=MagicMock(newsapi_api_key="test_key"),
                http_client=client,
            )
            tags = await service.enrich_artist("Queen")

        assert isinstance(tags, list)
        assert any("news" in t.lower() for t in tags)

    @pytest.mark.anyio
    async def test_enrich_artist_no_results(
        self, mock_newsapi_no_results: httpx.MockTransport
    ) -> None:
        """Artist with no news -> returns empty list."""
        async with httpx.AsyncClient(transport=mock_newsapi_no_results) as client:
            service = CulturalService(
                settings=MagicMock(newsapi_api_key="test_key"),
                http_client=client,
            )
            tags = await service.enrich_artist("Vaporwave Unknown 3000")

        assert tags == []

    @pytest.mark.anyio
    async def test_enrich_artist_api_error(
        self, mock_newsapi_error: httpx.MockTransport
    ) -> None:
        """NewsAPI returns error -> returns empty list gracefully."""
        async with httpx.AsyncClient(transport=mock_newsapi_error) as client:
            service = CulturalService(
                settings=MagicMock(newsapi_api_key="test_key"),
                http_client=client,
            )
            tags = await service.enrich_artist("Queen")

        assert tags == []

    @pytest.mark.anyio
    async def test_enrich_artist_http_error(self) -> None:
        """HTTP 500 -> returns empty list gracefully."""

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, text="Internal Server Error")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            service = CulturalService(
                settings=MagicMock(newsapi_api_key="test_key"),
                http_client=client,
            )
            tags = await service.enrich_artist("Queen")

        assert tags == []
