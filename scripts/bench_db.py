#!/usr/bin/env python3
"""The Phase H cost ladder's benchmark: the top ten queries against a given DATABASE_URL.

Roadmap item **H-2** (*"The benchmark itself"*).  One command per target, the same
queries every time, seeded from ``A-4``'s committed fixture, and a table that can be
pasted into ``docs/deployment-status.md``::

    # the app's own database (the .env DSN, i.e. Cloud SQL through the proxy)
    uv run python scripts/bench_db.py --label "Cloud SQL db-g1-small"

    # a named target, seeded with A-4's committed fixture first
    uv run python scripts/bench_db.py \
        --database-url postgresql://spotify:…@127.0.0.1:5433/spotify \
        --label "Target A — compose postgres 17 + pgvector" --seed

    # machine-readable, for the regression gate
    uv run python scripts/bench_db.py --json

The target is ``--database-url``, else ``$DATABASE_URL``, else the app's own DSN
(``Settings``/``.env``).  Which of the three was used is printed on the first line, and
the password is replaced by ``***`` everywhere: an inherited ``DATABASE_URL`` in a
shell beats the ``.env``, so a run that measured the wrong database has to be visible
in its own output.

What it measures
----------------
Ten queries — the ones the two heaviest pages and the search box actually run — taken
from :mod:`spotify_ai.db.queries` **by calling that module's own builders**, so the
benchmark cannot drift from the SQL the app sends: an edit to a query moves the next
run with it instead of leaving a copy behind in this file.

Each query runs ``--iterations`` times after ``--warmup`` discarded runs, serially on
one connection — the concurrency assumption ``H-1`` names (*single user, ≤ 3 tabs*) is
handled by the app's own single shared session, so a serial run is the shape the
database actually sees.  Reported per query: rows returned, p50, p95, min, max, the
target p95 and the verdict.  ``p50``/``p95`` are nearest-rank percentiles of the
wall-clock time the *caller* observes (constructing nothing, executing the statement
and fetching every row, exactly what ``AnalyticsService._fetch_all`` times).

The targets
-----------
``H-1`` ("name the budget") owns the latency targets, and it has landed: they live in
``docs/performance-budget.md`` — ten rows, each carrying its target *and* where the target
came from — and this script **reads that document** instead of keeping a second copy of the
numbers (:func:`load_budget`).  The document wins every disagreement, and a registry row with
no row there, a documented row with nothing to run, a duplicate key or a different order
stops the run *before* it connects, so the benchmark and the budget cannot drift apart.
``explore.search_catalog``'s target is ``E-9``'s own stated criterion ("< 200 ms on the
deployed app") and is the one row under the 250 ms band.

The bands are the application's own latency-histogram buckets
(:data:`spotify_ai.observability.metrics.LATENCY_BUCKETS`): 0.5 s for a query the
first paint waits on, 1.0 s for a full-window scan over the history.  The 0.25 s band
is deliberately *not* used, because a target below the path's own round-trip floor is
a target on the network: the run therefore measures and prints that floor (``SELECT 1``
round trips, **FLOOR** line) beside the table, so a 300 ms materialized-view read on a
host whose floor is 250 ms is read for what it is.  A floor that high is a fact about
the path (WSL → Cloud SQL Auth Proxy → Cloud SQL), not about the query, and it is the
reason the numbers in this file are only ever compared between runs on the same path.  The
budget document states the same rationale for a reader who has only that document.

Exit status: ``0`` when every query is at or under its target, ``1`` when any query
breaches its target or fails to run, ``2`` when the target could not be reached at
all.  A breach is a result, not a crash: the table is printed first, so a failing run
still produces the evidence.  ``--no-fail-on-breach`` measures without the gate.

Seeding (``--seed``)
--------------------
Off by default, because the shared cloud database **is** the data — wiping or
bulk-loading it is exactly what this campaign forbids.  ``--seed`` is for a fresh
target (``H-3``'s containerised Postgres, ``H-4``'s serverless instance) and loads
``tests/fixtures/dev_fixture.csv``, ``A-4``'s committed fixture, through ``A-4``'s own
loader (``scripts/seed_dev_fixture.py``) pointed at this run's engine, so the seed
semantics are the committed ones and there is no second fixture loader to rot.

Runners-up, named so a later item can widen the list without re-deriving it: the
listening streak, ``get_unique_counts_range``, the monthly trend, the day-of-week
breakdown and the history export.  Ten is ``H-1``'s number, not a limit of this file.
"""

