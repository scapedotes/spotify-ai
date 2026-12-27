#!/usr/bin/env python3
"""Create a fresh VS Code profile with native Copilot + BYOK support.

Run on each VS Code host (local WSL, onecom-vps, cloudy). The script:
1. backs up the existing User/Machine configs, Copilot CLI config, and unit files;
2. merges all supplied env files into a mode-600 ``vscode.env`` and wires it
   into ``vscode-web.service`` via a systemd EnvironmentFile drop-in;
3. writes a fresh canonical settings.json/layout, mcp.json, and a
   chatLanguageModels.json containing bridge providers plus direct BYOK
   providers whose API keys come from the supplied env files;
4. prunes user-installed extensions to an optional allowlist (default: none,
   leaving only the bundled Copilot Chat + built-in VS Code extensions);
5. optionally reloads/restarts ``vscode-web.service``.

Secrets are never printed; the summary only reports counts and paths.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import time
from pathlib import Path
from typing import Any

KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
DEFAULT_ENV_FILES = (
    "~/.config/ai/unified.env",
    "~/.hermes/.env",
    "~/.config/ai/cloudy-n8n.env",
)
DEFAULT_TEMPLATE = (
    Path(__file__).resolve().parents[1] / "config" / "vscode" / "settings.json"
)
DEFAULT_BACKUP_ROOT = "~/vscode-backups"

BRIDGE = "http://127.0.0.1:4097"
AGY_MESH_BRIDGE = "http://127.0.0.1:4099"


def parse_env_text(text: str) -> dict[str, str]:
    """Parse KEY=VALUE lines from an env file without evaluating shell code."""
    env: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not KEY_RE.match(key):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        env[key] = value
    return env


def parse_env_file(path: Path) -> dict[str, str]:
    """Read and parse one env file when it exists."""
    try:
        return parse_env_text(path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return {}


def merge_env_files(paths: list[Path]) -> dict[str, str]:
    """Merge env files in order (later files win)."""
    merged: dict[str, str] = {}
    for path in paths:
        merged.update(parse_env_file(path))
    return merged


def format_systemd_env(env: dict[str, str]) -> str:
    """Render a systemd EnvironmentFile with quoted single-line values."""
    lines = []
    for key in sorted(env):
        if not KEY_RE.match(key):
            continue
        value = env[key]
        lines.append(f"{key}={json.dumps(value)}")
    return "\n".join(lines) + "\n"


def _model(
    model_id: str,
    url: str,
    name: str | None = None,
    max_in: int = 256000,
    max_out: int = 32000,
    vision: bool = True,
) -> dict[str, Any]:
    """Build one customendpoint model entry."""
    return {
        "id": model_id,
        "name": name or model_id,
        "url": url,
        "toolCalling": True,
        "vision": vision,
        "streaming": True,
        "maxInputTokens": max_in,
        "maxOutputTokens": max_out,
    }


def _group(name: str, url: str, models: list[tuple[str, str]]) -> dict[str, Any]:
    """Build one bridge-backed customendpoint provider group."""
    return {
        "name": name,
        "vendor": "customendpoint",
        "apiType": "chat-completions",
        "models": [_model(model_id, url, label) for model_id, label in models],
    }


def _direct_group(
    name: str,
    api_key: str,
    url: str,
    models: list[tuple[str, str]],
    request_headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Build one direct BYOK customendpoint group carrying its apiKey."""
    built = [_model(model_id, url, label) for model_id, label in models]
    if request_headers:
        for model in built:
            model["requestHeaders"] = dict(request_headers)
    return {
        "name": name,
        "vendor": "customendpoint",
        "apiType": "chat-completions",
        "apiKey": api_key,
        "models": built,
    }


def is_ollama_reachable(timeout: float = 0.5) -> bool:
    """Return True if a local Ollama server is listening on 127.0.0.1:11434."""
    try:
        with socket.create_connection(("127.0.0.1", 11434), timeout=timeout):
            return True
    except OSError:
        return False


