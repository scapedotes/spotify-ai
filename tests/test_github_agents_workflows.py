"""Validation for GitHub Copilot agents, prompts, VS Code config, and workflows.

Guards the repository's Copilot customizations and CI workflow fixes:

- every `.github/agents/*.agent.md` and `.github/prompts/*.prompt.md` carries
  valid YAML frontmatter with non-empty metadata;
- every `.github/instructions/*.instructions.md` carries an `applyTo` glob;
- `.vscode/mcp.json` uses the VS Code top-level `servers` schema and neither
  VS Code config contains hardcoded secrets or user-specific absolute paths;
- `.github/workflows/opencode.yml` keeps `github.event_name` in its concurrency
  group so review-comment runs cannot cancel PR review runs;
- `.github/workflows/copilot-setup-steps.yml` defines the single required
  Copilot Coding Agent job and installs uv plus Python dependencies;
- `.github/scripts/opencode_go_proxy.py` binds loopback by default;
- `deepseek-cr.yml` dereferences the annotated `setup-nu` tag correctly and
  `opencode-variants.yml` parses and uses strict shell mode in every run step;
- secret scanners reject GitHub OAuth tokens (`gho_...`) alongside classic and
  fine-grained PATs, and every `aw-*.lock.yml` keeps the compiler-managed OAuth
  token check wired to the activation output without source-level overrides.
"""

import importlib.util
import json
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
GITHUB_DIR = ROOT / ".github"
AGENTS_DIR = GITHUB_DIR / "agents"
PROMPTS_DIR = GITHUB_DIR / "prompts"
INSTRUCTIONS_DIR = GITHUB_DIR / "instructions"
WORKFLOWS_DIR = GITHUB_DIR / "workflows"
VSCODE_DIR = ROOT / ".vscode"

SETUP_NU_V330_COMMIT = "1b8faed9a8ff673c8ce0beae243e0b72d0787241"

EXPECTED_AGENT_FILES = frozenset(
    {
        "auto-coder.agent.md",
        "azure-devops.agent.md",
        "cleaner.agent.md",
        "code-reviewer.agent.md",
        "codebase-auditor.agent.md",
        "deepseek.agent.md",
        "hermes-bridge.agent.md",
        "multi-repo-ops.agent.md",
        "my-agent.agent.md",
        "repo-analyst.agent.md",
        "swarm-coordinator.agent.md",
        "workflow-orchestrator.agent.md",
    }
)

NEW_AGENT_FILES = frozenset(
    {
        "auto-coder.agent.md",
        "cleaner.agent.md",
        "code-reviewer.agent.md",
        "codebase-auditor.agent.md",
        "deepseek.agent.md",
        "hermes-bridge.agent.md",
        "multi-repo-ops.agent.md",
        "repo-analyst.agent.md",
        "swarm-coordinator.agent.md",
        "workflow-orchestrator.agent.md",
    }
)

EXPECTED_PROMPT_FILES = frozenset(
    {
        "ado-work-item-triage.prompt.md",
        "ado-work-item-update.prompt.md",
        "agent-debate.prompt.md",
        "autoagent.prompt.md",
        "automated.prompt.md",
        "autosolve.prompt.md",
        "ci-autofix.prompt.md",
        "cleaner.prompt.md",
        "deepseek-task.prompt.md",
        "deepseek.prompt.md",
        "dynamic-workflow.prompt.md",
        "model-router-check.prompt.md",
        "permanent-task-actor.prompt.md",
        "pr-autopilot.prompt.md",
        "repo-switch-audit.prompt.md",
        "swarm-review.prompt.md",
        "swarm.prompt.md",
    }
)

NEW_PROMPT_FILES = frozenset(
    {
        "agent-debate.prompt.md",
        "autoagent.prompt.md",
        "automated.prompt.md",
        "autosolve.prompt.md",
        "ci-autofix.prompt.md",
        "deepseek.prompt.md",
        "dynamic-workflow.prompt.md",
        "model-router-check.prompt.md",
        "permanent-task-actor.prompt.md",
        "pr-autopilot.prompt.md",
        "repo-switch-audit.prompt.md",
        "swarm-review.prompt.md",
        "swarm.prompt.md",
    }
)

_FRONTMATTER_RE = re.compile(r"\A---[ \t]*\n(.*?)\n---[ \t]*(?:\n|\Z)", re.DOTALL)

