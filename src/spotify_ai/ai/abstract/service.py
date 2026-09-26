"""Unified LLM service that works with any cloud provider implementation."""

import logging
from collections.abc import AsyncGenerator
from typing import Any, Dict, List

from spotify_ai.ai.abstract.factory import LLMClientFactory
from spotify_ai.ai.abstract.interfaces import LLMClient, LLMResponse, ToolCall  # noqa: F401 — re-exported for backward compat

logger = logging.getLogger(__name__)


class UniversalLLMService:
    """Unified LLM service that abstracts cloud provider differences."""

    def __init__(self, provider: str, config_dict: Dict[str, Any]):
        """Initialize the LLM service with a specific provider and configuration."""
        self.provider = provider
        self.client: LLMClient = LLMClientFactory.create_client(provider, config_dict)

    async def invoke(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> str:
        """Send a prompt to the LLM and return the concatenated text response."""
        return await self.client.invoke(system_prompt, messages, max_tokens, **kwargs)

    async def invoke_with_tools(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> LLMResponse:
        """Send a prompt with tool definitions and return a parsed response."""
        return await self.client.invoke_with_tools(
            system_prompt, messages, tools, max_tokens, **kwargs
        )

    async def stream(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> AsyncGenerator[str, None]:
        """Stream a response from the LLM, yielding text chunks incrementally."""
        async for chunk in self.client.stream(
            system_prompt, messages, max_tokens, **kwargs
        ):
            yield chunk

    async def health_check(self) -> bool:
        """Check if the LLM service is healthy."""
        return await self.client.health_check()

    async def get_provider_info(self) -> Dict[str, str]:
        """Return information about the current LLM provider."""
        return {
            "provider": self.provider,
            "status": "connected" if await self.health_check() else "disconnected",
        }
