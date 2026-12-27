#!/usr/bin/env python3
"""Render and verify client MCP configs from ``config/mcp/servers.json``.

Single source of truth for:
- ``.vscode/mcp.json`` (VS Code + Copilot Chat ``servers`` schema)
- ``.mcp.json.example`` (OpenCode / Claude Code / Codex ``mcpServers`` schema)
- ``.agents/plugins/spotrecap-mesh/mcp_config.json`` (Google Antigravity
  Streamable HTTP + stdio schema; legacy HTTP+SSE is rejected)

Usage:
    uv run python scripts/sync_mcp_configs.py --write
    uv run python scripts/sync_mcp_configs.py --check
"""

import argparse
from collections.abc import Sequence
import json
from pathlib import Path
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
CATALOG_PATH = REPO_ROOT / "config" / "mcp" / "servers.json"
VSCODE_MCP_PATH = REPO_ROOT / ".vscode" / "mcp.json"
MCP_EXAMPLE_PATH = REPO_ROOT / ".mcp.json.example"
AGY_MCP_PATH = REPO_ROOT / ".agents" / "plugins" / "spotrecap-mesh" / "mcp_config.json"


def load_catalog(path: Path = CATALOG_PATH) -> dict[str, Any]:
    """Load the canonical MCP server catalog."""
    return json.loads(path.read_text(encoding="utf-8"))


def render_vscode_config(catalog: dict[str, Any]) -> dict[str, Any]:
    """Build ``.vscode/mcp.json`` using the VS Code ``servers`` schema."""
    servers: dict[str, Any] = {}
    inputs: list[dict[str, Any]] = []
    seen_inputs: set[str] = set()
    for name, spec in catalog.get("servers", {}).items():
        if "vscode" not in spec.get("targets", []):
            continue
        if spec["transport"] == "streamable_http":
            entry: dict[str, Any] = {"url": spec["url"], "type": "http"}
            if spec.get("headers"):
                headers: dict[str, str] = {}
                for h_key, h_val in spec["headers"].items():
                    rendered = str(h_val)
                    for var in spec.get("variables", []):
                        var_name = str(var["name"])
                        input_id = var_name.lower()
                        if f"${{{var_name}}}" in rendered:
                            rendered = rendered.replace(
                                f"${{{var_name}}}", f"${{input:{input_id}}}"
                            )
                            if input_id not in seen_inputs:
                                seen_inputs.add(input_id)
                                inputs.append(
                                    {
                                        "id": input_id,
                                        "type": "promptString",
                                        "description": str(
                                            var.get("title") or var_name
                                        ),
                                        "password": True,
                                    }
                                )
                    headers[h_key] = rendered
                entry["headers"] = headers
            servers[name] = entry
        else:
            entry = {
                "type": "stdio",
                "command": spec["command"],
                "args": list(spec.get("args", [])),
            }
            if spec.get("env"):
                entry["env"] = dict(spec["env"])
            servers[name] = entry
    return {"servers": servers, "inputs": inputs}


def render_mcp_example_config(catalog: dict[str, Any]) -> dict[str, Any]:
    """Build ``.mcp.json.example`` using the ``mcpServers`` schema."""
    servers: dict[str, Any] = {}
    for name, spec in catalog.get("servers", {}).items():
        if "mcp_example" not in spec.get("targets", []):
            continue
        if spec["transport"] == "streamable_http":
            entry: dict[str, Any] = {"type": "http", "url": spec["url"]}
            if spec.get("headers"):
                entry["headers"] = dict(spec["headers"])
            servers[name] = entry
        else:
            entry = {
                "command": spec["command"],
                "args": list(spec.get("args", [])),
            }
            if spec.get("env"):
                entry["env"] = dict(spec["env"])
            servers[name] = entry
    return {"mcpServers": servers}


def render_antigravity_config(catalog: dict[str, Any]) -> dict[str, Any]:
    """Build ``.agents/plugins/spotrecap-mesh/mcp_config.json`` for Antigravity.

    Antigravity supports Streamable HTTP (``url`` + optional ``headers`` and
    user-prompted ``variables``) and ``stdio`` (``command`` / ``args``). Legacy
    HTTP+SSE (``/sse``) is rejected.
    """
    servers: dict[str, Any] = {}
    for name, spec in catalog.get("servers", {}).items():
        if "antigravity" not in spec.get("targets", []):
            continue
        if spec["transport"] == "streamable_http":
            url = str(spec["url"])
            if url.rstrip("/").endswith("/sse"):
                raise ValueError(
                    f"Antigravity MCP server {name!r} cannot use legacy SSE endpoint: {url}"
                )
            entry: dict[str, Any] = {"url": url}
            if spec.get("headers"):
                entry["headers"] = dict(spec["headers"])
            if spec.get("variables"):
                entry["variables"] = [dict(v) for v in spec["variables"]]
            servers[name] = entry
        else:
            entry = {
                "command": spec["command"],
                "args": list(spec.get("args", [])),
            }
            if spec.get("env"):
                entry["env"] = dict(spec["env"])
            servers[name] = entry
    return {"mcpServers": servers}


def desired_outputs(
    catalog: dict[str, Any], *, repo_root: Path = REPO_ROOT
) -> dict[Path, str]:
    """Return ``{target_path: formatted_json}`` for all generated MCP files."""
    mapping = {
        repo_root / ".vscode" / "mcp.json": render_vscode_config(catalog),
        repo_root / ".mcp.json.example": render_mcp_example_config(catalog),
        repo_root
        / ".agents"
        / "plugins"
        / "spotrecap-mesh"
        / "mcp_config.json": render_antigravity_config(catalog),
    }
    return {
        path: json.dumps(payload, indent=2) + "\n" for path, payload in mapping.items()
    }


def sync_all(*, write: bool, repo_root: Path = REPO_ROOT) -> list[Path]:
    """Write or check all generated MCP files. Returns paths that differ."""
    catalog = load_catalog(repo_root / "config" / "mcp" / "servers.json")
    outputs = desired_outputs(catalog, repo_root=repo_root)
    drifted: list[Path] = []
    for path, content in outputs.items():
        current = path.read_text(encoding="utf-8") if path.exists() else None
        if current != content:
            drifted.append(path)
            if write:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
    return drifted


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true", help="Regenerate MCP configs.")
    mode.add_argument(
        "--check", action="store_true", help="Exit non-zero if any target drifted."
    )
    args = parser.parse_args(argv)

    drifted = sync_all(write=args.write)
    if args.check:
        if drifted:
            for path in drifted:
                print(f"DRIFT: {path.relative_to(REPO_ROOT)}")
            return 1
        print("OK: all MCP configs match config/mcp/servers.json")
        return 0

    for path in drifted:
        print(f"UPDATED: {path.relative_to(REPO_ROOT)}")
    if not drifted:
        print("UP TO DATE: no MCP configs needed changes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
