#!/usr/bin/env python3
"""Unified Antigravity + Multi-Agent BYOK Peer Bridge (OpenAI + Streamable HTTP MCP).

Exposes one lightweight loopback service (default ``127.0.0.1:4099``) so
n8n, OpenCode, VS Code Copilot BYOK, and Google Antigravity can interoperate as
peers over standard protocols:

- ``GET  /health``               Fleet + engine health summary
- ``GET  /v1/models``            OpenAI-compatible model catalog (Antigravity agents + mesh/auto)
- ``POST /v1/chat/completions``  OpenAI-compatible chat endpoint routing Antigravity -> BYOK
- ``POST /mcp``                  Streamable HTTP MCP (JSON-RPC 2.0: ``initialize``,
                                 ``tools/list``, ``tools/call``)

Set ``AGY_MESH_BRIDGE_TOKEN`` to require ``Authorization: Bearer <token>`` or
``X-Replica-Token: <token>`` on write/invoke routes.

Usage:
    uv run uvicorn scripts.agy_mesh_bridge:create_bridge_app --factory --host 127.0.0.1 --port 4099
"""

import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import time
from typing import Any
import uuid

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
import uvicorn

from scripts import agy_mesh_runner, sync_mcp_configs, verify_vps_fleet

REPO_ROOT = Path(__file__).resolve().parents[1]
MCP_PROTOCOL_VERSION = "2025-03-26"


class ChatMessage(BaseModel):
    """One OpenAI-compatible chat message."""

    role: str
    content: str


class ChatCompletionRequest(BaseModel):
    """Minimal OpenAI-compatible chat completions request body."""

    model: str = "mesh/auto"
    messages: list[ChatMessage] = Field(default_factory=list)
    temperature: float | None = 0.2
    max_tokens: int | None = None


def _check_auth(authorization: str | None, x_replica_token: str | None) -> None:
    expected = os.environ.get("AGY_MESH_BRIDGE_TOKEN", "").strip()
    if not expected:
        return
    bearer = ""
    if authorization and authorization.lower().startswith("bearer "):
        bearer = authorization[7:].strip()
    provided = bearer or (x_replica_token or "").strip()
    if provided != expected:
        raise HTTPException(status_code=401, detail="Invalid mesh bridge token")


def _model_to_agent(model_id: str) -> tuple[str, str]:
    """Map an OpenAI model ID to ``(agent_name, engine)``."""
    cleaned = model_id.strip()
    if cleaned.startswith("antigravity/"):
        return cleaned.split("/", 1)[1], "auto"
    if cleaned == "mesh/deepseek-v4.1-flash":
        return "pr-autopilot", "byok"
    return "mesh-coordinator", "auto"


MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "mesh_fleet_status",
        "description": "Return the canonical 3-VPS fleet manifest (cloudy, onecom-vps, major-vps) and protected workload rules.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "mesh_list_agents",
        "description": "List all Google Antigravity custom agents defined in .agents/agents/*.md.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "mesh_check_mcp_parity",
        "description": "Verify that .vscode/mcp.json, .mcp.json.example, and .agents/plugins/spotrecap-mesh/mcp_config.json match config/mcp/servers.json.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "mesh_dispatch_task",
        "description": "Execute a planning, coding, review, or autofix objective across Antigravity Pro with BYOK failover.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent": {"type": "string", "default": "mesh-coordinator"},
                "mode": {
                    "type": "string",
                    "enum": ["plan", "code", "review", "autofix"],
                    "default": "plan",
                },
                "objective": {"type": "string"},
                "dry_run": {"type": "boolean", "default": False},
            },
            "required": ["objective"],
            "additionalProperties": False,
        },
    },
]


