"""Tests for model/provider prompt profiles, parallel agent tools, curation events, and Spotify rate limiting."""

import asyncio
import time
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx

from spotify_ai.ai.abstract.interfaces import LLMResponse, ToolCall
from spotify_ai.ai.agent import ToolCallingAgent
from spotify_ai.ai.prompt_profiles import (
    build_agent_system_prompt,
    detect_prompt_family,
)
from spotify_ai.services.spotify_rate_limit import (
    _TokenBucket,
    get_cached_audio_features,
    get_cached_saved,
    invalidate_saved_cache,
    reset_rate_limit_state,
    set_cached_audio_features,
    set_cached_saved,
    spotify_request_sync,
)


def test_detect_prompt_family_covers_all_providers() -> None:
    assert detect_prompt_family("opencode_go", "deepseek-v4.1-flash") == "deepseek"
    assert detect_prompt_family("litellm", "gemini-2.5-flash") == "gemini"
    assert detect_prompt_family("google_vertexai", "gemini-fast") == "gemini"
    assert detect_prompt_family("bedrock", "claude-sonnet-4") == "claude"
    assert detect_prompt_family("9router", "gpt-5-mini") == "openai"
    assert detect_prompt_family(None, None) == "openai"


def test_build_agent_system_prompt_includes_profile_rules_and_context() -> None:
    ds_prompt = build_agent_system_prompt(
        "opencode_go",
        "deepseek-v4.1-flash",
        schema_brief="TABLES: listening_history, tracks",
        recalled_context=["User loves late-night slowcore."],
        persona="concise music critic",
    )
    assert "DSML" in ds_prompt
    assert "PARALLEL BATCHING" in ds_prompt
    assert "INTERACTIVE PLAYLIST PROTOCOL" in ds_prompt
    assert "Hindsight" in ds_prompt
    assert "User loves late-night slowcore." in ds_prompt
    assert "concise music critic" in ds_prompt

    claude_prompt = build_agent_system_prompt("bedrock", "claude-sonnet-4")
    assert '<provider_tuning provider="claude">' in claude_prompt

    gemini_prompt = build_agent_system_prompt("litellm", "gemini-2.5-flash")
    assert "PARALLEL FAN-OUT" in gemini_prompt


def test_agent_executes_read_only_tools_in_parallel() -> None:
    class _FakeLLM:
        supports_tool_calling = True

        def __init__(self) -> None:
            self.calls = 0

        async def invoke_with_tools(
            self,
            system_prompt: str,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]],
            **kwargs: Any,
        ) -> LLMResponse:
            self.calls += 1
            if self.calls == 1:
                return LLMResponse(
                    text="",
                    tool_calls=[
                        ToolCall(
                            id="c1",
                            name="recall_hindsight_memory",
                            input={"query": "mood"},
                        ),
                        ToolCall(
                            id="c2",
                            name="query_extended_history",
                            input={"limit": 3},
                        ),
                        ToolCall(
                            id="c3",
                            name="query_playlists_and_likes",
                            input={"limit": 3},
                        ),
                    ],
                )
            return LLMResponse(text="All three lookups completed.", tool_calls=[])

    async def _slow_tool(
        name: str, args: dict[str, Any], state: dict[str, Any]
    ) -> dict[str, Any]:
        await asyncio.sleep(0.08)
        return {"tool": name, "ok": True}

    statuses: list[str] = []

    async def _on_status(msg: str) -> None:
        statuses.append(msg)

    async def _run() -> None:
        agent = ToolCallingAgent(llm=_FakeLLM())
        with patch.object(agent, "_execute_tool", side_effect=_slow_tool):
            t0 = time.monotonic()
            _intent, result = await agent.run(
                "Compare my recent listening and memories",
                on_status=_on_status,
            )
            elapsed = time.monotonic() - t0
        assert result.answer == "All three lookups completed."
        assert len(result.tool_calls or []) == 3
        # 3 * 0.08s = 0.24s sequential; parallel should finish well under 0.20s.
        assert elapsed < 0.20
        assert any("parallel" in s.lower() for s in statuses)

    asyncio.run(_run())


