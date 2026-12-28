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
OPENCODE_AUTOSOLVE_PATH = (
    REPO_ROOT / ".opencode" / "workflows" / "ai-tools" / "swarm-autosolve.ts"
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


def test_deduplicate_agent_specs_prevents_overwrite() -> None:
    mod = _load_dynamic_module()
    specs = [
        mod.AgentSpec(
            id="dup", role="R1", focus="F1", model="deepseek-v4.1-flash", paths=[]
        ),
        mod.AgentSpec(
            id="dup", role="R2", focus="F2", model="deepseek-v4.1-flash", paths=[]
        ),
        mod.AgentSpec(id="dup", role="R3", focus="F3", model="glm-5.3-flash", paths=[]),
    ]
    deduped = mod.deduplicate_agent_specs(specs)
    assert [s.id for s in deduped] == ["dup", "dup-2", "dup-3"]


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

    for mode in ("multi-agent-task", "consensus", "debate", "repo-audit", "auto-solve"):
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
            "debate",
            "--dry-run",
        ]
    )
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["mode"] == "debate"
    assert data["primary_model"] == "deepseek-v4.1-flash"
    assert data["cleaner_model"] == "glm-5.3-flash"
    assert data["peer_dialogue_enabled"] is True
    assert len(data["planned_agents"]) >= 3


def test_retry_and_fallback_when_reasoning_exhausts_budget() -> None:
    mod = _load_dynamic_module()
    calls: list[tuple[str, int]] = []

    def _flaky_invoke(
        base_url: str,
        model: str,
        system_prompt: str,
        user_prompt: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        calls.append((model, kwargs.get("max_tokens", 0)))
        if model == "deepseek-v4.1-flash":
            return {
                "choices": [
                    {
                        "finish_reason": "length",
                        "message": {
                            "content": "",
                            "reasoning_content": "still thinking...",
                        },
                    }
                ],
                "usage": {"total_tokens": 2400},
            }
        return {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": '{"summary":"fallback ok","findings":[]}'},
                }
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
        }

    with (
        patch.object(mod, "invoke_chat_completion", side_effect=_flaky_invoke),
        patch.object(mod.time, "sleep"),
    ):
        res = mod._run_single_agent(
            agent_id="lane-1",
            role="Specialist",
            model="deepseek-v4.1-flash",
            system_prompt="Return JSON",
            user_prompt="Check",
            base_url="http://127.0.0.1:4141/v1",
            api_key="k",
            max_tokens=2000,
            timeout_seconds=30,
            fallback_model="glm-5.3-flash",
            max_retries=1,
        )

    assert res.status == "ok"
    assert res.fallback_used is True
    assert res.model == "glm-5.3-flash"
    assert res.attempts == 3
    assert calls[0][1] == 2000
    assert calls[1][1] == 3000
    assert calls[2][0] == "glm-5.3-flash"