def create_bridge_app() -> FastAPI:
    """Create the FastAPI application for the Antigravity + BYOK Mesh Bridge."""
    app = FastAPI(
        title="SpotRecap Antigravity & Multi-Agent Mesh Bridge",
        version="1.0.0",
    )

    @app.get("/health")
    async def health() -> dict[str, Any]:
        manifest = verify_vps_fleet.load_fleet_manifest()
        agents = agy_mesh_runner.list_custom_agents()
        return {
            "status": "ok",
            "service": "antigravity-mesh-bridge",
            "mcp_protocol": MCP_PROTOCOL_VERSION,
            "engines": agy_mesh_runner.detect_available_engines(),
            "agents": [a.name for a in agents],
            "fleet_nodes": [node["id"] for node in manifest.get("nodes", [])],
            "failover_order": manifest.get("failover_order", []),
        }

    @app.get("/v1/models")
    async def list_models() -> dict[str, Any]:
        now = int(time.time())
        agents = agy_mesh_runner.list_custom_agents()
        models: list[dict[str, Any]] = [
            {
                "id": "mesh/auto",
                "object": "model",
                "created": now,
                "owned_by": "spotrecap-mesh",
            },
            {
                "id": "mesh/deepseek-v4.1-flash",
                "object": "model",
                "created": now,
                "owned_by": "spotrecap-byok",
            },
        ]
        for agent in agents:
            models.append(
                {
                    "id": f"antigravity/{agent.name}",
                    "object": "model",
                    "created": now,
                    "owned_by": "google-antigravity",
                }
            )
        return {"object": "list", "data": models}

    @app.post("/v1/chat/completions")
    async def chat_completions(
        body: ChatCompletionRequest,
        authorization: str | None = Header(default=None),
        x_replica_token: str | None = Header(default=None),
    ) -> JSONResponse:
        _check_auth(authorization, x_replica_token)
        agent_name, engine = _model_to_agent(body.model)
        user_text = "\n\n".join(
            f"{m.role}: {m.content}" for m in body.messages if m.content.strip()
        )
        if not user_text:
            raise HTTPException(status_code=400, detail="messages must not be empty")

        result = await agy_mesh_runner.run_mesh_task(
            agent_name=agent_name,
            objective=user_text,
            mode="plan",
            engine=engine,
        )
        if not result.ok:
            return JSONResponse(
                status_code=503,
                content={
                    "error": {
                        "message": "All Antigravity and BYOK mesh backends failed",
                        "type": "mesh_unavailable",
                        "attempts": result.attempts,
                    }
                },
            )
        return JSONResponse(
            status_code=200,
            content={
                "id": f"chatcmpl-mesh-{uuid.uuid4().hex[:12]}",
                "object": "chat.completion",
                "created": int(time.time()),
                "model": result.model_used or body.model,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": result.output},
                        "finish_reason": "stop",
                    }
                ],
                "mesh_meta": {
                    "agent": result.agent,
                    "engine_used": result.engine_used,
                    "elapsed_ms": result.elapsed_ms,
                },
            },
        )

    @app.post("/mcp")
    async def mcp_endpoint(
        request: Request,
        authorization: str | None = Header(default=None),
        x_replica_token: str | None = Header(default=None),
    ) -> JSONResponse:
        """Streamable HTTP MCP JSON-RPC 2.0 handler."""
        _check_auth(authorization, x_replica_token)
        try:
            rpc = await request.json()
        except Exception as exc:  # noqa: BLE001 — invalid JSON-RPC payload
            return JSONResponse(
                status_code=400,
                content={
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                },
            )

        req_id = rpc.get("id")
        method = str(rpc.get("method") or "")
        params = rpc.get("params") or {}

        if method == "initialize":
            return JSONResponse(
                content={
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": MCP_PROTOCOL_VERSION,
                        "capabilities": {"tools": {}},
                        "serverInfo": {
                            "name": "antigravity-mesh-bridge",
                            "version": "1.0.0",
                        },
                    },
                }
            )

        if method == "tools/list":
            return JSONResponse(
                content={
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"tools": MCP_TOOLS},
                }
            )

        if method == "tools/call":
            tool_name = str(params.get("name") or "")
            tool_args = params.get("arguments") or {}
            tool_payload: dict[str, Any]

            if tool_name == "mesh_fleet_status":
                tool_payload = verify_vps_fleet.load_fleet_manifest()
            elif tool_name == "mesh_list_agents":
                tool_payload = {
                    "agents": [asdict(a) for a in agy_mesh_runner.list_custom_agents()]
                }
            elif tool_name == "mesh_check_mcp_parity":
                drifted = sync_mcp_configs.sync_all(write=False)
                tool_payload = {
                    "in_sync": len(drifted) == 0,
                    "drifted": [str(p.relative_to(REPO_ROOT)) for p in drifted],
                }
            elif tool_name == "mesh_dispatch_task":
                objective = str(tool_args.get("objective") or "").strip()
                if not objective:
                    return JSONResponse(
                        status_code=400,
                        content={
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "error": {
                                "code": -32602,
                                "message": "objective is required",
                            },
                        },
                    )
                run_res = await agy_mesh_runner.run_mesh_task(
                    agent_name=str(tool_args.get("agent") or "mesh-coordinator"),
                    objective=objective,
                    mode=str(tool_args.get("mode") or "plan"),
                    dry_run=bool(tool_args.get("dry_run", False)),
                )
                tool_payload = asdict(run_res)
            else:
                return JSONResponse(
                    status_code=404,
                    content={
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {
                            "code": -32601,
                            "message": f"Unknown tool: {tool_name}",
                        },
                    },
                )

            return JSONResponse(
                content={
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [
                            {"type": "text", "text": json.dumps(tool_payload, indent=2)}
                        ]
                    },
                }
            )

        return JSONResponse(
            status_code=404,
            content={
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            },
        )

    return app


def main() -> None:
    """Run the Antigravity + BYOK Mesh Bridge via Uvicorn."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=4099)
    args = parser.parse_args()
    uvicorn.run(create_bridge_app(), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