def build_chat_language_models(
    env: dict[str, str], *, include_ollama: bool = True
) -> list[dict[str, Any]]:
    """Build the complete chatLanguageModels.json provider list."""
    providers: list[dict[str, Any]] = [
        {"name": "BYOK", "vendor": "copilot-byok"},
        {"name": "Anthropic", "vendor": "anthropic"},
        {
            "name": "Claude",
            "vendor": "agent-host-claude",
            "settings": {"@provider=anthropic:default": {"thinkingLevel": "low"}},
        },
        _group(
            "Hermes Smart Router (Auto Failover + Cache)",
            f"{BRIDGE}/smart/v1/chat/completions",
            [
                ("hermes-auto", "Hermes Auto (Fastest + Failover)"),
                ("hermes-fast", "Hermes Fast (DeepSeek -> Gemini -> Azure)"),
                ("hermes-deep", "Hermes Deep (GLM 5.3 -> GPT-6 -> Cascade)"),
                ("hermes-review", "Hermes Review (GPT-6 Luna -> Gemini 3.8 Strict)"),
                ("hermes-local", "Hermes Local (Ollama Qwen2.5-Coder -> Fast)"),
            ],
        ),
        _group(
            "OpenCode Go",
            f"{BRIDGE}/opencode/v1/chat/completions",
            [
                ("deepseek-v4.1-flash-fast", "DeepSeek v4.1 Flash Fast (OpenCode Go)"),
                ("deepseek-v4.1-flash", "DeepSeek v4.1 Flash (OpenCode Go)"),
                ("glm-5.3-flash", "GLM 5.3 Flash (OpenCode Go)"),
                ("glm-5.3", "GLM 5.3 Deep (OpenCode Go)"),
                ("mimo-v2.6-flash", "MiMo v2.6 Flash (OpenCode Go)"),
                ("minimax-m3.1-flash", "MiniMax M3.1 Flash (OpenCode Go)"),
            ],
        ),
        _group(
            "LiteLLM Proxy (Verified)",
            f"{BRIDGE}/litellm/v1/chat/completions",
            [
                ("gemini-fast", "Gemini Fast (LiteLLM)"),
                ("gemini-cascade", "Gemini Cascade (LiteLLM)"),
                ("gemini-lite", "Gemini Lite (LiteLLM)"),
                ("gemini-lite-cascade", "Gemini Lite Cascade (LiteLLM)"),
                ("gemini-flash-free", "Gemini Flash Free (LiteLLM)"),
                ("ocg-deepseek-v4.1-flash", "OCG DeepSeek v4.1 Flash (LiteLLM)"),
                ("ocg-glm-5.3-flash", "OCG GLM 5.3 Flash (LiteLLM)"),
            ],
        ),
        _group(
            "9Router (Azure GPT-6 + Cascade)",
            f"{BRIDGE}/9router/v1/chat/completions",
            [
                ("azure/gpt-6-luna-sc", "Azure GPT-6 Luna (9Router)"),
                ("azure/gpt-6-sol-swedencentral", "Azure GPT-6 Sol (9Router)"),
                ("litellm/gemini-lite-cascade", "Gemini Lite Cascade (9Router)"),
                ("litellm/gemini-cascade", "Gemini Cascade (9Router)"),
            ],
        ),
        _group(
            "Azure Foundry Direct",
            f"{BRIDGE}/azure/v1/chat/completions",
            [
                ("deepseek-v4.1-flash", "DeepSeek v4.1 Flash (Azure Foundry)"),
                ("gpt-5.4-mini", "GPT-5.4 Mini (Azure Foundry)"),
            ],
        ),
        _group(
            "Hermes Agent",
            f"{BRIDGE}/hermes/v1/chat/completions",
            [("hermes-agent", "Hermes Agent (Full Tools + Memory)")],
        ),
        _group(
            "Antigravity (AGY)",
            f"{BRIDGE}/agy/v1/chat/completions",
            [
                ("gemini-4-neon-high", "Gemini 4 Neon High (AGY)"),
                ("gemini-4-carbon-high", "Gemini 4 Carbon High (AGY)"),
                ("gemini-helium-high", "Gemini Helium High (AGY)"),
                ("gemini-4-hydrogen-high", "Gemini 4 Hydrogen High (AGY)"),
                ("claude-sonnet-5.5-high", "Claude Sonnet 5.5 High (AGY)"),
                ("claude-opus-5.5-high", "Claude Opus 5.5 High (AGY)"),
            ],
        ),
        _group(
            "Antigravity Mesh Bridge (Multi-Agent Failover)",
            f"{AGY_MESH_BRIDGE}/v1/chat/completions",
            [
                ("mesh/auto", "Mesh Auto (Antigravity Pro -> BYOK Failover)"),
                ("antigravity/mesh-coordinator", "AGY Mesh Coordinator (Pro Planner)"),
                ("antigravity/pr-autopilot", "AGY PR Autopilot (Branch + Tests + PR)"),
                ("antigravity/ci-autofixer", "AGY CI Autofixer"),
                ("antigravity/fleet-deployer", "AGY 3-VPS Fleet Deployer"),
                ("mesh/deepseek-v4.1-flash", "Mesh DeepSeek v4.1 Flash (BYOK)"),
            ],
        ),
    ]
    if include_ollama:
        providers.append(
            _group(
                "Ollama (100% Local Offline)",
                f"{BRIDGE}/ollama/v1/chat/completions",
                [("qwen2.5-coder:7b", "Qwen 2.5 Coder 7B (Local Ollama)")],
            )
        )

    opencode_key = env.get("OPENCODE_GO_API_KEY") or env.get("OPENCODE_API_KEY")
    if opencode_key:
        providers.append(
            _direct_group(
                "OpenCode Go (Direct BYOK)",
                opencode_key,
                "https://opencode.ai/zen/go/v1/chat/completions",
                [
                    ("deepseek-v4.1-flash", "DeepSeek v4.1 Flash (direct)"),
                    ("glm-5.3-flash", "GLM 5.3 Flash (direct)"),
                    ("glm-5.3", "GLM 5.3 (direct)"),
                    ("mimo-v2.6-flash", "MiMo v2.6 Flash (direct)"),
                    ("minimax-m3.1-flash", "MiniMax M3.1 Flash (direct)"),
                ],
                request_headers={"x-opencode-session": "ses_vscode_byok"},
            )
        )
    litellm_key = env.get("LITELLM_API_KEY") or env.get("LITELLM_VPS_KEY")
    if litellm_key:
        providers.append(
            _direct_group(
                "LiteLLM Proxy (Direct BYOK)",
                litellm_key,
                "http://127.0.0.1:8000/v1/chat/completions",
                [
                    ("gemini-fast", "Gemini Fast (direct LiteLLM)"),
                    ("gemini-cascade", "Gemini Cascade (direct LiteLLM)"),
                    ("gemini-lite-cascade", "Gemini Lite Cascade (direct LiteLLM)"),
                    ("gemini-flash-free", "Gemini Flash Free (direct LiteLLM)"),
                ],
            )
        )
    router_key = env.get("ROUTER9_API_KEY") or env.get("NINEROUTER_KEY")
    if router_key:
        providers.append(
            _direct_group(
                "9Router (Direct BYOK)",
                router_key,
                "http://127.0.0.1:20128/v1/chat/completions",
                [
                    ("azure/gpt-6-luna-sc", "Azure GPT-6 Luna (direct 9Router)"),
                    (
                        "azure/gpt-6-sol-swedencentral",
                        "Azure GPT-6 Sol (direct 9Router)",
                    ),
                    (
                        "litellm/gemini-lite-cascade",
                        "Gemini Lite Cascade (direct 9Router)",
                    ),
                    ("litellm/gemini-cascade", "Gemini Cascade (direct 9Router)"),
                ],
            )
        )
    azure_key = (
        env.get("AZURE_FOUNDRY_KEY_UE2")
        or env.get("AZURE_FOUNDRY_API_KEY")
        or env.get("AZURE_FOUNDRY_KEY_WESTUS")
    )
    if azure_key:
        azure_base = (
            env.get("AZURE_FOUNDRY_BASE_URL")
            or "https://hermes-foundry-ue2.openai.azure.com/openai/v1"
        ).rstrip("/")
        providers.append(
            _direct_group(
                "Azure Foundry (Direct BYOK)",
                azure_key,
                f"{azure_base}/chat/completions",
                [
                    ("deepseek-v4.1-flash", "DeepSeek v4.1 Flash (direct Azure)"),
                    ("gpt-5.4-mini", "GPT-5.4 Mini (direct Azure)"),
                ],
            )
        )
    deepseek_key = env.get("DEEPSEEK_API_KEY")
    if deepseek_key and env.get("VSCODE_ENABLE_DEEPSEEK_DIRECT") == "1":
        deepseek_base = (
            env.get("DEEPSEEK_BASE_URL") or "https://api.deepseek.com/v1"
        ).rstrip("/")
        providers.append(
            _direct_group(
                "DeepSeek (Direct BYOK)",
                deepseek_key,
                f"{deepseek_base}/chat/completions",
                [
                    ("deepseek-chat", "DeepSeek Chat"),
                    ("deepseek-reasoner", "DeepSeek Reasoner"),
                ],
            )
        )
    return providers


