"""Alibaba Cloud Tongyi Lab implementation of the LLM abstraction layer."""

import asyncio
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


class AlibabaTongyiConfig(LLMConfig):
    """Configuration for Alibaba Cloud Tongyi Lab."""

    def __init__(
        self,
        api_key: str,
        endpoint: str = "https://dashscope.aliyuncs.com/api/v1/services/aigc/text-generation/generation",
        model_id: str = "qwen-plus",
    ):
        self.api_key = api_key
        self.endpoint = endpoint
        self.model_id = model_id

    def get_config(self) -> Dict[str, Any]:
        """Return the configuration dictionary for Alibaba Tongyi client."""
        return {
            "api_key": self.api_key,
            "endpoint": self.endpoint,
            "model_id": self.model_id,
        }


class AlibabaTongyiClient(LLMClient):
    """Alibaba Cloud Tongyi Lab client implementation."""

    def __init__(self, config: Dict[str, Any]):
        self._api_key = config.get("api_key", "")
        self._endpoint = config.get(
            "endpoint",
            "https://dashscope.aliyuncs.com/api/v1/services/aigc/text-generation/generation",
        )
        self._model_id = config.get("model_id", "qwen-plus")

        try:
            import dashscope
        except ModuleNotFoundError as exc:
            msg = "dashscope is not installed. Install it with: pip install dashscope"
            raise RuntimeError(msg) from exc

        # Initialize the DashScope client
        dashscope.api_key = self._api_key

    async def invoke(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> str:
        """Send a prompt to Alibaba Tongyi and return the concatenated text response."""
        from dashscope import Generation

        tongyi_messages = []
        if system_prompt:
            tongyi_messages.append({"role": "system", "content": system_prompt})

        for msg in messages:
            tongyi_messages.append(
                {"role": msg.get("role", "user"), "content": msg.get("content", "")}
            )

        loop = asyncio.get_running_loop()
        response = await loop.run_in_executor(
            None,
            lambda: Generation.call(
                model=self._model_id,
                messages=tongyi_messages,
                max_tokens=max_tokens,
                temperature=kwargs.get("temperature", 0.7),
                top_p=kwargs.get("top_p", 0.8),
            ),
        )

        if response.status_code == 200 and response.output and response.output.text:
            return response.output.text
        else:
            error_msg = response.message if response.message else "Unknown error"
            raise RuntimeError(f"Tongyi API error: {error_msg}")

    async def invoke_with_tools(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> LLMResponse:
        """Send a prompt with tool definitions and return a parsed response."""
        import json

        from dashscope import Generation

        tongyi_messages: List[Dict[str, Any]] = []
        if system_prompt:
            tongyi_messages.append({"role": "system", "content": system_prompt})

        for msg in messages:
            tongyi_messages.append(
                {"role": msg.get("role", "user"), "content": msg.get("content", "")}
            )

        loop = asyncio.get_running_loop()
        response = await loop.run_in_executor(
            None,
            lambda: Generation.call(
                model=self._model_id,
                messages=tongyi_messages,
                tools=tools if tools else None,
                max_tokens=max_tokens,
                temperature=kwargs.get("temperature", 0.7),
                top_p=kwargs.get("top_p", 0.8),
            ),
        )

        if response.status_code != 200:
            error_msg = response.message if response.message else "Unknown error"
            raise RuntimeError(f"Tongyi API error: {error_msg}")

        # Extract text content
        text = response.output.text if response.output and response.output.text else ""

        # Extract tool calls
        tool_calls: List[ToolCall] = []
        raw_tool_calls = getattr(response.output, "tool_calls", None)
        if raw_tool_calls:
            for tc in raw_tool_calls:
                fn = tc.function if hasattr(tc, "function") else None
                if fn:
                    args_str = fn.arguments if hasattr(fn, "arguments") else "{}"
                    tool_calls.append(
                        ToolCall(
                            id=fn.name if hasattr(fn, "name") else "",
                            name=fn.name if hasattr(fn, "name") else "",
                            input=json.loads(args_str)
                            if isinstance(args_str, str)
                            else {},
                        )
                    )

        return LLMResponse(
            text=text,
            tool_calls=tool_calls,
        )

    async def stream(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> AsyncGenerator[str, None]:
        """Stream a response from Alibaba Tongyi, yielding text chunks incrementally."""
        from dashscope import Generation

        tongyi_messages = []
        if system_prompt:
            tongyi_messages.append({"role": "system", "content": system_prompt})

        for msg in messages:
            tongyi_messages.append(
                {"role": msg.get("role", "user"), "content": msg.get("content", "")}
            )

        loop = asyncio.get_running_loop()
        responses = await loop.run_in_executor(
            None,
            lambda: Generation.call(
                model=self._model_id,
                messages=tongyi_messages,
                max_tokens=max_tokens,
                temperature=kwargs.get("temperature", 0.7),
                top_p=kwargs.get("top_p", 0.8),
                stream=True,
            ),
        )

        for response in responses:
            if response.status_code == 200 and response.output and response.output.text:
                yield response.output.text
            elif response.status_code != 200:
                error_msg = response.message if response.message else "Unknown error"
                raise RuntimeError(f"Tongyi API error: {error_msg}")

    async def health_check(self) -> bool:
        """Check if the Alibaba Tongyi connection is healthy."""
        try:
            # Try to make a simple call to check connectivity
            from dashscope import Generation

            response = await asyncio.to_thread(
                Generation.call,
                model=self._model_id,
                prompt="health check",
                max_tokens=10,
            )

            return response.status_code == 200
        except Exception:
            return False