def test_agent_emits_interactive_curation_events_with_reasons() -> None:
    curation_events: list[dict[str, Any]] = []

    async def _on_curation(payload: dict[str, Any]) -> None:
        curation_events.append(payload)

    async def _run() -> None:
        agent = ToolCallingAgent(llm=object())
        state: dict[str, Any] = {
            "session_id": "s1",
            "question": "Make me a dreamy late-night playlist",
            "tool_calls": [],
            "memory_entries": [],
            "artifacts": {},
            "artifact_order": [],
            "intents_seen": [],
            "verified_tracks_by_uri": {
                "spotify:track:aaa": {
                    "name": "Cow",
                    "artist": "Sparklehorse",
                    "uri": "spotify:track:aaa",
                },
                "spotify:track:bbb": {
                    "name": "Ghosts",
                    "artist": "Japan",
                    "uri": "spotify:track:bbb",
                },
            },
            "verified_tracks_by_key": {},
            "sql_cache": {},
            "on_curation": _on_curation,
        }
        fake_access = type("Access", (), {"token": "tok_test", "report": None})()
        with (
            patch(
                "spotify_ai.ai.agent.owner_access",
                new=AsyncMock(return_value=fake_access),
            ),
            patch(
                "spotify_ai.ai.agent.playlist_creation.create_playlist",
                new=AsyncMock(
                    return_value={
                        "ok": True,
                        "id": "pl_123",
                        "name": "Late-Night Velvet",
                        "url": "https://open.spotify.com/playlist/pl_123",
                        "track_count": 2,
                    }
                ),
            ),
        ):
            res = await agent._tool_create_or_update_playlist(
                {
                    "action": "create",
                    "name": "Late-Night Velvet",
                    "tracks": [
                        {
                            "name": "Cow",
                            "artist": "Sparklehorse",
                            "uri": "spotify:track:aaa",
                            "reason": "Warm slowcore opener matching your 2025 top artist",
                        },
                        {
                            "name": "Ghosts",
                            "artist": "Japan",
                            "uri": "spotify:track:bbb",
                            "reason": "Sparse nocturnal synth texture that deepens the mood",
                        },
                    ],
                },
                state,
            )
        assert res["ok"] is True
        assert len(curation_events) == 2
        assert curation_events[0]["stage"] == "adding"
        assert curation_events[0]["track_index"] == 1
        assert curation_events[0]["total_tracks"] == 2
        assert "slowcore" in curation_events[0]["track"]["reason"].lower()
        assert curation_events[1]["track"]["name"] == "Ghosts"

    asyncio.run(_run())


def test_spotify_rate_limit_sync_retries_429_and_caches() -> None:
    reset_rate_limit_state()
    attempts = {"count": 0}

    def _handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        if attempts["count"] == 1:
            return httpx.Response(429, headers={"Retry-After": "1"}, json={})
        return httpx.Response(200, json={"ok": True})

    with httpx.Client(transport=httpx.MockTransport(_handler)) as client:
        resp = spotify_request_sync(client, "GET", "https://api.spotify.com/v1/me")
    assert resp.status_code == 200
    assert attempts["count"] == 2

    set_cached_audio_features("t1", {"tempo": 120.0, "energy": 0.72})
    assert get_cached_audio_features("t1") == {"tempo": 120.0, "energy": 0.72}

    set_cached_saved("tok", "t1", True)
    assert get_cached_saved("tok", "t1") is True
    invalidate_saved_cache("tok", "t1")
    assert get_cached_saved("tok", "t1") is None

    bucket = _TokenBucket(capacity=2.0, refill_per_s=2.0)
    assert bucket.reserve_delay() == 0.0
    assert bucket.reserve_delay() == 0.0
    assert bucket.reserve_delay() > 0.0
