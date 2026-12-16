"""Focused tests for honest chat usage/cost telemetry.

These tests pin the contract from TASK-005:

* provider-reported usage survives the client/helper path unchanged;
* missing/partial usage stays explicit and never becomes a fake exact cost;
* character-count estimates are labelled and always carry ``cost_usd=None``;
* pricing is only applied when explicitly configured for the model;
* empty/missing question/answer text never raises.
"""

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from fastapi.testclient import TestClient

from spotify_ai.ai import runtime_llm
from spotify_ai.ai.abstract.interfaces import LLMResponse
from spotify_ai.ai.chat_usage import (
    TokenPricing,
    build_chat_meta,
    get_last_usage,
    normalize_provider_usage,
    record_provider_usage,
    reset_usage,
)
from spotify_ai.ai.client import LLMClient
from spotify_ai.config.settings import Settings

_REQUIRED_META_KEYS = {
    "model",
    "provider",
    "latency_ms",
    "tokens_in",
    "tokens_out",
    "cost_usd",
    "memories_saved",
    "memory_ids",
    "context_usage",
    "usage_source",
    "usage_estimated",
    "usage_complete",
    "cost_source",
    "pricing_available",
}


class _FakeCompat:
    """Minimal OpenAICompatibleClient stand-in that returns real usage."""

    def __init__(
        self,
        *,
        usage: dict[str, Any],
        provider: str = "primary",
        model: str = "provider-model",
        text: str = "hello",
    ) -> None:
        self._active_provider = provider
        self._active_model = model
        self._usage = usage
        self._text = text

    async def invoke_with_tools(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> LLMResponse:
        return LLMResponse(
            text=self._text,
            tool_calls=[],
            stop_reason="stop",
            usage=self._usage,
        )


def _proxy_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "llm_provider": "proxy",
        "proxy_endpoint": "http://test.local/v1/chat/completions",
        "proxy_token": "test-token",
        "proxy_model": "proxy-model",
    }
    values.update(overrides)
    return Settings(**values)


def test_openai_compatible_tool_usage_preserved_through_client_and_helper() -> None:
    """OpenAI-compatible LLMResponse usage reaches the helper without loss."""
    settings = Settings(
        llm_provider="openai_compatible",
        llm_base_url="http://127.0.0.1:1/v1",
        llm_model="provider-model",
    )
    client = LLMClient(settings=settings, rail="chat")
    fake = _FakeCompat(
        usage={"prompt_tokens": 123, "completion_tokens": 45, "total_tokens": 168}
    )
    reset_usage(client)

    with (
        patch.object(client, "_ensure_compat_client", return_value=fake),
        patch.object(runtime_llm, "current_selection", return_value=None),
    ):
        response = asyncio.run(
            client.invoke_with_tools(
                "You are helpful.",
                [{"role": "user", "content": "hi"}],
                [],
            )
        )

    assert response.usage["prompt_tokens"] == 123
    usage = get_last_usage(client)
    assert usage is not None
    assert usage["tokens_in"] == 123
    assert usage["tokens_out"] == 45
    assert usage["total_tokens"] == 168
    assert usage["usage_source"] == "provider"
    assert usage["usage_complete"] is True
    assert usage["provider"] == "primary"
    assert usage["model"] == "provider-model"
    assert client.last_usage == usage

    meta = build_chat_meta(
        question="hi",
        answer="hello",
        model="provider-model",
        provider="primary",
        latency_ms=12.5,
        memories_saved=2,
        memory_ids=["mem-1"],
        context_usage={"used_tokens": 7},
        provider_usage=usage,
        pricing=TokenPricing(
            input_usd_per_million=1000.0,
            output_usd_per_million=2000.0,
        ),
    )
    assert _REQUIRED_META_KEYS <= set(meta)
    assert meta["tokens_in"] == 123
    assert meta["tokens_out"] == 45
    assert meta["total_tokens"] == 168
    assert meta["usage_source"] == "provider"
    assert meta["usage_estimated"] is False
    assert meta["cost_source"] == "configured"
    assert meta["pricing_available"] is True
    assert meta["cost_usd"] == round(
        (123 * 1000.0 + 45 * 2000.0) / 1_000_000,
        6,
    )
    assert meta["memories_saved"] == 2
    assert meta["memory_ids"] == ["mem-1"]
    assert meta["context_usage"] == {"used_tokens": 7}


