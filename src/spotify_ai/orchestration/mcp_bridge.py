"""Authenticated cloud HTTP bridge to the local stdio Copilot Studio MCP server."""

import hmac
import json
import select
import subprocess
import threading
import time
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from spotify_ai.orchestration.config import OrchestratorSettings
from spotify_ai.orchestration.store import OrchestratorStore


class McpBridgeError(RuntimeError):
    """Raised when the MCP child process cannot complete a request."""


class McpStdioProxy:
    """Persistent stdio JSON-RPC proxy to an MCP server process."""

    def __init__(
        self,
        command: Sequence[str],
        *,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
        request_timeout: float = 30.0,
    ) -> None:
        self.command = list(command)
        self._env = env
        self._cwd = cwd
        self.request_timeout = request_timeout
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._next_id = 1

    @property
    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def start(self) -> None:
        if self.is_running:
            return
        try:
            self._proc = subprocess.Popen(
                self.command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1,
                env=self._env,
                cwd=self._cwd,
            )
        except OSError as exc:
            raise McpBridgeError(f"Failed to start MCP child process: {exc}") from exc

    def _write(self, message: dict[str, Any]) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.poll() is not None:
            raise McpBridgeError("MCP child process is not running")
        try:
            proc.stdin.write(json.dumps(message) + "\n")
            proc.stdin.flush()
        except OSError as exc:
            raise McpBridgeError(
                f"Failed to write to MCP child process: {exc}"
            ) from exc

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        with self._lock:
            self.start()
            message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
            if params is not None:
                message["params"] = params
            self._write(message)

    def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        client_id: Any = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            self.start()
            proc = self._proc
            if proc is None or proc.stdout is None:
                raise McpBridgeError("MCP child process has no stdout")
            request_id = self._next_id
            self._next_id += 1
            self._write(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "method": method,
                    "params": params or {},
                }
            )
            deadline = time.monotonic() + (timeout or self.request_timeout)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise McpBridgeError(f"MCP request {method!r} timed out")
                ready, _, _ = select.select([proc.stdout], [], [], remaining)
                if not ready:
                    raise McpBridgeError(f"MCP request {method!r} timed out")
                line = proc.stdout.readline()
                if not line:
                    raise McpBridgeError("MCP child process closed its output")
                try:
                    message = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(message, dict) or message.get("id") != request_id:
                    continue
                message["id"] = client_id
                return message

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


def _require_bridge_token(request: Request, expected: str) -> None:
    if not expected:
        raise HTTPException(
            status_code=503, detail="VSCODE_MCP_BRIDGE_TOKEN is not configured"
        )
    header = request.headers.get("authorization", "")
    if not header.startswith("Bearer ") or not hmac.compare_digest(
        header[7:].strip(), expected
    ):
        raise HTTPException(status_code=401, detail="Invalid MCP bridge token")


def create_mcp_bridge_app(
    proxy: McpStdioProxy | None = None,
    *,
    token: str | None = None,
    store: OrchestratorStore | None = None,
) -> FastAPI:
    """Create an authenticated HTTP JSON-RPC bridge for the Copilot Studio MCP server."""
    settings = OrchestratorSettings.from_env()
    active_proxy = proxy or McpStdioProxy(settings.mcp_command)
    active_store = store
    bridge_token = token if token is not None else settings.mcp_bridge_token

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            if isinstance(active_proxy, McpStdioProxy):
                active_proxy.close()

    app = FastAPI(title="VS Code MCP Bridge", version="1.0.0", lifespan=lifespan)
    app.state.proxy = active_proxy
    app.state.bridge_token = bridge_token
    app.state.store = active_store

    @app.get("/healthz")
    def healthz() -> dict[str, Any]:
        return {"status": "ok", "mcp_child_running": active_proxy.is_running}

    @app.post("/v1/mcp")
    async def mcp_endpoint(request: Request) -> JSONResponse:
        _require_bridge_token(request, str(app.state.bridge_token or ""))
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON body") from exc
        messages = body if isinstance(body, list) else [body]
        if not messages or not all(isinstance(item, dict) for item in messages):
            raise HTTPException(
                status_code=400, detail="Expected JSON-RPC object or list"
            )
        responses: list[dict[str, Any]] = []
        for message in messages:
            method = message.get("method")
            if not isinstance(method, str) or not method:
                raise HTTPException(status_code=400, detail="Missing JSON-RPC method")
            params = message.get("params")
            if params is not None and not isinstance(params, dict):
                raise HTTPException(status_code=400, detail="params must be an object")
            has_id = "id" in message
            try:
                if has_id:
                    response = active_proxy.request(
                        method, params, client_id=message.get("id")
                    )
                    responses.append(response)
                else:
                    active_proxy.notify(method, params)
            except McpBridgeError as exc:
                if active_store is not None:
                    active_store.record_audit(
                        "mcp_bridge_error",
                        actor="vscode-mcp-bridge",
                        status="error",
                        metadata={"method": method, "error": str(exc)[:300]},
                    )
                raise HTTPException(status_code=502, detail=str(exc)) from exc
        if active_store is not None:
            active_store.record_audit(
                "mcp_bridge_request",
                actor="vscode-mcp-bridge",
                status="ok",
                metadata={"methods": [str(m.get("method")) for m in messages]},
            )
        if isinstance(body, list):
            return JSONResponse(status_code=200, content=responses)
        if not responses:
            return JSONResponse(status_code=202, content={"accepted": True})
        return JSONResponse(status_code=200, content=responses[0])

    return app


def create_app() -> FastAPI:
    """Zero-argument factory for uvicorn."""
    return create_mcp_bridge_app()
