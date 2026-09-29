"""I-3 · the offline suite's 5-minute budget, as a check rather than a memory.

``scripts/offline_suite_budget.py`` is the harness the roadmap's third I-3
criterion needs: *"the offline suite stays under 5 minutes"* has to be a thing
something measures, not a sentence in a document.  These tests pin the parts
that can silently rot —

* the selection really is the offline one (the four ignores the campaign driver
  uses; a typo there would silently *narrow* what is measured), and
* the verdict distinguishes the three real outcomes (green inside budget, green
  over budget, red) instead of collapsing them into one non-zero code.

The last test runs the script for real against one fast module, so the wiring
(argument parsing → subprocess → summary line → exit code) is exercised end to
end and not just unit-mocked.
"""

import subprocess
import sys
from pathlib import Path

import pytest

from scripts.offline_suite_budget import (
    DEFAULT_BUDGET_S,
    DEFAULT_COV_TARGET,
    OFFLINE_IGNORES,
    RECORDED_NO_OP_IGNORES,
    build_command,
    main,
    parse_summary,
    within_budget,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


class _Completed:
    """The bit of ``subprocess.CompletedProcess`` the script actually uses."""

    def __init__(self, stdout: str, returncode: int = 0) -> None:
        self.stdout = stdout
        self.stderr = ""
        self.returncode = returncode


def _runner(stdout: str, returncode: int = 0):
    """A ``subprocess.run`` stand-in that records the command it was given."""

    class _Runner:
        def __init__(self) -> None:
            self.commands: list[list[str]] = []

        def __call__(self, command, **_kwargs) -> _Completed:
            self.commands.append(list(command))
            return _Completed(stdout, returncode)

    return _Runner()


# ---------------------------------------------------------------------------
# The selection
# ---------------------------------------------------------------------------


class TestTheSelectionIsTheOfflineSuite:
    def test_it_ignores_the_browser_suites_by_default(self) -> None:
        command = build_command()
        for ignore in OFFLINE_IGNORES:
            assert ignore in command, f"{ignore} is not passed to pytest"
        assert "--ignore=tests/e2e" in command
        # No positional paths: the whole offline selection, not a sample of it.
        assert not [arg for arg in command if arg.startswith("tests/")]

    def test_every_ignored_path_is_real_or_a_recorded_no_op(self) -> None:
        """An ``--ignore`` for a path that is not there is a silent no-op.

        Three of the four entries the brief and the campaign driver name point at
        ``tests/<name>_playwright.py``, while those modules actually live under
        ``tests/e2e`` — already ignored by the first entry.  This proves each such
        entry is *redundant* (the file it means exists, under an ignored
        directory) rather than a hole: a new ``--ignore`` for a path nobody has
        fails here.
        """
        for ignore in OFFLINE_IGNORES:
            target = ignore.split("=", 1)[1]
            if (REPO_ROOT / target).exists():
                continue
            assert target in RECORDED_NO_OP_IGNORES, (
                f"{target!r} does not exist and is not a recorded no-op, so the "
                "budget would measure a different suite than the one it names"
            )
            meant = REPO_ROOT / "tests" / "e2e" / Path(target).name
            assert meant.exists(), f"{target!r} means {meant}, which is not there"

    def test_the_browser_suite_is_really_ignored(self) -> None:
        assert (REPO_ROOT / "tests" / "e2e").is_dir()
        assert "--ignore=tests/e2e" in OFFLINE_IGNORES

    def test_explicit_paths_replace_the_selection(self) -> None:
        command = build_command(paths=("tests/test_queries_property.py",))
        assert "tests/test_queries_property.py" in command
        assert not [arg for arg in command if arg.startswith("--ignore=")]

    def test_coverage_is_only_measured_when_a_floor_is_asked_for(self) -> None:
        assert "--cov=spotify_ai" not in build_command()
        covered = build_command(cov_target=DEFAULT_COV_TARGET)
        assert "--cov=spotify_ai" in covered
        assert f"--cov-fail-under={DEFAULT_COV_TARGET:g}" in covered


# ---------------------------------------------------------------------------
# Reading pytest's own line
# ---------------------------------------------------------------------------


class TestTheSummaryIsReadFromPytestsLine:
    def test_a_green_run(self) -> None:
        summary = parse_summary("1785 passed, 13 skipped in 254.31s\n")
        assert (summary.passed, summary.skipped, summary.failed) == (1785, 13, 0)
        assert summary.reported_seconds == 254.31
        assert summary.green

    def test_a_red_run_keeps_its_counts(self) -> None:
        summary = parse_summary(
            "1 failed, 1783 passed, 13 skipped in 260.00s\n"
            "=== short test summary info ===\n"
            "FAILED tests/test_x.py::test_y\n"
        )
        assert (summary.failed, summary.passed) == (1, 1783)
        assert not summary.green

    def test_an_empty_run_is_not_green_by_accident(self) -> None:
        nothing_ran = parse_summary("no tests ran in 0.01s\n")
        assert nothing_ran.passed == 0
        assert not nothing_ran.green, (
            "a selection that collected nothing must not read as a green suite"
        )
        # Unparseable output is the same story: no evidence of a green run.
        assert not parse_summary("").green

    def test_errors_count_as_not_green(self) -> None:
        assert not parse_summary("3 errors in 1.00s\n").green


# ---------------------------------------------------------------------------
# The verdict
# ---------------------------------------------------------------------------


class TestTheVerdict:
    def test_the_budget_is_inclusive(self) -> None:
        assert within_budget(299.9, DEFAULT_BUDGET_S)
        assert within_budget(DEFAULT_BUDGET_S, DEFAULT_BUDGET_S)
        assert not within_budget(DEFAULT_BUDGET_S + 0.1, DEFAULT_BUDGET_S)

    def test_green_and_inside_the_budget_is_zero(self, capsys) -> None:
        runner = _runner("1772 passed, 13 skipped in 240.00s\n")
        assert main(["--budget", "300"], runner=runner) == 0
        printed = capsys.readouterr().out
        assert "offline suite: 1772 passed, 13 skipped, 0 failed, 0 errors" in printed
        assert "within budget" in printed
        assert "tests/test_queries_property.py" not in runner.commands[0]

    def test_green_but_over_the_budget_is_two(self, capsys) -> None:
        runner = _runner("1772 passed, 13 skipped in 240.00s\n")
        assert main(["--budget", "-1"], runner=runner) == 2
        assert "OVER BUDGET" in capsys.readouterr().out

    def test_red_is_one_even_inside_the_budget(self, capsys) -> None:
        runner = _runner("1 failed, 1771 passed in 10.00s\n", returncode=1)
        assert main(["--budget", "300"], runner=runner) == 1
        assert "FAILED" in capsys.readouterr().out

    def test_the_floor_travels_into_the_pytest_command(self) -> None:
        runner = _runner("1772 passed in 240.00s\n")
        assert main(["--budget", "300", "--cov-target", "65"], runner=runner) == 0
        assert "--cov-fail-under=65" in runner.commands[0]


# ---------------------------------------------------------------------------
# End to end
# ---------------------------------------------------------------------------


@pytest.mark.timeout(180)
def test_it_runs_a_real_subset_and_stays_inside_a_generous_budget() -> None:
    """The whole path — parse args, spawn pytest, read the line, exit 0."""
    completed = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "offline_suite_budget.py"),
            "--paths",
            "tests/test_queries_property.py",
            "--budget",
            "120",
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "within budget" in completed.stdout
    assert "errors" in completed.stdout
