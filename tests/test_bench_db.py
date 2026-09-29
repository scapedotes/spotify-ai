"""Tests for ``scripts/bench_db.py`` (roadmap H-2).

No database is ever contacted: the benchmark runs against a fake engine that records
the statements it was asked to execute and returns scripted rows, and every duration
comes from a scripted timer.  What is asserted:

* The registry really is the top ten — ten unique keys, every one carrying the page it
  belongs to, a target and a note saying where the target came from — and every
  statement is the application's own SQL, built by its own builder.
* p50/p95 are nearest-rank percentiles of *measured* samples, not interpolations.
* The run takes ``--warmup`` discarded executions plus ``--iterations`` measured ones
  per query, on one connection, and a query that raises is reported without hiding the
  other nine.
* The round-trip **floor** is measured and printed beside the table.
* The output is the pasteable block (header, ten-row table, per-page Σ p95) and the
  verdict gate is real: a missed p95 exits non-zero, ``--no-fail-on-breach`` does not.
* ``--seed`` is off by default and, when asked, loads **A-4's committed fixture**
  through **A-4's own loader**, pointed at the run's engine.
* A DSN password never reaches stdout, and an unreachable target exits 2 without
  pretending to have measured anything.
"""

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "bench_db.py"
_spec = importlib.util.spec_from_file_location("bench_db", SCRIPT)
assert _spec is not None and _spec.loader is not None, f"cannot load {SCRIPT}"
bench_db = importlib.util.module_from_spec(_spec)
sys.modules["bench_db"] = bench_db
_spec.loader.exec_module(bench_db)

FIRST_KEY = bench_db.QUERIES[0].key
SEARCH_KEY = "explore.search_catalog"


# ── a scripted engine ────────────────────────────────────────────────────────


class FakeResult:
    def __init__(self, rows: list[Any], scalar: Any = None) -> None:
        self._rows = rows
        self._scalar = scalar

    def fetchall(self) -> list[Any]:
        return self._rows

    def scalar(self) -> Any:
        return self._scalar


class FakeConnection:
    """Answers whatever SQL it is handed with a documented, scripted value."""

    def __init__(self, failing: tuple[str, ...] = ()) -> None:
        self.statements: list[str] = []
        self.failing = failing

    def execute(self, statement: Any, params: Any = None) -> FakeResult:
        sql = str(statement)
        self.statements.append(sql)
        if any(marker in sql for marker in self.failing):
            raise RuntimeError("relation does not exist")
        if sql.strip() == "SELECT 1":
            return FakeResult([], scalar=1)
        if sql.strip() == "SELECT version()":
            return FakeResult([], scalar="PostgreSQL 17.11 on x86_64-pc-linux-gnu")
        if "extversion FROM pg_extension" in sql:
            return FakeResult([], scalar="0.8.5")
        if "max(ts) FROM listening_history" in sql:
            return FakeResult([], scalar="2026-09-27 20:32:46+00:00")
        if sql.startswith("SELECT count(*)"):
            table = sql.split("FROM")[1].strip()
            return FakeResult([], scalar={"listening_history": 271_629}.get(table, 42))
        return FakeResult([{"row": 1}, {"row": 2}])

    def close(self) -> None:
        return None


def _ctx(conn: FakeConnection) -> Any:
    class _Ctx:
        def __enter__(self) -> FakeConnection:
            return conn

        def __exit__(self, *exc: Any) -> None:
            return None

    return _Ctx()


class FakeEngine:
    def __init__(
        self, conn: FakeConnection | None = None, error: Exception | None = None
    ) -> None:
        self.conn = conn if conn is not None else FakeConnection()
        self.error = error
        self.connects = 0

    def connect(self) -> Any:
        self.connects += 1
        if self.error is not None:
            raise self.error
        return _ctx(self.conn)