def resolve_command(name: str, home: Path, existing: str | None = None) -> str:
    """Resolve a local binary path, preferring an existing working path."""
    if existing and Path(existing).is_file():
        return existing
    candidates = (
        home / ".local/bin" / name,
        home / ".npm-global/bin" / name,
        Path("/usr/local/bin") / name,
        Path("/usr/bin") / name,
    )
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return str(home / ".local/bin" / name)


def build_mcp_config(
    existing: dict[str, Any] | None,
    home: Path,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Build the canonical MCP config with host-local paths and optional n8n MCP."""
    existing_servers = {}
    existing_inputs = existing.get("inputs") if isinstance(existing, dict) else None
    if isinstance(existing, dict) and isinstance(existing.get("servers"), dict):
        existing_servers = existing["servers"]

    def _existing_cmd(key: str) -> str | None:
        server = existing_servers.get(key)
        if isinstance(server, dict) and isinstance(server.get("command"), str):
            return server["command"]
        return None

    def _stdio(key: str, binary: str, args: list[str]) -> dict[str, Any]:
        return {
            "type": "stdio",
            "command": resolve_command(binary, home, _existing_cmd(key)),
            "args": args,
        }

    servers: dict[str, Any] = {
        **existing_servers,
        "dynamic-workflow": {"type": "http", "url": "http://127.0.0.1:4098/mcp"},
        "antigravity-mesh": {"type": "http", "url": f"{AGY_MESH_BRIDGE}/mcp"},
        "hindsight": {"type": "http", "url": "http://127.0.0.1:8888/mcp/hermes/"},
        "codegraph": _stdio("codegraph", "codegraph", ["serve", "--mcp"]),
        "token-optimizer": _stdio("token-optimizer", "token-optimizer-mcp", []),
        "scrapling": _stdio("scrapling", "scrapling-mcp", []),
        "playwright": _stdio(
            "playwright",
            "playwright-mcp",
            ["--headless", "--caps=vision,pdf", "--isolated"],
        ),
        "memory": _stdio("memory", "mcp-server-memory", []),
        "sequential-thinking": _stdio(
            "sequential-thinking", "mcp-server-sequential-thinking", []
        ),
        "context7": _stdio("context7", "context7-mcp", []),
    }
    merged_env = env or {}
    n8n_mcp_url = merged_env.get("N8N_MCP_URL", "").strip()
    n8n_mcp_key = merged_env.get("N8N_MCP_API_KEY", "").strip()
    if n8n_mcp_url:
        n8n_entry: dict[str, Any] = {"type": "http", "url": n8n_mcp_url}
        if n8n_mcp_key:
            n8n_entry["headers"] = {"Authorization": f"Bearer {n8n_mcp_key}"}
        servers["n8n"] = n8n_entry
    else:
        servers.pop("n8n", None)
    return {
        "servers": servers,
        "inputs": existing_inputs if isinstance(existing_inputs, list) else [],
    }


def detect_acp_agents(
    home: Path, existing: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Return host-specific ACP agent commands for the known binaries."""
    existing = existing if isinstance(existing, dict) else {}

    def _config(key: str, binary: str, args: list[str]) -> dict[str, Any]:
        old = existing.get(key)
        old_cmd = old.get("command") if isinstance(old, dict) else None
        return {"command": resolve_command(binary, home, old_cmd), "args": args}

    return {
        "Hermes Agent": _config("Hermes Agent", "hermes", ["acp"]),
        "OpenCode 2.0": _config("OpenCode 2.0", "opencode", ["acp"]),
        "Antigravity (AGY)": _config("Antigravity (AGY)", "agy", ["acp"]),
        "GitHub Copilot CLI": _config("GitHub Copilot CLI", "copilot", ["--acp"]),
    }


def build_settings(
    template: dict[str, Any],
    home: Path,
    existing_acp: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the canonical settings object with host-specific ACP paths."""
    settings = json.loads(json.dumps(template))
    settings["acp.agents"] = detect_acp_agents(home, existing_acp)
    return settings


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def backup_profile(
    home: Path,
    backup_root: Path,
    timestamp: str | None = None,
    extra_paths: tuple[Path, ...] = (),
) -> dict[str, Any]:
    """Archive the existing VS Code/Copilot config files and return a manifest."""
    stamp = timestamp or time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    target_dir = backup_root / f"vscode-fresh-{stamp}"
    target_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(target_dir, 0o700)
    archive = target_dir / "config-backup.tar.gz"

    candidates: list[Path] = [
        home / ".vscode-server/data/User",
        home / ".vscode-server/data/data/User",
        home / ".config/Code/User",
        home / ".vscode-server/data/Machine",
        home / ".vscode-server/data/data/Machine",
        home / ".vscode-server/data/extensions/extensions.json",
        home / ".vscode-server/extensions/extensions.json",
        home / ".copilot/config.json",
        home / ".copilot/mcp-config.json",
        home / ".copilot/settings.json",
        home / ".config/systemd/user/vscode-web.service",
        home / ".config/systemd/user/vscode-web.service.d",
        home / ".config/ai/unified.env",
        home / ".hermes/.env",
    ]
    candidates.extend(extra_paths)
    seen: set[Path] = set()
    archived: list[str] = []
    checksums: dict[str, str] = {}
    with tarfile.open(archive, "w:gz") as tar:
        for path in candidates:
            if path in seen or not path.exists():
                continue
            seen.add(path)
            try:
                tar.add(path, arcname=str(path.relative_to(home)))
            except OSError:
                continue
            except ValueError:
                continue
            archived.append(str(path.relative_to(home)))
            if path.is_file():
                checksums[str(path.relative_to(home))] = _sha256(path)
            elif path.is_dir():
                for child in sorted(path.rglob("*")):
                    if child.is_file():
                        checksums[str(child.relative_to(home))] = _sha256(child)
    os.chmod(archive, 0o600)
    manifest = {
        "host": socket.gethostname(),
        "timestamp": stamp,
        "archive": str(archive),
        "archived": archived,
        "checksums": checksums,
    }
    manifest_path = target_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    os.chmod(manifest_path, 0o600)
    return manifest


def _extension_entries(path: Path) -> list[dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        return []
    except ValueError:
        return []
    return data if isinstance(data, list) else []


def prune_extensions(home: Path, keep_ids: set[str]) -> dict[str, Any]:
    """Remove user-installed extensions not in keep_ids from both server dirs."""
    removed: list[str] = []
    kept: list[str] = []
    for ext_dir in (
        home / ".vscode-server/data/extensions",
        home / ".vscode-server/extensions",
    ):
        if not ext_dir.is_dir():
            continue
        manifest_path = ext_dir / "extensions.json"
        entries = _extension_entries(manifest_path)
        allowed_entries: list[dict[str, Any]] = []
        for entry in entries:
            identifier = entry.get("identifier") if isinstance(entry, dict) else None
            ext_id = identifier.get("id") if isinstance(identifier, dict) else None
            relative = (
                entry.get("relativeLocation") if isinstance(entry, dict) else None
            )
            if isinstance(ext_id, str) and ext_id in keep_ids:
                allowed_entries.append(entry)
                kept.append(ext_id)
                continue
            if isinstance(relative, str):
                candidate = (ext_dir / relative).resolve()
                if candidate.parent == ext_dir.resolve() and candidate.exists():
                    if candidate.is_dir() and not candidate.is_symlink():
                        shutil.rmtree(candidate, ignore_errors=True)
                    else:
                        candidate.unlink(missing_ok=True)
                if isinstance(ext_id, str):
                    removed.append(ext_id)
        for child in ext_dir.iterdir():
            if child.name in (
                "extensions.json",
                ".obsolete",
                "node_modules",
            ) or child.name.startswith("."):
                continue
            if not child.is_dir() or child.is_symlink():
                continue
            if any(child.name.startswith(f"{ext_id}-") for ext_id in keep_ids):
                continue
            shutil.rmtree(child, ignore_errors=True)
            if child.name not in removed:
                removed.append(child.name)
        if manifest_path.exists():
            manifest_path.write_text(
                json.dumps(allowed_entries, indent=2) + "\n", encoding="utf-8"
            )
    return {"removed": sorted(set(removed)), "kept": sorted(set(kept))}


def _write_private(path: Path, content: str, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    os.chmod(path, mode)


def _write_json(path: Path, data: Any, indent: int = 2, mode: int = 0o600) -> None:
    _write_private(path, json.dumps(data, indent=indent) + "\n", mode)


def write_systemd_env_dropin(home: Path, env_path: Path) -> Path:
    """Wire the merged env file into the user vscode-web.service."""
    dropin = home / ".config/systemd/user/vscode-web.service.d/10-vscode-env.conf"
    content = "[Service]\nEnvironmentFile=" + str(env_path) + "\n"
    _write_private(dropin, content, 0o644)
    return dropin


def apply_profile(
    home: Path,
    env: dict[str, str],
    template_path: Path,
    backup_root: Path,
    *,
    keep_extensions: set[str] | None = None,
    prune: bool = True,
    restart: bool = True,
    skip_backup: bool = False,
    include_ollama: bool = True,
    timestamp: str | None = None,
) -> dict[str, Any]:
    """Apply the fresh profile to one host and return a redacted report."""
    report: dict[str, Any] = {"host": socket.gethostname(), "home": str(home)}
    if not skip_backup:
        backup = backup_profile(home, backup_root, timestamp)
        report["backup"] = {
            "archive": backup["archive"],
            "files": len(backup["archived"]),
        }

    template = json.loads(template_path.read_text(encoding="utf-8"))
    user_dirs = [
        home / ".vscode-server/data/User",
        home / ".vscode-server/data/data/User",
        home / ".config/Code/User",
    ]
    env_content = format_systemd_env(env)
    for user_dir in user_dirs:
        existing_settings: dict[str, Any] = {}
        settings_path = user_dir / "settings.json"
        try:
            loaded = json.loads(settings_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing_settings = loaded
        except OSError:
            existing_settings = {}
        except ValueError:
            existing_settings = {}
        existing_acp = (
            existing_settings.get("acp.agents")
            if isinstance(existing_settings, dict)
            else None
        )
        settings = build_settings(
            template, home, existing_acp if isinstance(existing_acp, dict) else None
        )
        _write_json(settings_path, settings, indent=4)
        existing_mcp: dict[str, Any] | None = None
        try:
            loaded_mcp = json.loads((user_dir / "mcp.json").read_text(encoding="utf-8"))
            if isinstance(loaded_mcp, dict):
                existing_mcp = loaded_mcp
        except OSError:
            existing_mcp = None
        except ValueError:
            existing_mcp = None
        _write_json(user_dir / "mcp.json", build_mcp_config(existing_mcp, home, env))
        _write_json(
            user_dir / "chatLanguageModels.json",
            build_chat_language_models(env, include_ollama=include_ollama),
        )
        _write_private(user_dir / "vscode.env", env_content)
    for machine_dir in (
        home / ".vscode-server/data/Machine",
        home / ".vscode-server/data/data/Machine",
    ):
        if machine_dir.exists():
            _write_json(
                machine_dir / "settings.json", build_settings(template, home), indent=4
            )

    primary_env_path = home / ".vscode-server/data/User/vscode.env"
    dropin = write_systemd_env_dropin(home, primary_env_path)
    report["env_path"] = str(primary_env_path)
    report["env_keys"] = len(env)
    report["dropin"] = str(dropin)
    providers = build_chat_language_models(env, include_ollama=include_ollama)
    mcp_preview = build_mcp_config(None, home, env)
    report["mcp_servers"] = sorted(mcp_preview["servers"])
    report["providers"] = len(providers)
    report["models"] = sum(len(provider.get("models") or []) for provider in providers)
    report["direct_byok_providers"] = [p["name"] for p in providers if p.get("apiKey")]

    if prune:
        report["extensions"] = prune_extensions(home, keep_extensions or set())
    else:
        report["extensions"] = {"removed": [], "kept": []}

    restart_ok = False
    if restart:
        for command in (
            ["systemctl", "--user", "daemon-reload"],
            ["systemctl", "--user", "restart", "vscode-web.service"],
        ):
            try:
                proc = subprocess.run(
                    command, capture_output=True, text=True, timeout=20, check=False
                )
                if proc.returncode == 0:
                    restart_ok = True
            except OSError:
                pass
            except subprocess.TimeoutExpired:
                pass
    report["service_restarted"] = restart_ok
    return report


def _default_env_paths(explicit: list[str] | None) -> list[Path]:
    if explicit:
        return [Path(item).expanduser() for item in explicit]
    paths = [Path(item).expanduser() for item in DEFAULT_ENV_FILES]
    secrets_dir = Path("~/.secrets").expanduser()
    if secrets_dir.is_dir():
        paths.extend(sorted(secrets_dir.glob("*.env")))
    return paths


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--env-file", action="append", help="Env file to merge (repeatable; later wins)"
    )
    parser.add_argument(
        "--template", default=str(DEFAULT_TEMPLATE), help="Canonical settings template"
    )
    parser.add_argument(
        "--backup-root",
        default=DEFAULT_BACKUP_ROOT,
        help="Where backup archives are stored",
    )
    parser.add_argument(
        "--keep-extension", action="append", default=[], help="Extension id to keep"
    )
    parser.add_argument(
        "--no-prune-extensions",
        action="store_true",
        help="Keep existing user extensions",
    )
    parser.add_argument(
        "--no-restart", action="store_true", help="Do not restart vscode-web.service"
    )
    parser.add_argument(
        "--skip-backup", action="store_true", help="Do not create a backup archive"
    )
    parser.add_argument(
        "--no-ollama",
        action="store_true",
        help="Omit the local Ollama provider group (recommended on VPSes without Ollama)",
    )
    parser.add_argument(
        "--include-ollama",
        action="store_true",
        help="Force-include the local Ollama provider group even if port 11434 is closed",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would be configured without writing",
    )
    args = parser.parse_args(argv)

    home = Path.home()
    env_paths = _default_env_paths(args.env_file)
    env = merge_env_files(env_paths)
    if args.no_ollama:
        include_ollama = False
    elif args.include_ollama:
        include_ollama = True
    else:
        include_ollama = is_ollama_reachable()
    if args.dry_run:
        providers = build_chat_language_models(env, include_ollama=include_ollama)
        mcp_preview = build_mcp_config(None, home, env)
        print(
            json.dumps(
                {
                    "env_files": [str(path) for path in env_paths if path.exists()],
                    "env_keys": len(env),
                    "include_ollama": include_ollama,
                    "mcp_servers": sorted(mcp_preview["servers"]),
                    "providers": len(providers),
                    "models": sum(len(p.get("models") or []) for p in providers),
                    "direct_byok_providers": [
                        p["name"] for p in providers if p.get("apiKey")
                    ],
                    "keep_extensions": args.keep_extension,
                },
                indent=2,
            )
        )
        return 0
    report = apply_profile(
        home,
        env,
        Path(args.template).expanduser(),
        Path(args.backup_root).expanduser(),
        keep_extensions=set(args.keep_extension),
        prune=not args.no_prune_extensions,
        restart=not args.no_restart,
        skip_backup=args.skip_backup,
        include_ollama=include_ollama,
    )
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
