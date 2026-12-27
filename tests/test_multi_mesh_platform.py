"""Contract tests for the 3-VPS Multi-Mesh AI Platform & Antigravity integration.

Covers:
1. Canonical 3-VPS fleet manifest (`config/fleet/vps-fleet.json`) and
   Nextcloud AIO protection policy on `major-vps`.
2. Unified MCP catalog (`config/mcp/servers.json`) parity across
   `.vscode/mcp.json`, `.mcp.json.example`, and
   `.agents/plugins/spotrecap-mesh/mcp_config.json` (Streamable HTTP only).
3. Native Antigravity `.agents/` bundle (`plugin.json`, `hooks.json`,
   `hooks/prism_guard.py`, custom agents under `.agents/agents/*.md`).
4. Headless `scripts/agy_mesh_runner.py` dry-run and multi-agent BYOK failover.
5. Unified `scripts/agy_mesh_bridge.py` OpenAI `/v1/*` and Streamable HTTP
   `/mcp` JSON-RPC 2.0 endpoints via FastAPI `TestClient`.
6. GitHub workflow YAML validity and sanitized n8n 3-VPS blueprints.
"""

import asyncio
import importlib.util
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient
import httpx
import yaml

from scripts import (
    agy_mesh_bridge,
    agy_mesh_runner,
    configure_vscode_stack,
    sync_mcp_configs,
    verify_vps_fleet,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
PLUGIN_DIR = REPO_ROOT / ".agents" / "plugins" / "spotrecap-mesh"
PRISM_GUARD_PATH = PLUGIN_DIR / "hooks" / "prism_guard.py"


def _load_prism_guard() -> Any:
    spec = importlib.util.spec_from_file_location("prism_guard", PRISM_GUARD_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestFleetManifest:
    """Validate the canonical 3-VPS fleet manifest."""

    def test_manifest_declares_all_three_vps_nodes_and_failover(self) -> None:
        manifest = verify_vps_fleet.load_fleet_manifest()
        assert manifest["failover_order"] == ["cloudy", "onecom-vps", "major-vps"]
        nodes = {node["id"]: node for node in manifest["nodes"]}
        assert set(nodes) == {"cloudy", "onecom-vps", "major-vps"}
        assert nodes["cloudy"]["public_ip"] == "164.37.124.45"
        assert nodes["cloudy"]["tailscale_ip"] == "100.74.24.115"
        assert nodes["onecom-vps"]["public_ip"] == "164.37.124.101"
        assert nodes["onecom-vps"]["tailscale_ip"] == "100.79.12.88"
        assert nodes["major-vps"]["public_ip"] == "164.37.120.230"
        assert nodes["major-vps"]["tailscale_ip"] == "100.77.6.39"

    def test_major_vps_protects_nextcloud_aio_and_uses_additive_sync(self) -> None:
        manifest = verify_vps_fleet.load_fleet_manifest()
        major = next(n for n in manifest["nodes"] if n["id"] == "major-vps")
        assert major["sync_policy"] == "additive_ai_config_only"
        protected = set(major["protected_workloads"])
        assert {"nextcloud-aio", "mariadb", "redis", "dokploy"}.issubset(protected)


class TestMcpCatalogParity:
    """All client MCP configs must match config/mcp/servers.json with zero legacy SSE."""

    def test_all_generated_mcp_configs_are_in_sync(self) -> None:
        drifted = sync_mcp_configs.sync_all(write=False)
        assert drifted == [], f"Drifted MCP configs: {drifted}"

    def test_antigravity_mcp_config_uses_streamable_http_only(self) -> None:
        agy_mcp = json.loads(
            (PLUGIN_DIR / "mcp_config.json").read_text(encoding="utf-8")
        )
        servers = agy_mcp["mcpServers"]
        assert "dynamic-workflow" in servers
        assert "antigravity-mesh" in servers
        assert "hindsight" in servers
        assert "n8n-mcp" in servers
        assert "github" in servers

        n8n_agy = servers["n8n-mcp"]
        assert n8n_agy["url"].endswith("/mcp-server/http")
        assert n8n_agy["headers"]["Authorization"] == "Bearer ${N8N_MCP_TOKEN}"
        assert n8n_agy["variables"][0]["name"] == "N8N_MCP_TOKEN"
        assert "eyJ" not in json.dumps(agy_mcp), "Hardcoded JWT forbidden in repo"

        vscode_mcp = json.loads(
            (REPO_ROOT / ".vscode" / "mcp.json").read_text(encoding="utf-8")
        )
        assert (
            vscode_mcp["servers"]["n8n-mcp"]["headers"]["Authorization"]
            == "Bearer ${input:n8n_mcp_token}"
        )
        assert any(
            inp.get("id") == "n8n_mcp_token" and inp.get("password") is True
            for inp in vscode_mcp.get("inputs", [])
        )

        for name, cfg in servers.items():
            if "url" in cfg:
                assert not cfg["url"].rstrip("/").endswith("/sse"), name
                assert "type" not in cfg, (
                    f"Antigravity uses url without legacy type: {name}"
                )


class TestAntigravityBundleAndHooks:
    """Validate .agents/ plugin, hooks.json, prism_guard.py, and custom agents."""

    def test_plugin_manifest_hooks_and_custom_agents_are_valid(self) -> None:
        manifest = json.loads((PLUGIN_DIR / "plugin.json").read_text(encoding="utf-8"))
        assert manifest["name"] == "spotrecap-mesh"

        hooks = json.loads((PLUGIN_DIR / "hooks.json").read_text(encoding="utf-8"))
        assert hooks["spotrecap-prism-guard"]["enabled"] is True
        assert hooks["spotrecap-prism-guard"]["PreToolUse"]

        agents = agy_mesh_runner.list_custom_agents()
        names = {a.name for a in agents}
        assert {
            "mesh-coordinator",
            "pr-autopilot",
            "ci-autofixer",
            "fleet-deployer",
        }.issubset(names)
        for agent in agents:
            assert agent.description
            assert agent.instructions

    def test_prism_guard_blocks_master_push_nextcloud_stop_and_secrets(self) -> None:
        guard = _load_prism_guard()

        blocked_push = guard.evaluate_hook_payload(
            {
                "hookEventName": "PreToolUse",
                "toolCall": {
                    "name": "run_command",
                    "args": {"CommandLine": "git push origin master"},
                },
            }
        )
        assert blocked_push["decision"] == "deny"

        blocked_nextcloud = guard.evaluate_hook_payload(
            {
                "hookEventName": "PreToolUse",
                "toolCall": {
                    "name": "run_command",
                    "args": {
                        "CommandLine": "docker restart nextcloud-aio-mastercontainer"
                    },
                },
            }
        )
        assert blocked_nextcloud["decision"] == "deny"

        blocked_secret = guard.evaluate_hook_payload(
            {
                "hookEventName": "PreToolUse",
                "toolCall": {
                    "name": "write_to_file",
                    "args": {"CodeContent": "token = 'ghp_1234567890abcdefghij123456'"},
                },
            }
        )
        assert blocked_secret["decision"] == "deny"

        blocked_oauth_token = guard.evaluate_hook_payload(
            {
                "hookEventName": "PreToolUse",
                "toolCall": {
                    "name": "write_to_file",
                    "args": {"CodeContent": "token = 'gho_1234567890abcdefghij123456'"},
                },
            }
        )
        assert blocked_oauth_token["decision"] == "deny"

        allowed = guard.evaluate_hook_payload(
            {
                "hookEventName": "PreToolUse",
                "toolCall": {
                    "name": "run_command",
                    "args": {"CommandLine": "git push -u origin mesh/fix-123"},
                },
            }
        )
        assert allowed["decision"] == "allow"


class TestAgyMeshRunnerAndBridge:
    """Exercise failover routing in agy_mesh_runner and OpenAI/MCP endpoints in agy_mesh_bridge."""

    def test_runner_dry_run_resolves_agent_and_failover_chain(self) -> None:
        result = asyncio.run(
            agy_mesh_runner.run_mesh_task(
                agent_name="pr-autopilot",
                objective="Verify dry run",
                mode="plan",
                dry_run=True,
            )
        )
        assert result.ok is True
        assert result.dry_run is True
        assert result.agent == "pr-autopilot"
        assert "copilot-model-bridge" in result.output

    def test_runner_fails_over_across_byok_endpoints_when_primary_fails(self) -> None:
        endpoints = [
            agy_mesh_runner.ByokEndpoint(
                name="primary-down",
                url="https://primary.test/v1/chat/completions",
                model="hermes-auto",
            ),
            agy_mesh_runner.ByokEndpoint(
                name="deepseek-backup",
                url="https://backup.test/v1/chat/completions",
                model="deepseek-v4.1-flash",
            ),
        ]

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "primary.test":
                return httpx.Response(503, text="upstream overloaded")
            return httpx.Response(
                200,
                json={
                    "model": "deepseek-v4.1-flash",
                    "choices": [
                        {"message": {"role": "assistant", "content": "Backup OK"}}
                    ],
                },
            )

        with patch.object(
            agy_mesh_runner,
            "_run_antigravity_cli",
            return_value=(False, "", "agy not installed"),
        ):
            result = asyncio.run(
                agy_mesh_runner.run_mesh_task(
                    agent_name="mesh-coordinator",
                    objective="Test failover",
                    mode="plan",
                    engine="auto",
                    byok_endpoints=endpoints,
                    transport=httpx.MockTransport(handler),
                )
            )

        assert result.ok is True
        assert result.engine_used == "byok:deepseek-backup"
        assert result.model_used == "deepseek-v4.1-flash"
        assert result.output == "Backup OK"
        assert len(result.attempts) == 3

    def test_runner_falls_back_to_n8n_https_webhook_failover(
        self, monkeypatch: Any
    ) -> None:
        monkeypatch.setenv("REPLICA_WEBHOOK_TOKEN", "test-mesh-token")
        endpoints = [
            agy_mesh_runner.ByokEndpoint(
                name="local-down",
                url="https://local.test/v1/chat/completions",
                model="hermes-auto",
            ),
        ]
        n8n_bases = [
            ("cloudy", "https://cloudy.n8n.test"),
            ("onecom-vps", "https://onecom.n8n.test"),
        ]
        seen_headers: list[tuple[str, str | None]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen_headers.append(
                (str(request.url), request.headers.get("X-Replica-Token"))
            )
            if request.url.host == "local.test":
                return httpx.Response(502, text="unreachable")
            if request.url.host == "cloudy.n8n.test":
                return httpx.Response(503, text="cloudy busy")
            assert request.url.path == "/webhook/mesh-autopilot"
            body = json.loads(request.content.decode("utf-8"))
            assert body["agent"] == "pr-autopilot"
            assert body["mode"] == "execute"
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "reply": "Dispatched via onecom-vps n8n bridge",
                    "requested_model": "deepseek-v4.1-chat",
                },
            )

        with patch.object(
            agy_mesh_runner,
            "_run_antigravity_cli",
            return_value=(False, "", "agy not installed"),
        ):
            result = asyncio.run(
                agy_mesh_runner.run_mesh_task(
                    agent_name="pr-autopilot",
                    objective="Run remote mesh task",
                    mode="execute",
                    engine="auto",
                    byok_endpoints=endpoints,
                    n8n_bases=n8n_bases,
                    transport=httpx.MockTransport(handler),
                )
            )

        assert result.ok is True
        assert result.engine_used == "n8n:onecom-vps"
        assert result.model_used == "deepseek-v4.1-chat"
        assert result.output == "Dispatched via onecom-vps n8n bridge"
        assert len(result.attempts) == 4
        assert (
            "https://onecom.n8n.test/webhook/mesh-autopilot",
            "test-mesh-token",
        ) in seen_headers

    def test_bridge_health_models_chat_and_streamable_http_mcp(self) -> None:
        client = TestClient(agy_mesh_bridge.create_bridge_app())

        health = client.get("/health")
        assert health.status_code == 200
        hdata = health.json()
        assert hdata["status"] == "ok"
        assert hdata["fleet_nodes"] == ["cloudy", "onecom-vps", "major-vps"]

        models = client.get("/v1/models")
        assert models.status_code == 200
        model_ids = {m["id"] for m in models.json()["data"]}
        assert "mesh/auto" in model_ids
        assert "antigravity/mesh-coordinator" in model_ids

        # MCP initialize
        init_res = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        )
        assert init_res.status_code == 200
        assert init_res.json()["result"]["protocolVersion"] == "2025-03-26"

        # MCP tools/list
        list_res = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        )
        assert list_res.status_code == 200
        tool_names = {t["name"] for t in list_res.json()["result"]["tools"]}
        assert {
            "mesh_fleet_status",
            "mesh_list_agents",
            "mesh_check_mcp_parity",
            "mesh_dispatch_task",
        }.issubset(tool_names)

        # MCP tools/call: mesh_check_mcp_parity
        parity_res = client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "mesh_check_mcp_parity", "arguments": {}},
            },
        )
        assert parity_res.status_code == 200
        parity_payload = json.loads(parity_res.json()["result"]["content"][0]["text"])
        assert parity_payload["in_sync"] is True

        # OpenAI /v1/chat/completions mocked through run_mesh_task
        mocked_result = agy_mesh_runner.MeshRunResult(
            ok=True,
            agent="mesh-coordinator",
            mode="plan",
            engine_used="antigravity-cli",
            model_used="antigravity/pro",
            output="Planned cleanly.",
            elapsed_ms=12,
            attempts=[],
        )
        with patch.object(agy_mesh_runner, "run_mesh_task", return_value=mocked_result):
            chat_res = client.post(
                "/v1/chat/completions",
                json={
                    "model": "antigravity/mesh-coordinator",
                    "messages": [{"role": "user", "content": "Check fleet"}],
                },
            )
        assert chat_res.status_code == 200
        chat_body = chat_res.json()
        assert chat_body["choices"][0]["message"]["content"] == "Planned cleanly."
        assert chat_body["mesh_meta"]["engine_used"] == "antigravity-cli"


