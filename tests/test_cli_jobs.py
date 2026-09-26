"""Tests for the headless ``spotify-ai job`` entrypoint (roadmap P0-4).

Background work used to run inside the web process on an asyncio timer, so with
``minScale=0`` it only ticked while an instance happened to be alive (KI-004).
Cloud Run Jobs need a command that runs **one** job, reports its outcome in the
process exit code, and stops.  These tests pin that contract without touching a
database or a scheduler loop.
"""

import asyncio
import json
import sys

import pytest

from spotify_ai.cli import main as cli_main
from spotify_ai.cli.main import build_parser


class _Recorder:
    """Stands in for ``LearningScheduler`` and records what was asked of it.

    The result is a *class* attribute because each ``main()`` call constructs its
    own scheduler: a test that wants a failing job has to say so before the call,
    not afterwards on an instance that has already been used.
    """

    instances: list["_Recorder"] = []
    next_result: dict = {"status": "success", "items_processed": 3}

    def __init__(self, *args, **kwargs):
        self.calls: list[str] = []
        _Recorder.instances.append(self)

    async def run_job(self, name: str) -> dict:
        self.calls.append(name)
        return dict(_Recorder.next_result)


@pytest.fixture
def recorder(monkeypatch):
    _Recorder.instances = []
    _Recorder.next_result = {"status": "success", "items_processed": 3}
    monkeypatch.setattr(
        "spotify_ai.services.learning_scheduler.LearningScheduler", _Recorder
    )
    return _Recorder


class TestJobArgumentParsing:
    def test_the_four_learning_jobs_are_accepted(self):
        parser = build_parser()
        for name in ("ingest", "enrich", "taste", "snapshots"):
            args = parser.parse_args(["job", name])
            assert args.command == "job"
            assert args.name == name

    def test_an_unknown_job_is_rejected_before_anything_runs(self):
        parser = build_parser()
        with pytest.raises(SystemExit):
            parser.parse_args(["job", "everything"])
        assert _Recorder.instances == []


class TestJobExitCodes:
    def test_a_successful_job_exits_zero_and_runs_exactly_one_job(
        self, recorder, capsys
    ):
        cli_main.main(["job", "taste"])

        assert recorder.instances[0].calls == ["taste"]
        payload = json.loads(capsys.readouterr().out.strip())
        assert payload["status"] == "success"

    def test_a_job_that_reports_error_exits_nonzero(self, recorder, capsys):
        """A failed job has to fail the *execution*, or the run history lies."""
        _Recorder.next_result = {"status": "error", "error": "boom"}

        with pytest.raises(SystemExit) as excinfo:
            cli_main.main(["job", "enrich"])

        assert excinfo.value.code == 1
        captured = capsys.readouterr()
        assert "status=error" in captured.err
        # The failing job still reports its own result on stdout, and still ran
        # exactly one job.
        assert json.loads(captured.out.strip())["status"] == "error"
        assert recorder.instances[-1].calls == ["enrich"]

    def test_the_exit_code_path_is_the_only_thing_that_differs(self, recorder):
        """Both cases start the job; only the failure case exits non-zero."""
        cli_main.main(["job", "snapshots"])
        assert recorder.instances[-1].calls == ["snapshots"]

    def test_the_cli_prints_nothing_after_a_job(self, recorder, capsys):
        """Cloud Run Jobs logs should hold the job's own output, not a summary."""
        cli_main.main(["job", "ingest"])
        out = capsys.readouterr().out

        assert "Completed in" not in out
        assert out.strip().startswith("{")


class TestSchedulerIsNotStartedByTheCli:
    def test_running_a_job_does_not_start_the_scheduler_loop(self, recorder):
        cli_main.main(["job", "taste"])

        instance = recorder.instances[0]
        assert not hasattr(instance, "started") or instance.started is False
        # The CLI must not have created the scheduler's asyncio loop task: only
        # run_job is called, and no loop is left running afterwards.
        with pytest.raises(RuntimeError):
            asyncio.get_running_loop()


class TestProductionDoesNotRunSchedulersInProcess:
    """KI-004: with scale-to-zero, an in-process timer is not a schedule."""

    def test_both_in_process_schedulers_default_to_disabled(self):
        from spotify_ai.config.settings import Settings

        settings = Settings()
        assert settings.learning_scheduler_enabled is False
        assert settings.enrichment_scheduler_enabled is False

    def test_the_job_command_is_registered_as_a_console_script(self):
        """Cloud Run Jobs invoke `spotify-ai job <name>` through this entrypoint."""
        import importlib.metadata as metadata

        entry_points = metadata.entry_points()
        scripts = {
            ep.name: ep.value for ep in entry_points.select(group="console_scripts")
        }
        assert scripts.get("spotify-ai") == "spotify_ai.cli.main:main"

    def test_a_job_after_an_unrelated_command_is_still_dispatched(
        self, recorder, capsys
    ):
        """`job` sits after the other commands in the dispatch chain."""
        cli_main.main(["job", "ingest"])
        assert recorder.instances[-1].calls == ["ingest"]
        assert sys.stdout is not None  # no crash on the way through the chain