class FakeTimer:
    """Scripted durations, in milliseconds, cycled — one timed span per two calls."""

    def __init__(self, durations_ms: list[float]) -> None:
        self._durations_us = [int(round(value * 1000)) for value in durations_ms]
        self._calls = 0
        self._now_us = 0

    def __call__(self) -> float:
        span = self._calls // 2
        if self._calls % 2 == 0:
            self._calls += 1
            return self._now_us / 1_000_000.0
        # integer microseconds internally, so a scripted duration comes back exactly
        self._now_us += self._durations_us[span % len(self._durations_us)]
        self._calls += 1
        return self._now_us / 1_000_000.0


# ── the registry ─────────────────────────────────────────────────────────────


class TestRegistry:
    def test_it_is_the_top_ten(self) -> None:
        assert len(bench_db.QUERIES) == 10
        assert len({query.key for query in bench_db.QUERIES}) == 10

    def test_every_row_names_its_page_target_and_provenance(self) -> None:
        for query in bench_db.QUERIES:
            assert query.key.strip(), query
            assert query.page.strip().startswith("/"), query.key
            assert query.target_p95_ms > 0, query.key
            assert query.note.strip(), (
                f"{query.key} has no note saying where the target came from"
            )

    def test_every_statement_is_the_applications_own_sql(self) -> None:
        """Each row must compile to a statement against the app's own tables."""
        for query in bench_db.QUERIES:
            sql = str(query.statement())
            assert sql.strip(), query.key
            assert any(
                marker in sql
                for marker in (
                    "listening_history",
                    "daily_listening",
                    "hourly_patterns",
                    "platform_usage",
                    "artists",
                    "tracks",
                    "albums",
                    "user_playlists",
                )
            ), query.key

    def test_targets_are_above_the_measured_floor_band(self) -> None:
        """A target under 200 ms is a target on the proxy, not on the query.

        The 0.25 s histogram band is deliberately unused: on this path the round-trip
        floor's p95 alone reaches ~250 ms, so a smaller target would fail every query
        for the network's reasons.  200 ms is kept for the search row only because it
        is *E-9's own stated budget*, quoted from that item rather than chosen here.
        """
        assert bench_db.QUERIES[-1].key == SEARCH_KEY
        assert bench_db.QUERIES[-1].target_p95_ms == 200.0
        for query in bench_db.QUERIES[:-1]:
            assert query.target_p95_ms >= 250.0, query.key

    def test_the_registry_covers_both_heavy_pages_and_search(self) -> None:
        pages = {query.page for query in bench_db.QUERIES}
        assert "/ (dashboard)" in pages
        assert any(page.startswith("/insights") for page in pages)
        assert any(page.startswith("/explore") for page in pages)

    def test_the_script_avoids_the_repositorys_banned_constructs(self) -> None:
        source = SCRIPT.read_text()
        assert "from __future__ import annotations" not in source
        assert "type: ignore" not in source


# ── percentiles ──────────────────────────────────────────────────────────────


class TestPercentile:
    def test_nearest_rank_of_a_known_sequence(self) -> None:
        values = [float(n) for n in range(1, 101)]
        assert bench_db.percentile(values, 0.5) == 50.0
        assert bench_db.percentile(values, 0.95) == 95.0
        assert bench_db.percentile(values, 1.0) == 100.0
        assert bench_db.percentile(values, 0.01) == 1.0

    def test_a_single_sample_is_its_own_percentile(self) -> None:
        assert bench_db.percentile([7.5], 0.5) == 7.5
        assert bench_db.percentile([7.5], 0.95) == 7.5

    def test_samples_are_not_interpolated(self) -> None:
        """p95 of nine samples must be one of the samples, never a mean of two."""
        samples = [10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 70.0, 80.0, 90.0]
        assert bench_db.percentile(samples, 0.95) == 90.0

    def test_it_refuses_nothing_and_nonsense(self) -> None:
        with pytest.raises(ValueError):
            bench_db.percentile([], 0.5)
        with pytest.raises(ValueError):
            bench_db.percentile([1.0], 0.0)