def test_proxy_invoke_captures_provider_reported_usage() -> None:
    """The proxy invoke path records usage from the provider response."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"content": "hello"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 11,
                    "completion_tokens": 7,
                    "total_tokens": 18,
                },
            },
        )

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = LLMClient(settings=_proxy_settings(), http_client=http_client)
    reset_usage(client)

    with patch.object(runtime_llm, "current_selection", return_value=None):
        text = asyncio.run(
            client.invoke("You are helpful.", [{"role": "user", "content": "hi"}])
        )

    assert text == "hello"
    usage = get_last_usage(client)
    assert usage is not None
    assert usage["tokens_in"] == 11
    assert usage["tokens_out"] == 7
    assert usage["total_tokens"] == 18
    assert usage["usage_source"] == "provider"
    assert usage["provider"] == "proxy"
    assert usage["model"] == "proxy-model"


def test_proxy_stream_captures_provider_usage_when_emitted() -> None:
    """A usage frame in proxy SSE is preserved instead of dropped."""
    sse_body = (
        'data: {"choices":[{"delta":{"content":"Hi"}}]}\n\n'
        'data: {"choices":[],"usage":{"prompt_tokens":8,'
        '"completion_tokens":3,"total_tokens":11}}\n\n'
        "data: [DONE]\n\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=sse_body)

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = LLMClient(settings=_proxy_settings(), http_client=http_client)
    reset_usage(client)

    async def run() -> list[str]:
        return [
            chunk
            async for chunk in client.stream(
                "You are helpful.",
                [{"role": "user", "content": "hi"}],
                max_tokens=20,
            )
        ]

    with patch.object(runtime_llm, "current_selection", return_value=None):
        chunks = asyncio.run(run())
    assert chunks == ["Hi"]
    usage = get_last_usage(client)
    assert usage is not None
    assert usage["tokens_in"] == 8
    assert usage["tokens_out"] == 3
    assert usage["total_tokens"] == 11
    assert usage["usage_source"] == "provider"
    assert usage["provider"] == "proxy"


def test_unavailable_usage_is_labeled_estimated_and_cost_is_null() -> None:
    """When no provider usage exists, estimates are labelled and cost is null."""
    meta = build_chat_meta(
        question="What was my top track this week?",
        answer="Your top track was Example Song.",
        model="provider-model",
        provider="some-provider",
        latency_ms=42.0,
        provider_usage=None,
        pricing=TokenPricing(
            input_usd_per_million=1.0,
            output_usd_per_million=2.0,
        ),
    )

    assert _REQUIRED_META_KEYS <= set(meta)
    assert meta["usage_source"] == "estimated"
    assert meta["usage_estimated"] is True
    assert meta["tokens_in"] is not None and meta["tokens_in"] > 0
    assert meta["tokens_out"] is not None and meta["tokens_out"] > 0
    assert meta["cost_usd"] is None
    assert meta["cost_source"] == "unavailable"

    empty_usage_meta = build_chat_meta(
        question="hi",
        answer="hello",
        provider_usage={},
    )
    assert empty_usage_meta["usage_source"] == "estimated"
    assert empty_usage_meta["cost_usd"] is None


def test_partial_provider_usage_keeps_missing_fields_null_and_no_cost() -> None:
    """Partial provider usage preserves what is known and never invents a cost."""
    normalized = normalize_provider_usage({"completion_tokens": 50})
    assert normalized is not None
    assert normalized["tokens_in"] is None
    assert normalized["tokens_out"] == 50
    assert normalized["total_tokens"] is None
    assert normalized["usage_source"] == "provider"
    assert normalized["usage_complete"] is False

    meta = build_chat_meta(
        question="ignored when provider usage exists",
        answer="ignored when provider usage exists",
        model="provider-model",
        provider="some-provider",
        provider_usage={"completion_tokens": 50},
        pricing=TokenPricing(
            input_usd_per_million=1.0,
            output_usd_per_million=2.0,
        ),
    )
    assert meta["usage_source"] == "provider"
    assert meta["usage_estimated"] is False
    assert meta["tokens_in"] is None
    assert meta["tokens_out"] == 50
    assert meta["total_tokens"] is None
    assert meta["usage_complete"] is False
    assert meta["pricing_available"] is True
    assert meta["cost_source"] == "unavailable"
    assert meta["cost_usd"] is None


def test_usage_capture_resets_between_turns() -> None:
    """A new turn clears stale usage instead of reusing the previous call."""

    class _ClientLike:
        _last_usage: dict[str, Any] | None = None

    client = _ClientLike()
    reset_usage(client)
    record_provider_usage(
        {"input_tokens": 9, "output_tokens": 4},
        provider="p",
        model="m",
        client=client,
    )
    captured = get_last_usage(client)
    assert captured is not None
    assert captured["tokens_in"] == 9

    reset_usage(client)
    assert get_last_usage(client) is None


def test_usage_box_without_usage_does_not_read_shared_client_cache() -> None:
    """An empty per-turn box must not inherit a concurrent request's usage."""

    class _ClientLike:
        _last_usage: dict[str, Any] | None = None

    client = _ClientLike()
    reset_usage(client)
    # Simulate another concurrent request overwriting the shared attribute.
    client._last_usage = {"prompt_tokens": 999, "completion_tokens": 999}
    assert get_last_usage(client) is None


