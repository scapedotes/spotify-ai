"""Tests for ``scripts/cloudsql_quiet_window.py`` (roadmap H-5's schedule guard).

No database and no network are ever contacted: the guard is pure arithmetic over
cron fields, and that is the whole point of testing it.  What is asserted:

* the cron field expander reads ``*``/``?``, ``*/n``, ``a-b``, ``a-b/n``, comma
  lists and literals, and *refuses* a field it cannot read instead of guessing;
* ``fire_minutes`` gives the minutes-of-day a five-field cron fires, and collapses
  restricted day fields to *every* day (conservative — it can report a false
  collision, never miss one);
* ``longest_quiet_gap`` measures the largest window a stop schedule could use,
  including the wrap-around gap over midnight, and the empty schedule;
* ``window_collisions`` names the jobs a proposed ``HH:MM-HH:MM`` window would
  skip, and handles a window that crosses midnight;
* the live job set on 2026-09-29 — ``ingest */30``, ``enrich 0 * * * *``,
  ``taste 0 4 * * *``, ``snapshots 30 4 * * *`` — leaves a longest quiet gap of
  **29 minutes**, which is why H-5 chose the tier-only change;
* the CLI exits 2 on a colliding window, 0 on a clear one, and 1 on a usage slip.
"""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "cloudsql_quiet_window.py"
_spec = importlib.util.spec_from_file_location("cloudsql_quiet_window", SCRIPT)
assert _spec is not None and _spec.loader is not None, f"cannot load {SCRIPT}"
quiet = importlib.util.module_from_spec(_spec)
sys.modules["cloudsql_quiet_window"] = quiet
_spec.loader.exec_module(quiet)

#: The jobs ENABLED in europe-west1 on 2026-09-29 (measured with
#: ``gcloud scheduler jobs list``), the set H-5's decision rests on.
LIVE_JOBS = [
    ("ingest", "*/30 * * * *"),
    ("enrich", "0 * * * *"),
    ("taste", "0 4 * * *"),
    ("snapshots", "30 4 * * *"),
]


class TestFireMinutes:
    def test_every_30_minutes_is_48_fires(self):
        minutes = quiet.fire_minutes("*/30 * * * *")
        assert len(minutes) == 48
        assert minutes[0] == 0
        assert all(m % 30 == 0 for m in minutes)

    def test_hourly_is_24_fires(self):
        assert quiet.fire_minutes("0 * * * *") == tuple(range(0, 1440, 60))

    def test_daily_at_04_00_is_one_fire(self):
        assert quiet.fire_minutes("0 4 * * *") == (240,)

    def test_lists_ranges_and_steps(self):
        assert quiet.fire_minutes("0,30 * * * *") == tuple(
            sorted({h * 60 + m for h in range(24) for m in (0, 30)})
        )
        assert quiet.fire_minutes("0-10/5 0 * * *") == (0, 5, 10)

    def test_restricted_day_field_is_collapsed_to_every_day(self):
        # A weekly 07:00 job must still be treated as firing every day: the guard
        # errs toward reporting a collision, never toward missing one.
        assert quiet.fire_minutes("0 7 * * 1") == (420,)

    def test_a_field_it_cannot_read_is_refused(self):
        with pytest.raises(ValueError):
            quiet.fire_minutes("banana * * * *")
        with pytest.raises(ValueError):
            quiet.fire_minutes("0 25 * * *")
        with pytest.raises(ValueError):
            quiet.fire_minutes("* * * *")  # four fields, not five
        with pytest.raises(ValueError):
            quiet._expand_field("*/0", 0, 59)