_GITHUB_TOKEN_RE = re.compile(
    r"(?:gh[oprsu]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"
)

_SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_-]{20,}"),
    _GITHUB_TOKEN_RE,
    re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"AIza[0-9A-Za-z_-]{20,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    re.compile(
        r"(?i)(?:api[_-]?key|token|secret|password)\s*[:=]\s*"
        r"[\"'][A-Za-z0-9_\-]{12,}[\"']"
    ),
)

_USER_PATH_PATTERNS = (
    re.compile(r"/home/[A-Za-z0-9_.-]+"),
    re.compile(r"[A-Za-z]:\\\\Users\\\\"),
    re.compile(r"/Users/[A-Za-z0-9_.-]+"),
)

AGENT_FILES = sorted(AGENTS_DIR.glob("*.agent.md"))
PROMPT_FILES = sorted(PROMPTS_DIR.glob("*.prompt.md"))
INSTRUCTION_FILES = sorted(INSTRUCTIONS_DIR.glob("*.instructions.md"))
AW_SOURCE_FILES = sorted(WORKFLOWS_DIR.glob("aw-*.md"))
AW_LOCK_FILES = sorted(WORKFLOWS_DIR.glob("aw-*.lock.yml"))
AW_OAUTH_TOKEN_SECRETS = frozenset(
    {
        "COPILOT_GITHUB_TOKEN",
        "GH_AW_GITHUB_TOKEN",
        "GH_AW_GITHUB_MCP_SERVER_TOKEN",
    }
)


def _parse_frontmatter(path: Path) -> dict[str, object]:
    """Extract and load the YAML frontmatter block from a Markdown file."""
    text = path.read_text(encoding="utf-8")
    match = _FRONTMATTER_RE.match(text)
    assert match is not None, f"{path}: missing YAML frontmatter block"
    loaded = yaml.safe_load(match.group(1))
    assert isinstance(loaded, dict), f"{path}: frontmatter must be a YAML mapping"
    return loaded


def _require_non_empty_string(data: dict[str, object], key: str, path: Path) -> str:
    value = data.get(key)
    assert isinstance(value, str) and value.strip(), (
        f"{path}: frontmatter '{key}' must be a non-empty string"
    )
    return value


def _assert_no_secrets(text: str, path: Path) -> None:
    for pattern in _SECRET_PATTERNS:
        match = pattern.search(text)
        assert match is None, (
            f"{path}: possible hardcoded secret matched {pattern.pattern!r}"
        )


def _assert_no_github_tokens(text: str, path: Path) -> None:
    match = _GITHUB_TOKEN_RE.search(text)
    assert match is None, f"{path}: possible hardcoded GitHub token literal"


def _assert_no_user_paths(text: str, path: Path) -> None:
    for pattern in _USER_PATH_PATTERNS:
        match = pattern.search(text)
        assert match is None, (
            f"{path}: user-specific absolute path matched {pattern.pattern!r}"
        )


@pytest.mark.parametrize("prefix", ["gho_", "ghp_", "ghr_", "ghs_", "ghu_"])
def test_secret_patterns_reject_github_tokens(prefix: str) -> None:
    token = prefix + "A" * 36
    with pytest.raises(AssertionError, match="hardcoded secret"):
        _assert_no_secrets(f"token = '{token}'", Path("synthetic-config"))
    _assert_no_secrets("${{ secrets.GH_AW_GITHUB_TOKEN }}", Path("synthetic-config"))


@pytest.mark.parametrize("path", AW_SOURCE_FILES, ids=lambda path: path.name)
def test_aw_workflow_sources_do_not_override_oauth_token_checks(path: Path) -> None:
    raw = path.read_text(encoding="utf-8")
    _assert_no_github_tokens(raw, path)
    data = _parse_frontmatter(path)

    env = data.get("env")
    if isinstance(env, dict):
        assert not AW_OAUTH_TOKEN_SECRETS & set(env), (
            f"{path}: workflow-level env must not override compiler-managed OAuth token checks"
        )

    engine = data.get("engine")
    if isinstance(engine, dict):
        engine_env = engine.get("env")
        if isinstance(engine_env, dict):
            for token_name in (
                "GH_AW_GITHUB_TOKEN",
                "GH_AW_GITHUB_MCP_SERVER_TOKEN",
            ):
                assert token_name not in engine_env, (
                    f"{path}: engine.env must not override {token_name}"
                )
            if "COPILOT_GITHUB_TOKEN" in engine_env:
                override = engine_env["COPILOT_GITHUB_TOKEN"]
                assert isinstance(override, str) and re.fullmatch(
                    r"\$\{\{\s*secrets\.[A-Za-z0-9_]+\s*\}\}", override.strip()
                ), (
                    f"{path}: engine.env COPILOT_GITHUB_TOKEN override must be a secret expression"
                )