import argparse
import importlib.util
import json
import math
import os
import re
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import make_url

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

from spotify_ai.db.queries import (  # noqa: E402
    get_daily_trend,
    get_genre_distribution,
    get_hourly_patterns,
    get_mood_map,
    get_platform_breakdown,
    get_tempo_breakdown,
    get_top_artists,
    get_top_tracks,
    get_total_unique_artists,
    search_catalog,
)

#: ``A-4``'s committed fixture — the one every target is seeded from.
DEFAULT_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "dev_fixture.csv"
#: ``A-4``'s committed loader.  Reused rather than reimplemented: same upserts, same
#: idempotent plays, same view refresh, so a seeded target means the same thing here.
SEED_SCRIPT = REPO_ROOT / "scripts" / "seed_dev_fixture.py"

#: The DSN is given by ``--database-url``, else this variable, else the app's own
#: ``Settings`` DSN (the ``.env`` the developer already has).
DATABASE_URL_VAR = "DATABASE_URL"

#: ``E-9`` measured this term (252 ms for the single-table query it replaced,
#: 490–990 ms for ``search_catalog``).  Keeping the same term is what makes this row
#: comparable with that item's recorded number instead of a fresh, unrelated one.
SEARCH_TERM = "weeknd"

DEFAULT_ITERATIONS = 20
DEFAULT_WARMUP = 3

#: The concurrency assumption every number is measured under (``H-1``).
CONCURRENCY = "single user, ≤ 3 tabs — queries run serially on one connection"


@dataclass(frozen=True)
class BenchQuery:
    """One benchmark row: what it is, which surface runs it, and its p95 budget."""

    key: str
    page: str
    target_p95_ms: float
    note: str
    statement: Callable[[], Any]
    params: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RegistryRow:
    """What *this file* owns: a key, the page it belongs to, and the app's own statement.

    Deliberately no target and no note.  A budget is not a property of a benchmark script:
    the ten numbers live in ``docs/performance-budget.md``, the document roadmap ``H-1``
    names them in, and this registry cannot hold a second, staler copy of them.
    """

    key: str
    page: str
    statement: Callable[[], Any]
    params: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class BudgetRow:
    """What ``docs/performance-budget.md`` owns: one target and where it came from."""

    key: str
    target_p95_ms: float
    provenance: str


#: The document ``H-1`` names the budget in.  This script reads its ten targets from it.
BUDGET_DOC = REPO_ROOT / "docs" / "performance-budget.md"
#: The same document as the repository writes it — what a run's output names.
BUDGET_DOC_NAME = "docs/performance-budget.md"
#: The heading that document's ten-row budget table lives under.
BUDGET_SECTION = "The ten"

#: One budget row: ``| # | `key` | page | target ms | where the target came from |``.
_BUDGET_ROW = re.compile(
    r"^\|\s*\d+\s*\|\s*`(?P<key>[^`]+)`\s*\|\s*(?P<page>[^|]+?)\s*\|"
    r"\s*(?P<target>[0-9]+(?:\.[0-9]+)?)\s*\|\s*(?P<provenance>[^|]+?)\s*\|\s*$"
)


def _budget_table(text: str, source: str) -> str:
    """The text of *source*'s ``## BUDGET_SECTION`` section — where the ten rows are."""
    heading = re.search(rf"^## {re.escape(BUDGET_SECTION)}\s*$", text, re.MULTILINE)
    if heading is None:
        raise SystemExit(
            f"bench_db: {source} has no '## {BUDGET_SECTION}' section, so the budget "
            "cannot be read from it"
        )
    rest = text[heading.end() :]
    end = re.search(r"^## ", rest, re.MULTILINE)
    return rest[: end.start()] if end else rest