# ── the run ──────────────────────────────────────────────────────────────────


class TestRunBenchmark:
    def test_warmup_is_discarded_and_iterations_are_kept(self) -> None:
        conn = FakeConnection()
        engine = FakeEngine(conn)
        queries = (bench_db.QUERIES[0],)
        run = bench_db.run_benchmark(
            engine,
            queries,
            iterations=4,
            warmup=2,
            floor_probes=0,
            timer=FakeTimer([5.0]),
        )
        assert len(run.results[0].samples_ms) == 4
        assert run.results[0].samples_ms == pytest.approx([5.0, 5.0, 5.0, 5.0])
        # one execution per warm-up run plus one per measured run
        assert len(conn.statements) == 6

    def test_one_connection_is_used_for_the_whole_run(self) -> None:
        engine = FakeEngine()
        bench_db.run_benchmark(
            engine,
            (bench_db.QUERIES[0], bench_db.QUERIES[1]),
            iterations=1,
            warmup=0,
            floor_probes=0,
            timer=FakeTimer([1.0]),
        )
        assert engine.connects == 1

    def test_rows_are_recorded_from_the_fetched_result(self) -> None:
        run = bench_db.run_benchmark(
            FakeEngine(),
            (bench_db.QUERIES[0],),
            iterations=2,
            warmup=1,
            floor_probes=0,
            timer=FakeTimer([1.0]),
        )
        assert run.results[0].rows == 2

    def test_the_floor_is_measured_separately_from_the_queries(self) -> None:
        conn = FakeConnection()
        run = bench_db.run_benchmark(
            FakeEngine(conn),
            (bench_db.QUERIES[0],),
            iterations=1,
            warmup=0,
            floor_probes=3,
            timer=FakeTimer([100.0, 200.0, 300.0]),
        )
        assert run.floor.samples_ms == pytest.approx([100.0, 200.0, 300.0])
        assert run.floor.p50_ms == pytest.approx(200.0)
        assert run.floor.p95_ms == pytest.approx(300.0)
        assert conn.statements.count("SELECT 1") == 3

    def test_the_floor_probe_count_is_capped(self) -> None:
        run = bench_db.run_benchmark(
            FakeEngine(),
            (bench_db.QUERIES[0],),
            iterations=500,
            warmup=0,
            timer=FakeTimer([1.0]),
        )
        assert len(run.floor.samples_ms) == bench_db.FLOOR_PROBES_CAP

    def test_a_failing_query_is_reported_and_the_rest_still_run(self) -> None:
        conn = FakeConnection(failing=("daily_listening",))
        run = bench_db.run_benchmark(
            FakeEngine(conn),
            bench_db.QUERIES,
            iterations=1,
            warmup=0,
            floor_probes=0,
            timer=FakeTimer([1.0]),
        )
        failed = [result for result in run.results if result.error]
        assert [result.bench.key for result in failed] == ["dashboard.daily_trend_30d"]
        assert failed[0].verdict == "ERROR"
        assert failed[0].samples_ms == []
        assert len([result for result in run.results if not result.error]) == 9
        assert failed[0] in run.breaches

    def test_breaches_lists_only_the_misses(self) -> None:
        run = bench_db.run_benchmark(
            FakeEngine(),
            bench_db.QUERIES,
            iterations=1,
            warmup=0,
            floor_probes=0,
            timer=FakeTimer([1.0]),
        )
        assert run.breaches == []


