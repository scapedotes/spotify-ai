"""Validation tests for n8n workflow blueprints and GitHub Actions/layout hygiene."""

import importlib.util
import json
import re
from pathlib import Path
from typing import Any
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
N8N_DIR = ROOT / "config" / "n8n" / "workflows"
GH_DIR = ROOT / ".github"
WF_DIR = GH_DIR / "workflows"

AGENT_SPEC = importlib.util.spec_from_file_location(
    "deepseek_dynamic_agent", GH_DIR / "scripts" / "deepseek_dynamic_agent.py"
)
assert AGENT_SPEC is not None and AGENT_SPEC.loader is not None
dynamic_agent = importlib.util.module_from_spec(AGENT_SPEC)
AGENT_SPEC.loader.exec_module(dynamic_agent)


class TestN8nWorkflowBlueprints:
    """Sanitized n8n blueprints in config/n8n/workflows/ must be valid and safe."""

    def test_expected_blueprints_exist_and_parse(self) -> None:
        expected = {
            "github-event-router.json",
            "vps-fleet-watchdog.json",
            "vscode-task-dispatcher.json",
        }
        actual = {p.name for p in N8N_DIR.glob("*.json")}
        assert expected.issubset(actual)
        for name in expected:
            data = json.loads((N8N_DIR / name).read_text(encoding="utf-8"))
            assert isinstance(data.get("name"), str) and data["name"]
            assert isinstance(data.get("nodes"), list) and len(data["nodes"]) >= 4
            assert isinstance(data.get("connections"), dict) and data["connections"]

    def test_blueprints_have_no_secrets_no_env_in_code_and_use_smart_router(
        self,
    ) -> None:
        secret_patterns = (
            re.compile(r"sk-[A-Za-z0-9]{20,}"),
            re.compile(r"gh[oprsu]_[A-Za-z0-9]{20,}"),
            re.compile(r"AIza[0-9A-Za-z_-]{30,}"),
            re.compile(r"dl1mJdePpHYq7kE5"),
        )
        for path in sorted(N8N_DIR.glob("*.json")):
            raw = path.read_text(encoding="utf-8")
            for pat in secret_patterns:
                assert not pat.search(raw), f"Potential secret leaked in {path.name}"
            assert "/opencode/v1/chat/completions" not in raw, (
                f"{path.name} should route via /smart/v1/chat/completions"
            )
            data = json.loads(raw)
            for node in data["nodes"]:
                if node.get("type") == "n8n-nodes-base.code":
                    js = str(node.get("parameters", {}).get("jsCode", ""))
                    assert "$env." not in js, (
                        f"Code node {node.get('name')} in {path.name} must not access $env (blocked in n8n 3.x)"
                    )


class TestGitHubLayoutAndRunners:
    """GitHub layout includes CODEOWNERS, n8n agent/bridge, and self-hosted runner routing."""

    def test_stray_foreign_workflow_removed(self) -> None:
        assert not (WF_DIR / "Workflow.yaml").exists()

    def test_custom_workflows_route_via_runner_variable(self) -> None:
        checked = [
            "tests.yml",
            "deepseek-dynamic-workflow.yml",
            "deepseek-cr.yml",
            "deepseek-harness.yml",
            "deepseek-task.yml",
            "opencode-variants.yml",
            "validate-ado-mcp-config.yml",
            "copilot-setup-steps.yml",
            "gemini-dispatch.yml",
            "gemini-invoke.yml",
            "gemini-plan-execute.yml",
            "gemini-review.yml",
            "gemini-triage.yml",
            "n8n-event-bridge.yml",
        ]
        bare_ubuntu = re.compile(
            r"^\s*runs-on:\s*['\"]?ubuntu-latest['\"]?\s*$", re.MULTILINE
        )
        for name in checked:
            text = (WF_DIR / name).read_text(encoding="utf-8")
            assert not bare_ubuntu.search(text), (
                f"{name} must use vars.RUNNER_LABEL / vars.TESTS_RUNNER_LABEL"
            )

    def test_tests_workflow_pg_isready_uses_spotify_admin(self) -> None:
        text = (WF_DIR / "tests.yml").read_text(encoding="utf-8")
        assert "pg_isready -U spotify_admin -d spotify" in text

    def test_github_expansion_files_present(self) -> None:
        for rel in (
            "CODEOWNERS",
            "ISSUE_TEMPLATE/config.yml",
            "ISSUE_TEMPLATE/bug-report.yml",
            "ISSUE_TEMPLATE/n8n-automation-task.yml",
            "agents/n8n-orchestrator.agent.md",
            "prompts/n8n-workflow.prompt.md",
            "workflows/n8n-event-bridge.yml",
        ):
            assert (GH_DIR / rel).is_file(), f"Missing .github/{rel}"

        config_yml = (GH_DIR / "ISSUE_TEMPLATE/config.yml").read_text(encoding="utf-8")
        assert "cloudy.tailb9956.ts.net:8458" in config_yml
        assert "cloudy.tailb9956.ts.net:8452" in config_yml
        assert "164-37-124-45.sslip.io" in config_yml


class TestDualVpsN8nFailover:
    """query_replica_vps_hub fails over to CLOUDY_N8N_BASE_URL when primary errors."""

    def test_failover_to_cloudy_when_primary_fails(self, monkeypatch: Any) -> None:
        monkeypatch.setenv("CLOUDY_N8N_BASE_URL", "https://cloudy.n8n.test")
        called_urls: list[str] = []

        class _FakeResp:
            def __init__(self, body: str) -> None:
                self._body = body.encode("utf-8")

            def read(self) -> bytes:
                return self._body

            def __enter__(self) -> "_FakeResp":
                return self

            def __exit__(self, *args: object) -> None:
                return None

        def _fake_urlopen(req: Any, timeout: int = 45) -> _FakeResp:
            called_urls.append(req.full_url)
            if "onecom.n8n.test" in req.full_url:
                raise OSError("primary timed out")
            return _FakeResp(
                json.dumps({"ok": True, "reply": "from-cloudy", "host": "cloudy"})
            )

        with patch.object(dynamic_agent.urllib.request, "urlopen", _fake_urlopen):
            res = dynamic_agent.query_replica_vps_hub(
                replica_base_url="https://onecom.n8n.test",
                replica_token="tok-123",
                mode="ask",
                prompt="ping",
            )

        assert res["ok"] is True
        assert res["reply"] == "from-cloudy"
        assert called_urls == [
            "https://onecom.n8n.test/webhook/github-agent-hub",
            "https://cloudy.n8n.test/webhook/github-agent-hub",
        ]