def parse_budget(text: str, source: str = BUDGET_DOC.name) -> list[BudgetRow]:
    """Every budget row in *text*, in the order the document writes them.

    The table *is* the budget: a row that cannot be parsed is an error, never a row that
    was quietly skipped, because a budget with a hole in it is worse than no budget.
    """
    rows: list[BudgetRow] = []
    for line in _budget_table(text, source).splitlines():
        match = _BUDGET_ROW.match(line)
        if match is None:
            if line.startswith("|") and "`" in line:
                raise SystemExit(
                    f"bench_db: malformed budget row in {source}: {line.strip()}"
                )
            continue
        target = float(match.group("target"))
        if target <= 0:
            raise SystemExit(
                f"bench_db: {source} gives {match.group('key')} a target of {target} ms"
            )
        rows.append(
            BudgetRow(
                key=match.group("key").strip(),
                target_p95_ms=target,
                provenance=match.group("provenance").strip(),
            )
        )
    if not rows:
        raise SystemExit(f"bench_db: {source} carries no budget rows")
    return rows


def load_budget(
    path: Path = BUDGET_DOC, keys: Sequence[str] = ()
) -> dict[str, BudgetRow]:
    """``docs/performance-budget.md``'s targets, keyed, validated against *keys*.

    *keys* is this script's own registry, in registry order.  A budget row with no query,
    a query with no budget row, a duplicate, or a different order is a mismatch between
    the document and the benchmark — and the *document* wins, so this stops before
    anything connects instead of measuring against a number nobody agreed to.
    """
    if not path.is_file():
        raise SystemExit(f"bench_db: the budget document is missing: {path}")
    rows = parse_budget(path.read_text(), path.name)
    budget: dict[str, BudgetRow] = {}
    for row in rows:
        if row.key in budget:
            raise SystemExit(f"bench_db: {path.name} lists {row.key} twice")
        budget[row.key] = row
    if keys:
        missing = [key for key in keys if key not in budget]
        unknown = [key for key in budget if key not in set(keys)]
        if missing or unknown:
            raise SystemExit(
                f"bench_db: {path.name} and this script's registry disagree — "
                f"undocumented here: {missing}; documented there but not runnable: {unknown}"
            )
        if [row.key for row in rows] != list(keys):
            raise SystemExit(
                f"bench_db: {path.name}'s rows are in a different order than the "
                f"registry: {[row.key for row in rows]} != {list(keys)}"
            )
    return budget


#: The top ten — the surface each belongs to and the app's own SQL, and nothing else.
_REGISTRY: tuple[RegistryRow, ...] = (
    RegistryRow(
        key="dashboard.top_artists_30d",
        page="/ (dashboard)",
        statement=lambda: get_top_artists(period_days=30, limit=10),
        params={"data_anchor": None},
    ),
    RegistryRow(
        key="dashboard.top_tracks_30d",
        page="/ (dashboard)",
        statement=lambda: get_top_tracks(period_days=30, limit=10),
        params={"data_anchor": None},
    ),
    RegistryRow(
        key="dashboard.total_unique_artists",
        page="/ (dashboard)",
        statement=get_total_unique_artists,
    ),
    RegistryRow(
        key="dashboard.daily_trend_30d",
        page="/ (dashboard)",
        statement=lambda: get_daily_trend(days=30),
        params={"data_anchor": None},
    ),
    RegistryRow(
        key="dashboard.hourly_patterns",
        page="/ (dashboard)",
        statement=get_hourly_patterns,
    ),
    RegistryRow(
        key="dashboard.platform_breakdown",
        page="/ (dashboard)",
        statement=get_platform_breakdown,
    ),
    RegistryRow(
        key="insights.stats_home_genres_30d",
        page="/insights (stats home)",
        statement=lambda: get_genre_distribution(period_days=30),
        params={"data_anchor": None},
    ),
    RegistryRow(
        key="insights.mood_map_30d",
        page="/insights (C-3 mood map)",
        statement=lambda: get_mood_map(period_days=30),
        params={"data_anchor": None},
    ),
    RegistryRow(
        key="insights.tempo_breakdown_30d",
        page="/insights (C-8 tempo)",
        statement=lambda: get_tempo_breakdown(period_days=30),
        params={"data_anchor": None},
    ),
    RegistryRow(
        key="explore.search_catalog",
        page="/explore (search box)",
        statement=lambda: search_catalog(SEARCH_TERM, limit=20),
    ),
)