class TestQueryResult:
    def test_a_p95_over_target_is_a_breach(self) -> None:
        query = bench_db.BenchQuery(
            key="x", page="/p", target_p95_ms=100.0, note="n", statement=lambda: None
        )
        result = bench_db.QueryResult(bench=query, samples_ms=[50.0, 120.0])
        assert result.verdict == "BREACH"
        assert result.breached

    def test_a_p95_at_or_under_target_passes(self) -> None:
        query = bench_db.BenchQuery(
            key="x", page="/p", target_p95_ms=100.0, note="n", statement=lambda: None
        )
        result = bench_db.QueryResult(bench=query, samples_ms=[50.0, 100.0])
        assert result.verdict == "PASS"
        assert not result.breached

    def test_no_samples_is_not_a_pass(self) -> None:
        query = bench_db.BenchQuery(
            key="x", page="/p", target_p95_ms=100.0, note="n", statement=lambda: None
        )
        result = bench_db.QueryResult(bench=query)
        assert result.verdict == "NO SAMPLES"
        assert result.breached


# ── per-page subtotals ───────────────────────────────────────────────────────


class TestPageSubtotals:
    def _result(self, page: str, p95: float) -> Any:
        bench = bench_db.BenchQuery(
            key=f"k{p95}",
            page=page,
            target_p95_ms=1.0,
            note="n",
            statement=lambda: None,
        )
        return bench_db.QueryResult(bench=bench, samples_ms=[p95, p95])

    def test_it_sums_p95_per_page_in_first_seen_order(self) -> None:
        results = [
            self._result("/ (dashboard)", 10.0),
            self._result("/insights (x)", 5.0),
            self._result("/ (dashboard)", 20.0),
        ]
        assert bench_db.page_subtotals(results) == [
            ("/ (dashboard)", 2, 30.0),
            ("/insights (x)", 1, 5.0),
        ]

    def test_a_failed_row_contributes_nothing(self) -> None:
        bench = bench_db.BenchQuery(
            key="k", page="/p", target_p95_ms=1.0, note="n", statement=lambda: None
        )
        result = bench_db.QueryResult(bench=bench, error="boom")
        assert bench_db.page_subtotals([result]) == [("/p", 1, 0.0)]


# ── rendering ────────────────────────────────────────────────────────────────


def _facts() -> dict[str, Any]:
    return {
        "server_version": "PostgreSQL 17.11 on x86_64-pc-linux-gnu",
        "pgvector": "0.8.5",
        "newest_play": "2026-09-27 20:32:46+00:00",
        "count_listening_history": 271_629,
        "count_tracks": 84_187,
        "count_track_features": 79_560,
        "count_playlist_tracks": 636_229,
    }


def _run(iterations: int = 3, durations: list[float] | None = None) -> Any:
    """A run whose every query is comfortably inside its target unless told otherwise."""
    return bench_db.run_benchmark(
        FakeEngine(),
        bench_db.QUERIES,
        iterations=iterations,
        warmup=1,
        floor_probes=2,
        timer=FakeTimer(durations or [1.0, 2.0, 3.0]),
    )


class TestRenderMarkdown:
    def test_it_renders_the_pasteable_block(self) -> None:
        lines = bench_db.render_markdown(
            label="Target A",
            dsn="postgresql://u:p@127.0.0.1:5433/spotify",
            facts=_facts(),
            run=_run(),
            iterations=3,
            warmup=1,
        )
        text = "\n".join(lines)
        assert lines[0] == "### `scripts/bench_db.py` — Target A"
        assert (
            "| # | query | page | rows | p50 ms | p95 ms | min ms | max ms | target p95 ms | verdict |"
            in text
        )
        assert "|---|---|---|---|---|---|---|---|---|---|" in text
        for query in bench_db.QUERIES:
            assert f"`{query.key}`" in text
        assert "| page | queries | Σ p95 ms |" in text
        assert "listening_history=271,629" in text
        assert "PostgreSQL 17.11" in text
        assert "pgvector 0.8.5" in text

    def test_it_prints_the_floor_beside_the_table(self) -> None:
        text = "\n".join(
            bench_db.render_markdown(
                label="Target A",
                dsn="postgresql://u@127.0.0.1:5433/spotify",
                facts=_facts(),
                run=_run(durations=[100.0, 300.0]),
                iterations=3,
                warmup=1,
            )
        )
        assert "**FLOOR**" in text
        # the scripted floor is 100 ms / 300 ms
        assert "p50 100.0 ms, p95 300.0 ms" in text

    def test_an_unknown_target_is_rendered_as_a_question_mark(self) -> None:
        text = "\n".join(
            bench_db.render_markdown(
                label="half-built",
                dsn="postgresql://u@h/db",
                facts={"server_version": None, "pgvector": None, "newest_play": None},
                run=_run(),
                iterations=3,
                warmup=1,
            )
        )
        assert "listening_history=?" in text
        assert "pgvector absent" in text

    def test_a_failed_query_prints_its_error_row(self) -> None:
        run = bench_db.run_benchmark(
            FakeEngine(FakeConnection(failing=("daily_listening",))),
            bench_db.QUERIES,
            iterations=1,
            warmup=0,
            floor_probes=0,
            timer=FakeTimer([1.0]),
        )
        text = "\n".join(
            bench_db.render_markdown(
                label="t",
                dsn="postgresql://u@h/db",
                facts=_facts(),
                run=run,
                iterations=1,
                warmup=0,
            )
        )
        assert "| ERROR |" in text
        assert "relation does not exist" in text


