#!/usr/bin/env python3
"""Headless multi-mesh task runner: Antigravity Pro primary + BYOK failover.

Execution order (when ``--engine auto``):
1. Google Antigravity CLI (``agy --agent <name>``) if installed and enabled.
2. Multi-agent BYOK OpenAI-compatible chain:
   - Copilot Model Bridge (``http://127.0.0.1:4097/smart/v1/chat/completions``, ``hermes-auto``)
   - DeepSeek v4.1 / OpenCode Go endpoint (``OPENCODE_BASE_URL`` / ``OPENAI_BASE_URL``)
   - LiteLLM proxy (``http://127.0.0.1:8000/v1/chat/completions``)
   - 9Router (``http://127.0.0.1:20128/v1/chat/completions``)

Usage:
    uv run python scripts/agy_mesh_runner.py --agent pr-autopilot --objective "Fix issue #12" --dry-run --json
    uv run python scripts/agy_mesh_runner.py --agent mesh-coordinator --mode plan --objective "Audit PR #7"
"""

import argparse
import asyncio
from collections.abc import Sequence
from dataclasses import asdict, dataclass
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import uuid
from typing import Any

import httpx
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
AGENTS_DIR = REPO_ROOT / ".agents" / "agents"
FLEET_MANIFEST_PATH = REPO_ROOT / "config" / "fleet" / "vps-fleet.json"
_FRONTMATTER_RE = re.compile(r"\A---[ \t]*\n(.*?)\n---[ \t]*\n(.*)\Z", re.DOTALL)


@dataclass(frozen=True)
class AgentDefinition:
    """Parsed `.agents/agents/<name>.md` custom agent definition."""

    name: str
    description: str
    model: str
    tools: tuple[str, ...]
    instructions: str
    path: str


@dataclass(frozen=True)
class ByokEndpoint:
    """One OpenAI-compatible BYOK failover backend."""

    name: str
    url: str
    model: str
    api_key_env: str | None = None


@dataclass(frozen=True)
class MeshRunResult:
    """Structured outcome of a mesh task execution."""

    ok: bool
    agent: str
    mode: str
    engine_used: str
    model_used: str
    output: str
    elapsed_ms: int
    attempts: list[dict[str, Any]]
    dry_run: bool = False


def list_custom_agents(agents_dir: Path = AGENTS_DIR) -> list[AgentDefinition]:
    """Load all YAML-frontmatter custom agents from ``.agents/agents/*.md``."""
    results: list[AgentDefinition] = []
    if not agents_dir.is_dir():
        return results
    for path in sorted(agents_dir.glob("*.md")):
        raw = path.read_text(encoding="utf-8")
        match = _FRONTMATTER_RE.match(raw)
        if not match:
            continue
        meta = yaml.safe_load(match.group(1))
        if not isinstance(meta, dict):
            continue
        raw_tools = meta.get("tools") or []
        tools = tuple(str(t) for t in raw_tools) if isinstance(raw_tools, list) else ()
        results.append(
            AgentDefinition(
                name=str(meta.get("name") or path.stem),
                description=str(meta.get("description") or "").strip(),
                model=str(meta.get("model") or "pro"),
                tools=tools,
                instructions=match.group(2).strip(),
                path=str(path.relative_to(REPO_ROOT)),
            )
        )
    return results


def get_custom_agent(name: str, agents_dir: Path = AGENTS_DIR) -> AgentDefinition:
    """Resolve one custom agent by name, falling back to a generic coordinator."""
    for agent in list_custom_agents(agents_dir):
        if agent.name == name:
            return agent
    return AgentDefinition(
        name=name,
        description="Fallback mesh agent",
        model="pro",
        tools=(),
        instructions=(
            "You are a multi-mesh engineering agent on spotrecaps/spotify-ai. "
            "Follow AGENTS.md PRISM rules and return concise, actionable output."
        ),
        path="",
    )


