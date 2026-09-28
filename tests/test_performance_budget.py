"""Tests for ``docs/performance-budget.md`` — the budget ``H-1`` names (roadmap H-1).

The document is not documentation *about* the budget: it **is** the budget.  ``scripts/bench_db.py``
reads its ten rows to get the p95 target and the provenance of the target it judges a run against, so
these tests have two jobs:

* the document keeps everything a budget must not lose in an edit — the ten rows, each with a target
  and where the target came from; each row's own measurement command; the concurrency assumption
  (a single user, ≤ 3 tabs); the measured actuals with the path's floor and a date; an explicit list
  of what the budget does *not* cover; and working links and anchors;
* the document and the benchmark's registry cannot drift — a row in one and not the other, a
  duplicate, a reordering, a malformed row, a missing or non-positive target, or a second copy of the
  numbers inside the script all stop a run rather than silently judging against an unagreed number.

No database is contacted: the benchmark's own gate is exercised through a scripted engine, so the
gate is proved to be real without measuring anything here.  The numbers the document records were
measured against the live target and are a dated reading, not a claim re-asserted on every run.
"""

import importlib.util
import re
import sys
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[1]
DOC_PATH = REPO / "docs" / "performance-budget.md"
SCRIPT = REPO / "scripts" / "bench_db.py"

_spec = importlib.util.spec_from_file_location("bench_db", SCRIPT)
assert _spec is not None and _spec.loader is not None, f"cannot load {SCRIPT}"
bench_db = importlib.util.module_from_spec(_spec)
sys.modules["bench_db"] = bench_db
_spec.loader.exec_module(bench_db)

DOC = DOC_PATH.read_text()
ROWS = bench_db.parse_budget(DOC, DOC_PATH.name)
KEYS = [row.key for row in ROWS]


def section(heading: str) -> str:
    """The text of the ``## <heading>`` section, up to the next ``## ``."""
    match = re.search(rf"^## {re.escape(heading)}.*?$", DOC, re.MULTILINE)
    assert match is not None, (
        f"docs/performance-budget.md has no '## {heading}' section"
    )
    rest = DOC[match.end() :]
    end = re.search(r"^## ", rest, re.MULTILINE)
    return rest[: end.start()] if end else rest


# ── the document ─────────────────────────────────────────────────────────────