#: ``H-1``'s budget, read from the document that owns it and checked against the registry
#: above *before* a connection is opened: a row in one and not the other stops the run.
_BUDGET: dict[str, BudgetRow] = load_budget(
    BUDGET_DOC, tuple(row.key for row in _REGISTRY)
)

#: The top ten with the target the document names — what a run is judged against.
QUERIES: tuple[BenchQuery, ...] = tuple(
    BenchQuery(
        key=row.key,
        page=row.page,
        target_p95_ms=_BUDGET[row.key].target_p95_ms,
        note=_BUDGET[row.key].provenance,
        statement=row.statement,
        params=row.params,
    )
    for row in _REGISTRY
)


# ── percentiles ──────────────────────────────────────────────────────────────


def percentile(values: Sequence[float], q: float) -> float:
    """Nearest-rank percentile of *values* — ``q`` as a fraction (0.5, 0.95).

    Nearest-rank, not an interpolated estimate: the answer is always a duration
    that was *actually measured*, which is what makes it defensible as a budget
    statement.  With ``n`` samples, p95 is the ``ceil(0.95 * n)``-th smallest, so at
    the default ``n = 20`` p95 is the 19th of 20 — stated in the output, because a
    p95 read off 20 samples is coarser than one read off 200 and the reader should
    not have to know that.
    """
    if not values:
        raise ValueError("percentile of no samples")
    if not 0.0 < q <= 1.0:
        raise ValueError(f"q must be in (0, 1], got {q!r}")
    ordered = sorted(values)
    rank = max(1, math.ceil(q * len(ordered)))
    return ordered[rank - 1]


# ── measurement ──────────────────────────────────────────────────────────────


@dataclass
class QueryResult:
    """One measured query: its samples, its rows, and whatever went wrong."""

    bench: BenchQuery
    samples_ms: list[float] = field(default_factory=list)
    rows: int | None = None
    error: str | None = None

    @property
    def p50_ms(self) -> float | None:
        return percentile(self.samples_ms, 0.5) if self.samples_ms else None

    @property
    def p95_ms(self) -> float | None:
        return percentile(self.samples_ms, 0.95) if self.samples_ms else None

    @property
    def verdict(self) -> str:
        if self.error is not None:
            return "ERROR"
        p95 = self.p95_ms
        if p95 is None:
            return "NO SAMPLES"
        return "PASS" if p95 <= self.bench.target_p95_ms else "BREACH"

    @property
    def breached(self) -> bool:
        return self.verdict in {"ERROR", "NO SAMPLES", "BREACH"}


@dataclass
class FloorProbe:
    """What an empty round trip costs on this path, measured, not assumed.

    ``SELECT 1`` moves no data: whatever it costs is the connection's own cost —
    process scheduling, the Cloud SQL Auth Proxy's relay, the network.  A query whose
    p95 is close to this floor is a query whose time is not the query's.
    """

    samples_ms: list[float] = field(default_factory=list)

    @property
    def p50_ms(self) -> float | None:
        return percentile(self.samples_ms, 0.5) if self.samples_ms else None

    @property
    def p95_ms(self) -> float | None:
        return percentile(self.samples_ms, 0.95) if self.samples_ms else None


@dataclass
class BenchRun:
    """One run's floor probe and its per-query results, in registry order."""

    results: list[QueryResult] = field(default_factory=list)
    floor: FloorProbe = field(default_factory=FloorProbe)

    @property
    def breaches(self) -> list[QueryResult]:
        return [result for result in self.results if result.breached]


#: How many floor probes to take at most, so ``--iterations 500`` does not spend a
#: minute of the run measuring the network.
FLOOR_PROBES_CAP = 50


