"""Tests for Roadmap v5 Phase 5 — Bidirectional Runtime MCP Client & SpotRecap /mcp Server."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.ai.mcp_client import MCPServerConfig, RuntimeMCPRegistry
from spotify_ai.api.mcp_routes import router as mcp_router
from spotify_ai.api.session import SessionAuthMiddleware
from spotify_ai.config.settings import Settings
from spotify_ai.db.session import get_db
from spotify_ai.services.playback import PlaybackDevice, PlaybackState, TrackInfo
from spotify_ai.services.playback_poller import AdaptivePlaybackPoller


def test_runtime_mcp_registry_discovers_calls_and_circuit_breaks() -> None:
    """RuntimeMCPRegistry discovers tools, invokes them via JSON-RPC 2.0, and trips circuit on repeated errors."""
    fail_mode = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal fail_mode
        if fail_mode:
            return httpx.Response(
                503, json={"error": {"message": "downstream unavailable"}}
            )
        payload = json.loads(request.content.decode("utf-8"))
        method = payload.get("method")
        if method == "tools/list":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": payload["id"],
                    "result": {
                        "tools": [
                            {
                                "name": "recall",
                                "description": "Recall Hindsight taste memories",
                                "inputSchema": {
                                    "type": "object",
                                    "properties": {"query": {"type": "string"}},
                                },
                            }
                        ]
                    },
                },
            )
        if method == "tools/call":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": payload["id"],
                    "result": {"content": [{"type": "text", "text": "Loves synthpop"}]},
                },
            )
        return httpx.Response(404)

    reg = RuntimeMCPRegistry(
        transport=httpx.MockTransport(handler),
        cooldown_s=60.0,
        failure_threshold=2,
    )
    reg.register_server(
        MCPServerConfig(
            name="hindsight",
            url="http://127.0.0.1:8888/mcp/hermes/",
            bearer_token="secret-token",
            description="Hindsight MCP",
        )
    )

    # Public listing masks bearer_token
    listed = reg.list_servers()
    assert len(listed) == 1
    assert listed[0]["has_token"] is True
    assert "bearer_token" not in listed[0]

    async def _run() -> None:
        nonlocal fail_mode
        tools = await reg.discover_tools()
        assert len(tools) == 1
        assert tools[0].qualified_name == "mcp__hindsight__recall"
        oa = tools[0].as_openai_tool()
        assert oa["function"]["name"] == "mcp__hindsight__recall"

        res = await reg.call_tool("mcp__hindsight__recall", {"query": "synthpop"})
        assert res["content"][0]["text"] == "Loves synthpop"

        # Two consecutive failures trip the circuit breaker
        fail_mode = True
        for _ in range(2):
            try:
                await reg.call_tool("mcp__hindsight__recall", {"query": "x"})
            except Exception:  # noqa: BLE001
                pass
        assert reg.is_circuit_open("hindsight") is True

    asyncio.run(_run())


def test_spotrecap_mcp_server_initialize_tools_and_auth_gate() -> None:
    """POST /mcp serves initialize, tools/list, and tools/call and respects Phase 1 owner auth."""
    settings = Settings(
        session_secret="test-secret",
        session_password="",
        owner_access_pin="424242",
        api_key="mcp-owner-key",
    )
    app = FastAPI()
    app.include_router(mcp_router)
    app.add_middleware(SessionAuthMiddleware, settings=settings)

    poller = AdaptivePlaybackPoller()
    poller.observe_state(
        PlaybackState(
            available=True,
            is_playing=True,
            device=PlaybackDevice(
                id="d1", name="iPhone", kind="Smartphone", is_active=True
            ),
            track=TrackInfo(
                spotify_id="trk1",
                uri="spotify:track:trk1",
                name="Gold Guns Girls",
                artists="Metric",
                duration_ms=245_000,
            ),
            progress_ms=55_000,
        )
    )
    app.state.playback_poller = poller
    app.state.chat_services = SimpleNamespace(
        memory_store=SimpleNamespace(
            recall_hybrid=AsyncMock(
                return_value=[{"text": "Loves Metric", "score": 0.91}]
            )
        )
    )

    async def _fake_db():
        yield AsyncMock()

    app.dependency_overrides[get_db] = _fake_db
    client = TestClient(app)

    # Unauthenticated /mcp -> 401 JSON
    r_unauth = client.post(
        "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"}
    )
    assert r_unauth.status_code == 401

    headers = {"Authorization": "Bearer mcp-owner-key"}

    # initialize
    r_init = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
        headers=headers,
    )
    assert r_init.status_code == 200
    assert r_init.json()["result"]["serverInfo"]["name"] == "spotrecap-mcp"

    # tools/list
    r_list = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        headers=headers,
    )
    tool_names = [t["name"] for t in r_list.json()["result"]["tools"]]
    assert "spotrecap_now_playing" in tool_names
    assert "spotrecap_recall_memory" in tool_names

    # tools/call -> spotrecap_now_playing
    r_now = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "spotrecap_now_playing", "arguments": {}},
        },
        headers=headers,
    )
    now_payload = json.loads(r_now.json()["result"]["content"][0]["text"])
    assert now_payload["playing"] is True
    assert now_payload["track"] == "Gold Guns Girls"

    # tools/call -> spotrecap_recall_memory
    r_mem = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "spotrecap_recall_memory",
                "arguments": {"query": "Metric"},
            },
        },
        headers=headers,
    )
    mem_payload = json.loads(r_mem.json()["result"]["content"][0]["text"])
    assert mem_payload["memories"][0]["text"] == "Loves Metric"

    # /api/mcp/servers upsert & list
    r_add = client.post(
        "/api/mcp/servers",
        json={
            "name": "n8n",
            "url": "http://127.0.0.1:5678/mcp",
            "description": "Automations",
        },
        headers=headers,
    )
    assert r_add.status_code == 200
    assert any(s["name"] == "n8n" for s in r_add.json()["servers"])
