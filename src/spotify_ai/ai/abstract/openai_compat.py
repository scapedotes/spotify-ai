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

import inspect
import json
import logging
import time
from collections.abc import AsyncGenerator
from typing import Any, Dict, List, Optional

import httpx

from spotify_ai.ai.abstract.interfaces import LLMClient, LLMResponse, ToolCall

logger = logging.getLogger(__name__)

_DEFAULT_TIMEOUT = httpx.Timeout(connect=10.0, read=120.0, write=30.0, pool=10.0)
#: A single non-streaming attempt must not hold the turn for two minutes: a
#: stalled rail fails over in ~35 s instead of blocking the chat.  Streaming
#: keeps the longer default because a slow token stream is still useful.
_ATTEMPT_TIMEOUT = httpx.Timeout(connect=5.0, read=35.0, write=15.0, pool=5.0)
#: Cooldown windows for a rail that just failed at the transport/auth layer.
_RAIL_COOLDOWN_AUTH = 60.0
_RAIL_COOLDOWN_TRANSIENT = 20.0


def _is_forbidden_model(model: str) -> bool:
    """Block retired/disallowed Azure or gpt-4.1 model routes."""
    low = (model or "").strip().lower()
    return (
        low.startswith("gpt-4.1")
        or "/gpt-4.1" in low
        or low.startswith("azure")
        or low.startswith("az6/")
    )