def measure_floor(
    conn: Any,
    probes: int,
    timer: Callable[[], float] = time.perf_counter,
) -> FloorProbe:
    """Time *probes* ``SELECT 1`` round trips on *conn*."""
    floor = FloorProbe()
    for _ in range(max(0, probes)):
        start = timer()
        conn.execute(text("SELECT 1")).scalar()
        floor.samples_ms.append((timer() - start) * 1000.0)
    return floor


def run_benchmark(
    engine: Any,
    queries: Sequence[BenchQuery] = QUERIES,
    *,
    iterations: int = DEFAULT_ITERATIONS,
    warmup: int = DEFAULT_WARMUP,
    floor_probes: int | None = None,
    timer: Callable[[], float] = time.perf_counter,
) -> BenchRun:
    """Time the floor and every query on one connection.

    The measured span covers ``execute`` **and** ``fetchall`` — a statement that
    returns quickly but ships a large result set is not a fast query.  A query that
    raises is recorded as an error and the rest of the list still runs: one missing
    view on a half-built target must not hide the other nine numbers.
    """
    run = BenchRun()
    if floor_probes is None:
        floor_probes = min(iterations, FLOOR_PROBES_CAP)
    with engine.connect() as conn:
        run.floor = measure_floor(conn, floor_probes, timer)
        for bench in queries:
            result = QueryResult(bench=bench)
            run.results.append(result)
            try:
                statement = bench.statement()
                for _ in range(warmup):
                    conn.execute(statement, dict(bench.params)).fetchall()
                observed: int | None = None
                for _ in range(iterations):
                    start = timer()
                    observed = len(
                        conn.execute(statement, dict(bench.params)).fetchall()
                    )
                    result.samples_ms.append((timer() - start) * 1000.0)
                result.rows = observed
            except Exception as exc:  # noqa: BLE001 - reported, never hidden
                result.error = f"{type(exc).__name__}: {exc}".splitlines()[0][:200]
    return run


def page_subtotals(results: Sequence[QueryResult]) -> list[tuple[str, int, float]]:
    """``(page, query count, Σ p95)`` per page, in first-seen order.

    The service runs a page's queries **serially on one shared session**
    (``AnalyticsService.dashboard_summary``'s own docstring), so a page's cold render
    is their sum, cached for 300 s.  An upper bound, not an average: a page's queries
    are not concurrent, and this is the number a phone actually waits for on a cache
    miss.
    """
    order: list[str] = []
    totals: dict[str, list[float]] = {}
    for result in results:
        page = result.bench.page
        if page not in totals:
            totals[page] = []
            order.append(page)
        totals[page].append(result.p95_ms or 0.0)
    return [(page, len(totals[page]), sum(totals[page])) for page in order]


# ── the target's identity ────────────────────────────────────────────────────

#: Tables whose row counts describe the dataset a run was measured on.  Every target
#: reports these, so two targets' p95s are only ever compared beside their data size.
DATASET_TABLES: tuple[str, ...] = (
    "listening_history",
    "tracks",
    "track_features",
    "playlist_tracks",
)


def dataset_facts(conn: Any) -> dict[str, Any]:
    """Server version, pgvector version, the dataset's row counts and its newest play.

    Each fact is read defensively: on a target that is still missing a table or the
    extension the value is ``None`` and the table says ``?``, rather than the whole
    run failing because a half-built target could not answer a question about itself.
    """
    facts: dict[str, Any] = {
        "server_version": None,
        "pgvector": None,
        "newest_play": None,
    }
    for name, sql in (
        ("server_version", "SELECT version()"),
        (
            "pgvector",
            "SELECT extversion FROM pg_extension WHERE extname = 'vector'",
        ),
        ("newest_play", "SELECT max(ts) FROM listening_history"),
    ):
        try:
            value = conn.execute(text(sql)).scalar()
        except Exception:  # noqa: BLE001 - an unknown target is a fact, not a crash
            value = None
        facts[name] = value
    for table in DATASET_TABLES:
        try:
            facts[f"count_{table}"] = conn.execute(
                text(f"SELECT count(*) FROM {table}")
            ).scalar()
        except Exception:  # noqa: BLE001 - same reason
            facts[f"count_{table}"] = None
    return facts


# ── presentation ─────────────────────────────────────────────────────────────


