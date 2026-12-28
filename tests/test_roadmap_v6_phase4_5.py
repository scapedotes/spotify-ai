"""Roadmap v6 Phases 4 & 5: Studio hub, compact surfaces, MCP, quota, workflows."""

from __future__ import annotations

from pathlib import Path

import httpx
import yaml
from fastapi.testclient import TestClient

from spotify_ai.ai import agent as agent_mod
from spotify_ai.ai import mcp_client
from spotify_ai.api import mcp_routes
from spotify_ai.api.main import create_app
from spotify_ai.db import models
from spotify_ai.services import spotify_rate_limit

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src" / "spotify_ai" / "web" / "static"
TEMPLATES = ROOT / "src" / "spotify_ai" / "web" / "templates"


def test_playlist_studio_hub_and_studio_alias() -> None:
    client = TestClient(create_app())
    hub = client.get("/playlists", follow_redirects=False)
    assert hub.status_code == 200
    html = hub.text
    assert 'data-testid="playlist-hub"' in html
    assert "Playlist Studio Hub" in html
    hub_template = (TEMPLATES / "playlist_hub.html").read_text(encoding="utf-8")
    assert "op=dedupe" in hub_template and "op=normalize" in hub_template
    assert "Refine in Chat" in hub_template
    assert "Undo last edit" in hub_template
    studio = client.get("/studio", follow_redirects=False)
    assert studio.status_code in (302, 307)
    assert studio.headers["location"] == "/playlists"


def test_compact_library_history_bulk_and_insights_ux() -> None:
    liked = (TEMPLATES / "liked.html").read_text(encoding="utf-8")
    history = (TEMPLATES / "history.html").read_text(encoding="utf-8")
    history_rows = (TEMPLATES / "partials" / "_history_rows.html").read_text(
        encoding="utf-8"
    )
    css = (STATIC / "css" / "v6.css").read_text(encoding="utf-8")
    bulk_js = (STATIC / "js" / "track-bulk.js").read_text(encoding="utf-8")
    settings = (TEMPLATES / "settings.html").read_text(encoding="utf-8")

    assert "v6-track-row" in liked
    assert "v6-track-title-link" in liked
    assert "data-bulk-track" in liked
    assert "data-bulk-action" in liked
    assert "min-height: 68px" in css
    assert "min-width: 44px" in css
    assert "v6-history-row" in history_rows
    assert "data-bulk-track" in history_rows
    assert "data-bulk-toolbar" in history
    assert "queueSelected()" in bulk_js
    assert "addSelectedToPlaylist()" in bulk_js
    assert "data-sync-liked" in bulk_js
    assert 'id="health"' in settings
    assert "data-settings-quota" in settings
    assert "data-settings-rail-circuit" in settings


def test_workflows_pruned_to_four_core_and_playwright_gate_added() -> None:
    wf = ROOT / ".github" / "workflows"
    files = sorted(p.name for p in wf.glob("*.yml"))
    assert len(files) <= 4
    assert files == sorted(
        [
            "tests.yml",
            "playwright-qa.yml",
            "fleet-deploy-mesh.yml",
            "n8n-event-bridge.yml",
        ]
    )
    for name in files:
        parsed = yaml.safe_load((wf / name).read_text(encoding="utf-8"))
        assert isinstance(parsed, dict) and parsed.get("jobs")
    gate = (wf / "playwright-qa.yml").read_text(encoding="utf-8")
    assert "test_roadmap_v6_viewports.py" in gate
    assert "chromium" in gate
    e2e = (ROOT / "tests" / "e2e" / "test_roadmap_v6_viewports.py").read_text(
        encoding="utf-8"
    )
    assert "390x844" in e2e and "375x667" in e2e and "1440x900" in e2e
    assert "scrollWidth" in e2e and "44" in e2e and "500" in e2e