class TestRenderJson:
    def test_it_carries_the_floor_pages_and_verdicts(self) -> None:
        payload = json.loads(
            bench_db.render_json(
                label="Target A",
                dsn="postgresql://u:p@127.0.0.1:5433/spotify",
                facts=_facts(),
                run=_run(),
                iterations=3,
                warmup=1,
            )
        )
        assert payload["label"] == "Target A"
        assert payload["floor"]["probes"] == 2
        # two probes, scripted at 1 ms and 2 ms: nearest-rank p95 is the 2nd
        assert payload["floor"]["p50_ms"] == pytest.approx(1.0)
        assert payload["floor"]["p95_ms"] == pytest.approx(2.0)
        assert len(payload["queries"]) == 10
        assert {query["key"] for query in payload["queries"]} == {
            query.key for query in bench_db.QUERIES
        }
        assert payload["pages"]
        assert all(query["verdict"] == "PASS" for query in payload["queries"])


class TestRedaction:
    def test_the_password_never_reaches_any_output(self) -> None:
        dsn = "postgresql://spotify_ai:hunter2@127.0.0.1:5432/spotify"
        run = _run()
        markdown = "\n".join(
            bench_db.render_markdown(
                label="t", dsn=dsn, facts=_facts(), run=run, iterations=3, warmup=1
            )
        )
        payload = bench_db.render_json(
            label="t", dsn=dsn, facts=_facts(), run=run, iterations=3, warmup=1
        )
        assert "hunter2" not in markdown
        assert "hunter2" not in payload
        assert "***" in markdown
        assert "***" in payload

    def test_redact_keeps_the_host_and_database(self) -> None:
        redacted = bench_db.redact("postgresql://u:pw@db.example:5432/spotify")
        assert "db.example:5432/spotify" in redacted
        assert "pw" not in redacted.replace("spotify", "")

    def test_an_unparseable_dsn_does_not_leak(self) -> None:
        assert "secret" not in bench_db.redact("not a dsn secret")


# ── the target ───────────────────────────────────────────────────────────────