class TestTheDocument:
    def test_it_exists_and_names_the_item_it_belongs_to(self) -> None:
        assert DOC_PATH.is_file()
        assert "**H-1**" in DOC
        assert "p95" in DOC

    def test_it_states_the_concurrency_assumption_the_roadmap_names(self) -> None:
        """H-1's assumption is verbatim: a single user, at most three tabs."""
        assert re.search(r"single user, ≤ 3 tabs", DOC, re.IGNORECASE), (
            "the budget does not state the concurrency assumption it was measured under"
        )
        assumption = section("The concurrency assumption")
        assert "three page loads" in assumption.lower(), (
            "the assumption must say what three tabs mean for the database"
        )
        assert "serial" in assumption, (
            "the assumption must say the ten are measured serially on one connection"
        )

    def test_the_ten_are_ten_and_each_carries_a_target_and_its_origin(self) -> None:
        assert len(ROWS) == 10
        assert len(set(KEYS)) == 10
        for row in ROWS:
            assert row.key.strip()
            assert row.target_p95_ms > 0, row.key
            assert len(row.provenance.strip()) >= 20, (
                f"{row.key} does not say where its target came from"
            )

    def test_every_row_names_the_measurement_that_reproduces_it(self) -> None:
        for key in KEYS:
            assert f"--only {key}" in DOC, (
                f"{key} has a target but no row-level command that reproduces it"
            )
        assert re.search(r"scripts/bench_db\.py", DOC)

    def test_the_whole_budget_has_one_command(self) -> None:
        """Measured by the same instrument as every row, in one invocation."""
        body = section("How to re-run")
        assert "scripts/bench_db.py --label" in body
        assert "--json" in body
        assert "--database-url" in body, "a candidate target must be nameable"

    def test_the_exit_contract_is_stated(self) -> None:
        body = section("How to re-run")
        assert "Exit status" in body
        assert "`0`" in body and "`1`" in body and "`2`" in body
        assert "--no-fail-on-breach" in body

    def test_the_measured_actuals_carry_a_date_the_floor_and_verdicts(self) -> None:
        actuals = section("The actuals, 2026-09-28")
        assert "2026-09-28" in actuals
        assert "floor" in actuals.lower(), "the path's round-trip floor is not recorded"
        assert "PASS" in actuals and "BREACH" in actuals, (
            "the actuals do not say which rows met their target"
        )
        assert "per page" in DOC.lower()

    def test_the_rows_that_breach_are_named_rather_than_smoothed_away(self) -> None:
        """The current target misses four of ten; a budget that hid that would be a mood."""
        actuals = section("The actuals, 2026-09-28")
        assert actuals.count("BREACH") >= 4
        assert "four of ten" in DOC.lower()

    def test_the_runs_variance_is_recorded_with_the_count_it_moved(self) -> None:
        """Three identical runs, three breach counts: the instrument's precision is a finding."""
        actuals = section("The actuals, 2026-09-28")
        for phrase in ("run 1", "run 2", "run 3", "five in", "six in run 3"):
            assert phrase in actuals, phrase
        floors = re.findall(r"\*\*(\d+\.\d) ms\*\*", actuals)
        assert len(floors) == 3, "each run's floor p95 must be recorded: {floors}"
        assert [float(value) for value in floors] == sorted(float(v) for v in floors), (
            "the recorded floors are the order the runs happened in"
        )
        assert "within" in actuals and "flip" in actuals, (
            "the document must say how near a target a verdict stops being stable"
        )

    def test_it_says_what_it_does_not_cover(self) -> None:
        body = section("What this budget is not")
        for phrase in ("HTTP", "cold start", "deployed URL", "page-level"):
            assert phrase.lower() in body.lower(), phrase

    def test_the_bands_are_the_applications_own(self) -> None:
        assert "LATENCY_BUCKETS" in DOC
        from spotify_ai.observability.metrics import LATENCY_BUCKETS

        for band in (0.5, 1.0):
            assert band in LATENCY_BUCKETS, f"{band} is not a latency-histogram bucket"
        assert 0.2 not in LATENCY_BUCKETS

    def test_relative_links_resolve(self) -> None:
        links = re.findall(r"\]\(([a-zA-Z0-9_./-]+\.md)\)", DOC)
        assert links, "the budget links to nothing at all"
        for target in links:
            assert (DOC_PATH.parent / target).resolve().is_file(), (
                f"docs/performance-budget.md links to missing {target}"
            )

    def test_internal_anchors_resolve(self) -> None:
        headings = re.findall(r"^#{1,6} (.+)$", DOC, re.MULTILINE)

        def slug(text: str) -> str:
            lowered = text.strip().lower()
            return re.sub(r"[^a-z0-9 -]", "", lowered).replace(" ", "-")

        available = {slug(heading) for heading in headings}
        anchors = set(re.findall(r"\]\(#([a-z0-9-]+)\)", DOC))
        assert anchors, "the document links to nothing internally"
        assert anchors <= available, f"broken anchors: {sorted(anchors - available)}"


# ── the document is the benchmark's source of truth ──────────────────────────


class TestTheDocumentIsTheSourceOfTruth:
    def test_the_registry_has_no_targets_of_its_own(self) -> None:
        """A second copy of the numbers inside the script is what H-1 exists to prevent."""
        source = SCRIPT.read_text()
        registry = source.split("_REGISTRY: tuple[RegistryRow, ...] = (", 1)[1]
        registry = registry.split("\n)\n", 1)[0]
        assert "target_p95_ms=" not in registry, (
            "the registry carries its own targets; the document is the budget"
        )
        assert "note=" not in registry, (
            "the registry carries its own provenance; the document owns it"
        )
        assert registry.count("RegistryRow(") == 10

    def test_every_budget_row_is_a_key_the_benchmark_runs(self) -> None:
        assert KEYS == [query.key for query in bench_db.QUERIES]

    def test_target_and_provenance_are_read_from_the_document(self) -> None:
        documented = {row.key: row for row in ROWS}
        for query in bench_db.QUERIES:
            row = documented[query.key]
            assert query.target_p95_ms == row.target_p95_ms, query.key
            assert query.note == row.provenance, query.key

    def test_the_pages_the_benchmark_reports_are_the_pages_the_document_names(
        self,
    ) -> None:
        documented = {row.key: row for row in ROWS}
        table = section("The ten")
        for query in bench_db.QUERIES:
            assert documented[query.key].key in table
            assert f"| {query.page} |" in table, (
                f"{query.key} is documented under a different page than the benchmark reports"
            )

    def test_the_documents_own_path_is_what_the_benchmark_reads(self) -> None:
        assert bench_db.BUDGET_DOC == DOC_PATH
        assert bench_db.BUDGET_DOC_NAME == "docs/performance-budget.md"

    def test_the_nine_database_bound_targets_are_inside_the_bands(self) -> None:
        """Only E-9's search row may sit under the 250 ms the path's floor eats."""
        search = [row for row in ROWS if row.key == "explore.search_catalog"]
        assert len(search) == 1 and search[0].target_p95_ms == 200.0
        for row in ROWS:
            if row.key == "explore.search_catalog":
                continue
            assert row.target_p95_ms >= 250.0, row.key
            assert row.target_p95_ms in {500.0, 1000.0}, (
                f"{row.key}'s target is not one of the app's histogram bands"
            )