class TestWorkflowsAndN8nBlueprints:
    """Validate new/updated GitHub workflows and 3-VPS n8n JSON templates."""

    def test_github_workflows_parse_and_prevent_bot_loops(self) -> None:
        wf_dir = REPO_ROOT / ".github" / "workflows"
        for name in (
            "antigravity-mesh-autopilot.yml",
            "fleet-deploy-mesh.yml",
            "n8n-event-bridge.yml",
        ):
            raw = (wf_dir / name).read_text(encoding="utf-8")
            parsed = yaml.safe_load(raw)
            assert isinstance(parsed, dict), name
            assert "jobs" in parsed and parsed["jobs"], name

        autopilot_raw = (wf_dir / "antigravity-mesh-autopilot.yml").read_text(
            encoding="utf-8"
        )
        assert "[mesh-bot]" in autopilot_raw
        assert "endsWith(github.actor, '[bot]')" in autopilot_raw
        assert "scripts/agy_mesh_runner.py" in autopilot_raw
        assert "CLOUDY_N8N_BASE_URL" in autopilot_raw
        assert "REPLICA_N8N_BASE_URL" in autopilot_raw
        assert "MAJOR_N8N_BASE_URL" in autopilot_raw
        assert "REPLICA_WEBHOOK_TOKEN" in autopilot_raw
        assert "astral-sh/setup-uv@" in autopilot_raw

        deploy_raw = (wf_dir / "fleet-deploy-mesh.yml").read_text(encoding="utf-8")
        assert "/webhook/fleet-sync" in deploy_raw
        assert "X-Replica-Token" in deploy_raw
        assert "astral-sh/setup-uv@" in deploy_raw

        bridge_raw = (wf_dir / "n8n-event-bridge.yml").read_text(encoding="utf-8")
        assert "MAJOR_N8N_BASE_URL" in bridge_raw
        assert "[mesh-bot]" in bridge_raw

    def test_n8n_blueprints_are_valid_json_and_secret_free(self) -> None:
        n8n_dir = REPO_ROOT / "config" / "n8n" / "workflows"
        for name in (
            "vps-fleet-watchdog.json",
            "mesh-autopilot-orchestrator.json",
            "github-event-router.json",
            "fleet-sync-webhook.json",
        ):
            raw = (n8n_dir / name).read_text(encoding="utf-8")
            data = json.loads(raw)
            assert data["nodes"] and data["connections"]
            assert "ghp_" not in raw and "sk-" not in raw
            assert "$env." not in raw, f"$env. forbidden in {name}"

        watchdog = json.loads(
            (n8n_dir / "vps-fleet-watchdog.json").read_text(encoding="utf-8")
        )
        node_names = {n["name"] for n in watchdog["nodes"]}
        assert "Probe Antigravity Mesh Bridge" in node_names
        assert "Probe Major VPS Edge" in node_names

        fleet_sync = json.loads(
            (n8n_dir / "fleet-sync-webhook.json").read_text(encoding="utf-8")
        )
        webhook_node = next(
            n for n in fleet_sync["nodes"] if n["type"] == "n8n-nodes-base.webhook"
        )
        assert webhook_node["parameters"]["path"] == "fleet-sync"
        code_nodes = [
            n["parameters"]["jsCode"]
            for n in fleet_sync["nodes"]
            if n["type"] == "n8n-nodes-base.code"
        ]
        combined_code = "\n".join(code_nodes)
        assert "X-Replica-Token" in combined_code
        assert "nextcloud-aio" in combined_code
        assert "configure_vscode_stack.py" in combined_code

    def test_vscode_stack_wires_antigravity_mesh_bridge_and_systemd_unit(self) -> None:
        providers = configure_vscode_stack.build_chat_language_models(
            {}, include_ollama=False
        )
        by_name = {p["name"]: p for p in providers}
        assert "Antigravity Mesh Bridge (Multi-Agent Failover)" in by_name
        mesh_models = {
            m["id"]
            for m in by_name["Antigravity Mesh Bridge (Multi-Agent Failover)"]["models"]
        }
        assert {
            "mesh/auto",
            "antigravity/mesh-coordinator",
            "antigravity/pr-autopilot",
        }.issubset(mesh_models)
        agy_models = {m["id"] for m in by_name["Antigravity (AGY)"]["models"]}
        assert {"gemini-helium-high", "gemini-4-carbon-high"}.issubset(agy_models)

        mcp_cfg = configure_vscode_stack.build_mcp_config(None, REPO_ROOT, {})
        assert (
            mcp_cfg["servers"]["antigravity-mesh"]["url"] == "http://127.0.0.1:4099/mcp"
        )

        unit = (REPO_ROOT / "config" / "systemd" / "agy-mesh-bridge.service").read_text(
            encoding="utf-8"
        )
        assert "scripts.agy_mesh_bridge:create_bridge_app" in unit
        assert "--port 4099" in unit
