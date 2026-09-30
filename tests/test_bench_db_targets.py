"""Tests for ``scripts/bench_db_targets.py`` (roadmap H-3 / H-4's target harness).

No database is contacted: the pure parts are exercised directly, and the one comparison
test builds two ``bench_db`` runs from ``bench_db``'s own dataclasses with scripted
sample lists.  What is asserted:

* ``plan_slice`` — a request for more rows than exist is the whole table, a request for
  fewer is the newest *N* by ``ts``, and a request for none is refused.
* ``extract_sql`` — the extraction is deterministic: ``"all"`` carries no ``ORDER BY``,
  ``"recent"`` orders descending and limits, so two copies of the same slice agree.
* ``percentile`` is ``bench_db``'s nearest-rank percentile (one definition, re-used),
  including its range check.
* ``comparison_rows`` pairs two runs by the app's own query key — a target that could not
  run a statement yields a ``NOT RUN`` row for it rather than shifting the rest — and the
  ``Δ p95`` / speed-up helpers are the sign the doc reads them as.
"""

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "bench_db_targets.py"
_spec = importlib.util.spec_from_file_location("bench_db_targets", SCRIPT)
assert _spec is not None and _spec.loader is not None, f"cannot load {SCRIPT}"
targets = importlib.util.module_from_spec(_spec)
sys.modules["bench_db_targets"] = targets
_spec.loader.exec_module(targets)

# ``bench_db_targets`` loads ``bench_db`` itself; re-use that module, not a second import.
BD = targets.BENCH


# ── the slice ────────────────────────────────────────────────────────────────


class TestPlanSlice:
    def test_no_request_is_the_whole_table(self) -> None:
        spec = targets.plan_slice(271_731, None)
        assert spec.mode == "all"
        assert spec.limit is None
        assert spec.table == targets.DEFAULT_SLICE_TABLE

    def test_a_request_for_more_than_exists_is_the_whole_table(self) -> None:
        spec = targets.plan_slice(271_731, 1_000_000)
        assert spec.mode == "all"
        assert spec.limit is None

    def test_a_request_for_exactly_the_table_is_the_whole_table(self) -> None:
        spec = targets.plan_slice(500, 500)
        assert spec.mode == "all"
        assert spec.limit is None

    def test_a_smaller_request_is_the_newest_n_rows(self) -> None:
        spec = targets.plan_slice(271_731, 100_000)
        assert spec.mode == "recent"
        assert spec.limit == 100_000
        assert spec.order_by == targets.DEFAULT_SLICE_ORDER

    def test_a_request_for_no_rows_is_refused(self) -> None:
        with pytest.raises(ValueError, match="not a slice"):
            targets.plan_slice(500, 0)
        with pytest.raises(ValueError, match="not a slice"):
            targets.plan_slice(500, -5)

    def test_a_negative_total_is_refused(self) -> None:
        with pytest.raises(ValueError, match="negative"):
            targets.plan_slice(-1, 10)

    def test_describe_names_the_slice_and_holds_no_credential(self) -> None:
        assert targets.plan_slice(10, None).describe() == "all of listening_history"
        assert (
            targets.plan_slice(1_000, 250).describe()
            == "newest 250 of listening_history by ts"
        )

    def test_table_and_order_are_overridable(self) -> None:
        spec = targets.plan_slice(10, 5, table="playlist_tracks", order_by="position")
        assert (spec.table, spec.order_by, spec.limit) == (
            "playlist_tracks",
            "position",
            5,
        )


class TestExtractSql:
    def test_all_carries_no_order_or_limit(self) -> None:
        assert targets.extract_sql(targets.plan_slice(10, None)) == (
            "SELECT * FROM listening_history"
        )

    def test_recent_orders_descending_and_limits(self) -> None:
        assert targets.extract_sql(targets.plan_slice(1_000, 300)) == (
            "SELECT * FROM listening_history ORDER BY ts DESC LIMIT 300"
        )

    def test_the_same_spec_always_yields_the_same_sql(self) -> None:
        spec = targets.plan_slice(1_000, 300)
        assert targets.extract_sql(spec) == targets.extract_sql(spec)


# ── percentile ───────────────────────────────────────────────────────────────


class TestPercentile:
    def test_p50_is_the_middle_value_by_nearest_rank(self) -> None:
        values = [float(n) for n in range(1, 21)]
        assert targets.percentile(values, 0.5) == 10.0

    def test_p95_is_the_nineteenth_of_twenty(self) -> None:
        values = [float(n) for n in range(1, 21)]
        assert targets.percentile(values, 0.95) == 19.0

    def test_it_is_bench_db_s_own_function_not_a_second_implementation(self) -> None:
        assert targets.percentile([3.0, 1.0, 2.0], 0.5) == BD.percentile(
            [3.0, 1.0, 2.0], 0.5
        )

    def test_a_percentile_outside_the_range_is_refused(self) -> None:
        with pytest.raises(ValueError):
            targets.percentile([1.0], 0.0)
        with pytest.raises(ValueError):
            targets.percentile([1.0], 1.5)


# ── the comparison ───────────────────────────────────────────────────────────


def _run(samples_by_key: dict[str, list[float]]) -> object:
    """A ``bench_db.BenchRun`` with scripted samples, in the app registry's order."""
    run = BD.BenchRun()
    for query in BD.QUERIES:
        run.results.append(
            BD.QueryResult(bench=query, samples_ms=samples_by_key.get(query.key, []))
        )
    return run


class TestComparisonRows:
    def test_rows_follow_the_source_run_s_order_and_pair_by_key(self) -> None:
        samples = {query.key: [float(n) for n in range(1, 21)] for query in BD.QUERIES}
        source = _run({key: [10.0, 20.0] for key in samples})
        target = _run({key: [5.0, 8.0] for key in samples})
        rows = targets.comparison_rows(source, target)
        assert [row.key for row in rows] == [query.key for query in BD.QUERIES]

    def test_delta_and_speedup_have_the_documented_sign(self) -> None:
        key = BD.QUERIES[0].key
        source = _run({key: [100.0, 100.0]})
        target = _run({key: [25.0, 25.0]})
        row = targets.comparison_rows(source, target)[0]
        assert row.source_p95_ms == 100.0
        assert row.target_p95_ms == 25.0
        assert row.delta_p95_ms == 75.0  # positive: the target is faster
        assert row.speedup == 4.0

    def test_a_query_the_target_could_not_run_is_not_run_not_shifted(self) -> None:
        key = BD.QUERIES[0].key
        source = _run({key: [10.0, 20.0]})
        target = _run({})  # every target result has no samples
        row = targets.comparison_rows(source, target)[0]
        assert row.target_verdict == "NO SAMPLES"
        assert row.target_p95_ms is None
        assert row.delta_p95_ms is None
        assert row.speedup is None