# ── the loader refuses every way the two can disagree ────────────────────────


def _document(rows: list[tuple[str, str, float, str]]) -> str:
    """A minimal budget document of the shape ``parse_budget`` reads."""
    body = "\n".join(
        f"| {n} | `{key}` | {page} | {target:g} | {provenance} |"
        for n, (key, page, target, provenance) in enumerate(rows, start=1)
    )
    return f"# The budget\n\n## The ten\n\n{body}\n\n## Something else\n\ntext\n"


def _one_row(key: str = "a.b") -> list[tuple[str, str, float, str]]:
    return [(key, "/ (dashboard)", 500.0, "a stated basis for the number")]


class TestLoadBudget:
    def test_a_document_that_agrees_loads(self, tmp_path: Path) -> None:
        path = tmp_path / "performance-budget.md"
        path.write_text(_document(_one_row()))
        budget = bench_db.load_budget(path, ("a.b",))
        assert budget["a.b"].target_p95_ms == 500.0
        assert budget["a.b"].provenance == "a stated basis for the number"

    def test_a_missing_document_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(SystemExit) as excinfo:
            bench_db.load_budget(tmp_path / "nope.md", ())
        assert "budget document is missing" in str(excinfo.value)

    def test_a_document_with_no_table_section_is_refused(self, tmp_path: Path) -> None:
        path = tmp_path / "performance-budget.md"
        path.write_text("# The budget\n\nno table here at all\n")
        with pytest.raises(SystemExit) as excinfo:
            bench_db.parse_budget(path.read_text(), path.name)
        assert "has no '## The ten' section" in str(excinfo.value)

    def test_a_documented_row_with_nothing_to_run_is_refused(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "performance-budget.md"
        path.write_text(_document(_one_row("a.b") + _one_row("c.d")))
        with pytest.raises(SystemExit) as excinfo:
            bench_db.load_budget(path, ("a.b",))
        assert "not runnable: ['c.d']" in str(excinfo.value)

    def test_a_query_with_no_documented_row_is_refused(self, tmp_path: Path) -> None:
        path = tmp_path / "performance-budget.md"
        path.write_text(_document(_one_row("a.b")))
        with pytest.raises(SystemExit) as excinfo:
            bench_db.load_budget(path, ("a.b", "c.d"))
        assert "undocumented here: ['c.d']" in str(excinfo.value)

    def test_a_duplicate_row_is_refused(self, tmp_path: Path) -> None:
        path = tmp_path / "performance-budget.md"
        path.write_text(_document(_one_row("a.b") + _one_row("a.b")))
        with pytest.raises(SystemExit) as excinfo:
            bench_db.load_budget(path, ("a.b",))
        assert "lists a.b twice" in str(excinfo.value)

    def test_a_reordering_is_refused(self, tmp_path: Path) -> None:
        """The registry's order is the table's order: the output is read top to bottom."""
        path = tmp_path / "performance-budget.md"
        path.write_text(_document(_one_row("a.b") + _one_row("c.d")))
        with pytest.raises(SystemExit) as excinfo:
            bench_db.load_budget(path, ("c.d", "a.b"))
        assert "different order" in str(excinfo.value)

    def test_a_malformed_row_is_refused_rather_than_skipped(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "performance-budget.md"
        path.write_text(
            "# The budget\n\n## The ten\n\n| 1 | `a.b` | / (dashboard) | fast | basis |\n"
        )
        with pytest.raises(SystemExit) as excinfo:
            bench_db.parse_budget(path.read_text(), path.name)
        assert "malformed budget row" in str(excinfo.value)

    def test_a_non_positive_target_is_refused(self, tmp_path: Path) -> None:
        path = tmp_path / "performance-budget.md"
        path.write_text(_document([("a.b", "/ (dashboard)", 0.0, "no basis at all")]))
        with pytest.raises(SystemExit) as excinfo:
            bench_db.parse_budget(path.read_text(), path.name)
        assert "a target of 0.0 ms" in str(excinfo.value)

    def test_a_table_with_no_rows_is_refused(self, tmp_path: Path) -> None:
        path = tmp_path / "performance-budget.md"
        path.write_text(
            "# The budget\n\n## The ten\n\n| # | key | page | ms | why |\n|---|---|---|---|---|\n"
        )
        with pytest.raises(SystemExit) as excinfo:
            bench_db.parse_budget(path.read_text(), path.name)
        assert "carries no budget rows" in str(excinfo.value)


# ── the gate ─────────────────────────────────────────────────────────────────


class _Context:
    def __enter__(self) -> Any:
        return self

    def __exit__(self, *exc: Any) -> None:
        return None


class _Engine:
    """An engine that connects to nothing — the gate is proved without measuring."""

    def connect(self) -> _Context:
        return _Context()

    def dispose(self) -> None:
        return None


FACTS: dict[str, Any] = {
    "server_version": None,
    "pgvector": None,
    "newest_play": None,
    "count_listening_history": None,
}


@pytest.fixture
def wired(monkeypatch: pytest.MonkeyPatch) -> Any:
    """``main`` wired to the document's own registry, a scripted run and no database."""
    monkeypatch.setattr(
        bench_db,
        "resolve_dsn",
        lambda explicit: ("postgresql://spotify_ai:***@h/db", "--database-url"),
    )
    monkeypatch.setattr(bench_db, "build_engine", lambda dsn: _Engine())
    monkeypatch.setattr(bench_db, "dataset_facts", lambda conn: dict(FACTS))
    return monkeypatch


class TestTheBenchmarkGate:
    def test_every_documented_row_is_runnable_by_its_key(self, wired, capsys) -> None:
        passing = bench_db.BenchRun(
            results=[
                bench_db.QueryResult(bench=query, samples_ms=[1.0], rows=1)
                for query in bench_db.QUERIES
            ],
            floor=bench_db.FloorProbe(samples_ms=[1.0]),
        )
        wired.setattr(bench_db, "run_benchmark", lambda *a, **k: passing)
        for key in KEYS:
            capsys.readouterr()
            assert (
                bench_db.main(["--only", key, "--iterations", "1", "--warmup", "0"])
                == 0
            ), key

    def test_a_missed_document_target_exits_non_zero(self, wired, capsys) -> None:
        """A p95 the document calls too slow is a breach: exit 1, with the row named."""
        query = bench_db.QUERIES[-1]
        run = bench_db.BenchRun(
            results=[
                bench_db.QueryResult(bench=query, samples_ms=[query.target_p95_ms * 4])
            ],
            floor=bench_db.FloorProbe(samples_ms=[1.0]),
        )
        wired.setattr(bench_db, "run_benchmark", lambda *a, **k: run)
        code = bench_db.main(["--iterations", "1", "--warmup", "0"])
        out = capsys.readouterr().out
        assert code == 1
        assert f"{query.key} (BREACH)" in out
        assert f"| {query.target_p95_ms:.0f} |" in out, (
            "the document's target is not the one shown"
        )

    def test_the_run_names_the_budget_it_judged_against(self, wired, capsys) -> None:
        passing = bench_db.BenchRun(
            results=[bench_db.QueryResult(bench=bench_db.QUERIES[0], samples_ms=[1.0])],
            floor=bench_db.FloorProbe(samples_ms=[1.0]),
        )
        wired.setattr(bench_db, "run_benchmark", lambda *a, **k: passing)
        bench_db.main(["--only", KEYS[0], "--iterations", "1", "--warmup", "0"])
        out = capsys.readouterr().out
        assert f"budget: `{bench_db.BUDGET_DOC_NAME}`" in out

    def test_a_dsn_no_driver_can_load_exits_two_after_naming_the_target(
        self, monkeypatch, capsys
    ) -> None:
        """A traceback is not a reproducible measurement — H-1's own first run hit this."""
        monkeypatch.setattr(
            bench_db,
            "resolve_dsn",
            lambda explicit: ("postgres://u:pw@db.example/spotify", "DATABASE_URL"),
        )
        code = bench_db.main([])
        out = capsys.readouterr().out
        assert code == 2
        assert "bench_db: target " in out
        assert out.index("bench_db: target") < out.index("cannot build an engine")
        assert "NoSuchModuleError" in out
        assert "nothing was simulated" in out
        assert "pw@db.example" not in out, "the password reached stdout"
