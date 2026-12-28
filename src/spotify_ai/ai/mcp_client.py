"""Runtime MCP client registry for SpotRecap Chat Agent (Roadmap v5 P5.1).

Discovers and invokes tools from configured HTTP JSON-RPC 2.0 MCP servers
(pre-wired for Hindsight MCP and n8n MCP when env vars are set, plus custom
servers added via Settings) with per-server timeouts and a lightweight circuit
breaker so an unreachable plugin never stalls a chat turn.
"""

import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

logger = logging.getLogger(__name__)

DEFAULT_MCP_TIMEOUT_SECONDS = 8.0
DEFAULT_MCP_COOLDOWN_SECONDS = 60.0
DEFAULT_MCP_FAILURE_THRESHOLD = 2


@dataclass
class MCPServerConfig:
    """Configuration for one runtime HTTP MCP server."""

    name: str
    url: str
    enabled: bool = True
    bearer_token: str = ""
    timeout_s: float = DEFAULT_MCP_TIMEOUT_SECONDS
    description: str = ""

    def as_public(self) -> dict[str, Any]:
        """Serialize server config without leaking bearer tokens."""
        return {
            "name": self.name,
            "url": self.url,
            "enabled": self.enabled,
            "has_token": bool(self.bearer_token),
            "timeout_s": self.timeout_s,
            "description": self.description,
        }


@dataclass(frozen=True)
class MCPToolSpec:
    """One discovered MCP tool normalized for Chat Agent tool calling."""

    server: str
    name: str
    description: str
    input_schema: dict[str, Any] = field(default_factory=dict)

    @property
    def qualified_name(self) -> str:
        return f"mcp__{self.server}__{self.name}"

    def as_openai_tool(self) -> dict[str, Any]:
        """Convert to OpenAI/LiteLLM function-calling schema."""
        return {
            "type": "function",
            "function": {
                "name": self.qualified_name,
                "description": f"[{self.server} MCP] {self.description}".strip(),
                "parameters": self.input_schema or {"type": "object", "properties": {}},
            },
        }


@dataclass
class _ServerHealth:
    failures: int = 0
    cooldown_until: float = 0.0
    last_error: str | None = None


