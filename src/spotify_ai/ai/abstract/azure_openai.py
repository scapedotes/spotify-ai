"""Azure OpenAI Service implementation of the LLM abstraction layer."""

import asyncio
import json
import logging
from collections.abc import AsyncGenerator
from typing import Any, Dict, List

from spotify_ai.ai.abstract.interfaces import (
    LLMClient,
    LLMConfig,
    ToolCall,
    LLMResponse,
)

logger = logging.getLogger(__name__)


class AzureOpenAIConfig(LLMConfig):
    """Configuration for Azure OpenAI Service."""

    def __init__(
        self,
        endpoint: str,
        api_key: str,
        deployment_name: str,
        api_version: str = "2024-02-15-preview",
    ):
        self.endpoint = endpoint
        self.api_key = api_key
        self.deployment_name = deployment_name
        self.api_version = api_version

    def get_config(self) -> Dict[str, Any]:
        """Return the configuration dictionary for Azure OpenAI client."""
        return {
            "endpoint": self.endpoint,
            "api_key": self.api_key,
            "deployment_name": self.deployment_name,
            "api_version": self.api_version,
        }


class AzureOpenAIClient(LLMClient):
    """Azure OpenAI Service client implementation."""

    def __init__(self, config: Dict[str, Any]):
        self._endpoint = config.get("endpoint", "")
        self._api_key = config.get("api_key", "")
        self._deployment_name = config.get("deployment_name", "")
        self._api_version = config.get("api_version", "2024-02-15-preview")

        try:
            from openai import AsyncAzureOpenAI
        except ModuleNotFoundError as exc:
            msg = "openai is not installed. Install it with: pip install openai"
            raise RuntimeError(msg) from exc

        # Initialize the Azure OpenAI client
        self._client = AsyncAzureOpenAI(
            azure_endpoint=self._endpoint,
            api_key=self._api_key,
            api_version=self._api_version,
        )

    async def invoke(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> str:
        """Send a prompt to Azure OpenAI and return the concatenated text response."""
        # Prepare the messages in the format expected by OpenAI
        openai_messages = []
        if system_prompt:
            openai_messages.append({"role": "system", "content": system_prompt})

        for msg in messages:
            openai_messages.append(
                {"role": msg.get("role", "user"), "content": msg.get("content", "")}
            )

        # Make the API call
        response = await self._client.chat.completions.create(
            model=self._deployment_name,
            messages=openai_messages,
            max_tokens=max_tokens,
            temperature=kwargs.get("temperature", 0.7),
            top_p=kwargs.get("top_p", 1.0),
        )

        self.last_usage = self._usage_dict(response)
        # Extract the response text
        if response.choices and response.choices[0].message.content:
            return response.choices[0].message.content
        else:
            return ""

    async def invoke_with_tools(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> LLMResponse:
        """Send a prompt with tool definitions and return a parsed response."""
        # Prepare the messages in the format expected by OpenAI
        openai_messages = []
        if system_prompt:
            openai_messages.append({"role": "system", "content": system_prompt})

        for msg in messages:
            openai_messages.append(
                {"role": msg.get("role", "user"), "content": msg.get("content", "")}
            )

        # Make the API call with tools
        response = await self._client.chat.completions.create(
            model=self._deployment_name,
            messages=openai_messages,
            tools=tools,
            max_tokens=max_tokens,
            temperature=kwargs.get("temperature", 0.7),
            top_p=kwargs.get("top_p", 1.0),
        )

        # Parse the response
        choice = response.choices[0]
        message = choice.message

        # Extract text content
        text_content = message.content if message.content else ""

        # Extract tool calls if any
        tool_calls = []
        if message.tool_calls:
            for tool_call in message.tool_calls:
                tool_calls.append(
                    ToolCall(
                        id=tool_call.id,
                        name=tool_call.function.name,
                        input=json.loads(tool_call.function.arguments),
                    )
                )

        usage = self._usage_dict(response) or {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        }
        return LLMResponse(
            text=text_content,
            tool_calls=tool_calls,
            stop_reason=choice.finish_reason,
            usage=usage,
        )

    @staticmethod
    def _usage_dict(response: Any) -> Dict[str, Any] | None:
        usage = getattr(response, "usage", None)
        if usage is None:
            return None
        return {
            "prompt_tokens": getattr(usage, "prompt_tokens", 0) or 0,
            "completion_tokens": getattr(usage, "completion_tokens", 0) or 0,
            "total_tokens": getattr(usage, "total_tokens", 0) or 0,
        }

    async def stream(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> AsyncGenerator[str, None]:
        """Stream a response from Azure OpenAI, yielding text chunks incrementally."""
        # Prepare the messages in the format expected by OpenAI
        openai_messages = []
        if system_prompt:
            openai_messages.append({"role": "system", "content": system_prompt})

        for msg in messages:
            openai_messages.append(
                {"role": msg.get("role", "user"), "content": msg.get("content", "")}
            )

        # Make the streaming API call
        stream = await self._client.chat.completions.create(
            model=self._deployment_name,
            messages=openai_messages,
            max_tokens=max_tokens,
            temperature=kwargs.get("temperature", 0.7),
            top_p=kwargs.get("top_p", 1.0),
            stream=True,
        )

        # Yield text chunks as they arrive
        async for chunk in stream:
            usage = self._usage_dict(chunk)
            if usage is not None:
                self.last_usage = usage
            if chunk.choices and chunk.choices[0].delta.content:
                yield chunk.choices[0].delta.content

    async def health_check(self) -> bool:
        """Check if the Azure OpenAI connection is healthy."""
        try:
            # Try to make a simple call to check connectivity
            import httpx

            response = await asyncio.to_thread(
                httpx.get,
                f"{self._endpoint}/openai/deployments/{self._deployment_name}?api-version={self._api_version}",
                headers={"api-key": self._api_key},
            )
            return response.status_code == 200
        except Exception:
            return False