def redact(dsn: str) -> str:
    """*dsn* with the password replaced by ``***``, or unchanged if it has none.

    Nothing this script prints may carry a credential (AGENTS.md), and every path
    that echoes the DSN — the header, the JSON, an error message — goes through here.
    """
    try:
        return make_url(dsn).render_as_string(hide_password=True)
    except Exception:  # noqa: BLE001 - an unparseable DSN still must not leak
        return make_url("postgresql://").render_as_string(hide_password=True)


def _ms(value: float | None) -> str:
    return "—" if value is None else f"{value:.1f}"


def _dataset_line(facts: Mapping[str, Any]) -> str:
    counts = "  ".join(
        f"{table}={facts.get(f'count_{table}'):,}"
        if isinstance(facts.get(f"count_{table}"), int)
        else f"{table}=?"
        for table in DATASET_TABLES
    )
    return counts


def render_markdown(
    *,
    label: str,
    dsn: str,
    facts: Mapping[str, Any],
    run: BenchRun,
    iterations: int,
    warmup: int,
) -> list[str]:
    """The pasteable block: a header naming the target and its data, then the table."""
    results = run.results
    version = facts.get("server_version") or "unknown"
    server = str(version).split(" on ")[0]
    vector = facts.get("pgvector") or "absent"
    floor = run.floor
    header = [
        f"### `scripts/bench_db.py` — {label}",
        "",
        f"- target: `{redact(dsn)}` · {server} · pgvector {vector}",
        f"- dataset: {_dataset_line(facts)} · newest play {facts.get('newest_play')}",
        f"- {iterations} iterations after {warmup} warm-up · {CONCURRENCY}",
        (
            f"- budget: `{BUDGET_DOC_NAME}` (roadmap H-1) — the targets this table "
            "judges against are read from that document"
        ),
        (
            "- **FLOOR** — `SELECT 1` round trips on this path: "
            f"p50 {_ms(floor.p50_ms)} ms, p95 {_ms(floor.p95_ms)} ms, "
            f"min {_ms(min(floor.samples_ms) if floor.samples_ms else None)}, "
            f"max {_ms(max(floor.samples_ms) if floor.samples_ms else None)} "
            f"({len(floor.samples_ms)} probes). A row near this floor is measuring the "
            "path (proxy + network), not the query."
        ),
        (
            "- p50/p95 are nearest-rank percentiles of measured runs "
            f"(at n={iterations}, p95 is the {max(1, math.ceil(0.95 * iterations))}th value)"
        ),
        "",
        "| # | query | page | rows | p50 ms | p95 ms | min ms | max ms | target p95 ms | verdict |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    rows: list[str] = []
    for index, result in enumerate(results, start=1):
        samples = result.samples_ms
        rows.append(
            "| {n} | `{key}` | {page} | {rows} | {p50} | {p95} | {low} | {high} | "
            "{target:.0f} | {verdict} |".format(
                n=index,
                key=result.bench.key,
                page=result.bench.page,
                rows="—" if result.rows is None else result.rows,
                p50=_ms(result.p50_ms),
                p95=_ms(result.p95_ms),
                low=_ms(min(samples) if samples else None),
                high=_ms(max(samples) if samples else None),
                target=result.bench.target_p95_ms,
                verdict=result.verdict,
            )
        )
        if result.error is not None:
            rows.append(f"| | | | | | | | | | `{result.error}` |")

    subtotals = page_subtotals(results)
    page_lines = [
        "",
        (
            "Per page, Σ p95 of the rows above (the service runs them serially on one "
            "session; the analytics cache is 300 s, so this is a cold render):"
        ),
        "",
        "| page | queries | Σ p95 ms |",
        "|---|---|---|",
    ]
    page_lines.extend(
        f"| {page} | {count} | {total:.1f} |" for page, count, total in subtotals
    )
    return [*header, *rows, *page_lines]


def render_json(
    *,
    label: str,
    dsn: str,
    facts: Mapping[str, Any],
    run: BenchRun,
    iterations: int,
    warmup: int,
) -> str:
    """The same run, machine-readable — what a regression gate consumes."""
    results = run.results
    return json.dumps(
        {
            "label": label,
            "dsn": redact(dsn),
            "budget_doc": BUDGET_DOC_NAME,
            "dataset": {key: str(value) for key, value in facts.items()},
            "iterations": iterations,
            "warmup": warmup,
            "concurrency": CONCURRENCY,
            "floor": {
                "probes": len(run.floor.samples_ms),
                "p50_ms": run.floor.p50_ms,
                "p95_ms": run.floor.p95_ms,
                "min_ms": min(run.floor.samples_ms) if run.floor.samples_ms else None,
                "max_ms": max(run.floor.samples_ms) if run.floor.samples_ms else None,
            },
            "pages": [
                {"page": page, "queries": count, "sum_p95_ms": round(total, 1)}
                for page, count, total in page_subtotals(results)
            ],
            "queries": [
                {
                    "key": result.bench.key,
                    "page": result.bench.page,
                    "rows": result.rows,
                    "p50_ms": result.p50_ms,
                    "p95_ms": result.p95_ms,
                    "min_ms": min(result.samples_ms) if result.samples_ms else None,
                    "max_ms": max(result.samples_ms) if result.samples_ms else None,
                    "target_p95_ms": result.bench.target_p95_ms,
                    "verdict": result.verdict,
                    "note": result.bench.note,
                    "error": result.error,
                }
                for result in results
            ],
        },
        indent=2,
        sort_keys=True,
    )


# ── the target ───────────────────────────────────────────────────────────────


def resolve_dsn(
    explicit: str | None, environ: Mapping[str, str] | None = None
) -> tuple[str, str]:
    """``(dsn, source)``: the flag, else ``DATABASE_URL``, else the app's own DSN.

    The fallback is ``dsn_for(Settings())`` — the ``.env`` every other script here
    already uses — so a run with no arguments measures the database the app is
    actually pointed at, and says which of the three it used.
    """
    env = os.environ if environ is None else environ
    if explicit:
        return explicit, "--database-url"
    if env.get(DATABASE_URL_VAR):
        return env[DATABASE_URL_VAR], DATABASE_URL_VAR
    from spotify_ai.config.settings import Settings, dsn_for

    try:
        return dsn_for(Settings()), ".env (Settings)"
    except Exception as exc:  # noqa: BLE001 - named, never guessed
        raise SystemExit(
            f"bench_db: no target — pass --database-url, set {DATABASE_URL_VAR}, or provide a "
            f"readable .env; the app's own DSN could not be built ({type(exc).__name__})."
        ) from exc


def build_engine(dsn: str) -> Any:
    """An engine for *dsn*, with the app's own bounded connect attempt (KI-022)."""
    from sqlalchemy import create_engine

    from spotify_ai.db.session import _connect_args

    return create_engine(dsn, pool_pre_ping=True, connect_args=_connect_args(dsn))


def seed_target(engine: Any, fixture: Path) -> None:
    """Load ``A-4``'s committed fixture into *engine* using ``A-4``'s own loader.

    The loader is a script, not a library: it reads the module-level ``sync_engine``.
    Loading it by path and pointing that name at this run's engine keeps one fixture
    loader in the repository — a second one here would be a second definition of what
    seeding means, and the two could drift.
    """
    if not fixture.is_file():
        raise SystemExit(f"bench_db: fixture not found: {fixture}")
    spec = importlib.util.spec_from_file_location(
        "bench_db_seed_dev_fixture", SEED_SCRIPT
    )
    if spec is None or spec.loader is None:
        raise SystemExit(f"bench_db: cannot load the fixture loader: {SEED_SCRIPT}")
    loader = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loader)
    # setattr, not attribute syntax: the loader is a script whose engine is a module
    # global, so no type checker can see the name on a ModuleType.
    setattr(loader, "sync_engine", engine)  # noqa: B010 - a script's module global
    loader.main(str(fixture))