class RuntimeMCPRegistry:
    """Manages runtime HTTP MCP servers, tool discovery, and circuit-protected calls."""

    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        cooldown_s: float = DEFAULT_MCP_COOLDOWN_SECONDS,
        failure_threshold: int = DEFAULT_MCP_FAILURE_THRESHOLD,
    ) -> None:
        self._transport = transport
        self._cooldown_s = max(5.0, cooldown_s)
        self._failure_threshold = max(1, failure_threshold)
        self._servers: dict[str, MCPServerConfig] = {}
        self._health: dict[str, _ServerHealth] = {}
        self._tool_cache: dict[str, list[MCPToolSpec]] = {}
        self._req_id = 0

    @classmethod
    def from_env(cls) -> RuntimeMCPRegistry:
        """Build a registry pre-wired with Hindsight MCP and n8n MCP when configured."""
        reg = cls()
        hindsight_url = os.getenv("HINDSIGHT_MCP_URL", "").strip()
        if hindsight_url:
            reg.register_server(
                MCPServerConfig(
                    name="hindsight",
                    url=hindsight_url,
                    enabled=True,
                    bearer_token=os.getenv("HINDSIGHT_MCP_TOKEN", "").strip(),
                    description="Hindsight semantic memory recall & reflection",
                )
            )
        n8n_url = os.getenv("N8N_MCP_URL", "").strip()
        if n8n_url:
            reg.register_server(
                MCPServerConfig(
                    name="n8n",
                    url=n8n_url,
                    enabled=True,
                    bearer_token=os.getenv("N8N_MCP_TOKEN", "").strip(),
                    description="n8n workflow automation & notification triggers",
                )
            )
        return reg

    def register_server(self, config: MCPServerConfig) -> None:
        key = config.name.strip().lower()
        if not key:
            raise ValueError("MCP server name must be non-empty")
        config.name = key
        self._servers[key] = config
        self._tool_cache.pop(key, None)

    def remove_server(self, name: str) -> bool:
        key = name.strip().lower()
        self._tool_cache.pop(key, None)
        self._health.pop(key, None)
        return self._servers.pop(key, None) is not None

    def set_enabled(self, name: str, enabled: bool) -> bool:
        srv = self._servers.get(name.strip().lower())
        if srv is None:
            return False
        srv.enabled = enabled
        if enabled:
            self._health.pop(srv.name, None)
        return True

    def is_circuit_open(self, name: str, *, now: float | None = None) -> bool:
        health = self._health.get(name.strip().lower())
        if health is None or health.cooldown_until <= 0.0:
            return False
        ts = now if now is not None else time.monotonic()
        return health.cooldown_until > ts

    def list_servers(self) -> list[dict[str, Any]]:
        now = time.monotonic()
        rows: list[dict[str, Any]] = []
        for key, srv in sorted(self._servers.items()):
            health = self._health.get(key)
            circuit_open = self.is_circuit_open(key, now=now)
            rows.append(
                {
                    **srv.as_public(),
                    "circuit_open": circuit_open,
                    "last_error": health.last_error if health else None,
                    "cached_tools": len(self._tool_cache.get(key, [])),
                }
            )
        return rows

    async def _rpc(
        self, srv: MCPServerConfig, method: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        if self.is_circuit_open(srv.name):
            raise RuntimeError(f"MCP server '{srv.name}' circuit is open")
        self._req_id += 1
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if srv.bearer_token:
            headers["Authorization"] = f"Bearer {srv.bearer_token}"
        body: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": self._req_id,
            "method": method,
        }
        if params is not None:
            body["params"] = params

        client_kwargs: dict[str, Any] = {"timeout": srv.timeout_s}
        if self._transport is not None:
            client_kwargs["transport"] = self._transport

        try:
            async with httpx.AsyncClient(**client_kwargs) as client:
                resp = await client.post(srv.url, headers=headers, json=body)
                resp.raise_for_status()
                payload = resp.json()
        except Exception as exc:  # noqa: BLE001
            self._record_failure(srv.name, str(exc))
            raise

        if isinstance(payload, dict) and payload.get("error"):
            err = payload["error"]
            msg = err.get("message") if isinstance(err, dict) else str(err)
            self._record_failure(srv.name, str(msg))
            raise RuntimeError(f"MCP error from '{srv.name}': {msg}")

        self._health.pop(srv.name, None)
        return payload if isinstance(payload, dict) else {}

    def _record_failure(self, name: str, reason: str) -> None:
        health = self._health.setdefault(name, _ServerHealth())
        health.failures += 1
        health.last_error = reason[:200]
        if health.failures >= self._failure_threshold:
            health.cooldown_until = time.monotonic() + self._cooldown_s

    async def discover_tools(
        self, server_name: str | None = None, *, refresh: bool = False
    ) -> list[MCPToolSpec]:
        """Discover tools from one or all enabled MCP servers."""
        targets = (
            [self._servers[server_name.strip().lower()]]
            if server_name and server_name.strip().lower() in self._servers
            else list(self._servers.values())
        )
        discovered: list[MCPToolSpec] = []
        for srv in targets:
            if not srv.enabled:
                continue
            if not refresh and srv.name in self._tool_cache:
                discovered.extend(self._tool_cache[srv.name])
                continue
            if self.is_circuit_open(srv.name):
                continue
            try:
                resp = await self._rpc(srv, "tools/list", {})
                raw_tools = (resp.get("result") or {}).get("tools") or []
                specs = [
                    MCPToolSpec(
                        server=srv.name,
                        name=str(t.get("name") or ""),
                        description=str(t.get("description") or ""),
                        input_schema=dict(t.get("inputSchema") or {}),
                    )
                    for t in raw_tools
                    if isinstance(t, dict) and t.get("name")
                ]
                self._tool_cache[srv.name] = specs
                discovered.extend(specs)
            except Exception as exc:  # noqa: BLE001 - degraded server never blocks others
                logger.warning("MCP tool discovery failed for '%s': %s", srv.name, exc)
        return discovered

    async def call_tool(
        self, qualified_name: str, arguments: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Invoke a discovered MCP tool by its ``mcp__<server>__<tool>`` name."""
        parts = qualified_name.split("__", 2)
        if len(parts) != 3 or parts[0] != "mcp":
            raise ValueError(f"Invalid MCP tool name: {qualified_name!r}")
        _, server_name, tool_name = parts
        srv = self._servers.get(server_name.lower())
        if srv is None or not srv.enabled:
            raise ValueError(f"MCP server '{server_name}' is not enabled")
        resp = await self._rpc(
            srv,
            "tools/call",
            {"name": tool_name, "arguments": arguments or {}},
        )
        result = resp.get("result")
        return result if isinstance(result, dict) else {"content": result}