@pytest.mark.parametrize("path", AW_LOCK_FILES, ids=lambda path: path.name)
def test_aw_lock_files_keep_oauth_token_guard(path: Path) -> None:
    raw = path.read_text(encoding="utf-8")
    _assert_no_secrets(raw, path)
    data = yaml.safe_load(raw)
    assert isinstance(data, dict)

    jobs = data.get("jobs")
    assert isinstance(jobs, dict)
    activation = jobs.get("activation")
    assert isinstance(activation, dict)

    outputs = activation.get("outputs")
    assert isinstance(outputs, dict)
    assert outputs.get("oauth_token_check_failed") == (
        "${{ steps.check-oauth-tokens.outputs.oauth_token_check_failed == 'true' }}"
    )

    steps = activation.get("steps")
    assert isinstance(steps, list)
    check = next(
        (
            step
            for step in steps
            if isinstance(step, dict) and step.get("id") == "check-oauth-tokens"
        ),
        None,
    )
    assert isinstance(check, dict), f"{path}: missing check-oauth-tokens step"
    assert check.get("run") == (
        'bash "${RUNNER_TEMP}/gh-aw/actions/check_oauth_tokens.sh"'
    )
    env = check.get("env")
    assert isinstance(env, dict)
    assert env.get("GH_AW_GITHUB_TOKEN") == "${{ secrets.GH_AW_GITHUB_TOKEN }}"
    assert env.get("GH_AW_GITHUB_MCP_SERVER_TOKEN") == (
        "${{ secrets.GH_AW_GITHUB_MCP_SERVER_TOKEN }}"
    )

    source_path = path.with_name(path.name.removesuffix(".lock.yml") + ".md")
    source_data = _parse_frontmatter(source_path)
    permissions = source_data.get("permissions")
    copilot_requests = (
        permissions.get("copilot-requests") if isinstance(permissions, dict) else None
    )
    if copilot_requests == "write":
        assert "COPILOT_GITHUB_TOKEN" not in env
    else:
        engine = source_data.get("engine")
        engine_env = engine.get("env") if isinstance(engine, dict) else None
        expected_copilot = (
            engine_env.get("COPILOT_GITHUB_TOKEN")
            if isinstance(engine_env, dict)
            else None
        )
        assert env.get("COPILOT_GITHUB_TOKEN") == (
            expected_copilot or "${{ secrets.COPILOT_GITHUB_TOKEN }}"
        )


def test_expected_agent_prompt_and_instruction_files_exist() -> None:
    actual_agents = {path.name for path in AGENT_FILES}
    missing_agents = EXPECTED_AGENT_FILES - actual_agents
    assert not missing_agents, f"Missing agent files: {sorted(missing_agents)}"

    actual_prompts = {path.name for path in PROMPT_FILES}
    missing_prompts = EXPECTED_PROMPT_FILES - actual_prompts
    assert not missing_prompts, f"Missing prompt files: {sorted(missing_prompts)}"

    assert (INSTRUCTIONS_DIR / "spotify-ai.instructions.md").is_file()
    assert (GITHUB_DIR / "copilot-instructions.md").is_file()


@pytest.mark.parametrize("path", AGENT_FILES, ids=lambda path: path.name)
def test_agent_frontmatter_valid(path: Path) -> None:
    data = _parse_frontmatter(path)
    _require_non_empty_string(data, "name", path)
    _require_non_empty_string(data, "description", path)


@pytest.mark.parametrize(
    "filename",
    sorted(NEW_AGENT_FILES),
)
def test_new_agents_define_tools_and_agent_names_match_filename(
    filename: str,
) -> None:
    path = AGENTS_DIR / filename
    data = _parse_frontmatter(path)
    assert data["name"] == filename.removesuffix(".agent.md")
    tools = data.get("tools")
    assert isinstance(tools, list) and tools, (
        f"{path}: 'tools' must be a non-empty list"
    )


