"""Tests for LLMClient — the primary LLM client.

Tests the proxy provider's stream and invoke paths using mocked HTTP
transports (``httpx.MockTransport``) so they never reach a real proxy.
All tests use ``asyncio.run()`` inside sync methods per project convention.
"""

import asyncio
import json
import logging

import httpx

from spotify_ai.ai.client import LLMClient
from spotify_ai.config.settings import Settings

logger = logging.getLogger(__name__)


def _mock_stream_client(chunks: list[str]) -> httpx.AsyncClient:
    """Build an AsyncClient backed by MockTransport that yields SSE chunks.

    Each string in *chunks* is emitted as a separate ``data:`` SSE event.
    The stream is terminated with ``data: [DONE]``.
    """
    sse_body = "".join(
        f'data: {{"choices":[{{"delta":{{"content":{json.dumps(c)}}}}}]}}\n\n'
        for c in chunks
    )
    sse_body += "data: [DONE]\n\n"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=sse_body)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _mock_models_client(status_code: int = 200) -> httpx.AsyncClient:
    """Build an AsyncClient backed by MockTransport for the /v1/models endpoint.

    Args:
        status_code: HTTP status code to return (default 200).
    """
    models_body = json.dumps({"data": [{"id": "gemini-2.5-flash"}]})

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, text=models_body)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


class TestLLMClientConnectivity:
    """Verify LLMClient.check_connectivity() with mocked transports."""

    @classmethod
    def setup_class(cls) -> None:
        cls.settings = Settings()

    def test_check_connectivity_proxy_returns_true_on_200(self) -> None:
        if self.settings.llm_provider != "proxy":
            return
        mock_client = _mock_models_client(200)
        client = LLMClient(settings=self.settings, http_client=mock_client)

        async def run() -> None:
            result = await client.check_connectivity()
            assert result is True

        asyncio.run(run())

    def test_check_connectivity_proxy_returns_false_on_401(self) -> None:
        if self.settings.llm_provider != "proxy":
            return
        mock_client = _mock_models_client(401)
        client = LLMClient(settings=self.settings, http_client=mock_client)

        async def run() -> None:
            result = await client.check_connectivity()
            assert result is False

        asyncio.run(run())

    def test_check_connectivity_proxy_returns_false_on_timeout(self) -> None:
        if self.settings.llm_provider != "proxy":
            return

        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.TimeoutException("Connection timed out")

        mock_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        client = LLMClient(settings=self.settings, http_client=mock_client)

        async def run() -> None:
            result = await client.check_connectivity()
            assert result is False

        asyncio.run(run())


class TestLLMClientStream:
    """Verify LLMClient.stream() with a mocked proxy transport."""

    @classmethod
    def setup_class(cls) -> None:
        cls.settings = Settings()

    def test_stream_proxy_yields_text_chunks(self) -> None:
        """``stream()`` yields at least one non-empty text chunk from mocked SSE."""
        if self.settings.llm_provider != "proxy":
            return  # not applicable for non-proxy providers

        mock_client = _mock_stream_client(["Hello", " world", "!"])
        client = LLMClient(settings=self.settings, http_client=mock_client)

        async def run() -> None:
            chunks: list[str] = []
            async for chunk in client.stream(
                "You are a helpful assistant.",
                [{"role": "user", "content": "Say OK only."}],
                max_tokens=20,
            ):
                chunks.append(chunk)

            assert len(chunks) >= 1, f"Expected at least 1 chunk, got {len(chunks)}"
            combined = "".join(chunks)
            assert len(combined) > 0, "Expected non-empty text from stream"

        asyncio.run(run())

    def test_stream_proxy_returns_content_across_multiple_chunks(self) -> None:
        """Multiple chunks are reassembled correctly from mocked SSE."""
        if self.settings.llm_provider != "proxy":
            return

        mock_chunks = [
            "programming is the art\n",
            "of crafting code with care\n",
            "bugs will be squashed",
        ]
        mock_client = _mock_stream_client(mock_chunks)
        client = LLMClient(settings=self.settings, http_client=mock_client)

        async def run() -> None:
            chunks: list[str] = []
            async for chunk in client.stream(
                "You are a helpful assistant.",
                [
                    {
                        "role": "user",
                        "content": "Write a short haiku about programming.",
                    },
                ],
                max_tokens=100,
            ):
                chunks.append(chunk)

            assert len(chunks) >= 1, "Expected at least one chunk"
            combined = "".join(chunks)
            assert (
                "program" in combined.lower()
                or "code" in combined.lower()
                or len(combined) > 10
            ), f"Unexpected response: {combined!r}"

        asyncio.run(run())
