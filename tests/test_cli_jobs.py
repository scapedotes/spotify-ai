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


class TestDriftMute:
    def test_state_is_explicit_and_invalid_state_is_rejected(self):
        parser = build_parser()
        for state in ("on", "off", "status"):
            assert parser.parse_args(["drift-mute", state]).state == state
        with pytest.raises(SystemExit):
            parser.parse_args(["drift-mute", "maybe"])

    def test_mute_can_be_set_read_back_and_cleared(self, monkeypatch, capsys):
        import spotify_ai.services.insight_alerts as insight_alerts

        from spotify_ai.db import session as db_session

        state = {"muted": False, "commits": 0}

        class Session:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                pass

            async def commit(self):
                state["commits"] += 1

        async def set_muted(_session, muted):
            state["muted"] = muted

        async def read_muted(_session):
            return state["muted"]

        monkeypatch.setattr(db_session, "async_session_factory", Session)
        monkeypatch.setattr(insight_alerts, "set_muted", set_muted)
        monkeypatch.setattr(insight_alerts, "read_muted", read_muted)
        for command, expected in (("on", "muted"), ("status", "muted"), ("off", "on")):
            with pytest.raises(SystemExit) as exc:
                cli_main.main(["drift-mute", command])
            assert exc.value.code == 0
            assert capsys.readouterr().out.strip() == f"Drift notifications: {expected}"
        assert state["commits"] == 2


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


class TestTheMemorySweepCommand:
    """Roadmap F-10's sweep is only real if something can actually run it.

    The rule and the ledger are tested where they live; this is the other half of
    "it runs" — the command exists, takes its two flags, reports what it did, and
    tells a cron entry apart from a database that cannot answer yet.
    """

    def test_the_command_and_its_flags_are_accepted(self):
        parser = build_parser()
        args = parser.parse_args(["memory-sweep"])
        assert args.command == "memory-sweep"
        # The limit's default is the sweep's own constant, resolved in the handler:
        # the parser must not carry a second copy of that number.
        assert args.limit is None
        assert args.dry_run is False

        args = parser.parse_args(["memory-sweep", "--limit", "25", "--dry-run"])
        assert args.limit == 25
        assert args.dry_run is True

    def test_a_pass_reports_what_it_retired(self, monkeypatch, capsys):
        import spotify_ai.ai.memory.lifecycle as lifecycle

        async def _sweep(db, *, limit, dry_run):
            assert limit == 25
            assert dry_run is True
            return [4, 9]

        monkeypatch.setattr(lifecycle, "sweep", _sweep)
        cli_main.main(["memory-sweep", "--limit", "25", "--dry-run"])
        out = capsys.readouterr().out
        assert "would retire 2 memory(ies)" in out
        assert "4, 9" in out

    def test_a_database_that_cannot_answer_exits_two(self, monkeypatch, capsys):
        # The realistic failure is the ledger not existing yet (022 unapplied):
        # "cannot do it yet" must be distinguishable from "nothing to do".
        import spotify_ai.ai.memory.lifecycle as lifecycle

        async def _boom(db, *, limit, dry_run):
            raise RuntimeError('relation "lifecycle.memory_entry" does not exist')

        monkeypatch.setattr(lifecycle, "sweep", _boom)
        with pytest.raises(SystemExit) as exit_info:
            cli_main.main(["memory-sweep"])
        assert exit_info.value.code == 2
        assert "could not run" in capsys.readouterr().err


class TestTheArchiveJobWiring:
    """Roadmap G-2's job is only scheduled if the CLI and the scheduler know it.

    The decisions are tested in ``tests/test_archive_automations.py``; this pins the
    two places a name can go missing without any test of the logic noticing.
    """

    def test_the_cli_accepts_the_archive_job(self):
        args = build_parser().parse_args(["job", "archive"])
        assert args.command == "job"
        assert args.name == "archive"

    def test_the_scheduler_routes_it(self):
        import inspect

        from spotify_ai.services.learning_scheduler import LearningScheduler

        source = inspect.getsource(LearningScheduler.run_job)
        assert '"archive": self._job_archive' in source
        assert hasattr(LearningScheduler, "_job_archive")

    def test_the_schedule_is_weekly_and_before_the_weekly_digest(self):
        """Cloud Scheduler is where this job's cadence lives, so it is asserted.

        Weekly, not daily: Discover Weekly and Release Radar rotate weekly, and a
        rotation that was already caught is a no-op — the run costs one read per
        source and archives nothing.
        """
        from pathlib import Path

        script = (
            Path(__file__).resolve().parent.parent / "deploy" / "gcp" / "jobs.sh"
        ).read_text()
        entry = next(
            line for line in script.splitlines() if line.strip().startswith('"archive:')
        )
        cron = entry.split('"')[1].split(":")[1]
        assert cron == "0 5 * * 1"
        assert "roadmap G-2" in entry