def test_provider_usage_alias_normalization_preserves_real_total() -> None:
    """Anthropic- and Bedrock-style keys normalize while total stays real."""
    anthropic = normalize_provider_usage({"input_tokens": 10, "output_tokens": 5})
    assert anthropic is not None
    assert anthropic["tokens_in"] == 10
    assert anthropic["tokens_out"] == 5
    assert anthropic["total_tokens"] is None
    assert anthropic["usage_complete"] is True

    bedrock = normalize_provider_usage(
        {"inputTokens": 12, "outputTokens": 6, "totalTokens": 18}
    )
    assert bedrock is not None
    assert bedrock["tokens_in"] == 12
    assert bedrock["tokens_out"] == 6
    assert bedrock["total_tokens"] == 18
    assert bedrock["usage_complete"] is True

    assert normalize_provider_usage(None) is None
    assert normalize_provider_usage({}) is None


def test_missing_or_empty_question_and_answer_do_not_raise() -> None:
    """Missing/empty text yields a safe estimated meta with no cost."""
    for question, answer in ((None, None), ("", ""), (123, object())):
        meta = build_chat_meta(
            question=question,
            answer=answer,
            model="m",
            provider="p",
        )
        assert meta["tokens_in"] == 0
        assert meta["tokens_out"] == 0
        assert meta["total_tokens"] == 0
        assert meta["cost_usd"] is None
        assert meta["usage_source"] == "estimated"
        assert meta["usage_estimated"] is True
        assert meta["cost_source"] == "unavailable"


def test_configured_pricing_only_applies_when_configured_for_model() -> None:
    """Pricing is opt-in and matched by model; unconfigured models get no cost."""
    provider_usage = {
        "prompt_tokens": 1000,
        "completion_tokens": 500,
        "total_tokens": 1500,
    }

    unpriced = build_chat_meta(
        question="q",
        answer="a",
        model="model-a",
        provider="p",
        provider_usage=provider_usage,
        pricing=None,
    )
    assert unpriced["cost_usd"] is None
    assert unpriced["pricing_available"] is False
    assert unpriced["cost_source"] == "unavailable"

    pricing_table = {
        "model-a": {
            "input_usd_per_million": 1.0,
            "output_usd_per_million": 2.0,
        }
    }
    priced = build_chat_meta(
        question="q",
        answer="a",
        model="model-a",
        provider="p",
        provider_usage=provider_usage,
        pricing=pricing_table,
    )
    assert priced["pricing_available"] is True
    assert priced["cost_source"] == "configured"
    assert priced["cost_usd"] == round((1000 * 1.0 + 500 * 2.0) / 1_000_000, 6)

    wrong_model = build_chat_meta(
        question="q",
        answer="a",
        model="model-b",
        provider="p",
        provider_usage=provider_usage,
        pricing=pricing_table,
    )
    assert wrong_model["pricing_available"] is False
    assert wrong_model["cost_usd"] is None
    assert wrong_model["cost_source"] == "unavailable"

    # JSON-compatible payload sanity: metadata must serialize for SSE comments.
    assert json.loads(json.dumps(priced))["cost_usd"] == priced["cost_usd"]


