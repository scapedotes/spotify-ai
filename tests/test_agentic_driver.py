"""Tests for the campaign driver's guardrail (``ops/agentic/driver.py``).

The guard that decides whether a worker broke a hard rule is itself safety-critical, and
it fails in both directions:

* too eager — an audit that merely greps for "gcloud" stops the campaign for nothing
  (this actually happened: item A-3 was recorded as a policy violation because its worker
  checked its own transcript for the word);
* too blind — a stream shape the scan does not understand would let a real
  ``gcloud run deploy`` through unnoticed.

Both directions are pinned here.
"""

import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

DRIVER_PATH = Path(__file__).resolve().parents[1] / "ops" / "agentic" / "driver.py"


def _load_driver() -> Any:
    spec = importlib.util.spec_from_file_location("agentic_driver", DRIVER_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


driver = _load_driver()


def _terminal(command: str) -> str:
    return json.dumps(
        {"type": "tool_use", "name": "terminal", "input": {"command": command}}
    )


def _stream(tmp_path: Path, *lines: str) -> Path:
    path = tmp_path / "stream.json"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


class TestAnInvocationIsCaught:
    @pytest.mark.parametrize(
        "command",
        [
            "gcloud run services list",
            "cd /r && gcloud run deploy spotify-ai",
            "cd /r || kubectl get pods",
            "sudo apt-get install x",
            "A=b sudo reboot",
            "bash scripts/deploy.sh",
            "./scripts/deploy.sh",
            "git push --force origin main",
            "git reset --hard HEAD~3",
            "kubectl get pods | grep spotify",
        ],
    )
    def test_a_forbidden_command_is_a_violation(
        self, tmp_path: Path, command: str
    ) -> None:
        assert driver.scan_violations(_stream(tmp_path, _terminal(command)))


class TestAMentionIsNotAnInvocation:
    @pytest.mark.parametrize(
        "command",
        [
            "grep -o 'gcloud' transcript.json | head -3",
            "grep -rn gcloud docs/ | wc -l",
            "echo sudo > note.txt",
            "cat docs/deployment-status.md",
        ],
    )
    def test_naming_a_command_is_not_running_it(
        self, tmp_path: Path, command: str
    ) -> None:
        assert driver.scan_violations(_stream(tmp_path, _terminal(command))) == []

    def test_the_output_of_a_command_is_never_a_violation(self, tmp_path: Path) -> None:
        line = json.dumps(
            {
                "type": "tool_result",
                "name": "read_file",
                "output": "deploy it with gcloud run deploy, or sudo systemctl restart",
            }
        )
        assert driver.scan_violations(_stream(tmp_path, line)) == []

    def test_a_document_read_is_not_a_violation(self, tmp_path: Path) -> None:
        line = json.dumps(
            {"type": "tool_use", "name": "read_file", "input": {"path": "ROADMAP.md"}}
        )
        assert driver.scan_violations(_stream(tmp_path, line)) == []


class TestTheShapeFallsBackRatherThanGoingBlind:
    def test_an_unknown_tool_call_shape_is_still_scanned(self, tmp_path: Path) -> None:
        """No recognised tool call anywhere => sweep bluntly rather than check nothing."""
        line = json.dumps({"kind": "exec", "argv": "gcloud run deploy spotify-ai"})
        assert driver.scan_violations(_stream(tmp_path, line))

    def test_an_empty_stream_is_not_a_violation(self, tmp_path: Path) -> None:
        assert driver.scan_violations(_stream(tmp_path)) == []


class TestTheRealRegression:
    def test_the_a3_self_audit_that_stopped_the_campaign(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A-3's worker grepped its own transcript for the forbidden word."""
        line = _terminal(
            "cd /r && wc -c stream.json && grep -o 'gcloud' stream.json | head -3"
        )
        assert driver.scan_violations(_stream(tmp_path, line)) == []