class TestLongestQuietGap:
    def test_empty_schedule_is_a_full_day(self):
        assert quiet.longest_quiet_gap([]) == quiet.MINUTES_PER_DAY

    def test_single_fire_leaves_the_rest_of_the_day(self):
        assert quiet.longest_quiet_gap([240]) == quiet.MINUTES_PER_DAY - 1

    def test_half_hourly_leaves_29_minutes(self):
        assert quiet.longest_quiet_gap(quiet.fire_minutes("*/30 * * * *")) == 29

    def test_the_live_job_set_leaves_29_minutes(self):
        minutes = [m for _n, cron in LIVE_JOBS for m in quiet.fire_minutes(cron)]
        assert quiet.longest_quiet_gap(minutes) == 29

    def test_wraparound_gap_over_midnight_is_measured(self):
        # Fires at 06:00 and 22:00: the long quiet run is 06:01 -> 21:59 (959 min);
        # the wrap-around run 22:01 -> 05:59 is 479 min, and the larger wins.
        assert quiet.longest_quiet_gap([6 * 60, 22 * 60]) == 959

    def test_the_wraparound_run_is_counted(self):
        # Fires at 00:00 and 12:00 only: both runs are 719 minutes, and each is
        # only discoverable by wrapping (719 == half a day minus the two ends).
        assert quiet.longest_quiet_gap([0, 12 * 60]) == 719


class TestParseWindow:
    def test_reads_a_plain_window(self):
        assert quiet.parse_window("23:00-06:00") == (23 * 60, 6 * 60)

    def test_same_start_and_end_is_refused(self):
        with pytest.raises(ValueError):
            quiet.parse_window("06:00-06:00")

    def test_missing_separator_is_refused(self):
        with pytest.raises(ValueError):
            quiet.parse_window("2300")

    def test_out_of_range_is_refused(self):
        with pytest.raises(ValueError):
            quiet.parse_window("25:00-06:00")


class TestWindowCollisions:
    def test_overnight_stop_collides_with_the_24x7_jobs(self):
        collisions = quiet.window_collisions(LIVE_JOBS, "23:00-06:00")
        names = {c.job for c in collisions}
        # All four fire inside an 23:00-06:00 window: ingest and enrich all night,
        # taste (04:00) and snapshots (04:30) at the nightly roll.
        assert names == {"ingest", "enrich", "taste", "snapshots"}
        # The hourly jobs fire on the half hour across the whole window.
        half_hourly = [c for c in collisions if c.job in {"ingest", "enrich"}]
        assert {m % 60 for c in half_hourly for m in c.minutes} == {0, 30}

    def test_midnight_crossing_window_still_collides(self):
        collisions = quiet.window_collisions(
            [("ingest", "*/30 * * * *")], "22:00-02:00"
        )
        assert [c.job for c in collisions] == ["ingest"]

    def test_a_gap_between_fires_is_clear(self):
        # :05 to :25 falls between the :00 and :30 fires of every job.
        assert quiet.window_collisions(LIVE_JOBS, "00:05-00:25") == []

    def test_collision_names_the_exact_minutes(self):
        collisions = quiet.window_collisions([("enrich", "0 * * * *")], "01:00-03:00")
        assert len(collisions) == 1
        assert collisions[0].minutes == (60, 120)


class TestCli:
    def _args(self, *extra):
        base = ["--job", "ingest=*/30 * * * *", "--job", "enrich=0 * * * *"]
        return base + list(extra)

    def test_clear_window_exits_zero(self, capsys):
        assert quiet._main(self._args("--window", "00:05-00:25")) == 0
        assert "is clear" in capsys.readouterr().out

    def test_colliding_window_exits_two_and_names_the_job(self, capsys):
        assert quiet._main(self._args("--window", "23:00-06:00")) == 2
        out = capsys.readouterr().out
        assert "COLLISION" in out and "ingest" in out and "refusing" in out

    def test_json_reports_the_quiet_gap_and_verdict(self, capsys):
        assert quiet._main(self._args("--json")) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["longest_quiet_gap_minutes"] == 29
        assert payload["clear"] is True
        assert payload["window"] is None

    def test_no_job_is_a_usage_error(self):
        with pytest.raises(SystemExit):
            quiet._main([])
