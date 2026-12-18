"""Tests for the portable AI workflow migration script."""

import ast
import importlib.util
import json
import pathlib

import yaml

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / ".github" / "scripts" / "migrate_ai_config.py"


def _load_migrate_module():
    spec = importlib.util.spec_from_file_location("migrate_ai_config", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_migrate_script_parses_on_python_312_syntax() -> None:
    source = SCRIPT_PATH.read_text(encoding="utf-8")
    ast.parse(source, filename=str(SCRIPT_PATH), feature_version=(3, 12))


def test_detect_stack_for_known_project_layouts(tmp_path: pathlib.Path) -> None:
    migrate = _load_migrate_module()

    python_repo = tmp_path / "python"
    python_repo.mkdir()
    (python_repo / "pyproject.toml").write_text("[project]\nname='x'\n")
    assert migrate.detect_stack(python_repo) == "python"

    node_repo = tmp_path / "node"
    node_repo.mkdir()
    (node_repo / "package.json").write_text('{"scripts": {"test": "vitest"}}')
    assert migrate.detect_stack(node_repo) == "node"

    android_repo = tmp_path / "android"
    (android_repo / "app").mkdir(parents=True)
    (android_repo / "app" / "build.gradle.kts").write_text("")
    assert migrate.detect_stack(android_repo) == "android"

    web_repo = tmp_path / "web"
    web_repo.mkdir()
    (web_repo / "index.html").write_text("<html></html>")
    assert migrate.detect_stack(web_repo) == "web"


def test_rendered_tasks_are_valid_yaml_for_every_stack() -> None:
    migrate = _load_migrate_module()
    for stack in ("python", "node", "android", "web", "generic"):
        text = migrate.render_deepseek_tasks("demo-repo", "demo-repo", stack)
        loaded = yaml.safe_load(text)
        assert loaded["default_model"] == "deepseek-v4.1-flash"
        assert {"repo-health-audit", "ci-test-triage", "docs-consistency"} <= set(
            loaded["tasks"]
        )


def test_rendered_vscode_tasks_use_stack_runner() -> None:
    migrate = _load_migrate_module()
    python_tasks = migrate.render_vscode_tasks("python")
    node_tasks = migrate.render_vscode_tasks("node")

    python_commands = " ".join(task["command"] for task in python_tasks["tasks"])
    node_commands = " ".join(task["command"] for task in node_tasks["tasks"])
    assert "uv run python" in python_commands
    assert "uv run python" not in node_commands
    assert "python3 .github/scripts/run_deepseek_task.py" in node_commands


def test_migrate_repo_writes_portable_pack(tmp_path: pathlib.Path) -> None:
    migrate = _load_migrate_module()
    target = tmp_path / "termix"
    target.mkdir()
    (target / ".git").mkdir()
    (target / "package.json").write_text(
        json.dumps({"scripts": {"test": "vitest", "lint": "eslint ."}}),
        encoding="utf-8",
    )

    actions = migrate.migrate_repo(REPO_ROOT, target)
    assert any(action.startswith("update .github/agents/") for action in actions)
    assert (target / ".github" / "copilot-instructions.md").is_file()
    assert (target / ".github" / "instructions" / "termix.instructions.md").is_file()
    assert (target / ".github" / "workflows" / "copilot-setup-steps.yml").is_file()
    assert (
        target / ".opencode" / "workflows" / "ai-tools" / "review-diff.ts"
    ).is_file()
    assert (target / ".vscode" / "settings.json").is_file()

    settings = json.loads((target / ".vscode" / "settings.json").read_text())
    assert settings["chat.agentFilesLocations"] == {".github/agents": True}
    tasks = json.loads((target / ".vscode" / "tasks.json").read_text())
    assert any(
        "python3 .github/scripts/run_deepseek_task.py" in t["command"]
        for t in tasks["tasks"]
    )
    instructions = (
        target / ".github" / "instructions" / "termix.instructions.md"
    ).read_text()
    assert "**/*.{ts,tsx,js,jsx,json}" in instructions
