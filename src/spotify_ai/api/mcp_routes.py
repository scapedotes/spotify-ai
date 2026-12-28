"""Owner-authenticated SpotRecap MCP Server (/mcp) and plugin management API (Roadmap v5 P5.2).

Exposes SpotRecap's music intelligence to external MCP clients (Claude,
Antigravity, Codex, Hermes) over JSON-RPC 2.0 at ``POST /mcp`` (protected by
Phase 1's ``SessionAuthMiddleware`` with ``401`` JSON when the owner gate is
enabled), plus ``/api/mcp/servers`` management endpoints for the Settings UI.
"""

import json
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.ai.mcp_client import MCPServerConfig, RuntimeMCPRegistry
from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.db.session import get_db

logger = logging.getLogger(__name__)

router = APIRouter(tags=["mcp"])

MCP_PROTOCOL_VERSION = "2024-11-05"

SPOTRECAP_MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "spotrecap_now_playing",
        "description": "Return the owner's current Spotify playback state from the live poller snapshot.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "spotrecap_top_analytics",
        "description": "Return the owner's top Spotify artists and tracks for a trailing window in days.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "period_days": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 3650,
                    "default": 30,
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 25,
                    "default": 5,
                },
            },
        },
    },
    {
        "name": "spotrecap_recall_memory",
        "description": "Recall semantic taste memories from SpotRecap's Postgres/Hindsight memory store.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search query for taste memories",
                },
                "top_k": {"type": "integer", "minimum": 1, "maximum": 20, "default": 5},
            },
            "required": ["query"],
        },
    },
    {
        "name": "spotrecap_mcp_plugins",
        "description": "List configured runtime MCP plugin servers and their health status.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def _get_registry(request: Request) -> RuntimeMCPRegistry:
    reg = getattr(request.app.state, "mcp_registry", None)
    if reg is None:
        reg = RuntimeMCPRegistry.from_env()
        request.app.state.mcp_registry = reg
    return reg


def _jsonrpc_ok(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_err(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": code, "message": message},
    }


def _tool_text(payload: Any) -> dict[str, Any]:
    return {
        "content": [
            {
                "type": "text",
                "text": json.dumps(payload, default=str),
            }
        ]
    }


async def _execute_mcp_tool(
    request: Request,
    db: AsyncSession,
    name: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    if name == "spotrecap_now_playing":
        poller = getattr(request.app.state, "playback_poller", None)
        snap = poller.get_snapshot() if poller is not None else None
        if snap is None or not snap.available or snap.track is None:
            return _tool_text({"playing": False, "track": None})
        return _tool_text(
            {
                "playing": bool(snap.is_playing),
                "track": snap.track.name,
                "artists": snap.track.artists,
                "uri": snap.track.uri,
                "progress_ms": snap.progress_ms,
                "duration_ms": snap.track.duration_ms,
                "device": snap.device.name if snap.device else None,
            }
        )

    if name == "spotrecap_top_analytics":
        period_days = max(1, min(3650, int(arguments.get("period_days", 30))))
        limit = max(1, min(25, int(arguments.get("limit", 5))))
        service = AnalyticsService(session=db)
        artists = await service.top_artists(period_days=period_days, limit=limit)
        tracks = await service.top_tracks(period_days=period_days, limit=limit)
        return _tool_text(
            {
                "period_days": period_days,
                "top_artists": [a.model_dump() for a in artists],
                "top_tracks": [t.model_dump() for t in tracks],
            }
        )

    if name == "spotrecap_recall_memory":
        query = str(arguments.get("query") or "").strip()
        if not query:
            raise ValueError("query is required")
        top_k = max(1, min(20, int(arguments.get("top_k", 5))))
        cs = getattr(request.app.state, "chat_services", None)
        store = getattr(cs, "memory_store", None) if cs is not None else None
        recall = getattr(store, "recall_hybrid", None) if store is not None else None
        if not callable(recall):
            return _tool_text({"query": query, "memories": []})
        rows = await recall(session_id="default", query_text=query, top_k=top_k)
        return _tool_text({"query": query, "memories": rows})

    if name == "spotrecap_mcp_plugins":
        reg = _get_registry(request)
        return _tool_text({"servers": reg.list_servers()})

    raise KeyError(f"Unknown tool: {name}")


@router.post("/mcp", summary="SpotRecap JSON-RPC 2.0 MCP Server endpoint")
async def mcp_server_endpoint(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Handle MCP JSON-RPC 2.0 requests (initialize, tools/list, tools/call)."""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _jsonrpc_err(None, -32700, "Parse error: invalid JSON")
    if not isinstance(body, dict):
        return _jsonrpc_err(None, -32600, "Invalid Request")

    req_id = body.get("id")
    method = str(body.get("method") or "")
    params = body.get("params") if isinstance(body.get("params"), dict) else {}

    if method == "initialize":
        return _jsonrpc_ok(
            req_id,
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "spotrecap-mcp", "version": "1.0.0"},
            },
        )
    if method == "ping":
        return _jsonrpc_ok(req_id, {})
    if method == "tools/list":
        return _jsonrpc_ok(req_id, {"tools": SPOTRECAP_MCP_TOOLS})
    if method == "tools/call":
        tool_name = str(params.get("name") or "")
        tool_args = (
            params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        )
        try:
            result = await _execute_mcp_tool(request, db, tool_name, tool_args)
            return _jsonrpc_ok(req_id, result)
        except KeyError as exc:
            return _jsonrpc_err(req_id, -32601, str(exc))
        except ValueError as exc:
            return _jsonrpc_err(req_id, -32602, str(exc))
        except Exception as exc:  # noqa: BLE001
            logger.warning("SpotRecap MCP tool '%s' failed: %s", tool_name, exc)
            return _jsonrpc_err(req_id, -32000, f"Tool execution failed: {exc}")

    return _jsonrpc_err(req_id, -32601, f"Method not found: {method}")


class MCPServerUpsertRequest(BaseModel):
    """Register or update a runtime HTTP MCP server from Settings -> Plugins / MCP."""

    name: str = Field(..., min_length=1, max_length=64)
    url: str = Field(..., min_length=8, max_length=512)
    enabled: bool = True
    bearer_token: str = Field("", max_length=512)
    description: str = Field("", max_length=200)


@router.get("/api/mcp/servers", summary="List configured runtime MCP plugin servers")
async def list_mcp_servers(request: Request) -> dict[str, Any]:
    reg = _get_registry(request)
    return {"servers": reg.list_servers()}


@router.post(
    "/api/mcp/servers", summary="Register or update a runtime MCP plugin server"
)
async def upsert_mcp_server(
    body: MCPServerUpsertRequest, request: Request
) -> dict[str, Any]:
    reg = _get_registry(request)
    reg.register_server(
        MCPServerConfig(
            name=body.name,
            url=body.url,
            enabled=body.enabled,
            bearer_token=body.bearer_token,
            description=body.description,
        )
    )
    return {"ok": True, "servers": reg.list_servers()}


@router.post(
    "/api/mcp/servers/{name}/test", summary="Discover tools on a runtime MCP server"
)
async def test_mcp_server(name: str, request: Request) -> dict[str, Any]:
    reg = _get_registry(request)
    key = name.strip().lower()
    if not any(s["name"] == key for s in reg.list_servers()):
        raise HTTPException(status_code=404, detail=f"Unknown MCP server '{name}'")
    tools = await reg.discover_tools(key, refresh=True)
    return {
        "ok": not reg.is_circuit_open(key),
        "server": key,
        "tools": [t.qualified_name for t in tools],
    }
