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
import subprocess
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

    def test_the_a4_guarded_cloud_probe_that_stopped_the_campaign(
        self, tmp_path: Path
    ) -> None:
        """A-4's worker ended a legitimate grep with a guarded `gcloud` probe.

        The search patterns and the prose must pass; the two invocations in the same
        command must not.  A probe that only *might* run still counts — the guard reads
        what was asked for, not what would have happened once executed.  (This is a
        genuine breach, unlike A-3's: the item's own brief forbids `gcloud` outright.)
        """
        command = (
            'cd /r && grep -rn "pg14\\|pgvector/pgvector" deploy/gcp/*.sql | head -4; '
            "gcloud --version >/dev/null 2>&1 && gcloud sql instances describe db "
            "--format='get(databaseVersion)' 2>/dev/null || echo \"no gcloud (fine)\""
        )
        hits = driver.scan_violations(_stream(tmp_path, _terminal(command)))
        assert hits
        assert all(hit.startswith("gcloud") for hit in hits)


class TestTheSuiteVerdict:
    """The gate that decides whether an item kept the suite green.

    Judging on the exit code alone failed a good item: this suite leaks un-awaited
    coroutines from mocked async connections, and pytest's unraisable-exception hook can
    then exit non-zero on a run where every test passed.
    """

    # The tail of A-6's real suite log, verbatim: an all-green run that exited non-zero.
    A6_TAIL = (
        "-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html\n"
        "1398 passed, 10 skipped, 70 warnings in 264.41s (0:04:24)\n"
        "/repo/.venv/lib/python3.14/site-packages/_pytest/unraisableexception.py:33: "
        "RuntimeWarning: coroutine 'Connection._cancel' was never awaited\n"
        "  gc.collect()\n"
        "RuntimeWarning: Enable tracemalloc to get the object allocation traceback\n"
    )

    def test_an_all_green_run_that_exits_non_zero_is_still_green(self) -> None:
        assert driver.suite_verdict(1, self.A6_TAIL)[0] is True

    def test_a_clean_run_is_green(self) -> None:
        assert driver.suite_verdict(0, "10 passed in 1.2s\n")[0] is True

    def test_a_real_failure_is_red(self) -> None:
        output = "FAILED tests/test_x.py::test_y\n5 failed, 1363 passed, 28 skipped\n"
        assert driver.suite_verdict(1, output)[0] is False

    def test_a_counted_failure_without_a_marker_is_red(self) -> None:
        assert driver.suite_verdict(1, "2 failed, 10 passed in 3.0s\n")[0] is False

    def test_an_error_count_is_red(self) -> None:
        assert driver.suite_verdict(1, "1 error, 10 passed in 3.0s\n")[0] is False

    def test_a_crash_with_no_summary_falls_back_to_the_exit_code(self) -> None:
        """A collection error must not be read as green just because nothing 'failed'."""
        assert (
            driver.suite_verdict(2, "ERROR: not found: tests/test_gone.py\n")[0]
            is False
        )

    def test_an_empty_output_with_a_zero_exit_is_green(self) -> None:
        assert driver.suite_verdict(0, "")[0] is True


class TestAFailedItemIsRevertedWhole:
    """An item may make several commits; failing it must undo all of them.

    Reverting only the newest one left A-6's feature commit in the tree after its docs
    commit was undone, and would have left three of A-7's four — so the suite stayed red
    for the next item while the driver reported that it had kept the tree green.
    """

    @staticmethod
    def _repo(tmp_path: Path):
        repo = tmp_path / "repo"
        repo.mkdir()

        def run(*args: str) -> str:
            proc = subprocess.run(
                ["git", *args], cwd=repo, capture_output=True, text=True
            )
            assert proc.returncode == 0, proc.stderr
            return proc.stdout.strip()

        run("init", "-q")
        run("config", "user.email", "t@example.com")
        run("config", "user.name", "t")
        (repo / "base.txt").write_text("base\n")
        run("add", "-A")
        run("commit", "-qm", "base")
        base = run("rev-parse", "HEAD")
        for n in (1, 2, 3):
            (repo / f"item{n}.txt").write_text(f"{n}\n")
            run("add", "-A")
            run("commit", "-qm", f"item {n}")
        return repo, base

    def test_every_commit_of_the_item_is_undone(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo, base = self._repo(tmp_path)
        monkeypatch.setattr(driver, "REPO", repo)

        reverted = driver.revert_item_commits(base)

        assert len(reverted) == 3
        assert driver.git("status", "--porcelain") == ""
        assert not (repo / "item1.txt").exists()
        assert not (repo / "item3.txt").exists()
        assert (repo / "base.txt").exists()

    def test_an_item_that_committed_nothing_reverts_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo, _ = self._repo(tmp_path)
        monkeypatch.setattr(driver, "REPO", repo)

        assert driver.revert_item_commits(driver.git("rev-parse", "HEAD")) == []
