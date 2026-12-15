"""Token-level streaming for the tool-calling chat agent.

Covers the four contract points of the streaming tool-call completion:

1. streaming emits multiple ``text`` deltas and returns the same ``LLMResponse``;
2. a streaming failure falls back to the non-streaming request (no deltas
   emitted by the fallback) and yields a single complete ``text`` frame;
3. ``delta.tool_calls`` fragments are accumulated into real ``ToolCall`` objects;
4. an error mid-stream surfaces as a typed ``error`` SSE frame + ``done`` (never
   a hang), while partial text already emitted is preserved.

Also covers the DSML tool-call leakage guard and the 429 retry on playlist
track-adds.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

from spotify_ai.ai.abstract.interfaces import LLMResponse
from spotify_ai.ai.abstract.openai_compat import OpenAICompatibleClient
from spotify_ai.ai.agent import ToolCallingAgent, _has_dsml_markup
from spotify_ai.ai.handlers import HandlerResult, IntentResult, Intent

pytestmark = pytest.mark.asyncio


def _sse_body(chunks: list[dict[str, Any]]) -> bytes:
    parts = [f"data: {json.dumps(chunk)}\n\n" for chunk in chunks]
    parts.append("data: [DONE]\n\n")
    return "".join(parts).encode()


def _compat_client(handler: Any) -> OpenAICompatibleClient:
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return OpenAICompatibleClient(
        {
            "base_url": "http://rail.test/v1",
            "api_key": "test-key",
            "model": "deepseek-test",
            "label": "primary",
            "http_client": http_client,
        }
    )


class _FailingStream(httpx.AsyncByteStream):
    """Yields one SSE chunk, then fails like a dropped connection."""

    def __init__(self, first: bytes) -> None:
        self._first = first

    async def __aiter__(self):
        yield self._first
        raise httpx.ReadError("connection reset mid-stream")


class TestOpenAICompatToolStreaming:
    async def test_streaming_emits_multiple_text_deltas(self) -> None:
        body = _sse_body(
            [
                {"choices": [{"delta": {"role": "assistant", "content": ""}}]},
                {"choices": [{"delta": {"content": "Hello"}}]},
                {"choices": [{"delta": {"content": " there"}}]},
                {"choices": [{"delta": {"content": "!"}}]},
                {"choices": [{"delta": {}, "finish_reason": "stop"}]},
            ]
        )

        def handler(request: httpx.Request) -> httpx.Response:
            assert json.loads(request.content)["stream"] is True
            return httpx.Response(
                200, content=body, headers={"content-type": "text/event-stream"}
            )

        client = _compat_client(handler)
        deltas: list[str] = []

        async def on_text(piece: str) -> None:
            deltas.append(piece)

        response = await client.invoke_with_tools(
            "sys",
            [{"role": "user", "content": "hi"}],
            [],
            max_tokens=100,
            stream=True,
            on_text=on_text,
        )
        assert deltas == ["Hello", " there", "!"]
        assert response.text == "Hello there!"
        assert response.stop_reason == "stop"
        assert response.tool_calls == []
        await client.aclose()

    async def test_tool_calls_are_accumulated_from_stream_fragments(self) -> None:
        body = _sse_body(
            [
                {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "id": "call_abc",
                                        "type": "function",
                                        "function": {
                                            "name": "query_database_sql",
                                            "arguments": '{"sql": "SEL',
                                        },
                                    }
                                ]
                            }
                        }
                    ]
                },
                {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {"index": 0, "function": {"arguments": 'ECT 1"}'}}
                                ]
                            }
                        }
                    ]
                },
                {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
            ]
        )

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200, content=body, headers={"content-type": "text/event-stream"}
            )

        client = _compat_client(handler)
        deltas: list[str] = []

        async def on_text(piece: str) -> None:
            deltas.append(piece)

        response = await client.invoke_with_tools(
            "sys",
            [{"role": "user", "content": "count"}],
            [{"name": "query_database_sql", "description": "sql"}],
            max_tokens=100,
            stream=True,
            on_text=on_text,
        )
        assert deltas == []
        assert len(response.tool_calls) == 1
        call = response.tool_calls[0]
        assert call.id == "call_abc"
        assert call.name == "query_database_sql"
        assert call.input == {"sql": "SELECT 1"}
        assert response.stop_reason == "tool_calls"
        await client.aclose()

    async def test_stream_failure_falls_back_to_non_streaming(self) -> None:
        seen_stream_flags: list[bool] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            seen_stream_flags.append(bool(body.get("stream")))
            if body.get("stream"):
                raise httpx.ConnectError("rail refused stream", request=request)
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {"content": "Fallback answer"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 3, "completion_tokens": 2},
                },
            )

        client = _compat_client(handler)
        deltas: list[str] = []

        async def on_text(piece: str) -> None:
            deltas.append(piece)

        response = await client.invoke_with_tools(
            "sys",
            [{"role": "user", "content": "hi"}],
            [],
            max_tokens=100,
            stream=True,
            on_text=on_text,
        )
        assert seen_stream_flags == [True, False]
        assert deltas == []
        assert response.text == "Fallback answer"
        assert response.stop_reason == "stop"
        await client.aclose()

    async def test_mid_stream_error_falls_back_and_emits_no_extra_deltas(self) -> None:
        first = 'data: {"choices":[{"delta":{"content":"Par"}}]}\n\n'.encode()

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            if body.get("stream"):
                return httpx.Response(
                    200,
                    stream=_FailingStream(first),
                    headers={"content-type": "text/event-stream"},
                )
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {"content": "Partial then complete"},
                            "finish_reason": "stop",
                        }
                    ]
                },
            )

        client = _compat_client(handler)
        deltas: list[str] = []

        async def on_text(piece: str) -> None:
            deltas.append(piece)

        response = await client.invoke_with_tools(
            "sys",
            [{"role": "user", "content": "hi"}],
            [],
            max_tokens=100,
            stream=True,
            on_text=on_text,
        )
        # Only the delta that actually arrived before the drop was emitted;
        # the non-streaming fallback does not re-emit through on_text.
        assert deltas == ["Par"]
        assert response.text == "Partial then complete"
        await client.aclose()


class _StreamingLLM:
    """Fake LLM whose invoke_with_tools streams *chunks* through on_text."""

    supports_tool_calling = True

    def __init__(
        self, chunks: list[str], text: str | None = None, **kwargs: Any
    ) -> None:
        self.chunks = chunks
        self.text = "".join(chunks) if text is None else text
        self.calls: list[dict[str, Any]] = []
        self.extra = kwargs

    async def invoke_with_tools(self, *args: Any, **kwargs: Any) -> LLMResponse:
        self.calls.append(kwargs)
        on_text = kwargs.get("on_text")
        if on_text is not None and kwargs.get("stream"):
            for chunk in self.chunks:
                await on_text(chunk)
        return LLMResponse(text=self.text)

    async def invoke(self, *args: Any, **kwargs: Any) -> str:
        return self.text


class TestAgentStreamingPlumbing:
    async def test_agent_forwards_deltas_and_returns_answer(self) -> None:
        llm = _StreamingLLM(["Hel", "lo", " world"])
        agent = ToolCallingAgent(llm=llm)
        deltas: list[str] = []

        async def on_text(piece: str) -> None:
            deltas.append(piece)

        intent, result = await agent.run("hi", on_text=on_text)
        assert deltas == ["Hel", "lo", " world"]
        assert result.answer == "Hello world"
        assert intent is Intent.UNKNOWN
        assert llm.calls and llm.calls[0]["stream"] is True
        # The agent wraps the sink in its DSML text gate, so the callback is a
        # callable that forwards to on_text (not the same function object).
        assert callable(llm.calls[0]["on_text"])

    async def test_agent_without_on_text_does_not_pass_stream_kwargs(self) -> None:
        llm = _StreamingLLM(["Hi"], text="Hi")
        agent = ToolCallingAgent(llm=llm)
        _, result = await agent.run("hi")
        assert result.answer == "Hi"
        assert llm.calls
        assert "stream" not in llm.calls[0]
        assert "on_text" not in llm.calls[0]

    async def test_dsml_stream_fragments_never_reach_on_text(self) -> None:
        llm = _StreamingLLM(
            ["Sure. ", "<｜DS", 'ML｜ calls>\n<｜DSML｜ invoke name="x">']
        )
        agent = ToolCallingAgent(llm=llm)
        deltas: list[str] = []

        async def on_text(piece: str) -> None:
            deltas.append(piece)

        _, result = await agent.run("hi", on_text=on_text)
        joined = "".join(deltas)
        assert "<｜DSML｜" not in joined
        assert "<｜DS" not in joined
        assert not _has_dsml_markup(result.answer)


class _DSMLLLM:
    """Fake LLM that leaks DSML tool-call markup as plain text, then answers."""

    supports_tool_calling = True

    def __init__(self, first_text: str) -> None:
        self.first_text = first_text
        self.calls = 0

    async def invoke_with_tools(self, *args: Any, **kwargs: Any) -> LLMResponse:
        self.calls += 1
        if self.calls == 1:
            return LLMResponse(text=self.first_text)
        return LLMResponse(text="Saved to memory.")

    async def invoke(self, *args: Any, **kwargs: Any) -> str:
        return "Saved to memory."


#: DSML marker built from escapes so the literal glyphs never sit in this file.
_DSML = "<\uff5cDSML\uff5c"


def _dsml_invoke_leak() -> str:
    return (
        "Let me save that.\n\n"
        + _DSML
        + " calls>\n"
        + _DSML
        + ' invoke name="save_hindsight_memory">\n'
        + _DSML
        + ' parameter name="content" string="true">likes jazz'
        + "</"
        + _DSML[1:]
        + "parameter>\n"
        + "</"
        + _DSML[1:]
        + "invoke>"
    )


class TestDsmlLeakage:
    async def test_embedded_dsml_invoke_is_recovered_as_tool_call(self) -> None:
        leaked = _dsml_invoke_leak()
        llm = _DSMLLLM(leaked)
        agent = ToolCallingAgent(llm=llm)

        _, result = await agent.run("remember I like jazz")
        assert _has_dsml_markup(leaked) is True
        assert result.answer == "Saved to memory."
        assert "<" + "\uff5c" + "DSML" not in result.answer
        assert result.tool_calls is not None
        assert result.tool_calls[0]["tool"] == "save_hindsight_memory"
        assert result.tool_calls[0]["params"]["content"] == "likes jazz"
        assert result.memory_entries
        assert llm.calls == 2

    async def test_unparseable_dsml_is_redriven_once_and_stripped(self) -> None:
        garbage = "Working...\n" + _DSML + " calls>\n" + _DSML + " garbage"
        llm = _DSMLLLM(garbage)
        agent = ToolCallingAgent(llm=llm)

        _, result = await agent.run("hello")
        assert llm.calls == 2  # first leaked, second answered cleanly
        assert result.answer == "Saved to memory."
        assert not _has_dsml_markup(result.answer)

    async def test_final_text_with_dsml_is_stripped_even_when_retries_run_out(
        self,
    ) -> None:
        garbage = "All done.\n" + _DSML + " calls>\n" + _DSML + " whatever"

        class _TwiceDSMLLLM(_DSMLLLM):
            async def invoke_with_tools(self, *args: Any, **kwargs: Any) -> LLMResponse:
                self.calls += 1
                return LLMResponse(text=self.first_text)

        llm = _TwiceDSMLLLM(garbage)
        agent = ToolCallingAgent(llm=llm)
        _, result = await agent.run("hello")
        assert not _has_dsml_markup(result.answer)
        assert result.answer == "All done."


@pytest.fixture
def mock_services():
    """ChatServices with every collaborator mocked (same pattern as test_chat_tools)."""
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
        from spotify_ai.ai.routes import create_chat_services

        services = create_chat_services()
        services.router = MagicMock()
        services.router.route = AsyncMock()
        services.router.generate_response = AsyncMock(return_value="")
        services.memory_injector = MagicMock()
        services.memory_injector.inject = AsyncMock(return_value=[])
        services.memory_extractor = MagicMock()
        services.memory_extractor.extract = AsyncMock()
        yield services


@pytest.fixture
def client(mock_services):
    from spotify_ai.api.main import create_app

    app = create_app()
    app.state.chat_services = mock_services
    return TestClient(app)


def _events(client: TestClient) -> list[dict[str, Any]]:
    response = client.post(
        "/api/chat/query", json={"question": "hello", "session_id": "stream-test"}
    )
    assert response.status_code == 200
    events: list[dict[str, Any]] = []
    for block in response.text.strip().split("\n\n"):
        for line in block.split("\n"):
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    return events


class TestRoutesStreaming:
    def test_streamed_deltas_become_multiple_text_frames_without_duplicate(
        self, client: TestClient, mock_services
    ) -> None:
        async def fake_route(
            question: str,
            context: Any = None,
            session_id: str = "default",
            *,
            on_text: Any = None,
        ) -> tuple[IntentResult, HandlerResult]:
            assert on_text is not None
            for delta in ("Hel", "lo ", "world"):
                await on_text(delta)
            return (
                IntentResult(intent=Intent.UNKNOWN, confidence=0.5, params={}),
                HandlerResult(intent=Intent.UNKNOWN, context={}, answer="Hello world"),
            )

        mock_services.router.route = AsyncMock(side_effect=fake_route)
        events = _events(client)
        texts = [e["content"] for e in events if e["type"] == "text"]
        assert texts == ["Hel", "lo ", "world"]
        assert "".join(texts) == "Hello world"
        types = [e["type"] for e in events]
        assert types[-2:] == ["done"] or types[-1] == "done"
        assert "done" in types

    def test_non_streaming_answer_yields_exactly_one_text_frame(
        self, client: TestClient, mock_services
    ) -> None:
        async def fake_route(
            question: str,
            context: Any = None,
            session_id: str = "default",
            *,
            on_text: Any = None,
        ) -> tuple[IntentResult, HandlerResult]:
            return (
                IntentResult(intent=Intent.UNKNOWN, confidence=0.5, params={}),
                HandlerResult(intent=Intent.UNKNOWN, context={}, answer="Single shot"),
            )

        mock_services.router.route = AsyncMock(side_effect=fake_route)
        events = _events(client)
        texts = [e["content"] for e in events if e["type"] == "text"]
        assert texts == ["Single shot"]

    def test_error_mid_stream_yields_error_frame_and_done_not_a_hang(
        self, client: TestClient, mock_services
    ) -> None:
        async def fake_route(
            question: str,
            context: Any = None,
            session_id: str = "default",
            *,
            on_text: Any = None,
        ) -> tuple[IntentResult, HandlerResult]:
            await on_text("Partial answer")
            raise RuntimeError("upstream stream died")

        mock_services.router.route = AsyncMock(side_effect=fake_route)
        events = _events(client)
        types = [e["type"] for e in events]
        assert "error" in types
        assert "done" in types
        assert types.index("error") < types.index("done")
        # partial text already sent is not lost, and the full answer is not resent
        assert [e["content"] for e in events if e["type"] == "text"] == [
            "Partial answer"
        ]
        error_event = next(e for e in events if e["type"] == "error")
        assert "internal error" in error_event["content"].lower()


class TestPlaylistAddTracksRetry:
    async def test_429_retry_after_is_waited_and_retried(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from spotify_ai.services import spotify_rate_limit

        spotify_rate_limit.reset_rate_limit_state()
        calls = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            if calls["n"] == 1:
                return httpx.Response(
                    429, headers={"Retry-After": "0.01"}, json={"error": "rate"}
                )
            return httpx.Response(201, json={"snapshot_id": "s1"})

        real_client = httpx.AsyncClient
        transport = httpx.MockTransport(handler)
        monkeypatch.setattr(
            "spotify_ai.ai.agent.httpx.AsyncClient",
            lambda *a, **k: real_client(transport=transport, timeout=5.0),
        )
        ok = await ToolCallingAgent._async_add_playlist_tracks(
            "tok", "playlist-1", ["spotify:track:1", "spotify:track:2"]
        )
        assert ok is True
        assert calls["n"] == 2
        spotify_rate_limit.reset_rate_limit_state()
