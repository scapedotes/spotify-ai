"""LLM client wrapping a local Anthropic Messages proxy with Bedrock fallback.

Usage::

    client = LLMClient()
    answer = await client.invoke("You are a helpful assistant.", [
        {"role": "user", "content": "What is the capital of France?"},
    ])
    print(answer)

Streaming::

    async for chunk in client.stream("You are a poet.", [
        {"role": "user", "content": "Write a haiku."},
    ]):
        print(chunk, end="", flush=True)
"""

import json
import logging
import time
from collections.abc import AsyncGenerator
from typing import Any

import httpx
import tenacity

from spotify_ai.ai.abstract.aws_bedrock import AWSBedrockClient
from spotify_ai.ai.abstract.interfaces import LLMResponse, ToolCall
from spotify_ai.ai.abstract.openai_compat import OpenAICompatibleClient
from spotify_ai.ai.abstract.service import UniversalLLMService
from spotify_ai.ai.chat_usage import clear_usage, record_provider_usage
from spotify_ai.ai.rail_circuit import global_rail_circuit
from spotify_ai.analytics.telemetry import global_telemetry
from spotify_ai.ai import runtime_llm
from spotify_ai.config.settings import Settings
from spotify_ai.observability.instruments import llm_span

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------


class LLMClient:
    """Asynchronous LLM client with proxy (primary) and Bedrock (fallback).

    The **proxy** provider (default) sends requests to a local Anthropic
    Messages API proxy via ``httpx.AsyncClient``.

    The **bedrock** provider calls the AWS Bedrock Converse API synchronously
    (wrapped in a thread executor so it does not block the event loop).

    Retries are handled by ``tenacity`` with exponential backoff (3 attempts).
    """

    supports_tool_calling: bool = True

    def __init__(
        self,
        settings: Settings | None = None,
        http_client: httpx.AsyncClient | None = None,
        rail: str = "chat",
    ) -> None:
        """Initialise the client.

        Args:
            settings: Application settings (defaults to ``Settings()``).
            http_client: Optional shared httpx client.  A new one is created
                when ``None``.
            rail: Which LLM rail this client speaks on — ``chat`` for the
                interactive model, ``fallback`` for the chat failover endpoint,
                ``background`` for the learning/enrichment rail.
        """
        self.settings = settings or Settings()
        self.rail = rail
        self._http_client = http_client
        self._aws_bedrock_client: AWSBedrockClient | None = None
        self._universal_service: UniversalLLMService | None = None
        self._compat_client: OpenAICompatibleClient | None = None
        self._compat_signature = ""
        self._universal_signature = ""
        self._active_provider: str = ""  # populated during invoke for transparency
        self._active_model: str = ""
        self._last_usage: dict[str, Any] | None = None
        self._last_fallback_reason: str | None = None
        self._skipped_rails: list[str] = []

    def last_turn_telemetry(self) -> dict[str, Any]:
        """Compact per-turn provider, fallback, and dead-rail skip telemetry (P4.2)."""
        return {
            "provider": self._active_provider,
            "model": self._active_model,
            "fallback_reason": self._last_fallback_reason,
            "skipped_rails": list(self._skipped_rails),
        }

    # ── Internal: rail resolution ───────────────────────────────────────────

    @property
    def _rail_provider(self) -> str:
        """Return the provider name for this client's rail."""
        selection = self._runtime_selection
        if selection is not None:
            return selection.kind
        if self.rail == "chat":
            return self.settings.llm_provider
        return str(self.settings.get_llm_config(self.rail).get("provider", ""))

    @property
    def _runtime_selection(self) -> runtime_llm.RuntimeSelection | None:
        """The runtime override for the chat rail, if one is installed.

        Only the interactive rail honours it: background/enrichment work is
        intentionally pinned to the deployment's configured model.
        """
        if self.rail != "chat":
            return None
        return runtime_llm.current_selection(self.settings)

    @property
    def _rail_config(self) -> dict[str, Any]:
        """Return the provider config dict for this client's rail."""
        config = self.settings.get_llm_config(self.rail)
        selection = self._runtime_selection
        if selection is not None:
            config = runtime_llm.apply_to_config(selection, config, self.settings)
        return config

    # ── Internal: transport helpers ─────────────────────────────────────────

    async def _ensure_http_client(self) -> httpx.AsyncClient:
        """Return a reusable :class:`httpx.AsyncClient`."""
        if self._http_client is None or self._http_client.is_closed:
            self._http_client = httpx.AsyncClient(timeout=httpx.Timeout(120.0))
        return self._http_client

    def _ensure_aws_bedrock_client(self) -> AWSBedrockClient:
        """Lazy-init and return an AWSBedrockClient."""
        if self._aws_bedrock_client is None:
            bedrock_config = {
                "model_id": self.settings.bedrock_claude_model_id,
                "region": self.settings.bedrock_region,
                "claude_model_id": self.settings.bedrock_claude_model_id,
                "fallback_model_id": self.settings.bedrock_fallback_model_id,
            }
            self._aws_bedrock_client = AWSBedrockClient(bedrock_config)
        return self._aws_bedrock_client

    def _build_compat_config(self) -> dict[str, Any]:
        """Build OpenAI-compatible rail config with automatic multi-rail failover."""
        config = dict(self._rail_config)
        if self.rail != "chat":
            return config

        fallback_rails: list[dict[str, Any]] = list(config.get("fallback_rails") or [])
        selection = self._runtime_selection
        # When a runtime selection overrides the primary rail (or when a relay errors),
        # keep .env's primary and fallback rails plus 9Router in the failover chain.
        env_base = self.settings.llm_resolved_base_url
        env_model = self.settings.llm_model
        if selection is not None and env_base and env_model:
            fallback_rails.append(
                {
                    "base_url": env_base,
                    "api_key": self.settings.llm_api_key,
                    "model": env_model,
                    "label": "env-primary",
                }
            )
        fb_base = self.settings.llm_resolved_fallback_base_url
        fb_model = self.settings.llm_fallback_model
        if fb_base and fb_model:
            fallback_rails.append(
                {
                    "base_url": fb_base,
                    "api_key": self.settings.llm_fallback_api_key,
                    "model": fb_model,
                    "label": "env-fallback",
                }
            )
        nine_spec = runtime_llm.PROVIDERS.get("9router", {})
        nine_key = runtime_llm.provider_key(self.settings, "9router")
        nine_url = str(nine_spec.get("default_base_url") or "")
        nine_model = str(nine_spec.get("default_model") or "")
        if (
            nine_url
            and nine_model
            and (nine_key or (env_base and "127.0.0.1" in env_base))
        ):
            fallback_rails.append(
                {
                    "base_url": nine_url,
                    "api_key": nine_key,
                    "model": nine_model,
                    "label": "9router",
                }
            )
        config["fallback_rails"] = [
            rail
            for rail in fallback_rails
            if not str(rail.get("model") or "")
            .lower()
            .startswith(("gpt-4.1", "azure", "az6/"))
        ]
        return config

    def _ensure_compat_client(self) -> OpenAICompatibleClient:
        """Lazy-init the OpenAI-compatible client with multi-rail failover."""
        signature = runtime_llm.config_signature(self._runtime_selection)
        if self._compat_client is None or signature != self._compat_signature:
            self._compat_client = OpenAICompatibleClient(self._build_compat_config())
            self._compat_signature = signature
        return self._compat_client

    def _ensure_universal_service(self) -> UniversalLLMService:
        """Lazy-init a UniversalLLMService for the client's rail provider."""
        signature = (
            runtime_llm.config_signature(self._runtime_selection) or f"rail:{self.rail}"
        )
        if self._universal_service is None or (
            self._universal_signature and signature != self._universal_signature
        ):
            provider = self._rail_provider
            self._universal_service = UniversalLLMService(provider, self._rail_config)
            self._universal_signature = signature
        return self._universal_service

    # ── Connectivity check ──────────────────────────────────────────────────

    async def check_connectivity(self) -> bool:
        """Check whether the LLM provider is reachable.

        For the **proxy** provider, pings the ``/v1/models`` endpoint
        (derived from ``proxy_endpoint``) and returns ``True`` on a
        2xx response.

        For other providers, a lightweight ``invoke`` call is used.

        This method does **not** raise on failure — it logs a warning
        and returns ``False`` so callers can decide how to handle
        unreachability.

        Returns:
            ``True`` when the provider responds successfully,
            ``False`` otherwise.
        """
        if self.settings.llm_provider == "openai_compatible":
            return await self._ensure_compat_client().health_check()

        if self.settings.llm_provider == "proxy":
            client = await self._ensure_http_client()
            models_url = self.settings.proxy_endpoint.replace(
                "/chat/completions", "/models", 1
            )
            try:
                response = await client.get(
                    models_url,
                    headers={"Authorization": f"Bearer {self.settings.proxy_token}"},
                    timeout=httpx.Timeout(10.0),
                )
                response.raise_for_status()
                return True
            except (httpx.HTTPError, httpx.TimeoutException, ConnectionError) as exc:
                logger.warning("Proxy connectivity check failed: %s", exc)
                return False

        # For other providers, try a minimal invoke
        try:
            await self.invoke(
                "You are a test system.",
                [{"role": "user", "content": "Reply OK only."}],
                max_tokens=10,
            )
            return True
        except Exception as exc:
            logger.warning(
                "Provider connectivity check failed (%s): %s",
                self.settings.llm_provider,
                exc,
            )
            return False

    # ── Provider info ────────────────────────────────────────────────────────

    def _provider_info(self) -> dict[str, str]:
        """Return the current active provider and model identifiers.

        Does not reflect runtime fallback decisions — use the return value of
        :meth:`invoke` (via ``_provider_info``) for that.
        """
        if self.settings.llm_provider == "openai_compatible":
            selection = self._runtime_selection
            default_model = (
                selection.model if selection is not None else self.settings.llm_model
            )
            return {
                "provider": self._active_provider
                or (
                    selection.provider if selection is not None else "openai_compatible"
                ),
                "model": self._active_model or default_model,
            }
        if self.settings.llm_provider == "proxy":
            return {"provider": "proxy", "model": self.settings.proxy_model}
        if self.settings.llm_provider == "bedrock":
            return {
                "provider": "bedrock",
                "model": self.settings.bedrock_claude_model_id,
            }
        llm_config = self.settings.get_llm_config()
        return {
            "provider": self.settings.llm_provider,
            "model": llm_config.get(
                "model_id", llm_config.get("deployment_name", "unknown")
            ),
        }

    # ── Usage capture ───────────────────────────────────────────────────────

    @property
    def last_usage(self) -> dict[str, Any] | None:
        """Return a copy of normalized provider usage from the latest call."""
        if self._last_usage is None:
            return None
        return dict(self._last_usage)

    def _begin_call_usage(self) -> None:
        """Clear last-call usage so a stale or usage-less call reports ``None``."""
        self._last_usage = None
        clear_usage(self)

    def _record_usage(
        self,
        raw_usage: Any,
        *,
        provider: str | None = None,
        model: str | None = None,
    ) -> dict[str, Any] | None:
        """Capture provider-reported usage for this call when it is usable."""
        return record_provider_usage(
            raw_usage,
            provider=provider or self._active_provider or None,
            model=model or self._active_model or None,
            client=self,
        )

    # ── High-level public methods ───────────────────────────────────────────

    async def invoke(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> str:
        """Send a prompt to the LLM and return the concatenated text response.

        Implements a fallback chain:
          proxy → Bedrock (Claude) → Bedrock (fallback model)

        On ``llm_provider="proxy"``, if the proxy call fails with an HTTP or
        connection error, the client falls back to Bedrock Claude.  If that
        also fails, it tries the Bedrock fallback model.

        On ``llm_provider="bedrock"``, the primary Claude model is tried first;
        on RuntimeError the fallback model is used.

        Args:
            system_prompt: System-level instruction text.
            messages: Conversation history (e.g.
                ``[{"role": "user", "content": "..."}]``).
            max_tokens: Maximum tokens in the response.
            **kwargs: Additional parameters forwarded to the API
                (e.g. ``temperature``, ``top_p``).

        Returns:
            The text from all text content blocks, joined with newlines.
            If no text block is present, falls back to thinking content.
        """
        # I-13: one span, one counter, one histogram per LLM call, on whatever
        # rail the call actually took — including a call a failover produced,
        # which is its own (nested) span on its own rail.
        # v0.2 · apply this turn's generation controls (temperature / max tokens
        # / reasoning effort / persona prompt) from the chat composer popover.
        gen_options = runtime_llm.get_generation_options()
        if gen_options:
            persona_prompt = gen_options.get("persona_prompt")
            if persona_prompt:
                system_prompt = f"{persona_prompt}\n\n{system_prompt}"
            temperature = gen_options.get("temperature")
            if temperature is not None:
                kwargs["temperature"] = float(temperature)
            requested_max = gen_options.get("max_tokens")
            if requested_max:
                max_tokens = min(int(max_tokens), int(requested_max))
            if gen_options.get("reasoning_effort") == "deep" and max_tokens < 3072:
                max_tokens = 3072
        self._begin_call_usage()
        with llm_span(self, operation="invoke") as handle:
            text = await self._invoke_inner(
                system_prompt, messages, max_tokens, **kwargs
            )
            handle.set_attribute("response_chars", len(text))
            return text

    async def _invoke_inner(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> str:
        """The provider dispatch behind :meth:`invoke` (I-13 instruments it)."""
        kwargs.setdefault("thinking", {"type": "disabled"})
        provider = self._rail_provider

        if self.rail == "chat" and provider == "openai_compatible":
            t0 = time.monotonic()
            compat = self._ensure_compat_client()
            text = await compat.invoke(system_prompt, messages, max_tokens, **kwargs)
            self._active_provider = compat._active_provider or "openai_compatible"
            self._active_model = compat._active_model or self.settings.llm_model
            compat_usage = self._record_usage(
                getattr(compat, "last_usage", None),
                provider=self._active_provider,
                model=self._active_model,
            )
            if compat_usage is not None:
                global_telemetry.record_llm_call(
                    prompt_tokens=compat_usage["tokens_in"] or 0,
                    completion_tokens=compat_usage["tokens_out"] or 0,
                    latency_ms=(time.monotonic() - t0) * 1000,
                    model=self._active_model,
                )
            else:
                global_telemetry.record_llm_call(
                    prompt_tokens=0,
                    completion_tokens=max(1, len(text) // 4),
                    latency_ms=(time.monotonic() - t0) * 1000,
                    model=self._active_model,
                )
            logger.info(
                "LLM invoke via openai_compatible rail %s (%s)",
                self._active_provider,
                self._active_model,
            )
            return text

        if self.rail == "chat" and provider == "proxy":
            self._active_provider = "proxy"
            self._active_model = self.settings.proxy_model
            logger.info(
                "LLM invoke via proxy: %s",
                self._active_model,
            )
            try:
                data = await self._invoke_proxy(
                    system_prompt, messages, max_tokens, **kwargs
                )
                return _extract_text(data.get("content", []))
            except (httpx.HTTPError, httpx.TimeoutException, ConnectionError) as exc:
                logger.warning("Proxy failed (%s: %s)", type(exc).__name__, exc)
                if self.settings.has_fallback_rail():
                    return await self._invoke_fallback_rail(
                        system_prompt, messages, max_tokens, **kwargs
                    )
                logger.warning("Falling back to Bedrock Claude…")
                return await self._fallback_bedrock_claude(
                    system_prompt,
                    messages,
                    max_tokens,
                    **kwargs,
                )
        elif self.rail == "chat" and provider == "bedrock":
            return await self._fallback_bedrock_claude(
                system_prompt,
                messages,
                max_tokens,
                **kwargs,
            )

        # Universal provider (google_genai, google_vertexai, openai_compatible, …)
        self._last_fallback_reason = None
        self._skipped_rails = []
        if (
            self.rail == "chat"
            and self.settings.has_fallback_rail()
            and global_rail_circuit.is_open(provider)
        ):
            self._skipped_rails.append(provider)
            self._last_fallback_reason = f"skipped_dead_rail:{provider}"
            logger.info(
                "Auto-skipping open dead rail %s (%s) — routing directly to failover.",
                provider,
                global_rail_circuit.skip_reason(provider) or "cooldown",
            )
            return await self._invoke_fallback_rail(
                system_prompt, messages, max_tokens, **kwargs
            )

        self._active_provider = provider
        llm_config = self._rail_config
        self._active_model = llm_config.get(
            "model_id",
            llm_config.get("deployment_name", provider),
        )
        logger.info("LLM invoke via universal provider: %s", self._active_provider)
        svc = self._ensure_universal_service()
        t0 = time.monotonic()
        try:
            text_response = await svc.invoke(
                system_prompt, messages, max_tokens, **kwargs
            )
        except (RuntimeError, httpx.HTTPError, OSError, ValueError) as exc:
            global_rail_circuit.record_failure(provider, exc)
            if self.rail == "chat" and self.settings.has_fallback_rail():
                self._last_fallback_reason = f"{type(exc).__name__}:{provider}"
                logger.warning(
                    "Primary chat rail %s failed (%s: %s) — using failover rail.",
                    self._active_provider,
                    type(exc).__name__,
                    exc,
                )
                return await self._invoke_fallback_rail(
                    system_prompt, messages, max_tokens, **kwargs
                )
            raise
        global_rail_circuit.record_success(provider)
        latency_ms = (time.monotonic() - t0) * 1000
        provider_usage = self._record_usage(
            getattr(getattr(svc, "client", None), "last_usage", None),
            provider=self._active_provider,
            model=self._active_model,
        )
        if provider_usage is not None:
            global_telemetry.record_llm_call(
                prompt_tokens=provider_usage["tokens_in"] or 0,
                completion_tokens=provider_usage["tokens_out"] or 0,
                latency_ms=latency_ms,
                model=self._active_model,
            )
        else:
            estimated_tokens = max(1, len(text_response) // 4)
            global_telemetry.record_llm_call(
                prompt_tokens=0,
                completion_tokens=estimated_tokens,
                latency_ms=latency_ms,
                model=self._active_model,
            )
        return text_response

    async def _invoke_fallback_rail(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        max_tokens: int,
        **kwargs: Any,
    ) -> str:
        """Invoke the configured chat failover rail and report it as active."""
        fallback = type(self)(self.settings, rail="fallback")
        fallback._active_provider = self.settings.llm_fallback_provider
        fallback._active_model = self.settings.llm_fallback_model
        logger.info(
            "LLM invoke via failover rail: %s", self.settings.llm_fallback_model
        )
        global_telemetry.record_llm_fallback(self.settings.llm_fallback_model)
        text = await fallback.invoke(system_prompt, messages, max_tokens, **kwargs)
        self._active_provider = fallback._active_provider
        self._active_model = fallback._active_model
        if fallback._last_usage is not None:
            self._record_usage(
                fallback._last_usage,
                provider=self._active_provider,
                model=self._active_model,
            )
        return text

    async def _fallback_bedrock_claude(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        max_tokens: int,
        **kwargs: Any,
    ) -> str:
        """Try Bedrock Claude model, then fallback model on failure."""
        self._active_provider = "bedrock"
        client = self._ensure_aws_bedrock_client()
        self._active_model = self.settings.bedrock_claude_model_id
        logger.info(
            "LLM invoke via Bedrock Claude: %s",
            self._active_model,
        )
        global_telemetry.record_llm_fallback(self._active_model)
        try:
            t0 = time.monotonic()
            text = await client.invoke(
                system_prompt,
                messages,
                max_tokens,
                model_id=self.settings.bedrock_claude_model_id,
                **kwargs,
            )
            latency_ms = (time.monotonic() - t0) * 1000
            bedrock_usage = self._record_usage(
                getattr(client, "last_usage", None),
                provider="bedrock",
                model=self.settings.bedrock_claude_model_id,
            )
            if bedrock_usage is not None:
                global_telemetry.record_llm_call(
                    prompt_tokens=bedrock_usage["tokens_in"] or 0,
                    completion_tokens=bedrock_usage["tokens_out"] or 0,
                    latency_ms=latency_ms,
                    model=self.settings.bedrock_claude_model_id,
                )
            else:
                estimated_tokens = max(1, len(text) // 4)
                global_telemetry.record_llm_call(
                    prompt_tokens=0,
                    completion_tokens=estimated_tokens,
                    latency_ms=latency_ms,
                    model=self.settings.bedrock_claude_model_id,
                )
            return text
        except RuntimeError as exc:
            if not self.settings.bedrock_fallback_model_id:
                raise
            logger.warning(
                "Bedrock Claude failed (%s: %s), trying fallback model %s…",
                type(exc).__name__,
                exc,
                self.settings.bedrock_fallback_model_id,
            )
            self._active_model = self.settings.bedrock_fallback_model_id
            t0 = time.monotonic()
            text = await client.invoke(
                system_prompt,
                messages,
                max_tokens,
                model_id=self.settings.bedrock_fallback_model_id,
                **kwargs,
            )
            latency_ms = (time.monotonic() - t0) * 1000
            bedrock_usage = self._record_usage(
                getattr(client, "last_usage", None),
                provider="bedrock",
                model=self.settings.bedrock_fallback_model_id,
            )
            if bedrock_usage is not None:
                global_telemetry.record_llm_call(
                    prompt_tokens=bedrock_usage["tokens_in"] or 0,
                    completion_tokens=bedrock_usage["tokens_out"] or 0,
                    latency_ms=latency_ms,
                    model=self.settings.bedrock_fallback_model_id,
                )
            else:
                estimated_tokens = max(1, len(text) // 4)
                global_telemetry.record_llm_call(
                    prompt_tokens=0,
                    completion_tokens=estimated_tokens,
                    latency_ms=latency_ms,
                    model=self.settings.bedrock_fallback_model_id,
                )
            return text

    async def invoke_with_tools(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> LLMResponse:
        """Send a prompt with tool definitions and return a parsed response.

        Args:
            system_prompt: System-level instruction text.
            messages: Conversation messages.
            tools: Tool definitions in Anthropic tool format.
            max_tokens: Maximum tokens.
            **kwargs: Additional API parameters.

        Returns:
            An :class:`LLMResponse` with ``text``, ``tool_calls``,
            ``stop_reason``, and ``usage``.

        Raises:
            NotImplementedError: When the provider is not ``proxy`` (only the
                proxy provider supports tool use in this implementation).
        """
        self._begin_call_usage()
        kwargs.setdefault("thinking", {"type": "disabled"})
        stream = bool(kwargs.pop("stream", False))
        on_text = kwargs.pop("on_text", None)
        provider = self._rail_provider

        if self.rail == "chat" and provider == "openai_compatible":
            t0 = time.monotonic()
            compat = self._ensure_compat_client()
            compat_kwargs = dict(kwargs)
            if stream:
                compat_kwargs["stream"] = True
            if on_text is not None:
                compat_kwargs["on_text"] = on_text
            result = await compat.invoke_with_tools(
                system_prompt, messages, tools, max_tokens, **compat_kwargs
            )
            self._active_provider = compat._active_provider or "openai_compatible"
            self._active_model = compat._active_model or self.settings.llm_model
            normalized_usage = self._record_usage(
                result.usage,
                provider=self._active_provider,
                model=self._active_model,
            )
            if normalized_usage is not None:
                global_telemetry.record_llm_call(
                    prompt_tokens=normalized_usage["tokens_in"] or 0,
                    completion_tokens=normalized_usage["tokens_out"] or 0,
                    latency_ms=(time.monotonic() - t0) * 1000,
                    model=self._active_model,
                )
            else:
                global_telemetry.record_llm_call(
                    prompt_tokens=0,
                    completion_tokens=max(1, len(result.text or "") // 4),
                    latency_ms=(time.monotonic() - t0) * 1000,
                    model=self._active_model,
                )
            return result

        if self.rail == "chat" and provider == "proxy":
            self._active_provider = "proxy"
            self._active_model = self.settings.proxy_model
            result = await self._invoke_proxy_tools(
                system_prompt,
                messages,
                tools,
                max_tokens,
                **kwargs,
            )
            self._record_usage(
                result.usage,
                provider=self._active_provider,
                model=self._active_model,
            )
            return result
        if self.rail == "chat" and provider == "bedrock":
            raise NotImplementedError(
                "Tool use is not implemented for Bedrock provider",
            )
        # Universal provider (google_genai, azure_openai, openai_compatible, …)
        self._active_provider = provider
        rail_config = self._rail_config
        self._active_model = str(
            rail_config.get("model_id", rail_config.get("deployment_name", provider))
        )
        svc = self._ensure_universal_service()
        try:
            response = await svc.invoke_with_tools(
                system_prompt, messages, tools, max_tokens, **kwargs
            )
        except (RuntimeError, httpx.HTTPError, OSError, ValueError) as exc:
            if self.rail != "chat" or not self.settings.has_fallback_rail():
                raise
            logger.warning(
                "Primary chat rail %s failed on tool call (%s: %s) — using failover rail.",
                self._active_provider,
                type(exc).__name__,
                exc,
            )
            fallback = type(self)(self.settings, rail="fallback")
            response = await fallback.invoke_with_tools(
                system_prompt, messages, tools, max_tokens, **kwargs
            )
            self._active_provider = self.settings.llm_fallback_provider
            self._active_model = self.settings.llm_fallback_model
        self._record_usage(
            response.usage,
            provider=self._active_provider,
            model=self._active_model,
        )
        return LLMResponse(
            text=response.text,
            tool_calls=[
                ToolCall(
                    id=tc.id,
                    name=tc.name,
                    input=tc.input,
                    signature=tc.signature,
                )
                for tc in (response.tool_calls or [])
            ],
            stop_reason=response.stop_reason,
            usage=response.usage,
        )

    async def stream(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> AsyncGenerator[str]:
        """Stream a response from the LLM, yielding text chunks incrementally.

        Works with the **proxy** provider (true SSE streaming) and **bedrock**
        (yields the complete response as a single chunk via the Converse API).
        Other universal providers delegate to
        :meth:`UniversalLLMService.stream`.

        Args:
            system_prompt: System-level instruction text.
            messages: Conversation messages.
            max_tokens: Maximum tokens.
            **kwargs: Additional API parameters.

        Yields:
            Text string chunks as produced by the model.
        """
        # I-13: the span closes when the stream ends — or, if the caller stops
        # consuming, with status "cancelled", which is what a client walking away
        # from a chat turn looks like from here (roadmap I-12).
        self._begin_call_usage()
        with llm_span(self, operation="stream") as handle:
            chunks = 0
            async for chunk in self._stream_inner(
                system_prompt, messages, max_tokens, **kwargs
            ):
                chunks += 1
                yield chunk
            handle.set_attribute("chunks", chunks)

    async def _stream_inner(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> AsyncGenerator[str]:
        """The provider dispatch behind :meth:`stream` (I-13 instruments it)."""
        provider = self._rail_provider
        if self.rail == "chat" and provider == "openai_compatible":
            compat = self._ensure_compat_client()
            async for chunk in compat.stream(
                system_prompt, messages, max_tokens, **kwargs
            ):
                yield chunk
            self._active_provider = compat._active_provider or "openai_compatible"
            self._active_model = compat._active_model or self.settings.llm_model
            self._record_usage(
                getattr(compat, "last_usage", None),
                provider=self._active_provider,
                model=self._active_model,
            )
            return

        if self.rail == "chat" and provider == "bedrock":
            # Non-streaming fallback via Bedrock Converse — yield the complete
            # response as a single chunk since the Bedrock SDK does not provide
            # a streaming path through this client today.
            # Telemetry is recorded inside _fallback_bedrock_claude().
            text = await self._fallback_bedrock_claude(
                system_prompt,
                messages,
                max_tokens,
                **kwargs,
            )
            yield text
            return

        if not (self.rail == "chat" and provider == "proxy"):
            svc = self._ensure_universal_service()
            usage_client: Any = getattr(svc, "client", None)
            rail_config = self._rail_config
            self._active_provider = provider
            self._active_model = rail_config.get(
                "model_id", rail_config.get("deployment_name", provider)
            )
            t0 = time.monotonic()
            collected_chunks: list[str] = []
            try:
                async for chunk in svc.stream(
                    system_prompt, messages, max_tokens, **kwargs
                ):
                    collected_chunks.append(chunk)
                    yield chunk
            except (RuntimeError, httpx.HTTPError, OSError, ValueError) as exc:
                if (
                    self.rail != "chat"
                    or collected_chunks
                    or not self.settings.has_fallback_rail()
                ):
                    raise
                logger.warning(
                    "Primary chat rail %s failed mid-stream (%s: %s) — using failover rail.",
                    self._active_provider,
                    type(exc).__name__,
                    exc,
                )
                fallback = type(self)(self.settings, rail="fallback")
                self._active_provider = self.settings.llm_fallback_provider
                self._active_model = self.settings.llm_fallback_model
                usage_client = fallback
                async for chunk in fallback.stream(
                    system_prompt, messages, max_tokens, **kwargs
                ):
                    collected_chunks.append(chunk)
                    yield chunk
            latency_ms = (time.monotonic() - t0) * 1000
            full_text = "".join(collected_chunks)
            provider_stream_usage = self._record_usage(
                getattr(usage_client, "last_usage", None),
                provider=self._active_provider,
                model=self._active_model,
            )
            if provider_stream_usage is not None:
                global_telemetry.record_llm_call(
                    prompt_tokens=provider_stream_usage["tokens_in"] or 0,
                    completion_tokens=provider_stream_usage["tokens_out"] or 0,
                    latency_ms=latency_ms,
                    model=self._active_model,
                )
            else:
                estimated_tokens = max(1, len(full_text) // 4)
                global_telemetry.record_llm_call(
                    prompt_tokens=0,
                    completion_tokens=estimated_tokens,
                    latency_ms=latency_ms,
                    model=self._active_model,
                )
            return

        kwargs.setdefault("thinking", {"type": "disabled"})
        self._active_provider = "proxy"
        self._active_model = self.settings.proxy_model

        openai_messages = []
        if system_prompt:
            openai_messages.append({"role": "system", "content": system_prompt})
        openai_messages.extend(messages)

        body: dict[str, Any] = {
            "model": self.settings.proxy_model,
            "max_tokens": max_tokens,
            "messages": openai_messages,
            "stream": True,
        }
        # Forward compatible kwargs
        if "temperature" in kwargs:
            body["temperature"] = kwargs["temperature"]

        client = await self._ensure_http_client()

        t0 = time.monotonic()
        collected_text_parts: list[str] = []
        latest_usage: Any = None
        async with client.stream(
            "POST",
            self.settings.proxy_endpoint,
            json=body,
            headers={"Authorization": f"Bearer {self.settings.proxy_token}"},
        ) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                stripped = line.strip()
                if not stripped.startswith("data: "):
                    continue
                if stripped == "data: [DONE]":
                    break
                try:
                    payload = json.loads(stripped[6:])
                except json.JSONDecodeError:
                    logger.warning("SSE parse error: %s", stripped[:200])
                    continue
                if not isinstance(payload, dict):
                    continue
                payload_usage = payload.get("usage")
                if isinstance(payload_usage, dict) and payload_usage:
                    latest_usage = payload_usage

                choices = payload.get("choices", [])
                if choices:
                    delta = choices[0].get("delta", {})
                    if "content" in delta and delta["content"]:
                        collected_text_parts.append(delta["content"])
                        yield delta["content"]

        latency_ms = (time.monotonic() - t0) * 1000
        full_text = "".join(collected_text_parts)
        provider_stream_usage = self._record_usage(
            latest_usage,
            provider="proxy",
            model=self.settings.proxy_model,
        )
        if provider_stream_usage is not None:
            global_telemetry.record_llm_call(
                prompt_tokens=provider_stream_usage["tokens_in"] or 0,
                completion_tokens=provider_stream_usage["tokens_out"] or 0,
                latency_ms=latency_ms,
                model=self.settings.proxy_model,
            )
        else:
            estimated_tokens = max(1, len(full_text) // 4)
            global_telemetry.record_llm_call(
                prompt_tokens=0,
                completion_tokens=estimated_tokens,
                latency_ms=latency_ms,
                model=self.settings.proxy_model,
            )

    # ── Proxy transport ────────────────────────────────────────────────────

    @tenacity.retry(
        stop=tenacity.stop_after_attempt(3),
        wait=tenacity.wait_exponential(multiplier=1, min=2, max=10),
        retry=tenacity.retry_if_exception_type(
            (httpx.HTTPError, httpx.TimeoutException, ConnectionError),
        ),
        reraise=True,
        before_sleep=lambda retry_state: logger.warning(
            "Proxy call failed (attempt %d/%d), retrying…",
            retry_state.attempt_number,
            3,
        ),
    )
    async def _invoke_proxy(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        max_tokens: int,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Call the local Anthropic Messages proxy and return the parsed JSON.

        Retries up to 3 times with exponential backoff on HTTP/connection
        errors.
        """
        client = await self._ensure_http_client()

        openai_messages = []
        if system_prompt:
            openai_messages.append({"role": "system", "content": system_prompt})
        openai_messages.extend(messages)

        body: dict[str, Any] = {
            "model": self.settings.proxy_model,
            "max_tokens": max_tokens,
            "messages": openai_messages,
        }
        if "temperature" in kwargs:
            body["temperature"] = kwargs["temperature"]

        t0 = time.monotonic()
        response = await client.post(
            self.settings.proxy_endpoint,
            json=body,
            headers={"Authorization": f"Bearer {self.settings.proxy_token}"},
        )
        response.raise_for_status()
        data = response.json()
        latency_ms = (time.monotonic() - t0) * 1000

        # Record LLM telemetry from provider-reported usage data
        raw_usage = data.get("usage", {}) if isinstance(data, dict) else {}
        proxy_usage = self._record_usage(
            raw_usage,
            provider="proxy",
            model=self.settings.proxy_model,
        )
        if proxy_usage is not None:
            prompt_tokens = proxy_usage["tokens_in"] or 0
            completion_tokens = proxy_usage["tokens_out"] or 0
            if prompt_tokens > 0 or completion_tokens > 0:
                global_telemetry.record_llm_call(
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    latency_ms=latency_ms,
                    model=self.settings.proxy_model,
                )

        content_text = (
            data.get("choices", [{}])[0].get("message", {}).get("content", "")
        )
        return {
            "content": [{"type": "text", "text": content_text or ""}],
            "stop_reason": data.get("choices", [{}])[0].get("finish_reason"),
        }

    async def _invoke_proxy_tools(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        max_tokens: int,
        **kwargs: Any,
    ) -> LLMResponse:
        """Call the proxy with tool definitions and return a structured response."""
        openai_tools = []
        for t in tools:
            openai_tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": t.get("name"),
                        "description": t.get("description", ""),
                        "parameters": t.get("input_schema", {}),
                    },
                }
            )

        openai_messages = []
        if system_prompt:
            openai_messages.append({"role": "system", "content": system_prompt})
        openai_messages.extend(messages)

        body: dict[str, Any] = {
            "model": self.settings.proxy_model,
            "max_tokens": max_tokens,
            "messages": openai_messages,
            "tools": openai_tools,
        }
        if "temperature" in kwargs:
            body["temperature"] = kwargs["temperature"]

        client = await self._ensure_http_client()
        response = await client.post(
            self.settings.proxy_endpoint,
            json=body,
            headers={"Authorization": f"Bearer {self.settings.proxy_token}"},
        )
        response.raise_for_status()
        data = response.json()

        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []

        msg = data.get("choices", [{}])[0].get("message", {})
        if msg.get("content"):
            text_parts.append(msg["content"])

        for tc in msg.get("tool_calls", []):
            if tc.get("type") == "function":
                f = tc.get("function", {})
                try:
                    args = json.loads(f.get("arguments", "{}"))
                except Exception:
                    args = {}
                tool_calls.append(
                    ToolCall(
                        id=tc.get("id", ""),
                        name=f.get("name", ""),
                        input=args,
                    )
                )

        return LLMResponse(
            text="\n".join(text_parts),
            tool_calls=tool_calls,
            stop_reason=data.get("choices", [{}])[0].get("finish_reason"),
            usage=data.get("usage", {}),
        )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def build_background_client(settings: Settings | None = None) -> LLMClient:
    """Return an LLM client bound to the background/learning rail.

    Background work (enrichment, vibe vectors, memory extraction, digests) runs
    on its own rail — by default the LiteLLM proxy with its rotating Gemini key
    pool — so it never competes with the interactive chat model.

    Args:
        settings: Application settings (defaults to ``Settings()``).

    Returns:
        An :class:`LLMClient` whose provider is ``LLM_BACKGROUND_PROVIDER``.
    """
    return LLMClient(settings, rail="background")


def _extract_text(content_blocks: list[dict[str, Any]]) -> str:
    """Extract concatenated text from Anthropic-style content blocks.

    Falls back to thinking content if no text block is present.
    """
    texts: list[str] = []
    thinking: list[str] = []
    for block in content_blocks:
        block_type = block.get("type")
        if block_type == "text":
            texts.append(block.get("text", ""))
        elif block_type == "thinking":
            thinking.append(block.get("thinking", ""))
        elif block_type == "redacted_thinking" and not texts:
            thinking.append(block.get("data", ""))

    return "\n".join(texts) if texts else "\n".join(thinking)
