"""Unit tests for ToolCallingAgent, Router fallback, and OpenAICompatibleClient tool wire."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from spotify_ai.ai.abstract.interfaces import LLMResponse, ToolCall
from spotify_ai.ai.abstract.openai_compat import OpenAICompatibleClient
from spotify_ai.ai.handlers import Intent
from spotify_ai.ai.router import Router
from spotify_ai.services import spotify_scopes


class _StubToolLLM:
    supports_tool_calling = True

    def __init__(self, responses: list[LLMResponse], final_text: str = "Done.") -> None:
        self._responses = list(responses)
        self._final_text = final_text
        self.calls: list[dict] = []

    async def invoke_with_tools(
        self, system_prompt, messages, tools, max_tokens=2048, **kwargs
    ):
        self.calls.append({"messages": list(messages), "tools": list(tools)})
        if self._responses:
            return self._responses.pop(0)
        return LLMResponse(text=self._final_text, tool_calls=[])

    async def invoke(self, system_prompt, messages, max_tokens=1536, **kwargs):
        return self._final_text


class TestAgentAndRouter:
    @pytest.mark.asyncio
    async def test_compound_prompt_produces_playlist_and_player_artifacts(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        llm = _StubToolLLM(
            [
                LLMResponse(
                    text="",
                    tool_calls=[
                        ToolCall(
                            id="c1",
                            name="query_extended_history",
                            input={"year": 2023, "exclude_liked": True, "limit": 2},
                        )
                    ],
                ),
                LLMResponse(
                    text="",
                    tool_calls=[
                        ToolCall(
                            id="c2",
                            name="create_or_update_playlist",
                            input={
                                "action": "create",
                                "name": "Moody 2023 Finds",
                                "tracks": [
                                    {
                                        "name": "Bizarre Love Triangle",
                                        "artist": "New Order",
                                        "uri": "spotify:track:t1",
                                    }
                                ],
                            },
                        )
                    ],
                ),
                LLMResponse(
                    text="",
                    tool_calls=[
                        ToolCall(
                            id="c3", name="control_playback", input={"action": "play"}
                        )
                    ],
                ),
                LLMResponse(
                    text="Built Moody 2023 Finds and started Bizarre Love Triangle.",
                    tool_calls=[],
                ),
            ]
        )

        # Fake SQL result in ToolCallingAgent._tool_query_history
        monkeypatch.setattr(
            "spotify_ai.ai.agent.ToolCallingAgent._tool_query_history",
            AsyncMock(
                return_value={
                    "count": 1,
                    "rows": [
                        {
                            "name": "Bizarre Love Triangle",
                            "artist": "New Order",
                            "uri": "spotify:track:t1",
                            "spotify_id": "t1",
                            "duration_ms": 220000,
                            "liked": False,
                        }
                    ],
                }
            ),
        )
        # Keep the verified track cache exercised directly via _tool_search_catalog
        from spotify_ai.ai.handlers import playback_handler

        monkeypatch.setattr(
            "spotify_ai.ai.agent.owner_access",
            AsyncMock(
                return_value=playback_handler.OwnerAccess(
                    token="tok",
                    report=spotify_scopes.build_report(
                        "playlist-modify-public playlist-modify-private user-modify-playback-state",
                        source="test",
                    ),
                )
            ),
        )
        monkeypatch.setattr(
            "spotify_ai.ai.agent.playlist_creation.find_track_uris",
            AsyncMock(
                return_value=[
                    {
                        "name": "Bizarre Love Triangle",
                        "artist": "New Order",
                        "uri": "spotify:track:t1",
                        "spotify_id": "t1",
                        "duration_ms": 220000,
                        "source": "spotify",
                    }
                ]
            ),
        )
        monkeypatch.setattr(
            "spotify_ai.ai.agent.playlist_creation.create_playlist",
            AsyncMock(
                return_value={
                    "ok": True,
                    "id": "pl_80s",
                    "name": "Moody 2023 Finds",
                    "url": "https://open.spotify.com/playlist/pl_80s",
                    "uri": "spotify:playlist:pl_80s",
                    "track_count": 1,
                }
            ),
        )
        monkeypatch.setattr(
            "spotify_ai.ai.agent._local_liked_ids", AsyncMock(return_value=set())
        )

        played_params: list[dict] = []

        async def _fake_playback(self, params):
            played_params.append(params)
            return SimpleNamespace(
                context={"ok": True, "action": "play", "state": {"is_playing": True}},
                answer="Playing Bizarre Love Triangle.",
                artifact={
                    "type": "player",
                    "ok": True,
                    "action": "play",
                    "state": {"available": True, "is_playing": True},
                },
            )

        monkeypatch.setattr(
            "spotify_ai.ai.agent.PlaybackHandler.execute", _fake_playback
        )

        router = Router(llm=llm)
        intent_res, handler_res = await router.route(
            "Find moody 80s tracks I haven't liked from 2023, build a playlist, and play the first one",
            session_id="s1",
        )

        assert intent_res.intent == Intent.CREATE_PLAYLIST
        assert handler_res.artifact is not None
        assert handler_res.artifact["type"] == "playlist"
        assert handler_res.artifact["id"] == "pl_80s"
        assert len(handler_res.extra_artifacts) == 1
        assert handler_res.extra_artifacts[0]["type"] == "player"
        assert played_params[0]["uri"] == "spotify:track:t1"
        assert played_params[0]["question"] == ""

    @pytest.mark.asyncio
    async def test_not_implemented_falls_back_to_classifier(self) -> None:
        llm = MagicMock()
        llm.supports_tool_calling = True
        llm.invoke_with_tools = AsyncMock(side_effect=NotImplementedError("no tools"))
        llm.invoke = AsyncMock(
            side_effect=[
                '{"intent": "unknown", "confidence": 0.5, "params": {"question": "hi"}}',
                "Legacy reply",
            ]
        )
        router = Router(llm=llm)
        intent_res, handler_res = await router.route("hello", session_id="s-legacy")
        assert intent_res.intent == Intent.UNKNOWN
        assert handler_res.answer == "Legacy reply"

    @pytest.mark.asyncio
    async def test_openai_compat_normalises_tools_and_blocks_gpt41(self) -> None:
        seen_urls: list[str] = []
        seen_bodies: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen_urls.append(str(request.url))
            seen_bodies.append(json.loads(request.content))
            if "dead.local" in str(request.url):
                return httpx.Response(500, json={"error": "dead"})
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "call_1",
                                        "type": "function",
                                        "function": {
                                            "name": "recall_hindsight_memory",
                                            "arguments": '{"query":"jazz"}',
                                        },
                                    }
                                ],
                            },
                        }
                    ]
                },
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            client = OpenAICompatibleClient(
                {
                    "base_url": "http://dead.local/v1",
                    "model": "expired",
                    "label": "opencode-go",
                    "http_client": http,
                    "fallback_rails": [
                        {
                            "base_url": "http://bad.local/v1",
                            "model": "gpt-4.1-mini",
                            "label": "forbidden",
                        },
                        {
                            "base_url": "http://healthy.local/v1",
                            "model": "gemini-3.8-flash",
                            "label": "litellm",
                        },
                    ],
                }
            )
            resp = await client.invoke_with_tools(
                "sys",
                [
                    {
                        "role": "assistant",
                        "content": [
                            {
                                "type": "tool_use",
                                "id": "u0",
                                "name": "ping",
                                "input": {},
                            }
                        ],
                    },
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": "u0",
                                "content": {"ok": True},
                            }
                        ],
                    },
                ],
                [
                    {
                        "name": "recall_hindsight_memory",
                        "description": "Recall",
                        "input_schema": {
                            "type": "object",
                            "properties": {"query": {"type": "string"}},
                        },
                    }
                ],
            )

        assert resp.tool_calls[0].name == "recall_hindsight_memory"
        assert resp.tool_calls[0].input == {"query": "jazz"}
        assert client._active_provider == "litellm"
        assert all("bad.local" not in url for url in seen_urls)
        wire = seen_bodies[-1]
        assert wire["tools"][0]["type"] == "function"
        assert wire["tools"][0]["function"]["name"] == "recall_hindsight_memory"
        assert wire["messages"][1]["tool_calls"][0]["id"] == "u0"
        assert wire["messages"][2]["role"] == "tool"
        assert wire["messages"][2]["tool_call_id"] == "u0"

    @pytest.mark.asyncio
    async def test_openai_compat_400_tool_rejection_raises_not_implemented(
        self,
    ) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(400, json={"error": "tools parameter not supported"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            client = OpenAICompatibleClient(
                {
                    "base_url": "http://gw.local/v1",
                    "model": "legacy-text",
                    "http_client": http,
                }
            )
            with pytest.raises(NotImplementedError):
                await client.invoke_with_tools(
                    "sys",
                    [{"role": "user", "content": "hi"}],
                    [
                        {
                            "name": "ping",
                            "description": "d",
                            "input_schema": {"type": "object"},
                        }
                    ],
                )