def test_workflow_orchestrator_declares_specialists_and_handoffs() -> None:
    data = _parse_frontmatter(AGENTS_DIR / "workflow-orchestrator.agent.md")
    agents = data.get("agents")
    assert isinstance(agents, list)
    assert {
        "code-reviewer",
        "repo-analyst",
        "auto-coder",
        "codebase-auditor",
    }.issubset(set(agents))
    handoffs = data.get("handoffs")
    assert isinstance(handoffs, list) and handoffs
    for handoff in handoffs:
        assert isinstance(handoff, dict)
        assert isinstance(handoff.get("agent"), str) and handoff["agent"].strip()
        assert isinstance(handoff.get("prompt"), str) and handoff["prompt"].strip()


def test_multi_repo_ops_declares_handoffs() -> None:
    data = _parse_frontmatter(AGENTS_DIR / "multi-repo-ops.agent.md")
    agents = data.get("agents")
    assert isinstance(agents, list)
    assert "workflow-orchestrator" in agents
    handoffs = data.get("handoffs")
    assert isinstance(handoffs, list) and handoffs


@pytest.mark.parametrize("path", AGENT_FILES, ids=lambda path: path.name)
def test_agent_handoff_targets_exist(path: Path) -> None:
    data = _parse_frontmatter(path)
    handoffs = data.get("handoffs")
    if not handoffs:
        return
    assert isinstance(handoffs, list)
    known_agents = {
        _require_non_empty_string(_parse_frontmatter(p), "name", p) for p in AGENT_FILES
    }
    for handoff in handoffs:
        assert isinstance(handoff, dict)
        target = handoff.get("agent")
        assert isinstance(target, str) and target.strip()
        assert target in known_agents, (
            f"{path}: handoff target {target!r} is not defined in .github/agents/"
        )


@pytest.mark.parametrize("path", PROMPT_FILES, ids=lambda path: path.name)
def test_prompt_frontmatter_valid(path: Path) -> None:
    data = _parse_frontmatter(path)
    _require_non_empty_string(data, "name", path)
    _require_non_empty_string(data, "description", path)

    if "agent" in data:
        agent_name = data["agent"]
        assert isinstance(agent_name, str) and agent_name.strip(), (
            f"{path}: frontmatter 'agent' must be a non-empty string when present"
        )
        known_agents = {
            _require_non_empty_string(
                _parse_frontmatter(agent_path), "name", agent_path
            )
            for agent_path in AGENT_FILES
        }
        assert agent_name in known_agents, (
            f"{path}: agent {agent_name!r} is not defined in .github/agents/"
        )


@pytest.mark.parametrize("filename", sorted(NEW_PROMPT_FILES))
def test_new_prompts_define_required_frontmatter(filename: str) -> None:
    path = PROMPTS_DIR / filename
    data = _parse_frontmatter(path)
    assert data["name"] == filename.removesuffix(".prompt.md")
    for key in ("description", "argument-hint", "agent"):
        _require_non_empty_string(data, key, path)
    tools = data.get("tools")
    assert isinstance(tools, list) and tools, (
        f"{path}: 'tools' must be a non-empty list"
    )


@pytest.mark.parametrize("path", INSTRUCTION_FILES, ids=lambda path: path.name)
def test_instruction_frontmatter_valid(path: Path) -> None:
    data = _parse_frontmatter(path)
    apply_to = _require_non_empty_string(data, "applyTo", path)
    if path.name == "roadmap-review.instructions.md":
        assert all(
            pattern.strip().endswith(".md") for pattern in apply_to.split(",")
        ), f"{path}: 'applyTo' should target only Markdown files"
    else:
        assert "*.py" in apply_to, f"{path}: 'applyTo' should target Python files"


def test_vscode_mcp_json_schema_and_required_servers() -> None:
    path = VSCODE_DIR / "mcp.json"
    raw = path.read_text(encoding="utf-8")
    data = json.loads(raw)
    assert isinstance(data, dict)
    assert "servers" in data and isinstance(data["servers"], dict)
    assert "mcpServers" not in data, "VS Code mcp.json must use top-level 'servers'"

    servers = data["servers"]
    for name in ("github", "dynamic-workflow", "hindsight", "codegraph"):
        assert name in servers, f".vscode/mcp.json missing MCP server {name!r}"

    dynamic_wf = servers["dynamic-workflow"]
    assert isinstance(dynamic_wf, dict)
    assert dynamic_wf.get("url") == "http://127.0.0.1:4098/mcp"
    assert dynamic_wf.get("type") == "http"

    hindsight = servers["hindsight"]
    assert isinstance(hindsight, dict)
    assert hindsight.get("url") == "http://127.0.0.1:8888/mcp/hermes/"
    assert hindsight.get("type") == "http"

    codegraph = servers["codegraph"]
    assert isinstance(codegraph, dict)
    assert codegraph.get("type") == "stdio"
    assert codegraph.get("command") == "codegraph"
    assert codegraph.get("args") == ["serve", "--mcp"]

    _assert_no_secrets(raw, path)
    _assert_no_user_paths(raw, path)


