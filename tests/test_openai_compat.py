"""Tests for the OpenAI-compatible LLM rail (LiteLLM gateway + OpenCode Go).

No network: every HTTP call goes through ``httpx.MockTransport`` so the suite
runs in CI without keys.
"""

import json

import httpx
import pytest

from spotify_ai.ai.abstract.openai_compat import OpenAICompatibleClient
from spotify_ai.config.settings import Settings


def _mk(mock_client: httpx.AsyncClient, **overrides) -> OpenAICompatibleClient:
    cfg = {
        "base_url": "http://gw.local/v1",
        "api_key": "gw-key",
        "model": "spotify-chat",
        "label": "litellm",
        "http_client": mock_client,
    }
    cfg.update(overrides)
    return OpenAICompatibleClient(cfg)


def test_settings_strips_chat_completions_suffix(monkeypatch):
    """LLM_ENDPOINT and LLM_BASE_URL spellings must converge on one base URL."""
    monkeypatch.setenv("LLM_ENDPOINT", "http://127.0.0.1:4000/v1/chat/completions")
    monkeypatch.setenv("LLM_FALLBACK_ENDPOINT", "https://opencode.ai/zen/go/v1/chat/")
    settings = Settings()
    assert settings.llm_resolved_base_url == "http://127.0.0.1:4000/v1"
    assert settings.llm_resolved_fallback_base_url == "https://opencode.ai/zen/go/v1"


@pytest.mark.asyncio
async def test_invoke_sends_openai_wire_and_returns_text():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["session"] = request.headers.get("x-opencode-session")
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "PONG"},
                        "finish_reason": "stop",
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        llm = _mk(client, extra_headers={"x-opencode-session": "spotify-ai"})
        text = await llm.invoke(
            "be terse", [{"role": "user", "content": "ping"}], max_tokens=16
        )

    assert text == "PONG"
    assert seen["url"] == "http://gw.local/v1/chat/completions"
    assert seen["auth"] == "Bearer gw-key"
    assert seen["session"] == "spotify-ai"
    assert seen["body"]["model"] == "spotify-chat"
    assert seen["body"]["max_tokens"] == 16
    assert seen["body"]["messages"][0] == {"role": "system", "content": "be terse"}


@pytest.mark.asyncio
async def test_primary_5xx_falls_through_to_second_rail():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if "gw.local" in str(request.url):
            return httpx.Response(503, json={"error": "gateway down"})
        return httpx.Response(
            200, json={"choices": [{"message": {"content": "from-fallback"}}]}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        llm = _mk(
            client,
            fallback_base_url="https://go.local/v1",
            fallback_api_key="go-key",
            fallback_model="deepseek-v4.1-flash",
            fallback_label="opencode-go",
        )
        text = await llm.invoke("s", [{"role": "user", "content": "hi"}], max_tokens=8)

    assert text == "from-fallback"
    assert llm._active_provider == "opencode-go"
    assert calls[0].startswith("http://gw.local")
    assert calls[1].startswith("https://go.local")


@pytest.mark.asyncio
async def test_all_rails_failing_raises_with_both_reasons():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "nope"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        llm = _mk(
            client,
            fallback_base_url="https://go.local/v1",
            fallback_model="m2",
            fallback_label="opencode-go",
        )
        with pytest.raises(RuntimeError) as exc:
            await llm.invoke("s", [{"role": "user", "content": "hi"}], max_tokens=8)

    message = str(exc.value)
    assert "litellm" in message and "opencode-go" in message


@pytest.mark.asyncio
async def test_stream_yields_sse_deltas_and_stops_on_done():
    sse = (
        'data: {"choices":[{"delta":{"content":"Hel"}}]}\n\n'
        'data: {"choices":[{"delta":{"content":"lo"}}]}\n\n'
        "data: [DONE]\n\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=sse.encode(), headers={"content-type": "text/event-stream"}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        llm = _mk(client)
        chunks = [c async for c in llm.stream("s", [{"role": "user", "content": "x"}])]

    assert chunks == ["Hel", "lo"]


@pytest.mark.asyncio
async def test_stream_skips_dead_primary_before_emitting():
    def handler(request: httpx.Request) -> httpx.Response:
        if "gw.local" in str(request.url):
            return httpx.Response(502, text="bad gateway")
        return httpx.Response(
            200,
            content=b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n',
            headers={"content-type": "text/event-stream"},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        llm = _mk(
            client,
            fallback_base_url="https://go.local/v1",
            fallback_model="m2",
            fallback_label="opencode-go",
        )
        chunks = [c async for c in llm.stream("s", [{"role": "user", "content": "x"}])]

    assert chunks == ["ok"]
    assert llm._active_provider == "opencode-go"


@pytest.mark.asyncio
async def test_health_check_true_when_primary_models_answers():
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url).endswith("/v1/models")
        return httpx.Response(200, json={"data": [{"id": "spotify-chat"}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert await _mk(client).health_check() is True


@pytest.mark.asyncio
async def test_reasoning_only_response_is_not_empty():
    """Some relays return prose only in reasoning_content; don't lose the turn."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": "", "reasoning_content": "thought"}}
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        text = await _mk(client).invoke(
            "s", [{"role": "user", "content": "x"}], max_tokens=8
        )

    assert text == "thought"


def test_no_rail_configured_is_a_clear_error():
    llm = OpenAICompatibleClient({"base_url": "", "model": ""})
    with pytest.raises(RuntimeError, match="no usable rail"):
        llm._rails()


@pytest.mark.asyncio
async def test_invoke_captures_provider_usage():
    usage = {"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"role": "assistant", "content": "ok"}}],
                "usage": usage,
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        llm = _mk(client)
        await llm.invoke("s", [{"role": "user", "content": "x"}], max_tokens=8)
        assert llm.last_usage == usage


@pytest.mark.asyncio
async def test_stream_captures_provider_usage():
    usage = {"prompt_tokens": 21, "completion_tokens": 7, "total_tokens": 28}
    sse = (
        'data: {"choices":[{"delta":{"content":"Hi"}}]}\n\n'
        f'data: {{"choices":[],"usage":{json.dumps(usage)}}}\n\n'
        "data: [DONE]\n\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=sse.encode(), headers={"content-type": "text/event-stream"}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        llm = _mk(client)
        chunks = [c async for c in llm.stream("s", [{"role": "user", "content": "x"}])]
        assert chunks == ["Hi"]
        assert llm.last_usage == usage