def default_byok_endpoints() -> list[ByokEndpoint]:
    """Build the ordered multi-agent BYOK failover chain from environment."""
    bridge_base = os.environ.get(
        "COPILOT_BRIDGE_URL", "http://127.0.0.1:4097/smart/v1"
    ).rstrip("/")
    litellm_base = os.environ.get(
        "LITELLM_BASE_URL", "http://127.0.0.1:8000/v1"
    ).rstrip("/")
    router9_base = os.environ.get(
        "ROUTER9_BASE_URL", "http://127.0.0.1:20128/v1"
    ).rstrip("/")

    endpoints: list[ByokEndpoint] = [
        ByokEndpoint(
            name="copilot-model-bridge",
            url=f"{bridge_base}/chat/completions",
            model=os.environ.get("MESH_BRIDGE_MODEL", "hermes-auto"),
            api_key_env="COPILOT_BRIDGE_TOKEN",
        ),
    ]

    opencode_base = os.environ.get("OPENCODE_BASE_URL", "").strip().rstrip("/")
    if opencode_base:
        endpoints.append(
            ByokEndpoint(
                name="opencode-deepseek",
                url=f"{opencode_base}/chat/completions",
                model=os.environ.get("OPENCODE_MODEL", "deepseek-v4.1-flash"),
                api_key_env="OPENCODE_API_KEY",
            )
        )

    endpoints.extend(
        [
            ByokEndpoint(
                name="litellm",
                url=f"{litellm_base}/chat/completions",
                model=os.environ.get("LITELLM_MODEL", "deepseek-v4.1-flash"),
                api_key_env="OPENAI_API_KEY",
            ),
            ByokEndpoint(
                name="9router",
                url=f"{router9_base}/chat/completions",
                model=os.environ.get("ROUTER9_MODEL", "auto"),
                api_key_env="ROUTER9_API_KEY",
            ),
        ]
    )
    return endpoints


def detect_available_engines() -> dict[str, bool]:
    """Report which Antigravity runtimes are locally installed."""
    return {
        "antigravity_cli": shutil.which("agy") is not None,
        "antigravity_sdk": importlib.util.find_spec("google.antigravity") is not None,
        "byok_http": True,
    }


def _run_antigravity_cli(
    agent: AgentDefinition,
    prompt: str,
    *,
    timeout_s: float = 180.0,
) -> tuple[bool, str, str]:
    """Execute a non-interactive Antigravity CLI turn if ``agy`` is on PATH."""
    agy_bin = shutil.which("agy")
    if not agy_bin:
        return False, "", "agy binary not found on PATH"
    cmd = [agy_bin, "--agent", agent.name, "-p", prompt]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
            cwd=str(REPO_ROOT),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, "", f"agy execution error: {exc}"
    if proc.returncode == 0 and proc.stdout.strip():
        return True, proc.stdout.strip(), ""
    err = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
    return False, "", err[:400]