def test_vscode_settings_json_required_keys_and_no_secrets() -> None:
    path = VSCODE_DIR / "settings.json"
    raw = path.read_text(encoding="utf-8")
    data = json.loads(raw)
    assert isinstance(data, dict)

    assert data.get("chat.useAgentsMdFile") is True
    assert data.get("chat.agent.enabled") is True
    assert data.get("chat.mcp.autostart") == "newAndOutdated"
    assert data.get("chat.agentFilesLocations") == {".github/agents": True}
    assert data.get("chat.promptFilesLocations") == {".github/prompts": True}
    assert data.get("chat.instructionsFilesLocations") == {".github/instructions": True}

    assert any(key == "ruff.enable" or key.startswith("ruff.") for key in data)
    assert any(key.startswith("python.") for key in data)

    _assert_no_secrets(raw, path)
    _assert_no_user_paths(raw, path)


def test_opencode_workflow_preserves_event_name_in_concurrency_group() -> None:
    path = WORKFLOWS_DIR / "opencode.yml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    concurrency = data.get("concurrency")
    assert isinstance(concurrency, dict)
    group = concurrency.get("group")
    assert isinstance(group, str)
    assert "github.event_name" in group, (
        "opencode.yml concurrency.group must include github.event_name so "
        "review-comment runs cannot cancel PR review runs"
    )


def test_copilot_setup_steps_workflow_contract() -> None:
    path = WORKFLOWS_DIR / "copilot-setup-steps.yml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)

    jobs = data.get("jobs")
    assert isinstance(jobs, dict)
    assert set(jobs) == {"copilot-setup-steps"}

    job = jobs["copilot-setup-steps"]
    assert isinstance(job, dict)
    assert isinstance(job.get("runs-on"), str) and job["runs-on"].strip()
    steps = job.get("steps")
    assert isinstance(steps, list) and steps

    uses_uv_setup = any(
        isinstance(step, dict)
        and isinstance(step.get("uses"), str)
        and "setup-uv" in step["uses"]
        for step in steps
    )
    assert uses_uv_setup, "copilot-setup-steps must install uv via setup-uv"

    run_commands = [
        step["run"]
        for step in steps
        if isinstance(step, dict) and isinstance(step.get("run"), str)
    ]
    assert any("uv sync" in command for command in run_commands), (
        "copilot-setup-steps must run uv sync"
    )