# ── entry point ──────────────────────────────────────────────────────────────


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(__doc__ or "").strip().splitlines()[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help=f"target DSN (default: ${DATABASE_URL_VAR}, else the app's own .env DSN)",
    )
    parser.add_argument(
        "--label",
        default=None,
        help="name the target in the output (default: the redacted DSN's host/database)",
    )
    parser.add_argument(
        "--iterations",
        type=int,
        default=DEFAULT_ITERATIONS,
        help=f"measured runs per query (default: {DEFAULT_ITERATIONS})",
    )
    parser.add_argument(
        "--warmup",
        type=int,
        default=DEFAULT_WARMUP,
        help=f"discarded runs per query (default: {DEFAULT_WARMUP})",
    )
    parser.add_argument(
        "--seed",
        action="store_true",
        help="load A-4's committed fixture into the target first (fresh targets only)",
    )
    parser.add_argument(
        "--fixture",
        default=str(DEFAULT_FIXTURE),
        help=f"fixture to seed with (default: {DEFAULT_FIXTURE.name})",
    )
    parser.add_argument(
        "--only",
        action="append",
        default=[],
        metavar="KEY",
        help="run one query by key; repeatable (default: all ten)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="machine-readable output instead of the table",
    )
    parser.add_argument(
        "--no-fail-on-breach",
        action="store_true",
        help="measure and report without the non-zero exit on a missed target",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.iterations < 1:
        raise SystemExit("bench_db: --iterations must be at least 1")
    if args.warmup < 0:
        raise SystemExit("bench_db: --warmup cannot be negative")

    queries = QUERIES
    if args.only:
        wanted = set(args.only)
        known = {query.key for query in QUERIES}
        unknown = sorted(wanted - known)
        if unknown:
            raise SystemExit(
                f"bench_db: unknown query key(s) {unknown}; known keys: {sorted(known)}"
            )
        queries = tuple(query for query in QUERIES if query.key in wanted)

    dsn, source = resolve_dsn(args.database_url)
    label = args.label or redact(dsn)

    # The source is always printed, and printed before anything is connected: an inherited
    # DATABASE_URL in the shell beats the app's own .env, so a run that measured the wrong
    # database must be visible in the first line of its own output rather than inferred from
    # the p95s — and a DSN no driver can load has to leave with exit 2 and its reason named,
    # because a traceback is not a reproducible measurement (H-1).
    print(f"bench_db: target {redact(dsn)} (from {source})")

    try:
        engine = build_engine(dsn)
    except Exception as exc:  # noqa: BLE001 - exit 2, with the reason named
        print(
            f"bench_db: cannot build an engine for that target — {type(exc).__name__}: "
            f"{str(exc).splitlines()[0]}"
        )
        print("bench_db: nothing was simulated; fix the DSN and re-run.")
        return 2

    if args.seed:
        print(f"bench_db: seeding {redact(dsn)} from {Path(args.fixture).name}")
        seed_target(engine, Path(args.fixture))
    try:
        with engine.connect() as conn:
            facts = dataset_facts(conn)
    except Exception as exc:  # noqa: BLE001 - exit 2, with the reason named
        print(
            f"bench_db: cannot reach the target — {type(exc).__name__}: {str(exc).splitlines()[0]}"
        )
        print("bench_db: nothing was simulated; fix the DSN or the proxy and re-run.")
        return 2

    run = run_benchmark(engine, queries, iterations=args.iterations, warmup=args.warmup)

    if args.json:
        print(
            render_json(
                label=label,
                dsn=dsn,
                facts=facts,
                run=run,
                iterations=args.iterations,
                warmup=args.warmup,
            )
        )
    else:
        for line in render_markdown(
            label=label,
            dsn=dsn,
            facts=facts,
            run=run,
            iterations=args.iterations,
            warmup=args.warmup,
        ):
            print(line)

    breached = run.breaches
    if breached and not args.no_fail_on_breach:
        names = ", ".join(
            f"{result.bench.key} ({result.verdict})" for result in breached
        )
        print(
            f"bench_db: FAIL — {len(breached)} of {len(run.results)} outside target: {names}"
        )
        return 1
    if breached:
        names = ", ".join(
            f"{result.bench.key} ({result.verdict})" for result in breached
        )
        print(
            f"bench_db: {len(breached)} of {len(run.results)} outside target: {names}"
        )
    else:
        print(
            f"bench_db: PASS — all {len(run.results)} queries inside their p95 target"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