def test_runtime_mcp_wired_into_agent_and_persistent_crud() -> None:
    assert hasattr(models, "McpServer")
    assert models.McpServer.__tablename__ == "mcp_server"
    paths = {route.path for route in mcp_routes.router.routes}
    assert "/api/mcp/servers" in paths
    assert "/api/mcp/servers/{name}" in paths
    methods = {
        method
        for route in mcp_routes.router.routes
        if route.path == "/api/mcp/servers/{name}"
        for method in (route.methods or set())
    }
    assert {"PATCH", "DELETE"} <= methods
    tool_names = {t["name"] for t in mcp_routes.SPOTRECAP_MCP_TOOLS}
    assert "spotrecap_playback_control" in tool_names
    assert "spotrecap_preview_playlist_edit" in tool_names

    agent_src = (ROOT / "src" / "spotify_ai" / "ai" / "agent.py").read_text(
        encoding="utf-8"
    )
    assert "_runtime_mcp_schemas" in agent_src
    assert 'name.startswith("mcp__")' in agent_src
    assert "active_tool_schemas = [*TOOL_SCHEMAS, *runtime_mcp_schemas]" in agent_src


def test_split_quota_breaker_state_and_system_status() -> None:
    spotify_rate_limit.reset_rate_limit_state()
    state = spotify_rate_limit.quota_state()
    assert {"rolling_429_seconds", "quota_24h_seconds", "quota_blocked"} <= set(state)
    spotify_rate_limit.mark_rate_limited(1.0)
    assert spotify_rate_limit.quota_state()["rolling_blocked"] is True
    spotify_rate_limit.reset_rate_limit_state()
    spotify_rate_limit.mark_quota_blocked(120, scope="write")
    qt = spotify_rate_limit.quota_state()
    assert qt["quota_blocked"] is True
    assert qt["quota_24h_seconds"] >= 100
    spotify_rate_limit.reset_rate_limit_state()

    client = TestClient(create_app())
    resp = client.get("/api/system/status")
    assert resp.status_code == 200
    body = resp.json()
    assert "spotify_quota" in body
    assert "llm_rail_circuit" in body


def test_mcp_registry_discovers_and_agent_invokes_runtime_tool() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        import json

        body = json.loads(request.content or b"{}")
        method = body.get("method")
        if method == "tools/list":
            return httpx.Response(
                200,
                json={
                    "result": {
                        "tools": [
                            {
                                "name": "ping",
                                "description": "Ping runtime MCP",
                                "inputSchema": {"type": "object", "properties": {}},
                            }
                        ]
                    }
                },
            )
        if method == "tools/call":
            return httpx.Response(
                200,
                json={"result": {"content": [{"type": "text", "text": "pong"}]}},
            )
        return httpx.Response(200, json={"result": {}})

    registry = mcp_client.RuntimeMCPRegistry(transport=httpx.MockTransport(handler))
    registry.register_server(
        mcp_client.MCPServerConfig(name="demo", url="https://mcp.example.test/mcp")
    )
    import asyncio

    specs = asyncio.run(registry.discover_tools())
    assert [s.qualified_name for s in specs] == ["mcp__demo__ping"]
    result = asyncio.run(registry.call_tool("mcp__demo__ping", {}))
    assert result["content"][0]["text"] == "pong"

    class _LLM:
        def __init__(self) -> None:
            self.tool_names: list[str] = []

        async def invoke_with_tools(self, system, messages, tools, **kwargs):
            self.tool_names = [t["name"] for t in tools]
            from spotify_ai.ai.abstract.interfaces import LLMResponse

            return LLMResponse(text="done")

    async def _run() -> None:
        llm = _LLM()
        agent = agent_mod.ToolCallingAgent(llm=llm, mcp_registry=registry)
        await agent.run(
            "Find me obscure 1990s trip-hop tracks and build a playlist from them"
        )
        assert "mcp__demo__ping" in llm.tool_names

    asyncio.run(_run())
