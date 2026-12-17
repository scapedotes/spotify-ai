"""Generic OpenAI-compatible chat-completions client.

Speaks the ``/chat/completions`` contract implemented by LiteLLM, OpenCode Go
(``https://opencode.ai/zen/go/v1``), vLLM, Ollama and most hosted gateways, so
a single implementation covers the chat failover rail and the background
learning rail without pulling in the ``openai`` SDK.
"""

import json
import logging
from collections.abc import AsyncGenerator
from typing import Any, Dict, List

import httpx

from spotify_ai.ai.abstract.interfaces import (
    LLMClient,
    LLMConfig,
    LLMResponse,
    ToolCall,
)

logger = logging.getLogger(__name__)

_DEFAULT_TIMEOUT = 180.0


class OpenAICompatibleConfig(LLMConfig):
    """Configuration for an OpenAI-compatible chat-completions endpoint."""

    def __init__(
        self,
        endpoint: str,
        api_key: str = "",
        model_id: str = "",
        headers: Dict[str, str] | None = None,
    ):
        self.endpoint = endpoint
        self.api_key = api_key
        self.model_id = model_id
        self.headers = headers or {}

    def get_config(self) -> Dict[str, Any]:
        """Return the configuration dictionary for the OpenAI-compatible client."""
        return {
            "endpoint": self.endpoint,
            "api_key": self.api_key,
            "model_id": self.model_id,
            "headers": self.headers,
        }


class OpenAICompatibleClient(LLMClient):
    """Client for any endpoint that implements OpenAI chat completions."""

    def __init__(self, config: Dict[str, Any]):
        self._endpoint = config.get("endpoint", "")
        self._api_key = config.get("api_key", "")
        self._model_id = config.get("model_id", "")
        self._extra_headers = config.get("headers") or {}
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(_DEFAULT_TIMEOUT))
        self.last_usage: Dict[str, Any] | None = None

    # ── Internal helpers ────────────────────────────────────────────────────

    def _headers(self) -> Dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        headers.update(self._extra_headers)
        return headers

    @staticmethod
    def _to_messages(
        system_prompt: str, messages: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        payload: List[Dict[str, Any]] = []
        if system_prompt:
            payload.append({"role": "system", "content": system_prompt})
        for msg in messages:
            payload.append(
                {
                    "role": msg.get("role", "user"),
                    "content": msg.get("content", ""),
                }
            )
        return payload

    def _body(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        max_tokens: int,
        tools: List[Dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        body: Dict[str, Any] = {
            "model": self._model_id,
            "messages": self._to_messages(system_prompt, messages),
            "max_tokens": max_tokens,
        }
        temperature = kwargs.get("temperature")
        if temperature is not None:
            body["temperature"] = temperature
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool["name"],
                        "description": tool.get("description", ""),
                        "parameters": tool.get("parameters")
                        or tool.get("input_schema")
                        or {"type": "object", "properties": {}},
                    },
                }
                for tool in tools
            ]
        return body

    async def _raise_for_status(self, response: httpx.Response) -> None:
        """Convert non-2xx responses into RuntimeError with the body attached."""
        if response.status_code < 400:
            return
        detail = response.text[:500]
        msg = (
            f"OpenAI-compatible endpoint returned HTTP {response.status_code}: {detail}"
        )
        raise RuntimeError(msg)

    # ── Public API ──────────────────────────────────────────────────────────

    async def invoke(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> str:
        """Send a prompt and return the assistant's text response."""
        self.last_usage = None
        response = await self._client.post(
            self._endpoint,
            headers=self._headers(),
            json=self._body(system_prompt, messages, max_tokens, None, **kwargs),
        )
        await self._raise_for_status(response)
        data = response.json()
        usage = data.get("usage")
        if isinstance(usage, dict) and usage:
            self.last_usage = dict(usage)
        choices = data.get("choices") or []
        if not choices:
            return ""
        message = choices[0].get("message") or {}
        content = message.get("content")
        if isinstance(content, list):
            # Some gateways return content blocks instead of a plain string.
            return "".join(
                block.get("text", "") for block in content if isinstance(block, dict)
            )
        return content or ""

    async def invoke_with_tools(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> LLMResponse:
        """Send a prompt with tool definitions and return a parsed response."""
        response = await self._client.post(
            self._endpoint,
            headers=self._headers(),
            json=self._body(system_prompt, messages, max_tokens, tools, **kwargs),
        )
        await self._raise_for_status(response)
        data = response.json()
        choices = data.get("choices") or []
        if not choices:
            return LLMResponse(text="")
        choice = choices[0]
        message = choice.get("message") or {}

        tool_calls: List[ToolCall] = []
        for call in message.get("tool_calls") or []:
            function = call.get("function") or {}
            raw_args = function.get("arguments") or "{}"
            try:
                parsed = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
            except json.JSONDecodeError:
                parsed = {"_raw": raw_args}
            tool_calls.append(
                ToolCall(
                    id=call.get("id", ""),
                    name=function.get("name", ""),
                    input=parsed if isinstance(parsed, dict) else {"_raw": parsed},
                )
            )

        content = message.get("content")
        if isinstance(content, list):
            content = "".join(
                block.get("text", "") for block in content if isinstance(block, dict)
            )

        return LLMResponse(
            text=content or "",
            tool_calls=tool_calls,
            stop_reason=choice.get("finish_reason"),
            usage=data.get("usage") or {},
        )

    async def stream(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> AsyncGenerator[str, None]:
        """Stream a response as Server-Sent Events, yielding text chunks."""
        self.last_usage = None
        body = self._body(system_prompt, messages, max_tokens, None, **kwargs)
        body["stream"] = True

        async with self._client.stream(
            "POST", self._endpoint, headers=self._headers(), json=body
        ) as response:
            if response.status_code >= 400:
                detail = (await response.aread()).decode("utf-8", "replace")[:500]
                msg = (
                    "OpenAI-compatible endpoint returned "
                    f"HTTP {response.status_code}: {detail}"
                )
                raise RuntimeError(msg)
            async for line in response.aiter_lines():
                if not line or not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    break
                try:
                    chunk = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                if isinstance(chunk, dict) and isinstance(chunk.get("usage"), dict):
                    usage = chunk["usage"]
                    if usage:
                        self.last_usage = dict(usage)
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    text = delta.get("content")
                    if text:
                        yield text

    async def health_check(self) -> bool:
        """Check that the endpoint answers a minimal completion request."""
        try:
            response = await self._client.post(
                self._endpoint,
                headers=self._headers(),
                json=self._body("", [{"role": "user", "content": "ping"}], 8),
            )
            return response.status_code < 400
        except Exception as exc:  # noqa: BLE001 — health checks never raise
            logger.warning("OpenAI-compatible health check failed: %s", exc)
            return False
