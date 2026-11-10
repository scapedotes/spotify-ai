"""OpenAI-compatible LLM client (LiteLLM gateway, OpenCode Go, any ``/v1``).

The application historically spoke two dialects: an Anthropic *Messages* proxy
(``llm_provider="proxy"``) and the AWS Bedrock Converse API.  Neither can talk
to a standard OpenAI ``/v1/chat/completions`` endpoint, which is what both a
self-hosted LiteLLM gateway and the OpenCode Go API expose.

This module adds that dialect once, with a two-rail fallback chain:

1. **primary rail** — ``llm_base_url`` / ``llm_api_key`` / ``llm_model``
   (normally the LiteLLM gateway running next to the app);
2. **secondary rail** — ``llm_fallback_base_url`` / ``llm_fallback_api_key`` /
   ``llm_fallback_model`` (normally OpenCode Go, so a gateway outage does not
   take the assistant down).

Both rails are plain OpenAI chat-completions.  ``stream()`` speaks SSE so the
``/api/chat/query`` endpoint keeps streaming tokens to the browser.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncGenerator
from typing import Any, Dict, List, Optional

import httpx

from spotify_ai.ai.abstract.interfaces import LLMClient, LLMResponse, ToolCall

logger = logging.getLogger(__name__)

_DEFAULT_TIMEOUT = httpx.Timeout(connect=10.0, read=120.0, write=30.0, pool=10.0)


class OpenAICompatibleConfig:
    """Configuration for a single OpenAI-compatible rail."""

    def __init__(
        self,
        base_url: str,
        api_key: str = "",
        model: str = "",
        extra_headers: Optional[Dict[str, str]] = None,
        label: str = "",
    ) -> None:
        self.base_url = (base_url or "").rstrip("/")
        self.api_key = api_key or ""
        self.model = model or ""
        self.extra_headers = dict(extra_headers or {})
        self.label = label or self.base_url

    @property
    def enabled(self) -> bool:
        """A rail is usable only when it has a URL and a model."""
        return bool(self.base_url and self.model)

    def headers(self) -> Dict[str, str]:
        headers = {"Content-Type": "application/json", **self.extra_headers}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def chat_url(self) -> str:
        return f"{self.base_url}/chat/completions"

    def models_url(self) -> str:
        return f"{self.base_url}/models"


class OpenAICompatibleClient(LLMClient):
    """LLM client for OpenAI ``/v1`` endpoints with a two-rail fallback chain.

    Args:
        config: dict with ``primary`` and optional ``fallback`` entries, each of
            ``{base_url, api_key, model, extra_headers, label}``.  An
            ``http_client`` key may carry a shared :class:`httpx.AsyncClient`.
    """

    def __init__(self, config: Dict[str, Any]) -> None:
        cfg = config or {}
        self._primary = OpenAICompatibleConfig(
            base_url=cfg.get("base_url", ""),
            api_key=cfg.get("api_key", ""),
            model=cfg.get("model", ""),
            extra_headers=cfg.get("extra_headers"),
            label=cfg.get("label") or "primary",
        )
        self._fallback = OpenAICompatibleConfig(
            base_url=cfg.get("fallback_base_url", ""),
            api_key=cfg.get("fallback_api_key", ""),
            model=cfg.get("fallback_model", ""),
            extra_headers=cfg.get("fallback_extra_headers"),
            label=cfg.get("fallback_label") or "fallback",
        )
        self._client: Optional[httpx.AsyncClient] = cfg.get("http_client")
        self._owns_client = self._client is None
        self._active_provider = ""
        self._active_model = ""

    # ── plumbing ────────────────────────────────────────────────────────────

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=_DEFAULT_TIMEOUT)
        return self._client

    def _rails(self) -> List[OpenAICompatibleConfig]:
        rails = [r for r in (self._primary, self._fallback) if r.enabled]
        if not rails:
            raise RuntimeError(
                "openai_compatible provider has no usable rail: set LLM_BASE_URL "
                "and LLM_MODEL (plus the LLM_FALLBACK_* pair for the second rail)"
            )
        return rails

    @staticmethod
    def _body(
        rail: OpenAICompatibleConfig,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        max_tokens: int,
        stream: bool,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        wire: List[Dict[str, Any]] = []
        if system_prompt:
            wire.append({"role": "system", "content": system_prompt})
        wire.extend(messages)
        body: Dict[str, Any] = {
            "model": rail.model,
            "messages": wire,
            "max_tokens": max_tokens,
            "stream": stream,
        }
        # Only forward scalars the OpenAI wire understands; internal kwargs such
        # as ``thinking`` would be rejected by strict relays.
        for key in (
            "temperature",
            "top_p",
            "stop",
            "presence_penalty",
            "frequency_penalty",
        ):
            if kwargs.get(key) is not None:
                body[key] = kwargs[key]
        return body

    @staticmethod
    def _extract_text(data: Dict[str, Any]) -> str:
        choices = data.get("choices") or []
        if not choices:
            return ""
        message = choices[0].get("message") or {}
        text = message.get("content")
        if isinstance(text, list):  # some relays return content blocks
            text = "".join(
                part.get("text", "") for part in text if isinstance(part, dict)
            )
        # Reasoning-only responses still carry prose in ``reasoning_content``.
        if not text:
            text = message.get("reasoning_content") or ""
        return (text or "").strip()

    async def _post_with_fallback(
        self, payload_fn, **kwargs: Any
    ) -> tuple[Dict[str, Any], OpenAICompatibleConfig]:
        """POST to each rail in order; return the first JSON body that parses."""
        errors: List[str] = []
        for rail in self._rails():
            try:
                response = await self._http().post(
                    rail.chat_url(),
                    headers=rail.headers(),
                    json=payload_fn(rail),
                    **kwargs,
                )
                if response.status_code >= 400:
                    errors.append(
                        f"{rail.label}: HTTP {response.status_code} {response.text[:200]}"
                    )
                    continue
                return response.json(), rail
            except (httpx.HTTPError, ValueError) as exc:
                errors.append(f"{rail.label}: {type(exc).__name__} {exc}")
                continue
        raise RuntimeError("all LLM rails failed → " + " | ".join(errors))

    # ── public API ──────────────────────────────────────────────────────────

    async def invoke(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> str:
        """Send a chat completion and return the assistant text."""
        data, rail = await self._post_with_fallback(
            lambda rail: self._body(
                rail, system_prompt, messages, max_tokens, False, **kwargs
            )
        )
        self._active_provider = rail.label
        self._active_model = rail.model
        text = self._extract_text(data)
        if not text:
            finish = (data.get("choices") or [{}])[0].get("finish_reason")
            logger.warning(
                "Empty LLM text from %s (finish_reason=%s)", rail.label, finish
            )
        return text

    async def invoke_with_tools(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> LLMResponse:
        """Send a chat completion with OpenAI-style function tools."""

        def payload(rail: OpenAICompatibleConfig) -> Dict[str, Any]:
            body = self._body(
                rail, system_prompt, messages, max_tokens, False, **kwargs
            )
            if tools:
                body["tools"] = tools
            return body

        data, rail = await self._post_with_fallback(payload)
        self._active_provider = rail.label
        self._active_model = rail.model
        choice = (data.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        calls: List[ToolCall] = []
        for call in message.get("tool_calls") or []:
            fn = call.get("function") or {}
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {"_raw": fn.get("arguments")}
            calls.append(
                ToolCall(id=call.get("id", ""), name=fn.get("name", ""), input=args)
            )
        return LLMResponse(
            text=self._extract_text(data),
            tool_calls=calls,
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
        """Yield assistant text chunks from the first rail that streams.

        SSE frames are ``data: {...}`` lines; ``[DONE]`` terminates.  A rail that
        fails *before* emitting any content is skipped, so a dead gateway falls
        through to the secondary rail without the user seeing an error.
        """
        errors: List[str] = []
        for rail in self._rails():
            emitted = False
            body = self._body(rail, system_prompt, messages, max_tokens, True, **kwargs)
            try:
                async with self._http().stream(
                    "POST", rail.chat_url(), headers=rail.headers(), json=body
                ) as response:
                    if response.status_code >= 400:
                        await response.aread()
                        errors.append(f"{rail.label}: HTTP {response.status_code}")
                        continue
                    self._active_provider = rail.label
                    self._active_model = rail.model
                    async for line in response.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        chunk = line[5:].strip()
                        if chunk == "[DONE]":
                            return
                        try:
                            delta = json.loads(chunk)["choices"][0].get("delta") or {}
                        except json.JSONDecodeError, KeyError, IndexError:
                            continue
                        piece = delta.get("content") or ""
                        if piece:
                            emitted = True
                            yield piece
                    if emitted:
                        return
                    errors.append(f"{rail.label}: empty stream")
            except httpx.HTTPError as exc:
                errors.append(f"{rail.label}: {type(exc).__name__} {exc}")
                if emitted:
                    return
                continue
        raise RuntimeError("all LLM rails failed to stream → " + " | ".join(errors))

    async def health_check(self) -> bool:
        """Return True when either rail answers its ``/models`` endpoint."""
        for rail in self._rails():
            try:
                response = await self._http().get(
                    rail.models_url(),
                    headers=rail.headers(),
                    timeout=httpx.Timeout(8.0),
                )
                if response.status_code < 400:
                    return True
            except httpx.HTTPError as exc:
                logger.warning("Rail %s health check failed: %s", rail.label, exc)
        return False

    async def aclose(self) -> None:
        """Close the HTTP client when this instance created it."""
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None