async def _call_byok_endpoint(
    client: httpx.AsyncClient,
    endpoint: ByokEndpoint,
    system_prompt: str,
    user_prompt: str,
    *,
    timeout_s: float = 45.0,
) -> tuple[bool, str, str, str]:
    """Send a chat completion request to one OpenAI-compatible BYOK backend."""
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if endpoint.api_key_env:
        token = os.environ.get(endpoint.api_key_env, "").strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"

    if "opencode" in endpoint.name.lower() or "opencode.ai" in endpoint.url:
        headers.setdefault("x-opencode-session", "ses_mesh_" + uuid.uuid4().hex)
    payload = {
        "model": endpoint.model,
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    try:
        resp = await client.post(
            endpoint.url, json=payload, headers=headers, timeout=timeout_s
        )
    except httpx.HTTPError as exc:
        return False, "", endpoint.model, f"HTTP error: {exc}"

    if resp.status_code != 200:
        return False, "", endpoint.model, f"HTTP {resp.status_code}: {resp.text[:200]}"
    try:
        data = resp.json()
        choices = data.get("choices") or []
        content = str((choices[0].get("message") or {}).get("content") or "").strip()
        actual_model = str(data.get("model") or endpoint.model)
    except Exception as exc:  # noqa: BLE001 — malformed provider JSON
        return False, "", endpoint.model, f"Malformed JSON response: {exc}"
    if not content:
        return False, "", actual_model, "Empty response content"
    return True, content, actual_model, ""


def _n8n_webhook_bases() -> list[tuple[str, str]]:
    """Return configured 3-VPS n8n HTTPS base URLs in failover order."""
    pairs = (
        ("cloudy", os.environ.get("CLOUDY_N8N_BASE_URL", "").strip().rstrip("/")),
        ("onecom-vps", os.environ.get("REPLICA_N8N_BASE_URL", "").strip().rstrip("/")),
        ("major-vps", os.environ.get("MAJOR_N8N_BASE_URL", "").strip().rstrip("/")),
    )
    return [(host, url) for host, url in pairs if url]


async def _call_n8n_mesh_webhook(
    client: httpx.AsyncClient,
    host: str,
    base_url: str,
    agent_name: str,
    mode: str,
    objective: str,
    *,
    timeout_s: float = 45.0,
) -> tuple[bool, str, str, str]:
    """Dispatch task through the VPS n8n ``/webhook/mesh-autopilot`` HTTPS bridge."""
    url = f"{base_url}/webhook/mesh-autopilot"
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    token = os.environ.get("REPLICA_WEBHOOK_TOKEN", "").strip()
    if token:
        headers["X-Replica-Token"] = token
    payload = {
        "source": "agy-mesh-runner",
        "event": "mesh_dispatch",
        "repo": "spotrecaps/spotify-ai",
        "agent": agent_name,
        "mode": mode,
        "objective": objective,
    }
    try:
        resp = await client.post(url, json=payload, headers=headers, timeout=timeout_s)
    except httpx.HTTPError as exc:
        return False, "", f"n8n:{host}", f"HTTP error: {exc}"
    if resp.status_code != 200:
        return False, "", f"n8n:{host}", f"HTTP {resp.status_code}: {resp.text[:200]}"
    try:
        data = resp.json()
        reply = str(data.get("reply") or data.get("output") or "").strip()
        model_used = str(
            data.get("requested_model") or data.get("provider_used") or f"n8n:{host}"
        )
    except Exception as exc:  # noqa: BLE001 — malformed webhook JSON
        return False, "", f"n8n:{host}", f"Malformed JSON response: {exc}"
    if not data.get("ok") or not reply:
        return False, "", model_used, reply or "Empty n8n webhook response"
    return True, reply, model_used, ""


async def run_mesh_task(
    *,
    agent_name: str,
    objective: str,
    mode: str = "plan",
    engine: str = "auto",
    dry_run: bool = False,
    byok_endpoints: Sequence[ByokEndpoint] | None = None,
    n8n_bases: Sequence[tuple[str, str]] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> MeshRunResult:
    """Execute *objective* using Antigravity Pro -> BYOK -> 3-VPS n8n HTTPS fallback."""
    started = time.monotonic()
    agent = get_custom_agent(agent_name)
    endpoints = (
        list(byok_endpoints) if byok_endpoints is not None else default_byok_endpoints()
    )
    resolved_n8n = list(n8n_bases) if n8n_bases is not None else _n8n_webhook_bases()
    user_prompt = f"[mode={mode}]\nObjective:\n{objective.strip()}"
    attempts: list[dict[str, Any]] = []

    if dry_run:
        plan_lines = [
            f"Agent: {agent.name} (tier={agent.model})",
            f"Mode: {mode}",
            f"Engine preference: {engine}",
            f"Local runtimes: {json.dumps(detect_available_engines())}",
            "BYOK failover chain: " + " -> ".join(ep.name for ep in endpoints),
            "n8n HTTPS failover: "
            + (
                " -> ".join(h for h, _ in resolved_n8n)
                if resolved_n8n
                else "unconfigured"
            ),
        ]
        return MeshRunResult(
            ok=True,
            agent=agent.name,
            mode=mode,
            engine_used="dry-run",
            model_used=agent.model,
            output="\n".join(plan_lines),
            elapsed_ms=int((time.monotonic() - started) * 1000),
            attempts=attempts,
            dry_run=True,
        )

    if engine in ("auto", "antigravity-cli"):
        ok, text, err = _run_antigravity_cli(agent, user_prompt)
        attempts.append({"engine": "antigravity-cli", "ok": ok, "error": err})
        if ok:
            return MeshRunResult(
                ok=True,
                agent=agent.name,
                mode=mode,
                engine_used="antigravity-cli",
                model_used=f"antigravity/{agent.model}",
                output=text,
                elapsed_ms=int((time.monotonic() - started) * 1000),
                attempts=attempts,
            )
        if engine == "antigravity-cli":
            return MeshRunResult(
                ok=False,
                agent=agent.name,
                mode=mode,
                engine_used="none",
                model_used="",
                output="",
                elapsed_ms=int((time.monotonic() - started) * 1000),
                attempts=attempts,
            )

    if engine in ("auto", "byok"):
        async with httpx.AsyncClient(transport=transport) as client:
            for ep in endpoints:
                ok, text, actual_model, err = await _call_byok_endpoint(
                    client, ep, agent.instructions, user_prompt
                )
                attempts.append(
                    {
                        "engine": f"byok:{ep.name}",
                        "model": actual_model,
                        "ok": ok,
                        "error": err,
                    }
                )
                if ok:
                    return MeshRunResult(
                        ok=True,
                        agent=agent.name,
                        mode=mode,
                        engine_used=f"byok:{ep.name}",
                        model_used=actual_model,
                        output=text,
                        elapsed_ms=int((time.monotonic() - started) * 1000),
                        attempts=attempts,
                    )

            for host, base_url in resolved_n8n:
                ok, text, actual_model, err = await _call_n8n_mesh_webhook(
                    client, host, base_url, agent.name, mode, objective
                )
                attempts.append(
                    {
                        "engine": f"n8n:{host}",
                        "model": actual_model,
                        "ok": ok,
                        "error": err,
                    }
                )
                if ok:
                    return MeshRunResult(
                        ok=True,
                        agent=agent.name,
                        mode=mode,
                        engine_used=f"n8n:{host}",
                        model_used=actual_model,
                        output=text,
                        elapsed_ms=int((time.monotonic() - started) * 1000),
                        attempts=attempts,
                    )

    return MeshRunResult(
        ok=False,
        agent=agent.name,
        mode=mode,
        engine_used="none",
        model_used="",
        output="",
        elapsed_ms=int((time.monotonic() - started) * 1000),
        attempts=attempts,
    )


def build_parser() -> argparse.ArgumentParser:
    """Build CLI argument parser for ``agy_mesh_runner.py``."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--agent",
        default="mesh-coordinator",
        help="Custom agent name from .agents/agents/<name>.md",
    )
    parser.add_argument(
        "--mode",
        choices=("plan", "code", "review", "autofix"),
        default="plan",
        help="Execution mode for the mesh turn.",
    )
    parser.add_argument(
        "--engine",
        choices=("auto", "antigravity-cli", "byok"),
        default="auto",
        help="Preferred execution backend (default: auto = Antigravity -> BYOK).",
    )
    parser.add_argument(
        "--objective",
        required=True,
        help="Task prompt or objective to execute.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Resolve agent, engines, and failover order without calling providers.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON output.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point."""
    args = build_parser().parse_args(argv)
    result = asyncio.run(
        run_mesh_task(
            agent_name=args.agent,
            objective=args.objective,
            mode=args.mode,
            engine=args.engine,
            dry_run=args.dry_run,
        )
    )
    if args.as_json:
        print(json.dumps(asdict(result), indent=2))
    else:
        print(
            f"[{result.engine_used} | {result.model_used or '-'} | {result.elapsed_ms}ms]\n"
            f"{result.output or json.dumps(result.attempts)}"
        )
    return 0 if result.ok else 1


if __name__ == "__main__":
    sys.exit(main())
