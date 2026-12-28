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
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.ai.handlers.playback_handler import owner_access
from spotify_ai.ai.mcp_client import MCPServerConfig, RuntimeMCPRegistry
from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.db.session import get_db
from spotify_ai.services import mcp_store, prompt_playlist
from spotify_ai.services.playback import ConnectPlaybackClient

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
    {
        "name": "spotrecap_playback_control",
        "description": "Control the owner's Spotify playback (play, pause, next, previous, queue, seek, volume, transfer) with read-back verification.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "play",
                        "pause",
                        "next",
                        "previous",
                        "queue",
                        "seek",
                        "volume",
                        "transfer",
                        "resume",
                    ],
                },
                "uri": {"type": "string", "description": "Track URI for play/queue"},
                "device_id": {"type": "string"},
                "position_ms": {"type": "integer"},
                "volume_percent": {"type": "integer", "minimum": 0, "maximum": 100},
            },
            "required": ["action"],
        },
    },
    {
        "name": "spotrecap_preview_playlist_edit",
        "description": "Preview-first natural-language playlist edit: returns proposed adds/removes and a diff without writing to Spotify.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "playlist_id": {"type": "string"},
                "instruction": {"type": "string"},
                "prompt": {"type": "string"},
                "preview": {"type": "boolean", "default": True},
            },
            "required": ["playlist_id", "instruction"],
        },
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

    if name == "spotrecap_playback_control":
        action = str(arguments.get("action") or "").strip().lower()
        if action not in (
            "play",
            "resume",
            "pause",
            "next",
            "previous",
            "queue",
            "seek",
            "volume",
            "transfer",
        ):
            raise ValueError("Unsupported action")
        access = await owner_access()
        if not access.token:
            return _tool_text({"ok": False, "reason": "no_token"})
        client = ConnectPlaybackClient(access.token)
        key = action
        kwargs: dict[str, Any] = {}
        if arguments.get("device_id"):
            kwargs["device_id"] = str(arguments["device_id"])
        if arguments.get("uri"):
            kwargs["uri"] = str(arguments["uri"])
        if arguments.get("position_ms") is not None:
            kwargs["position_ms"] = int(arguments["position_ms"])
        if arguments.get("volume_percent") is not None:
            kwargs["volume_percent"] = int(arguments["volume_percent"])
        result = await run_in_threadpool(client.command, key, **kwargs)
        return _tool_text(
            {
                "ok": bool(getattr(result, "accepted", False)),
                "agrees": bool(getattr(result, "agrees", False)),
                "action": action,
                "detail": getattr(result, "failure", None)
                or getattr(result, "observation", None),
            }
        )

    if name == "spotrecap_preview_playlist_edit":
        playlist_id = str(arguments.get("playlist_id") or "").strip()
        instruction = str(arguments.get("instruction") or "").strip()
        if not playlist_id or not instruction:
            raise ValueError("playlist_id and instruction are required")
        access = await owner_access()
        if not access.token:
            return _tool_text({"ok": False, "reason": "no_token"})
        cs = getattr(request.app.state, "chat_services", None)
        llm = getattr(cs, "llm", None) if cs is not None else None
        if llm is None:
            return _tool_text({"ok": False, "reason": "no_llm"})
        previous = await prompt_playlist.fetch_playlist_tracks(
            access.token, playlist_id
        )
        plan = await prompt_playlist.generate_plan(
            llm,
            prompt=str(arguments.get("prompt") or "Refine this playlist"),
            db=db,
            token=access.token,
            refinement=instruction,
            previous_tracks=previous,
        )
        if not plan.get("ok"):
            return _tool_text({"ok": False, "reason": plan.get("reason")})
        diff = prompt_playlist.compute_playlist_diff(previous, plan["tracks"])
        return _tool_text(
            {
                "ok": True,
                "preview": True,
                "playlist_id": playlist_id,
                "instruction": instruction,
                "plan": plan,
                "diff": diff,
                "wrote": False,
            }
        )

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
async def list_mcp_servers(
    request: Request, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    reg = _get_registry(request)
    try:
        await mcp_store.load_into_registry(db, reg)
    except Exception as exc:  # noqa: BLE001
        logger.debug("MCP persisted servers unavailable: %s", exc)
    return {"servers": reg.list_servers()}


@router.post(
    "/api/mcp/servers", summary="Register or update a runtime MCP plugin server"
)
async def upsert_mcp_server(
    body: MCPServerUpsertRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    reg = _get_registry(request)
    try:
        await mcp_store.upsert_server(
            db,
            name=body.name,
            url=body.url,
            enabled=body.enabled,
            bearer_token=body.bearer_token,
            description=body.description,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("MCP server persistence failed: %s", exc)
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


class MCPServerUpdateRequest(BaseModel):
    url: str | None = Field(default=None, min_length=8, max_length=512)
    enabled: bool | None = None
    bearer_token: str | None = Field(default=None, max_length=512)
    description: str | None = Field(default=None, max_length=200)


@router.patch("/api/mcp/servers/{name}", summary="Update a runtime MCP server")
async def patch_mcp_server(
    name: str,
    body: MCPServerUpdateRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    reg = _get_registry(request)
    key = name.strip().lower()
    row = None
    try:
        row = await mcp_store.update_server(
            db,
            key,
            url=body.url,
            enabled=body.enabled,
            bearer_token=body.bearer_token,
            description=body.description,
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("MCP server update persistence skipped: %s", exc)
    if row is None and not any(s["name"] == key for s in reg.list_servers()):
        raise HTTPException(status_code=404, detail=f"Unknown MCP server '{name}'")
    existing = next((s for s in reg.list_servers() if s["name"] == key), None)
    reg.register_server(
        MCPServerConfig(
            name=key,
            url=body.url or (row.url if row else "") or (existing or {}).get("url", ""),
            enabled=body.enabled
            if body.enabled is not None
            else bool((existing or {}).get("enabled", True)),
            bearer_token=body.bearer_token or (row.bearer_token if row else ""),
            description=body.description
            if body.description is not None
            else (
                (row.description if row else "")
                or (existing or {}).get("description", "")
            ),
        )
    )
    return {"ok": True, "servers": reg.list_servers()}


@router.delete("/api/mcp/servers/{name}", summary="Delete a runtime MCP server")
async def delete_mcp_server(
    name: str, request: Request, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    reg = _get_registry(request)
    key = name.strip().lower()
    removed = reg.remove_server(key)
    persisted = False
    try:
        persisted = await mcp_store.delete_server(db, key)
    except Exception as exc:  # noqa: BLE001
        logger.debug("MCP server delete persistence skipped: %s", exc)
    if not removed and not persisted:
        raise HTTPException(status_code=404, detail=f"Unknown MCP server '{name}'")
    return {"ok": True, "removed": key, "servers": reg.list_servers()}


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