def _meta_from_response(text: str) -> dict[str, Any]:
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(": meta "):
            return json.loads(stripped[len(": meta ") :])
    raise AssertionError("chat response did not include a meta telemetry comment")


def _run_chat_turn(
    provider_usage_payload: dict[str, Any] | None,
    *,
    extractor_usage_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from spotify_ai.ai.handlers import HandlerResult, Intent, IntentResult
    from spotify_ai.ai.routes import create_chat_services
    from spotify_ai.api.main import create_app

    with (
        patch("spotify_ai.ai.routes.LLMClient"),
        patch("spotify_ai.ai.routes.EmbeddingService"),
        patch("spotify_ai.ai.routes.MemoryStore"),
        patch("spotify_ai.ai.routes.MemoryExtractor"),
        patch("spotify_ai.ai.routes.MemoryInjector"),
        patch("spotify_ai.ai.routes.NaturalLanguageQueryEngine"),
        patch("spotify_ai.ai.routes.HybridRecommender"),
        patch("spotify_ai.ai.routes.Router"),
    ):
        services = create_chat_services()
        services.llm = MagicMock()
        services.llm.settings = SimpleNamespace(
            llm_model="test-model", llm_provider="test-provider"
        )
        services.llm._active_model = "provider-model"
        services.llm._active_provider = "provider-x"
        services.memory_injector = MagicMock()
        services.memory_injector.inject = AsyncMock(return_value=[])
        services.memory_extractor = MagicMock()

        async def _extract(session_id: str, question: str, answer: str):
            if extractor_usage_payload is not None:
                record_provider_usage(
                    extractor_usage_payload,
                    provider="extractor-model",
                    model="extractor-model",
                    client=services.llm,
                )
            return []

        services.memory_extractor.extract = AsyncMock(side_effect=_extract)

        async def _route(question: str, **kwargs: Any):
            if provider_usage_payload is not None:
                record_provider_usage(
                    provider_usage_payload,
                    provider="provider-x",
                    model="provider-model",
                    client=services.llm,
                )
            return (
                IntentResult(
                    intent=Intent.QUERY_DB,
                    confidence=0.95,
                    params={"question": question},
                ),
                HandlerResult(
                    intent=Intent.QUERY_DB,
                    context={"result": "ok"},
                    answer="Your answer.",
                ),
            )

        services.router = MagicMock()
        services.router.route = AsyncMock(side_effect=_route)
        services.router.generate_response = AsyncMock()
        services.router.post_process = None
        app = create_app()
        app.state.chat_services = services
        client = TestClient(app)
        response = client.post(
            "/api/chat/query", json={"question": "how many plays?", "show_sql": False}
        )
        assert response.status_code == 200
        return _meta_from_response(response.text)


def test_route_meta_preserves_provider_usage_and_avoids_extractor_overwrite() -> None:
    meta = _run_chat_turn(
        {"prompt_tokens": 123, "completion_tokens": 45, "total_tokens": 168},
        extractor_usage_payload={"prompt_tokens": 999, "completion_tokens": 999},
    )
    assert meta["usage_source"] == "provider"
    assert meta["tokens_in"] == 123
    assert meta["tokens_out"] == 45
    assert meta["cost_usd"] is None
    assert meta["cost_source"] == "unavailable"


def test_route_meta_labels_estimates_and_never_fakes_cost() -> None:
    meta = _run_chat_turn(None)
    assert meta["usage_source"] == "estimated"
    assert meta["usage_estimated"] is True
    assert meta["tokens_in"] is not None
    assert meta["tokens_out"] is not None
    assert meta["cost_usd"] is None
    assert meta["cost_source"] == "unavailable"
