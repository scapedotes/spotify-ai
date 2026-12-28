"""Validation and unit tests for the configured DeepSeek task suite."""

import importlib.util
import io
import json
import pathlib
from unittest.mock import MagicMock, patch

import pytest
import yaml

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
CONFIG_PATH = REPO_ROOT / ".github" / "deepseek-tasks.yml"
RUNNER_PATH = REPO_ROOT / ".github" / "scripts" / "run_deepseek_task.py"
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "deepseek-task.yml"
VSCODE_TASKS_PATH = REPO_ROOT / ".vscode" / "tasks.json"
PROMPT_PATH = REPO_ROOT / ".github" / "prompts" / "deepseek-task.prompt.md"


def _load_runner_module():
    spec = importlib.util.spec_from_file_location("run_deepseek_task", RUNNER_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_deepseek_tasks_registry_schema() -> None:
    runner = _load_runner_module()
    registry = runner.load_task_registry(CONFIG_PATH)

    assert registry["default_model"] == "deepseek-v4.1-flash"
    expected_tasks = {
        "repo-health-audit",
        "spotify-health-audit",
        "analytics-query-review",
        "ui-chat-review",
        "ci-test-triage",
        "docs-consistency",
        "cleaner-pass",
    }
    assert set(registry["tasks"].keys()) == expected_tasks
    for name, task in registry["tasks"].items():
        assert task["description"].strip(), f"{name} missing description"
        assert task["prompt"].strip(), f"{name} missing prompt"
        assert isinstance(task["paths"], list) and task["paths"], (
            f"{name} missing paths"
        )


def test_deepseek_task_workflow_security_and_structure() -> None:
    if not WORKFLOW_PATH.exists():
        pytest.skip("deepseek-task.yml pruned by Roadmap v6 P5.4")
    raw_text = WORKFLOW_PATH.read_text(encoding="utf-8")
    workflow = yaml.safe_load(raw_text)

    assert workflow["name"] == "DeepSeek Configured Task"
    on_block = workflow.get("on", workflow.get(True))
    assert isinstance(on_block, dict)
    assert "workflow_dispatch" in on_block
    assert "issue_comment" in on_block
    assert "schedule" in on_block

    concurrency_group = workflow["concurrency"]["group"]
    assert "github.event_name" in concurrency_group

    job = workflow["jobs"]["run-deepseek-task"]
    assert "author_association" in job["if"]
    assert 'OPENCODE_PROXY_HOST: "127.0.0.1"' in raw_text
    assert "set -euo pipefail" in raw_text
    assert "ghp_" not in raw_text


def test_vscode_tasks_json_valid_and_secret_free() -> None:
    raw_text = VSCODE_TASKS_PATH.read_text(encoding="utf-8")
    data = json.loads(raw_text)

    assert data["version"] == "2.0.0"
    labels = {task["label"] for task in data["tasks"]}
    assert "DeepSeek: Spotify Health Audit" in labels
    assert "DeepSeek: Custom Task Prompt" in labels
    assert "DeepSeek: Dry-Run Validate Config" in labels
    assert "sk-" not in raw_text
    assert "ghp_" not in raw_text


def test_deepseek_prompt_actor_frontmatter() -> None:
    text = PROMPT_PATH.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    frontmatter = yaml.safe_load(text.split("---\n", 2)[1])
    assert frontmatter["name"] == "deepseek-task"
    assert frontmatter["description"].strip()
    assert frontmatter["agent"] == "hermes-bridge"


def test_collect_context_excludes_sensitive_files(tmp_path: pathlib.Path) -> None:
    runner = _load_runner_module()
    (tmp_path / ".env").write_text("SECRET_KEY=do_not_leak\n", encoding="utf-8")
    (tmp_path / ".env.example").write_text("SECRET_KEY=placeholder\n", encoding="utf-8")
    (tmp_path / "app.py").write_text("print('hello')\n", encoding="utf-8")
    (tmp_path / "private.key").write_text("PRIVATE KEY\n", encoding="utf-8")

    context, included = runner.collect_context(
        tmp_path,
        [".env", ".env.example", "app.py", "private.key"],
        max_chars=10000,
    )

    assert included == [".env.example", "app.py"]
    assert "do_not_leak" not in context
    assert "PRIVATE KEY" not in context
    assert "print('hello')" in context


def test_build_chat_payload_for_configured_and_custom_tasks() -> None:
    runner = _load_runner_module()
    registry = runner.load_task_registry(CONFIG_PATH)

    payload, included = runner.build_chat_payload(
        registry=registry,
        task_name="spotify-health-audit",
        repo_root=REPO_ROOT,
        custom_prompt="Focus on startup latency.",
    )
    assert payload["model"] == "deepseek-v4.1-flash"
    assert len(payload["messages"]) == 2
    assert "Focus on startup latency." in payload["messages"][1]["content"]
    assert "src/spotify_ai/api/main.py" in included

    custom_payload, _ = runner.build_chat_payload(
        registry=registry,
        task_name="custom",
        repo_root=REPO_ROOT,
        custom_prompt="Inspect pyproject.toml dependencies.",
    )
    assert (
        "Inspect pyproject.toml dependencies."
        in custom_payload["messages"][1]["content"]
    )

    with pytest.raises(ValueError, match="--prompt is required"):
        runner.build_chat_payload(
            registry=registry,
            task_name="custom",
            repo_root=REPO_ROOT,
        )


def test_cli_list_and_dry_run(capsys: pytest.CaptureFixture[str]) -> None:
    runner = _load_runner_module()

    exit_code = runner.main(["--repo-root", str(REPO_ROOT), "--list", "--json"])
    assert exit_code == 0
    listed = json.loads(capsys.readouterr().out)
    assert any(item["name"] == "spotify-health-audit" for item in listed)

    exit_code = runner.main(
        [
            "--repo-root",
            str(REPO_ROOT),
            "--task",
            "spotify-health-audit",
            "--dry-run",
        ]
    )
    assert exit_code == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["task"] == "spotify-health-audit"
    assert preview["model"] == "deepseek-v4.1-flash"
    assert preview["included_files"]


def test_invoke_chat_completion_mocked_http() -> None:
    runner = _load_runner_module()
    fake_body = json.dumps(
        {
            "choices": [{"message": {"content": "Audit OK"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
        }
    ).encode("utf-8")

    mock_resp = MagicMock()
    mock_resp.read.return_value = fake_body
    mock_resp.__enter__.return_value = mock_resp
    mock_resp.__exit__.return_value = False

    with patch.object(
        runner.urllib.request, "urlopen", return_value=mock_resp
    ) as mock_open:
        response = runner.invoke_chat_completion(
            base_url="http://127.0.0.1:4141/v1",
            payload={"model": "deepseek-v4.1-flash", "messages": []},
            api_key="test-token",
        )
        assert runner.extract_response_content(response) == "Audit OK"
        req = mock_open.call_args.args[0]
        assert req.full_url == "http://127.0.0.1:4141/v1/chat/completions"
        assert req.get_header("Authorization") == "Bearer test-token"


def test_extract_response_content_rejects_empty() -> None:
    runner = _load_runner_module()
    with pytest.raises(ValueError, match="no choices"):
        runner.extract_response_content({"choices": []})
    with pytest.raises(ValueError, match="empty"):
        runner.extract_response_content({"choices": [{"message": {"content": "   "}}]})
    with pytest.raises(ValueError, match="empty"):
        runner.extract_response_content({"choices": [{"message": {"content": None}}]})
    assert (
        runner.extract_response_content(
            {
                "choices": [
                    {
                        "message": {
                            "content": None,
                            "reasoning_content": "Reasoning fallback summary",
                        }
                    }
                ]
            }
        )
        == "Reasoning fallback summary"
    )


def test_runner_cli_writes_output_file(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = _load_runner_module()
    out_file = tmp_path / "report.md"
    fake_response = {
        "choices": [{"message": {"content": "### Critical\nNone found."}}],
        "usage": {"prompt_tokens": 25, "completion_tokens": 6, "total_tokens": 31},
    }
    with patch.object(runner, "invoke_chat_completion", return_value=fake_response):
        exit_code = runner.main(
            [
                "--repo-root",
                str(REPO_ROOT),
                "--task",
                "docs-consistency",
                "--output",
                str(out_file),
            ]
        )
    assert exit_code == 0
    captured = capsys.readouterr().out
    assert "docs-consistency" in captured
    assert out_file.is_file()
    assert "### Critical" in out_file.read_text(encoding="utf-8")
    assert isinstance(io.StringIO(captured), io.StringIO)
