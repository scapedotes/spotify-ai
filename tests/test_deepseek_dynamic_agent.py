"""Unit and contract tests for the DeepSeek v4.1 Agentic Dynamic Workflow."""

import ast
import importlib.util
import json
import pathlib
from typing import Any
from unittest.mock import patch

import pytest
import yaml

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / ".github" / "scripts" / "deepseek_dynamic_agent.py"
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "deepseek-dynamic-workflow.yml"
AW_ORCH_PATH = REPO_ROOT / ".github" / "workflows" / "aw-dynamic-orchestrator.md"
AW_ORCH_LOCK_PATH = (
    REPO_ROOT / ".github" / "workflows" / "aw-dynamic-orchestrator.lock.yml"
)
OPENCODE_SWARM_PATH = (
    REPO_ROOT / ".opencode" / "workflows" / "ai-tools" / "agentic-deepseek-swarm.ts"
)


def _load_dynamic_module():
    spec = importlib.util.spec_from_file_location("deepseek_dynamic_agent", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_script_parses_cleanly_on_python_312_syntax() -> None:
    source = SCRIPT_PATH.read_text(encoding="utf-8")
    ast.parse(source, filename=str(SCRIPT_PATH), feature_version=(3, 12))


def test_validate_git_ref_accepts_safe_and_rejects_unsafe() -> None:
    mod = _load_dynamic_module()
    assert mod.validate_git_ref("origin/master") == "origin/master"
    assert mod.validate_git_ref("HEAD~2") == "HEAD~2"
    assert mod.validate_git_ref("abc1234") == "abc1234"
    assert mod.validate_git_ref("") == ""

    for bad in ("--exec=id", "-p", "main; rm -rf /", "main $(whoami)", "a b"):
        with pytest.raises(ValueError, match="Unsafe git ref"):
            mod.validate_git_ref(bad)


def test_is_sensitive_path_blocks_secrets_and_allows_example() -> None:
    mod = _load_dynamic_module()
    assert mod.is_sensitive_path(pathlib.Path(".env")) is True
    assert mod.is_sensitive_path(pathlib.Path(".env.local")) is True
    assert mod.is_sensitive_path(pathlib.Path("certs/private.key")) is True
    assert mod.is_sensitive_path(pathlib.Path("tokens_prod.json")) is True
    assert mod.is_sensitive_path(pathlib.Path(".env.example")) is False
    assert mod.is_sensitive_path(pathlib.Path("src/spotify_ai/api/main.py")) is False


def test_extract_json_object_handles_fenced_and_embedded() -> None:
    mod = _load_dynamic_module()
    assert mod.extract_json_object('{"ok": true}') == {"ok": True}
    assert mod.extract_json_object('Here:\n```json\n{"a": 1}\n```') == {"a": 1}
    assert mod.extract_json_object('Prefix {"k": "v"} suffix') == {"k": "v"}
    assert mod.extract_json_object("not json at all") == {}


def test_default_specialist_plans_cover_all_modes() -> None:
    mod = _load_dynamic_module()

    simple_cx, simple_specs = mod.build_default_specialist_plan(
        "pr-review",
        primary_model="deepseek-v4.1-flash",
        cleaner_model="glm-5.3-flash",
        changed_files=["README.md"],
        extra_paths=[],
        max_agents=4,
    )
    assert simple_cx == "simple"
    assert len(simple_specs) == 2

    complex_cx, complex_specs = mod.build_default_specialist_plan(
        "pr-review",
        primary_model="deepseek-v4.1-flash",
        cleaner_model="glm-5.3-flash",
        changed_files=[
            "src/a.py",
            "tests/test_a.py",
            ".github/workflows/x.yml",
            "README.md",
        ],
        extra_paths=[],
        max_agents=4,
    )
    assert complex_cx == "complex"
    assert len(complex_specs) == 4
    assert any(s.model == "glm-5.3-flash" for s in complex_specs)

    for mode in ("multi-agent-task", "consensus", "repo-audit"):
        _, specs = mod.build_default_specialist_plan(
            mode,
            primary_model="deepseek-v4.1-flash",
            cleaner_model="glm-5.3-flash",
            changed_files=[],
            extra_paths=[],
            max_agents=4,
        )
        assert len(specs) >= 3


def test_cli_dry_run_outputs_planned_swarm(
    capsys: pytest.CaptureFixture[str],
) -> None:
    mod = _load_dynamic_module()
    rc = mod.main(
        [
            "--repo-root",
            str(REPO_ROOT),
            "--mode",
            "repo-audit",
            "--dry-run",
        ]
    )
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["mode"] == "repo-audit"
    assert data["primary_model"] == "deepseek-v4.1-flash"
    assert data["cleaner_model"] == "glm-5.3-flash"
    assert len(data["planned_agents"]) >= 3


def test_full_four_phase_multi_agent_swarm_mocked(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mod = _load_dynamic_module()
    out_md = tmp_path / "report.md"
    out_json = tmp_path / "report.json"

    def _fake_invoke(
        base_url: str,
        model: str,
        system_prompt: str,
        user_prompt: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        if "Lead Multi-Agent Workflow Planner" in system_prompt:
            content = json.dumps(
                {
                    "complexity": "complex",
                    "rationale": "Multiple subsystems require parallel review.",
                    "agents": [
                        {
                            "id": "security-lane",
                            "role": "Security Auditor",
                            "focus": "Audit secrets and shell safety.",
                            "tier": "primary",
                            "paths": ["AGENTS.md"],
                        },
                        {
                            "id": "cleaner-lane",
                            "role": "Cleaner Scout",
                            "focus": "Spot mechanical cleanups.",
                            "tier": "cleaner",
                            "paths": ["README.md"],
                        },
                    ],
                }
            )
        elif "Adversarial Code Verifier" in system_prompt:
            content = json.dumps(
                {
                    "verdicts": [
                        {
                            "agent": "security-lane",
                            "holds": True,
                            "severity": "Warning",
                            "file": "AGENTS.md",
                            "line": 12,
                            "title": "Confirmed config note",
                            "evidence": "Observed directly in file.",
                            "suggestion": "Update note.",
                            "reason": "Verified.",
                        },
                        {
                            "agent": "cleaner-lane",
                            "holds": False,
                            "severity": "Suggestion",
                            "file": "README.md",
                            "line": 1,
                            "title": "Speculative noise",
                            "evidence": "Not confirmed.",
                            "suggestion": "None.",
                            "reason": "False positive.",
                        },
                    ]
                }
            )
        elif "Lead Synthesizer" in system_prompt:
            content = "- Swarm completed cleanly.\n- 1 verified warning, 1 false positive dropped."
        else:
            finding_title = (
                "Confirmed config note"
                if "Security Auditor" in system_prompt
                else "Speculative noise"
            )
            finding_file = (
                "AGENTS.md" if "Security Auditor" in system_prompt else "README.md"
            )
            content = json.dumps(
                {
                    "summary": f"Completed {model} inspection.",
                    "findings": [
                        {
                            "severity": "Warning",
                            "file": finding_file,
                            "line": 12,
                            "title": finding_title,
                            "evidence": "Exact line check.",
                            "suggestion": "Minimal patch.",
                            "confidence": 0.9,
                        }
                    ],
                }
            )
        return {
            "choices": [{"message": {"content": content}}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 15, "total_tokens": 35},
        }

    with patch.object(mod, "invoke_chat_completion", side_effect=_fake_invoke):
        rc = mod.main(
            [
                "--repo-root",
                str(REPO_ROOT),
                "--mode",
                "multi-agent-task",
                "--objective",
                "Verify multi-agent workflow orchestration.",
                "--paths",
                "AGENTS.md,README.md",
                "--output",
                str(out_md),
                "--json-out",
                str(out_json),
            ]
        )

    assert rc == 0
    stdout = capsys.readouterr().out
    assert "<!-- deepseek-dynamic-workflow:v1 -->" in stdout
    assert "Confirmed config note" in stdout
    assert "Speculative noise" not in stdout
    assert "`1` unverified dropped by adversarial critic" in stdout

    assert out_md.is_file()
    payload = json.loads(out_json.read_text(encoding="utf-8"))
    assert payload["dropped_count"] == 1
    assert len(payload["verified_findings"]) == 1
    agent_ids = [a["id"] for a in payload["agents"]]
    assert agent_ids == [
        "planner",
        "security-lane",
        "cleaner-lane",
        "adversarial-verifier",
        "synthesizer",
    ]


def test_dynamic_workflow_github_actions_contract() -> None:
    raw = WORKFLOW_PATH.read_text(encoding="utf-8")
    data = yaml.safe_load(raw)
    assert data["name"] == "DeepSeek v4.1 Agentic Dynamic Workflow"

    on_block = data.get("on", data.get(True))
    assert isinstance(on_block, dict)
    assert "pull_request" in on_block
    assert "issue_comment" in on_block
    assert "workflow_dispatch" in on_block

    assert "github.event_name" in data["concurrency"]["group"]
    assert 'OPENCODE_PROXY_HOST: "127.0.0.1"' in raw
    assert "<!-- deepseek-dynamic-workflow:v1 -->" in raw
    assert "author_association" in raw
    assert "set -euo pipefail" in raw
    assert "ghp_" not in raw


def test_opencode_swarm_and_ghaw_orchestrator_exist() -> None:
    swarm_text = OPENCODE_SWARM_PATH.read_text(encoding="utf-8")
    assert "agentic-deepseek-swarm" in swarm_text
    assert "opencode-go/deepseek-v4.1-flash" in swarm_text
    assert "opencode-go/glm-5.3-flash" in swarm_text

    assert AW_ORCH_PATH.is_file()
    assert AW_ORCH_LOCK_PATH.is_file()
    orch_text = AW_ORCH_PATH.read_text(encoding="utf-8")
    assert "deepseek-v4.1-flash" in orch_text
    assert ".github/agents/workflow-orchestrator.agent.md" in orch_text