class TestResolveDsn:
    def test_the_flag_wins(self) -> None:
        dsn, source = bench_db.resolve_dsn(
            "postgresql://flag@h/db", {"DATABASE_URL": "postgresql://env@h/db"}
        )
        assert dsn == "postgresql://flag@h/db"
        assert source == "--database-url"

    def test_the_environment_variable_is_second(self) -> None:
        dsn, source = bench_db.resolve_dsn(
            None, {"DATABASE_URL": "postgresql://env@h/db"}
        )
        assert dsn == "postgresql://env@h/db"
        assert source == bench_db.DATABASE_URL_VAR

    def test_the_apps_own_dsn_is_the_last_fallback(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from spotify_ai.config import settings as settings_module

        monkeypatch.setattr(settings_module, "Settings", lambda: object())
        monkeypatch.setattr(
            settings_module, "dsn_for", lambda _s: "postgresql://app@h/db"
        )
        dsn, source = bench_db.resolve_dsn(None, {})
        assert dsn == "postgresql://app@h/db"
        assert "Settings" in source


class TestFixtureWiring:
    def test_the_default_fixture_is_a4s_committed_one(self) -> None:
        assert bench_db.DEFAULT_FIXTURE.is_file()
        assert bench_db.DEFAULT_FIXTURE.parent.name == "fixtures"
        assert bench_db.DEFAULT_FIXTURE.name == "dev_fixture.csv"
        header = bench_db.DEFAULT_FIXTURE.read_text().splitlines()[0]
        assert "spotify_uri" in header and "ts" in header

    def test_the_seed_script_is_a4s_loader(self) -> None:
        assert bench_db.SEED_SCRIPT.is_file()
        assert bench_db.SEED_SCRIPT.name == "seed_dev_fixture.py"


# ── the command ──────────────────────────────────────────────────────────────


class TestMain:
    def _wire(
        self, monkeypatch: pytest.MonkeyPatch, engine: FakeEngine | None = None
    ) -> FakeEngine:
        chosen = engine if engine is not None else FakeEngine()
        monkeypatch.setattr(
            bench_db,
            "resolve_dsn",
            lambda explicit: ("postgresql://u:p@h/db", "--database-url"),
        )
        monkeypatch.setattr(bench_db, "build_engine", lambda dsn: chosen)
        return chosen

    def test_a_clean_run_passes_and_exits_zero(self, monkeypatch, capsys) -> None:
        engine = self._wire(monkeypatch)
        code = bench_db.main(["--label", "t", "--iterations", "3", "--warmup", "1"])
        out = capsys.readouterr().out
        assert code == 0
        assert "bench_db: PASS — all 10 queries inside their p95 target" in out
        assert "### `scripts/bench_db.py` — t" in out
        assert "from --database-url" in out
        assert len(engine.conn.statements) >= 40

    def test_an_unknown_only_key_is_refused(self, monkeypatch) -> None:
        self._wire(monkeypatch)
        with pytest.raises(SystemExit) as excinfo:
            bench_db.main(["--only", "nope"])
        assert "unknown query key(s) ['nope']" in str(excinfo.value)

    def test_only_runs_a_subset(self, monkeypatch, capsys) -> None:
        engine = self._wire(monkeypatch)
        code = bench_db.main(
            ["--only", FIRST_KEY, "--iterations", "2", "--warmup", "0"]
        )
        out = capsys.readouterr().out
        assert code == 0
        assert "all 1 queries" in out
        assert f"`{bench_db.QUERIES[1].key}`" not in out
        wanted = str(bench_db.QUERIES[0].statement())
        assert engine.conn.statements.count(wanted) == 2
        assert str(bench_db.QUERIES[1].statement()) not in engine.conn.statements

    def test_a_missed_target_exits_non_zero(self, monkeypatch, capsys) -> None:
        self._wire(monkeypatch)
        breached = bench_db.BenchQuery(
            key="x", page="/p", target_p95_ms=1.0, note="n", statement=lambda: None
        )
        run = bench_db.BenchRun(
            results=[bench_db.QueryResult(bench=breached, samples_ms=[500.0])],
            floor=bench_db.FloorProbe(samples_ms=[100.0]),
        )
        monkeypatch.setattr(bench_db, "run_benchmark", lambda *a, **k: run)
        code = bench_db.main([])
        out = capsys.readouterr().out
        assert code == 1
        assert "bench_db: FAIL — 1 of 1 outside target: x (BREACH)" in out

    def test_no_fail_on_breach_measures_without_the_gate(
        self, monkeypatch, capsys
    ) -> None:
        self._wire(monkeypatch)
        breached = bench_db.BenchQuery(
            key="x", page="/p", target_p95_ms=1.0, note="n", statement=lambda: None
        )
        run = bench_db.BenchRun(
            results=[bench_db.QueryResult(bench=breached, samples_ms=[500.0])],
            floor=bench_db.FloorProbe(samples_ms=[100.0]),
        )
        monkeypatch.setattr(bench_db, "run_benchmark", lambda *a, **k: run)
        code = bench_db.main(["--no-fail-on-breach"])
        assert code == 0
        assert "outside target" in capsys.readouterr().out

    def test_json_mode_emits_the_payload_only(self, monkeypatch, capsys) -> None:
        self._wire(monkeypatch)
        code = bench_db.main(["--json", "--iterations", "1", "--warmup", "0"])
        out = capsys.readouterr().out
        assert code == 0
        payload = json.loads(out.split("bench_db: PASS")[0].split("\n", 1)[1])
        assert len(payload["queries"]) == 10

    def test_an_unreachable_target_exits_two_and_names_it(
        self, monkeypatch, capsys
    ) -> None:
        self._wire(monkeypatch, FakeEngine(error=OSError("connection refused")))
        code = bench_db.main([])
        out = capsys.readouterr().out
        assert code == 2
        assert "cannot reach the target — OSError: connection refused" in out
        assert "nothing was simulated" in out

    def test_seed_is_off_by_default(self, monkeypatch, capsys) -> None:
        self._wire(monkeypatch)
        calls: list[Any] = []
        monkeypatch.setattr(
            bench_db, "seed_target", lambda engine, fixture: calls.append(fixture)
        )
        bench_db.main(["--iterations", "1", "--warmup", "0"])
        assert calls == []

    def test_seed_loads_the_committed_fixture_into_this_runs_engine(
        self, monkeypatch, capsys
    ) -> None:
        engine = self._wire(monkeypatch)
        calls: list[Any] = []
        monkeypatch.setattr(
            bench_db, "seed_target", lambda eng, fixture: calls.append((eng, fixture))
        )
        bench_db.main(["--seed", "--iterations", "1", "--warmup", "0"])
        assert calls == [(engine, bench_db.DEFAULT_FIXTURE)]
        assert "seeding" in capsys.readouterr().out

    def test_iterations_must_be_at_least_one(self) -> None:
        with pytest.raises(SystemExit):
            bench_db.main(["--iterations", "0"])
        with pytest.raises(SystemExit):
            bench_db.main(["--warmup", "-1"])


class TestSeeding:
    def test_the_loader_is_pointed_at_this_runs_engine(self, monkeypatch) -> None:
        """A-4's loader reads its module-level ``sync_engine``; --seed must redirect it."""
        seen: dict[str, Any] = {}

        class FakeLoader:
            sync_engine = "the app's default engine"

            def main(self, path: str) -> None:
                seen["path"] = path
                seen["engine"] = self.sync_engine

        monkeypatch.setattr(
            bench_db.importlib.util, "spec_from_file_location", lambda *a: _Spec()
        )
        monkeypatch.setattr(
            bench_db.importlib.util, "module_from_spec", lambda spec: FakeLoader()
        )
        target = FakeEngine()
        bench_db.seed_target(target, bench_db.DEFAULT_FIXTURE)
        assert seen["engine"] is target
        assert seen["path"] == str(bench_db.DEFAULT_FIXTURE)

    def test_a_missing_fixture_is_named(self, tmp_path: Path) -> None:
        missing = tmp_path / "nope.csv"
        with pytest.raises(SystemExit) as excinfo:
            bench_db.seed_target(FakeEngine(), missing)
        assert "fixture not found" in str(excinfo.value)


class _FakeLoaderModule:
    def exec_module(self, module: Any) -> None:
        return None


class _Spec:
    loader = _FakeLoaderModule()