def test_opencode_go_proxy_defaults_to_loopback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OPENCODE_PROXY_HOST", raising=False)
    script = GITHUB_DIR / "scripts" / "opencode_go_proxy.py"
    spec = importlib.util.spec_from_file_location(
        "opencode_go_proxy_under_test", script
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert module.HOST == "127.0.0.1"


def test_deepseek_cr_workflow_parses_and_dereferences_tag() -> None:
    path = WORKFLOWS_DIR / "deepseek-cr.yml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)

    jobs = data.get("jobs")
    assert isinstance(jobs, dict)
    job = jobs.get("deepseek-cr")
    assert isinstance(job, dict)
    steps = job.get("steps")
    assert isinstance(steps, list)

    preflight = next(
        (
            step
            for step in steps
            if isinstance(step, dict)
            and step.get("name") == "Verify transitive setup-nu tag has not moved"
        ),
        None,
    )
    assert isinstance(preflight, dict), (
        "deepseek-cr.yml missing setup-nu preflight step"
    )
    script = preflight.get("run")
    assert isinstance(script, str)
    assert "refs/tags/v3.30^{}" in script
    assert f'expected="{SETUP_NU_V330_COMMIT}"' in script


def test_opencode_variants_workflow_parses_and_uses_strict_shell() -> None:
    path = WORKFLOWS_DIR / "opencode-variants.yml"
    raw = path.read_text(encoding="utf-8")
    data = yaml.safe_load(raw)
    assert isinstance(data, dict)
    assert "respond" not in raw, "stale 'respond' variant reference remains"

    jobs = data.get("jobs")
    assert isinstance(jobs, dict)
    run_count = 0
    for job in jobs.values():
        assert isinstance(job, dict)
        steps = job.get("steps")
        assert isinstance(steps, list)
        for step in steps:
            if not isinstance(step, dict) or "run" not in step:
                continue
            run_count += 1
            script = step["run"]
            assert isinstance(script, str)
            assert "set -euo pipefail" in script, (
                f"run step {step.get('name')!r} missing 'set -euo pipefail'"
            )
    assert run_count > 0


def test_github_issue_and_pr_templates_valid_and_wire_replica_commands() -> None:
    issue_form = GITHUB_DIR / "ISSUE_TEMPLATE" / "ai-autoagent-task.yml"
    issue_cfg = GITHUB_DIR / "ISSUE_TEMPLATE" / "config.yml"
    pr_template = GITHUB_DIR / "PULL_REQUEST_TEMPLATE.md"

    assert issue_form.is_file()
    assert issue_cfg.is_file()
    assert pr_template.is_file()

    form_raw = issue_form.read_text(encoding="utf-8")
    form_data = yaml.safe_load(form_raw)
    assert isinstance(form_data, dict)
    assert isinstance(form_data.get("body"), list) and form_data["body"]
    _assert_no_secrets(form_raw, issue_form)
    _assert_no_user_paths(form_raw, issue_form)
    assert (
        "@deepseek" in form_raw
        and "/autoagent" in form_raw
        and "/automated" in form_raw
    )

    cfg_raw = issue_cfg.read_text(encoding="utf-8")
    cfg_data = yaml.safe_load(cfg_raw)
    assert isinstance(cfg_data, dict)
    links = cfg_data.get("contact_links")
    assert isinstance(links, list) and len(links) >= 2
    assert any("vscode.domenode.cloud" in str(item.get("url", "")) for item in links)
    _assert_no_secrets(cfg_raw, issue_cfg)

    pr_raw = pr_template.read_text(encoding="utf-8")
    _assert_no_secrets(pr_raw, pr_template)
    assert "@deepseek" in pr_raw and "/autoagent" in pr_raw and "/automated" in pr_raw


def test_gitlab_duo_config_mcp_flows_and_templates_valid() -> None:
    gitlab_dir = ROOT / ".gitlab"
    duo_dir = gitlab_dir / "duo"
    chat_rules = duo_dir / "chat-rules.md"
    duo_mcp = duo_dir / "mcp.json"
    agent_cfg = duo_dir / "agent-config.yml"
    flows_dir = duo_dir / "flows"
    mr_tpl = gitlab_dir / "merge_request_templates" / "default.md"
    issue_tpl = gitlab_dir / "issue_templates" / "ai-autoagent-task.md"

    for p in (chat_rules, duo_mcp, agent_cfg, mr_tpl, issue_tpl):
        assert p.is_file(), f"Missing GitLab Duo asset: {p}"
        raw = p.read_text(encoding="utf-8")
        _assert_no_secrets(raw, p)
        _assert_no_user_paths(raw, p)

    rules_text = chat_rules.read_text(encoding="utf-8")
    for token in (
        "@deepseek",
        "/autoagent",
        "/automated",
        "/swarm",
        "/debate",
        "hindsight",
    ):
        assert token in rules_text

    mcp_data = json.loads(duo_mcp.read_text(encoding="utf-8"))
    assert isinstance(mcp_data, dict)
    servers = mcp_data.get("mcpServers")
    assert isinstance(servers, dict)
    assert {"dynamic-workflow", "hindsight", "codegraph"}.issubset(servers.keys())

    cfg_data = yaml.safe_load(agent_cfg.read_text(encoding="utf-8"))
    assert isinstance(cfg_data, dict) and isinstance(cfg_data.get("setup"), list)

    flow_files = sorted(flows_dir.glob("*.yml"))
    assert {f.name for f in flow_files} >= {
        "autoagent-swarm.yml",
        "automated-ci-healer.yml",
        "deepseek-cross-review.yml",
    }
    for flow in flow_files:
        raw = flow.read_text(encoding="utf-8")
        _assert_no_secrets(raw, flow)
        _assert_no_user_paths(raw, flow)
        parsed = yaml.safe_load(raw)
        assert (
            isinstance(parsed, dict) and parsed.get("name") and parsed.get("triggers")
        )