def _normalize_tools(tools: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Normalise Anthropic-style or OpenAI-style tool schemas to OpenAI wire format."""
    normalised: List[Dict[str, Any]] = []
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        if tool.get("type") == "function" and isinstance(tool.get("function"), dict):
            fn = tool["function"]
            normalised.append(
                {
                    "type": "function",
                    "function": {
                        "name": fn.get("name", ""),
                        "description": fn.get("description", ""),
                        "parameters": fn.get("parameters")
                        or {"type": "object", "properties": {}},
                    },
                }
            )
            continue
        name = tool.get("name", "")
        if not name:
            continue
        params = (
            tool.get("input_schema")
            or tool.get("parameters")
            or {"type": "object", "properties": {}}
        )
        normalised.append(
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": tool.get("description", ""),
                    "parameters": params,
                },
            }
        )
    return normalised


def _normalize_messages(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Translate Anthropic ``tool_use`` / ``tool_result`` blocks into OpenAI wire messages."""
    wire: List[Dict[str, Any]] = []
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role", "user")
        content = msg.get("content")
        if not isinstance(content, list):
            wire.append(dict(msg))
            continue

        # Tool result list from a user turn becomes one OpenAI ``tool`` message per block.
        tool_results = [
            b for b in content if isinstance(b, dict) and b.get("type") == "tool_result"
        ]
        if role == "user" and tool_results:
            for block in tool_results:
                raw_content = block.get("content", "")
                if not isinstance(raw_content, str):
                    raw_content = json.dumps(raw_content, default=str)
                wire.append(
                    {
                        "role": "tool",
                        "tool_call_id": block.get("tool_use_id") or block.get("id", ""),
                        "content": raw_content,
                    }
                )
            text_tail = "\n".join(
                b.get("text", "")
                for b in content
                if isinstance(b, dict) and b.get("type") == "text" and b.get("text")
            )
            if text_tail:
                wire.append({"role": "user", "content": text_tail})
            continue

        # Assistant block list with ``tool_use`` becomes assistant ``content`` + ``tool_calls``.
        tool_uses = [
            b for b in content if isinstance(b, dict) and b.get("type") == "tool_use"
        ]
        if role == "assistant" and tool_uses:
            texts = [
                b.get("text", "")
                for b in content
                if isinstance(b, dict) and b.get("type") == "text" and b.get("text")
            ]
            oai_calls = [
                {
                    "id": b.get("id", ""),
                    "type": "function",
                    "function": {
                        "name": b.get("name", ""),
                        "arguments": json.dumps(b.get("input") or {}),
                    },
                }
                for b in tool_uses
            ]
            wire.append(
                {
                    "role": "assistant",
                    "content": "\n".join(texts) if texts else "",
                    "tool_calls": oai_calls,
                }
            )
            continue

        # Generic list of text/mixed blocks -> concatenate text segments.
        joined = "\n".join(
            b.get("text", "") if isinstance(b, dict) else str(b) for b in content
        ).strip()
        wire.append({"role": role, "content": joined})
    return wire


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
        self._extra_rails: List[OpenAICompatibleConfig] = []
        for idx, extra in enumerate(cfg.get("fallback_rails") or ()):
            if not isinstance(extra, dict):
                continue
            self._extra_rails.append(
                OpenAICompatibleConfig(
                    base_url=extra.get("base_url", ""),
                    api_key=extra.get("api_key", ""),
                    model=extra.get("model", ""),
                    extra_headers=extra.get("extra_headers"),
                    label=extra.get("label") or f"fallback-{idx + 2}",
                )
            )
        self._client: Optional[httpx.AsyncClient] = cfg.get("http_client")
        self._owns_client = self._client is None
        self._active_provider = ""
        self._active_model = ""
        #: Raw provider-reported ``usage`` payload from the latest call, when
        #: the upstream returned one.  The wrapping ``LLMClient`` normalizes it
        #: through ``record_provider_usage``; keeping it here is what makes
        #: ordinary compat turns report provider tokens instead of estimates.
        self.last_usage: Optional[Dict[str, Any]] = None
        # Rail label -> monotonic deadline. A rail that answers auth/billing
        # failures (401/402/403) is skipped for the cooldown instead of being
        # probed again on every one of a turn's sequential model calls.
        self._rail_dead_until: dict[str, float] = {}

    # ── plumbing ────────────────────────────────────────────────────────────

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=_DEFAULT_TIMEOUT)
        return self._client

    def _rails(self) -> List[OpenAICompatibleConfig]:
        candidates = [self._primary, self._fallback, *self._extra_rails]
        rails: List[OpenAICompatibleConfig] = []
        seen: set[tuple[str, str]] = set()
        for r in candidates:
            if not r.enabled or _is_forbidden_model(r.model):
                continue
            key = (r.base_url.rstrip("/"), r.model)
            if key in seen:
                continue
            seen.add(key)
            rails.append(r)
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
        wire.extend(_normalize_messages(messages))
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
    def _usage_from(data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Return the raw provider ``usage`` mapping when one was reported."""
        usage = data.get("usage") if isinstance(data, dict) else None
        return dict(usage) if isinstance(usage, dict) and usage else None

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
        self, payload_fn, *, detect_unsupported_tools: bool = False, **kwargs: Any
    ) -> tuple[Dict[str, Any], OpenAICompatibleConfig]:
        """POST to each rail in order; return the first JSON body that parses."""
        errors: List[str] = []
        tool_rejections = 0
        attempts = 0
        now = time.monotonic()
        rails = self._rails()
        alive = [r for r in rails if self._rail_dead_until.get(r.label, 0.0) <= now]
        # Never skip every rail: if all are marked dead, probe them all again
        # rather than failing a turn with no upstream attempt at all.
        candidates = alive or rails
        for rail in candidates:
            attempts += 1
            post_kwargs = dict(kwargs)
            post_kwargs.setdefault("timeout", _ATTEMPT_TIMEOUT)
            try:
                response = await self._http().post(
                    rail.chat_url(),
                    headers=rail.headers(),
                    json=payload_fn(rail),
                    **post_kwargs,
                )
                if response.status_code >= 400:
                    body_snippet = response.text[:200]
                    errors.append(
                        f"{rail.label}: HTTP {response.status_code} {body_snippet}"
                    )
                    if response.status_code in (401, 402, 403):
                        # Auth/billing dead: cool the rail down for a minute so
                        # one bad key does not add a failed round-trip to every
                        # model call inside the same turn.
                        self._rail_dead_until[rail.label] = (
                            time.monotonic() + _RAIL_COOLDOWN_AUTH
                        )
                    elif response.status_code >= 500:
                        self._rail_dead_until[rail.label] = (
                            time.monotonic() + _RAIL_COOLDOWN_TRANSIENT
                        )
                    low = body_snippet.lower()
                    if (
                        detect_unsupported_tools
                        and response.status_code == 400
                        and ("tool" in low or "function" in low)
                    ):
                        tool_rejections += 1
                    continue
                self._rail_dead_until.pop(rail.label, None)
                return response.json(), rail
            except (httpx.HTTPError, ValueError) as exc:
                errors.append(f"{rail.label}: {type(exc).__name__} {exc}")
                # Timeouts / refused connections / truncated bodies cool the
                # rail down too, so a blackholed endpoint is not re-waited on
                # every sequential model call in the same turn.
                self._rail_dead_until[rail.label] = (
                    time.monotonic() + _RAIL_COOLDOWN_TRANSIENT
                )
                continue
        if detect_unsupported_tools and attempts > 0 and tool_rejections == attempts:
            raise NotImplementedError(
                "Model/rail rejected tool schemas: " + " | ".join(errors)
            )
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
        self.last_usage = None
        data, rail = await self._post_with_fallback(
            lambda rail: self._body(
                rail, system_prompt, messages, max_tokens, False, **kwargs
            )
        )
        self._active_provider = rail.label
        self._active_model = rail.model
        self.last_usage = self._usage_from(data)
        text = self._extract_text(data)
        if not text:
            finish = (data.get("choices") or [{}])[0].get("finish_reason")
            logger.warning(
                "Empty LLM text from %s (finish_reason=%s)", rail.label, finish
            )
        return text

    @staticmethod
    def _parse_tool_args(raw_args: Any) -> Dict[str, Any]:
        if isinstance(raw_args, dict):
            return raw_args
        try:
            parsed = json.loads(raw_args or "{}")
        except json.JSONDecodeError, TypeError:
            return {"_raw": raw_args}
        return parsed if isinstance(parsed, dict) else {"_raw": raw_args}

    async def invoke_with_tools(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> LLMResponse:
        """Send a chat completion with OpenAI-style or Anthropic-style function tools.

        When ``stream=True`` is passed, the completion is consumed as SSE: text
        deltas are forwarded to the ``on_text`` callback (if given) while
        ``delta.tool_calls`` fragments are accumulated and returned as the same
        :class:`LLMResponse`.  If streaming fails for any reason (rail down,
        malformed stream, mid-stream transport error) the call falls back to the
        ordinary non-streaming request, without invoking ``on_text`` — the caller
        then renders the complete answer from ``LLMResponse.text``.
        """
        self.last_usage = None
        stream = bool(kwargs.pop("stream", False))
        on_text = kwargs.pop("on_text", None)
        norm_tools = _normalize_tools(tools)

        if stream:
            try:
                return await self._invoke_with_tools_stream(
                    system_prompt,
                    messages,
                    norm_tools,
                    max_tokens,
                    on_text,
                    **kwargs,
                )
            except Exception as exc:  # noqa: BLE001 — any stream failure falls back
                logger.warning(
                    "Streaming tool call failed (%s: %s) — retrying non-streaming",
                    type(exc).__name__,
                    exc,
                )

        def payload(rail: OpenAICompatibleConfig) -> Dict[str, Any]:
            body = self._body(
                rail, system_prompt, messages, max_tokens, False, **kwargs
            )
            if norm_tools:
                body["tools"] = norm_tools
            return body

        data, rail = await self._post_with_fallback(
            payload, detect_unsupported_tools=bool(norm_tools)
        )
        self._active_provider = rail.label
        self._active_model = rail.model
        self.last_usage = self._usage_from(data)
        choice = (data.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        calls: List[ToolCall] = []
        for call in message.get("tool_calls") or []:
            fn = call.get("function") or {}
            calls.append(
                ToolCall(
                    id=call.get("id", ""),
                    name=fn.get("name", ""),
                    input=self._parse_tool_args(fn.get("arguments")),
                )
            )
        return LLMResponse(
            text=self._extract_text(data),
            tool_calls=calls,
            stop_reason=choice.get("finish_reason"),
            usage=data.get("usage") or {},
        )

    async def _invoke_with_tools_stream(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        norm_tools: List[Dict[str, Any]],
        max_tokens: int,
        on_text: Any,
        **kwargs: Any,
    ) -> LLMResponse:
        """Stream a tool-calling completion, accumulating text + tool-call deltas.

        Raises on any failure so :meth:`invoke_with_tools` can fall back to the
        non-streaming path; the caller's ``on_text`` sink is only invoked for
        deltas that actually arrived.
        """
        errors: List[str] = []
        now = time.monotonic()
        rails = self._rails()
        alive = [r for r in rails if self._rail_dead_until.get(r.label, 0.0) <= now]
        for rail in alive or rails:
            body = self._body(rail, system_prompt, messages, max_tokens, True, **kwargs)
            if norm_tools:
                body["tools"] = norm_tools
            content_parts: List[str] = []
            reasoning_parts: List[str] = []
            tool_slots: Dict[int, Dict[str, Any]] = {}
            finish_reason: Optional[str] = None
            usage: Dict[str, Any] = {}
            saw_tool_calls = False
            emitted = False
            try:
                async with self._http().stream(
                    "POST", rail.chat_url(), headers=rail.headers(), json=body
                ) as response:
                    if response.status_code >= 400:
                        await response.aread()
                        snippet = response.text[:200]
                        errors.append(
                            f"{rail.label}: HTTP {response.status_code} {snippet}"
                        )
                        if response.status_code in (401, 402, 403):
                            self._rail_dead_until[rail.label] = (
                                time.monotonic() + _RAIL_COOLDOWN_AUTH
                            )
                        elif response.status_code >= 500:
                            self._rail_dead_until[rail.label] = (
                                time.monotonic() + _RAIL_COOLDOWN_TRANSIENT
                            )
                        continue
                    self._rail_dead_until.pop(rail.label, None)
                    self._active_provider = rail.label
                    self._active_model = rail.model
                    async for line in response.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        chunk = line[5:].strip()
                        if chunk == "[DONE]":
                            break
                        try:
                            payload = json.loads(chunk)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(payload.get("usage"), dict):
                            usage = payload["usage"]
                        choices = payload.get("choices") or []
                        if not choices:
                            continue
                        choice = choices[0] or {}
                        delta = choice.get("delta") or {}
                        if choice.get("finish_reason"):
                            finish_reason = choice["finish_reason"]
                        tool_deltas = delta.get("tool_calls") or []
                        if tool_deltas:
                            saw_tool_calls = True
                            for tc in tool_deltas:
                                if not isinstance(tc, dict):
                                    continue
                                idx = tc.get("index", 0)
                                try:
                                    idx = int(idx)
                                except TypeError, ValueError:
                                    idx = 0
                                slot = tool_slots.setdefault(
                                    idx, {"id": "", "name": "", "arguments": ""}
                                )
                                if tc.get("id"):
                                    slot["id"] = tc["id"]
                                fn = tc.get("function") or {}
                                if fn.get("name"):
                                    slot["name"] += fn["name"]
                                if fn.get("arguments"):
                                    slot["arguments"] += fn["arguments"]
                        piece = delta.get("content") or ""
                        if piece:
                            content_parts.append(piece)
                            # Text that accompanies tool-call deltas is the
                            # model's preamble, not the final answer — never
                            # forward it to the user-facing sink.
                            if on_text is not None and not saw_tool_calls:
                                emitted = True
                                result = on_text(piece)
                                if inspect.isawaitable(result):
                                    await result
                        elif delta.get("reasoning_content"):
                            reasoning_parts.append(delta["reasoning_content"] or "")
            except (httpx.HTTPError, ValueError, RuntimeError) as exc:
                errors.append(f"{rail.label}: {type(exc).__name__} {exc}")
                self._rail_dead_until[rail.label] = (
                    time.monotonic() + _RAIL_COOLDOWN_TRANSIENT
                )
                if emitted:
                    raise RuntimeError(
                        f"{rail.label}: mid-stream failure {type(exc).__name__}: {exc}"
                    ) from exc
                continue

            if not content_parts and not reasoning_parts and not tool_slots:
                errors.append(f"{rail.label}: empty stream")
                continue

            calls: List[ToolCall] = []
            for idx in sorted(tool_slots):
                slot = tool_slots[idx]
                calls.append(
                    ToolCall(
                        id=slot.get("id", ""),
                        name=slot.get("name", ""),
                        input=self._parse_tool_args(slot.get("arguments") or "{}"),
                    )
                )
            text = "".join(content_parts).strip() or "".join(reasoning_parts).strip()
            self.last_usage = usage or None
            return LLMResponse(
                text=text,
                tool_calls=calls,
                stop_reason=finish_reason,
                usage=usage,
            )
        raise RuntimeError(
            "all LLM rails failed to stream tools → " + " | ".join(errors)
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
        self.last_usage = None
        errors: List[str] = []
        now = time.monotonic()
        rails = self._rails()
        alive = [r for r in rails if self._rail_dead_until.get(r.label, 0.0) <= now]
        for rail in alive or rails:
            emitted = False
            usage: Optional[Dict[str, Any]] = None
            body = self._body(rail, system_prompt, messages, max_tokens, True, **kwargs)
            try:
                async with self._http().stream(
                    "POST", rail.chat_url(), headers=rail.headers(), json=body
                ) as response:
                    if response.status_code >= 400:
                        await response.aread()
                        errors.append(f"{rail.label}: HTTP {response.status_code}")
                        if response.status_code in (401, 402, 403):
                            self._rail_dead_until[rail.label] = (
                                time.monotonic() + _RAIL_COOLDOWN_AUTH
                            )
                        elif response.status_code >= 500:
                            self._rail_dead_until[rail.label] = (
                                time.monotonic() + _RAIL_COOLDOWN_TRANSIENT
                            )
                        continue
                    self._rail_dead_until.pop(rail.label, None)
                    self._active_provider = rail.label
                    self._active_model = rail.model
                    async for line in response.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        chunk = line[5:].strip()
                        if chunk == "[DONE]":
                            self.last_usage = usage
                            return
                        try:
                            payload = json.loads(chunk)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(payload, dict) and isinstance(
                            payload.get("usage"), dict
                        ):
                            captured = self._usage_from(payload)
                            if captured:
                                usage = captured
                        try:
                            delta = payload["choices"][0].get("delta") or {}
                        except KeyError, IndexError, TypeError:
                            continue
                        piece = delta.get("content") or ""
                        if piece:
                            emitted = True
                            yield piece
                    self.last_usage = usage
                    if emitted:
                        return
                    errors.append(f"{rail.label}: empty stream")
            except httpx.HTTPError as exc:
                errors.append(f"{rail.label}: {type(exc).__name__} {exc}")
                self._rail_dead_until[rail.label] = (
                    time.monotonic() + _RAIL_COOLDOWN_TRANSIENT
                )
                self.last_usage = usage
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