def test_full_five_phase_multi_agent_swarm_with_peer_dialogue(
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
        elif "Inter-Agent Peer Dialogue" in system_prompt:
            content = json.dumps(
                {
                    "messages": [
                        {
                            "to": "cleaner-lane"
                            if "Security Auditor" in system_prompt
                            else "security-lane",
                            "stance": "challenge",
                            "message": "Confirmed config note holds; README noise looks speculative.",
                        }
                    ],
                    "refined_findings": [],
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
                    "questions_for_peers": ["Does README.md duplicate this?"],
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
    assert "Inter-Agent Dialogue Bus" in stdout

    assert out_md.is_file()
    payload = json.loads(out_json.read_text(encoding="utf-8"))
    assert payload["verifier_status"] == "verified"
    assert payload["dropped_count"] == 1
    assert len(payload["verified_findings"]) == 1
    assert len(payload["peer_messages"]) == 2
    agent_ids = [a["id"] for a in payload["agents"]]
    assert agent_ids == [
        "planner",
        "security-lane",
        "cleaner-lane",
        "peer:security-lane",
        "peer:cleaner-lane",
        "adversarial-verifier",
        "synthesizer",
    ]


def test_verifier_failure_marks_findings_unverified_honestly() -> None:
    mod = _load_dynamic_module()
    specialist = [
        mod.AgentRunResult(
            agent_id="lane-a",
            role="Reviewer",
            model="deepseek-v4.1-flash",
            status="ok",
            elapsed_ms=100.0,
            parsed={
                "summary": "Found one warning.",
                "findings": [
                    {
                        "severity": "Warning",
                        "file": "README.md",
                        "line": 5,
                        "title": "Raw candidate warning",
                        "evidence": "Quote",
                        "suggestion": "Fix",
                    }
                ],
            },
        )
    ]

    with (
        patch.object(
            mod,
            "invoke_chat_completion",
            side_effect=RuntimeError("verifier upstream 503"),
        ),
        patch.object(mod.time, "sleep"),
    ):
        findings, dropped, status, v_run = mod.run_adversarial_verifier(
            specialist_results=specialist,
            diff_info={},
            repo_root=REPO_ROOT,
            primary_model="deepseek-v4.1-flash",
            base_url="http://127.0.0.1:4141/v1",
            api_key="k",
            timeout_seconds=10,
            cleaner_model="",
        )

    assert status == "unverified"
    assert dropped == 0
    assert len(findings) == 1
    assert findings[0]["verified"] is False
    assert v_run is not None and v_run.status == "error"

    report = mod.render_markdown_report(
        mode="pr-review",
        complexity="simple",
        objective="Test honest verifier",
        primary_model="deepseek-v4.1-flash",
        cleaner_model="glm-5.3-flash",
        diff_info={},
        all_runs=[*specialist, v_run],
        verified_findings=findings,
        dropped_count=dropped,
        wall_ms=150.0,
        synthesis_text="Verifier failed.",
        verifier_status=status,
    )
    assert "Unverified Specialist Findings (Adversarial Verifier Failed)" in report
    assert "0 unverified dropped by adversarial critic" not in report


def test_auto_solve_loop_applies_patch_and_iterates_with_reviewer(
    tmp_path: pathlib.Path,
) -> None:
    mod = _load_dynamic_module()
    target = tmp_path / "sample.py"
    target.write_text("def greet() -> str:\n    return 'helo'\n", encoding="utf-8")

    # Verify secret/path-traversal protection directly
    applied_bad, rejected_bad = mod.apply_search_replace_edits(
        tmp_path,
        [
            {"file": "../escape.py", "search": "a", "replace": "b"},
            {"file": ".env", "search": "a", "replace": "b"},
        ],
        apply_changes=True,
    )
    assert applied_bad == []
    assert len(rejected_bad) == 2

    coder_round = {"n": 0}

    def _fake_invoke(
        base_url: str,
        model: str,
        system_prompt: str,
        user_prompt: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        if "You are `auto-coder`" in system_prompt:
            coder_round["n"] += 1
            if coder_round["n"] == 1:
                content = json.dumps(
                    {
                        "summary": "Fix typo partially",
                        "edits": [
                            {
                                "file": "sample.py",
                                "search": "return 'helo'",
                                "replace": "return 'hello!'",
                                "rationale": "Fix spelling",
                            }
                        ],
                        "message_to_reviewer": "Fixed greeting spelling.",
                    }
                )
            else:
                content = json.dumps(
                    {
                        "summary": "Remove exclamation mark per reviewer",
                        "edits": [
                            {
                                "file": "sample.py",
                                "search": "return 'hello!'",
                                "replace": "return 'hello'",
                                "rationale": "Match expected return value",
                            }
                        ],
                        "message_to_reviewer": "Updated per reviewer feedback.",
                    }
                )
        else:
            if "return 'hello!'" in target.read_text(encoding="utf-8"):
                content = json.dumps(
                    {
                        "verdict": "request-changes",
                        "feedback": "Remove trailing exclamation mark.",
                        "issues": ["Expected 'hello', got 'hello!'"],
                    }
                )
            else:
                content = json.dumps(
                    {
                        "verdict": "approve",
                        "feedback": "Clean minimal fix verified.",
                        "issues": [],
                    }
                )
        return {
            "choices": [{"message": {"content": content}}],
            "usage": {"prompt_tokens": 15, "completion_tokens": 15, "total_tokens": 30},
        }

    with patch.object(mod, "invoke_chat_completion", side_effect=_fake_invoke):
        summary, msgs, runs = mod.run_auto_solve_loop(
            objective="Fix greet() typo to return 'hello'",
            target_paths=["sample.py"],
            verified_findings=[],
            peer_messages=[],
            repo_root=tmp_path,
            primary_model="deepseek-v4.1-flash",
            cleaner_model="glm-5.3-flash",
            base_url="http://127.0.0.1:4141/v1",
            api_key="k",
            timeout_seconds=30,
            apply_changes=True,
            verify_cmd="python3 -c \"import sample; assert sample.greet() == 'hello'\"",
            max_rounds=2,
        )

    assert (
        target.read_text(encoding="utf-8")
        == "def greet() -> str:\n    return 'hello'\n"
    )
    assert summary["rounds_executed"] == 2
    assert summary["verify_passed"] is True
    assert summary["final_verdict"] == "approve"
    assert any(
        m.from_agent == "code-reviewer-r1" and m.stance == "challenge" for m in msgs
    )
    assert any(m.from_agent == "code-reviewer-r2" and m.stance == "agree" for m in msgs)
    assert len(runs) == 4


def test_dynamic_workflow_github_actions_contract() -> None:
    if not WORKFLOW_PATH.exists():
        pytest.skip("deepseek-dynamic-workflow.yml pruned by Roadmap v6 P5.4")
    raw = WORKFLOW_PATH.read_text(encoding="utf-8")
    data = yaml.safe_load(raw)
    assert data["name"] == "DeepSeek v4.1 Agentic Dynamic Workflow"

    on_block = data.get("on", data.get(True))
    assert isinstance(on_block, dict)
    assert "pull_request" in on_block
    assert "issue_comment" in on_block
    assert "pull_request_review_comment" in on_block
    assert "workflow_dispatch" in on_block
    assert "postgres" in data["jobs"]["autonomous-code"].get("services", {})
    assert "scripts/ci_test_env.sh" in raw
    assert "pulls/comments/${COMMENT_ID}/reactions" in raw
    assert raw.count("Post command acknowledgement") == 2
    assert "START_SHA" in raw

    job_conc = data["jobs"]["multi-agent-workflow"]["concurrency"]
    assert "github.event_name" not in job_conc["group"]
    assert "route" in data["jobs"]
    assert data["jobs"]["multi-agent-workflow"].get("needs") == "route"
    assert data["jobs"]["autonomous-code"].get("needs") == "route"
    assert (
        "needs.route.outputs.job == 'multi-agent-workflow'"
        in data["jobs"]["multi-agent-workflow"]["if"]
    )
    assert (
        "needs.route.outputs.job == 'autonomous-code'"
        in data["jobs"]["autonomous-code"]["if"]
    )
    assert "@deepseek-cr" in data["jobs"]["route"]["if"]
    assert "pull/${PR_TO_CHECKOUT}/head" in raw
    assert "@deepseek" in raw
    assert "/autoagent" in raw
    assert "/auoagent" in raw
    assert "/automated" in raw
    assert "/swarm" in raw
    assert "/autosolve" in raw
    assert "/debate" in raw
    assert "/triage-ci" in raw
    assert "REPLICA_N8N_BASE_URL" in raw
    assert "REPLICA_WEBHOOK_TOKEN" in raw
    assert "/reactions" in raw
    assert 'OPENCODE_PROXY_HOST: "127.0.0.1"' in raw
    assert "<!-- deepseek-dynamic-workflow:v1 -->" in raw
    assert "author_association" in raw
    assert "set -euo pipefail" in raw
    assert "ghp_" not in raw


def test_parse_github_command_handles_mentions_slash_commands_and_typos() -> None:
    mod = _load_dynamic_module()

    r_ask = mod.parse_github_command("@deepseek why does /api/chat retry?")
    assert r_ask["job"] == "multi-agent-workflow"
    assert r_ask["mode"] == "ask"
    assert "why does /api/chat retry?" in r_ask["objective"]

    r_fix = mod.parse_github_command("@deepseek fix the stale lockfile issue")
    assert r_fix["job"] == "autonomous-code"
    assert r_fix["mode"] == "auto-solve"

    for cmd in (
        "/autoagent add caching",
        "/auoagent add caching",
        "/auoagemt add caching",
    ):
        r_auto = mod.parse_github_command(cmd)
        assert r_auto["job"] == "autonomous-code"
        assert r_auto["mode"] == "auto-solve"
        assert r_auto["objective"] == "add caching"

    r_auto_ci = mod.parse_github_command("@copilot /auto")
    assert r_auto_ci["job"] == "autonomous-code"
    assert r_auto_ci["mode"] == "auto-solve"

    r_auto_rev = mod.parse_github_command("/automated review focus on oauth")
    assert r_auto_rev["job"] == "multi-agent-workflow"
    assert r_auto_rev["mode"] == "pr-review"
    assert r_auto_rev["objective"] == "focus on oauth"

    r_none = mod.parse_github_command("Just a normal human comment with no trigger.")
    assert r_none["job"] == "none"


def test_parse_github_command_disjoint_from_deepseek_cr_and_routes_all_code_words() -> (
    None
):
    mod = _load_dynamic_module()

    # Disjoint from @deepseek-cr and unrelated /auto-* commands
    for ignored in (
        "@deepseek-cr review this PR",
        "@deepseek-cr",
        "/auto-deploy staging",
        "/automated-backup run",
    ):
        res = mod.parse_github_command(ignored)
        assert res["job"] == "none", f"Expected job='none' for {ignored!r}, got {res}"

    # Every word in _CODE_ACTION_WORDS routes to autonomous-code across mentions & slash commands
    for word in sorted(mod._CODE_ACTION_WORDS):
        for sample in (
            f"@deepseek {word} the parser edge case",
            f"@DeepSeek: {word.upper()} the parser edge case",
            f"@deepseek-v4 {word} the parser edge case",
            f"@replica {word} the parser edge case",
            f"/swarm {word} the parser edge case",
            f"/SWARM {word.upper()} the parser edge case",
            f"/dynamic-workflow {word} the parser edge case",
            f"@dynamic-workflow {word} the parser edge case",
        ):
            res = mod.parse_github_command(sample)
            assert res["job"] == "autonomous-code", (
                f"Expected autonomous-code for {sample!r}, got {res}"
            )
            assert res["mode"] == "auto-solve"

    # File paths after /swarm stay intact
    r_path = mod.parse_github_command("/swarm src/spotify_ai/api/main.py check auth")
    assert r_path["job"] == "multi-agent-workflow"
    assert r_path["mode"] == "multi-agent-task"
    assert r_path["objective"] == "src/spotify_ai/api/main.py check auth"


def test_ask_mode_uses_replica_vps_hub_primary_and_renders_github_ui(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mod = _load_dynamic_module()
    out_md = tmp_path / "ask.md"
    out_json = tmp_path / "ask.json"

    monkeypatch.setenv("REPLICA_N8N_BASE_URL", "https://replica-n8n.example")
    monkeypatch.setenv("REPLICA_WEBHOOK_TOKEN", "test-replica-tok")
    monkeypatch.setenv("REPLICA_VSCODE_URL", "https://vscode.domenode.cloud")
    monkeypatch.setenv("REPLICA_PRIMARY_ENABLED", "true")

    fake_hub = {
        "ok": True,
        "replica_host": "cloud-server-replica-main (164.37.124.101)",
        "hindsight_status": "healthy",
        "model": "deepseek-v4.1-flash",
        "reply": "The OAuth flow validates state and PKCE verifier cleanly.",
        "elapsed_ms": 420.5,
    }
    with patch.object(mod, "query_replica_vps_hub", return_value=fake_hub) as hub_mock:
        rc = mod.main(
            [
                "--repo-root",
                str(REPO_ROOT),
                "--mode",
                "ask",
                "--objective",
                "Explain how OAuth state is checked.",
                "--paths",
                "AGENTS.md",
                "--output",
                str(out_md),
                "--json-out",
                str(out_json),
            ]
        )

    assert rc == 0
    assert hub_mock.called
    stdout = capsys.readouterr().out
    assert "Replica VPS" in stdout
    assert "cloud-server-replica-main" in stdout
    assert "https://vscode.domenode.cloud" in stdout
    assert "The OAuth flow validates state and PKCE verifier cleanly." in stdout
    assert "**Quick commands:**" in stdout

    payload = json.loads(out_json.read_text(encoding="utf-8"))
    assert payload["mode"] == "ask"
    assert payload["replica_hub"]["ok"] is True


def test_query_replica_vps_hub_graceful_when_unconfigured() -> None:
    mod = _load_dynamic_module()
    res = mod.query_replica_vps_hub(
        replica_base_url="",
        replica_token="",
        mode="ask",
        prompt="hello",
    )
    assert res["ok"] is False
    assert "not configured" in res["error"].lower()


def test_opencode_swarm_and_ghaw_orchestrator_exist() -> None:
    swarm_text = OPENCODE_SWARM_PATH.read_text(encoding="utf-8")
    assert "agentic-deepseek-swarm" in swarm_text
    assert "peer-dialogue" in swarm_text
    assert "opencode-go/deepseek-v4.1-flash" in swarm_text
    assert "opencode-go/glm-5.3-flash" in swarm_text

    autosolve_text = OPENCODE_AUTOSOLVE_PATH.read_text(encoding="utf-8")
    assert "swarm-autosolve" in autosolve_text
    assert "opencode-go/deepseek-v4.1-flash" in autosolve_text

    if AW_ORCH_PATH.is_file():
        assert AW_ORCH_LOCK_PATH.is_file()
        orch_text = AW_ORCH_PATH.read_text(encoding="utf-8")
        assert "deepseek-v4.1-flash" in orch_text
        assert ".github/agents/workflow-orchestrator.agent.md" in orch_text
