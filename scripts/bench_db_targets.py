#!/usr/bin/env python3
"""H-3 / H-4's target harness: put a source's data into a candidate target, then benchmark both.

``H-2`` owns the *measurement*: ``scripts/bench_db.py`` runs the app's own ten queries against one
``DATABASE_URL`` and judges them against the budget in ``docs/performance-budget.md``.  This file
owns the two things ``H-3`` (the containerised Postgres 17 + pgvector) and ``H-4`` (a serverless
managed Postgres) need on top of it:

* **putting the same data there.**  A candidate target starts empty, and ``bench_db.py --seed``
  loads ``A-4``'s sixteen-play fixture — the right thing for a smoke test and the wrong thing for a
  rung comparison, because sixteen plays fit in a page cache.  ``copy`` moves a *documented slice*
  of a source database — by default the whole table — into a target that already carries the
  schema.
* **reading two runs together.**  ``compare`` calls ``bench_db``'s own ``run_benchmark`` — never a
  second copy of it — against the source and the target and prints one table, so "same data, same
  queries, another engine" is a row a reader can check rather than a claim to be trusted.

The slice is deterministic and printed with every run.  :func:`plan_slice` takes either the whole
table (a request for more rows than exist is the whole table, not an error) or the most recent *N*
rows by ``ts`` — a trailing thirty-day window stays populated either way.  A partial slice changes
what the aggregate queries return, so the comparison only holds when both sides were given the same
slice; the output says which slice each side was measured on.

Usage::

    # the whole listening_history + tracks + playlist_tracks, into a target with the schema
    uv run python scripts/bench_db_targets.py copy \\
        --source "$BASELINE_DSN" --target "$TARGET_DSN"

    # a documented slice, for a target that cannot hold the whole dataset
    uv run python scripts/bench_db_targets.py copy \\
        --source "$BASELINE_DSN" --target "$TARGET_DSN" --plays 100000

    # the comparison table: H-2's own benchmark against each side
    uv run python scripts/bench_db_targets.py compare \\
        --source "$BASELINE_DSN" --source-label "Cloud SQL baseline" \\
        --target "$TARGET_DSN" --target-label "H-3 container"

No credential is printed: every DSN this file echoes goes through ``bench_db``'s ``redact``.
"""

import argparse
import importlib.util
import io
import json
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import make_url

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

#: ``H-2``'s harness, loaded by path — it is a script, not an importable module, and this file
#: must reuse its ``run_benchmark``/``QUERIES``/``percentile`` rather than re-derive them.
BENCH_SCRIPT = REPO_ROOT / "scripts" / "bench_db.py"

#: The table whose row count defines a slice's size: the largest, and the one every trailing
#: window reads.
DEFAULT_SLICE_TABLE = "listening_history"
#: The column the "recent" slice orders by.  ``ts`` is the play's own timestamp; the newest rows
#: are the ones a thirty-day window needs, so the slice keeps the app's queries meaningful.
DEFAULT_SLICE_ORDER = "ts"

#: The tables a candidate target is copied from, in dependency order (plays reference tracks).
DEFAULT_TABLES: tuple[str, ...] = (
    "artists",
    "albums",
    "tracks",
    "listening_history",
    "playlist_tracks",
)


def _load_bench_db() -> Any:
    """Import ``scripts/bench_db.py`` by path, exactly the way it imports the fixture loader.

    A script is not a module: it has no package, so it is loaded from its file.  Importing it also
    runs its budget-document check, which is wanted — a harness that cannot read the budget must
    not silently measure against a number nobody agreed to.
    """
    spec = importlib.util.spec_from_file_location(
        "bench_db_targets_bench", BENCH_SCRIPT
    )
    if spec is None or spec.loader is None:
        raise SystemExit(f"bench_db_targets: cannot load the benchmark: {BENCH_SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


BENCH = _load_bench_db()


def percentile(values: Sequence[float], q: float) -> float:
    """``H-2``'s nearest-rank percentile — one definition, re-used, not re-implemented.

    Re-exported so this file's own tests exercise the *same* function the measurements below use;
    a second implementation here would be a second answer to "what is p95".
    """
    return BENCH.percentile(values, q)


def redact(dsn: str) -> str:
    """*dsn* with the password replaced by ``***`` (``bench_db``'s redaction)."""
    return BENCH.redact(dsn)


# ── the slice ────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class SliceSpec:
    """Which rows a target is given — the one data decision this harness owns.

    ``mode`` is ``"all"`` (every row, ``limit`` is ``None``) or ``"recent"`` (the newest ``limit``
    rows by :attr:`order_by`).  The spec is frozen and printed, so a reader can reproduce the exact
    slice a number was measured on.
    """

    table: str
    mode: str
    limit: int | None
    order_by: str

    def describe(self) -> str:
        """A one-line, credential-free description of the slice, for the output header."""
        if self.mode == "all":
            return f"all of {self.table}"
        return f"newest {self.limit:,} of {self.table} by {self.order_by}"


def plan_slice(
    total_rows: int,
    requested: int | None,
    *,
    table: str = DEFAULT_SLICE_TABLE,
    order_by: str = DEFAULT_SLICE_ORDER,
) -> SliceSpec:
    """The slice for *total_rows* when *requested* rows were asked for.

    A request for more rows than the table holds is the **whole table**, not an error: the caller
    cannot always know the source size in advance, and "give me a million" against a table of
    271,731 means "all of it".  ``requested`` of ``None`` is the same thing spelled deliberately.
    A request for zero rows or fewer is refused — a slice of nothing is a target that will
    measure a page cache.
    """
    if total_rows < 0:
        raise ValueError(f"plan_slice: total_rows cannot be negative, got {total_rows}")
    if requested is None or requested >= total_rows:
        return SliceSpec(table=table, mode="all", limit=None, order_by=order_by)
    if requested < 1:
        raise ValueError(f"plan_slice: a slice of {requested} rows is not a slice")
    return SliceSpec(table=table, mode="recent", limit=requested, order_by=order_by)


def extract_sql(spec: SliceSpec) -> str:
    """The ``SELECT`` that pulls *spec*'s rows, deterministic so two copies agree.

    ``"all"`` carries no ``ORDER BY`` — every row is taken, and ordering a full-table copy only
    costs a sort.  ``"recent"`` orders by ``order_by`` descending and takes ``limit`` rows; the
    order is what makes the same slice reproducible on a re-run.
    """
    base = f"SELECT * FROM {spec.table}"
    if spec.mode == "all":
        return base
    return f"{base} ORDER BY {spec.order_by} DESC LIMIT {spec.limit}"


def count_rows(engine: Any, table: str) -> int:
    """``count(*)`` of *table*, or ``0`` when the table does not exist yet."""
    try:
        with engine.connect() as conn:
            return int(
                conn.execute(text(f"SELECT count(*) FROM {table}")).scalar() or 0
            )
    except Exception:  # noqa: BLE001 - an absent table is a fact, not a crash
        return 0


def copy_slice(
    source_engine: Any,
    target_engine: Any,
    spec: SliceSpec,
    *,
    truncate: bool = False,
) -> int:
    """Stream *spec* from *source_engine* into *target_engine*; return the rows written.

    The stream is Postgres's own ``COPY`` text format end to end (``COPY (SELECT …) TO STDOUT`` on
    the source, ``COPY table FROM STDIN`` on the target), so nothing is re-parsed in Python and a
    type the source can encode the target can decode.  The target table must already exist with the
    same columns; building the schema is ``bootstrap_schema.py`` / the migrations' job, not this
    file's.
    """
    sql = extract_sql(spec)
    # ``raw_connection`` hands back the driver's own connection, whose ``cursor()`` carries
    # ``copy_expert`` — psycopg2's COPY stream, which no SQLAlchemy connection type exposes.
    source = source_engine.raw_connection()
    target = target_engine.raw_connection()
    try:
        source_cursor = source.cursor()
        target_cursor = target.cursor()
        try:
            if truncate:
                target_cursor.execute(f"TRUNCATE {spec.table}")
            buffer = io.StringIO()
            source_cursor.copy_expert(f"COPY ({sql}) TO STDOUT", buffer)
            buffer.seek(0)
            target_cursor.copy_expert(f"COPY {spec.table} FROM STDIN", buffer)
            written = int(target_cursor.rowcount)
        finally:
            source_cursor.close()
            target_cursor.close()
        target.commit()
    finally:
        source.close()
        target.close()
    return written


# ── the comparison ───────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ComparisonRow:
    """One query on two targets: what each measured, and the p95 ratio between them."""

    key: str
    source_p50_ms: float | None
    source_p95_ms: float | None
    target_p50_ms: float | None
    target_p95_ms: float | None
    source_verdict: str
    target_verdict: str

    @property
    def delta_p95_ms(self) -> float | None:
        """``source p95 − target p95``: positive means the target is faster."""
        if self.source_p95_ms is None or self.target_p95_ms is None:
            return None
        return self.source_p95_ms - self.target_p95_ms

    @property
    def speedup(self) -> float | None:
        """``source p95 ÷ target p95``: ``2.0`` means the target is twice as fast."""
        if (
            self.source_p95_ms is None
            or self.target_p95_ms is None
            or self.target_p95_ms == 0
        ):
            return None
        return self.source_p95_ms / self.target_p95_ms


def comparison_rows(source_run: Any, target_run: Any) -> list[ComparisonRow]:
    """Pair two ``bench_db`` runs by query key, in the source run's order.

    The runs are matched on the app's own query key rather than on position, so a target that
    could not run one statement still produces a row for it (as an ``ERROR``/``None``) instead of
    shifting every later query against the wrong one.
    """
    by_key = {result.bench.key: result for result in target_run.results}
    rows: list[ComparisonRow] = []
    for source in source_run.results:
        key = source.bench.key
        target = by_key.get(key)
        rows.append(
            ComparisonRow(
                key=key,
                source_p50_ms=source.p50_ms,
                source_p95_ms=source.p95_ms,
                target_p50_ms=None if target is None else target.p50_ms,
                target_p95_ms=None if target is None else target.p95_ms,
                source_verdict=source.verdict,
                target_verdict="NOT RUN" if target is None else target.verdict,
            )
        )
    return rows


def _ms(value: float | None) -> str:
    return "—" if value is None else f"{value:.1f}"


def render_comparison(
    *,
    source_label: str,
    source_dsn: str,
    source_run: Any,
    source_spec: SliceSpec | None,
    target_label: str,
    target_dsn: str,
    target_run: Any,
    target_spec: SliceSpec | None,
    iterations: int,
    warmup: int,
) -> list[str]:
    """The pasteable comparison block: two targets' headers, then one row per query."""
    bench = BENCH
    lines = [
        f"### `scripts/bench_db_targets.py` — {source_label} vs {target_label}",
        "",
        f"- source: `{redact(source_dsn)}` ({source_label})"
        + (f" · slice {source_spec.describe()}" if source_spec else ""),
        f"- target: `{redact(target_dsn)}` ({target_label})"
        + (f" · slice {target_spec.describe()}" if target_spec else ""),
        f"- {iterations} iterations after {warmup} warm-up · same queries on both sides "
        "(H-2's registry, read from `spotify_ai.db.queries`)",
        (
            "- **FLOOR** — `SELECT 1` round trips: "
            f"source {_ms(source_run.floor.p50_ms)}/{_ms(source_run.floor.p95_ms)} ms, "
            f"target {_ms(target_run.floor.p50_ms)}/{_ms(target_run.floor.p95_ms)} ms "
            "(p50/p95). A row near its side's floor is measuring the path, not the query."
        ),
        "- p50/p95 are nearest-rank percentiles (H-2's `percentile`); "
        f"at n={iterations}, p95 is the {max(1, bench.math.ceil(0.95 * iterations))}th value",
        "",
        f"| # | query | {source_label} p50 | {source_label} p95 | "
        f"{target_label} p50 | {target_label} p95 | Δ p95 | source ÷ target |",
        "|---|---|---|---|---|---|---|---|",
    ]
    rows = comparison_rows(source_run, target_run)
    for index, row in enumerate(rows, start=1):
        speedup = row.speedup
        lines.append(
            "| {n} | `{key}` | {s50} | {s95} | {t50} | {t95} | {d} | {x} |".format(
                n=index,
                key=row.key,
                s50=_ms(row.source_p50_ms),
                s95=_ms(row.source_p95_ms),
                t50=_ms(row.target_p50_ms),
                t95=_ms(row.target_p95_ms),
                d=_ms(row.delta_p95_ms),
                x="—" if speedup is None else f"{speedup:.1f}×",
            )
        )
    return lines


def _engine_for(dsn: str) -> Any:
    """A synchronous engine for *dsn*, built with ``bench_db``'s own bounded connect attempt."""
    return BENCH.build_engine(dsn)


def _describe_dsn(dsn: str) -> str:
    """The redacted host/database of *dsn*, for a label default."""
    url = make_url(dsn)
    return f"{url.host}/{url.database}"


#: Environment names an endpoint may be given by, so a password stays out of ``ps``.
SOURCE_URL_VAR = "TARGET_BENCH_SOURCE_URL"
TARGET_URL_VAR = "TARGET_BENCH_TARGET_URL"


def resolve_endpoints(args: argparse.Namespace) -> tuple[str, str]:
    """*args*' two DSNs, each falling back to its environment variable.

    A DSN carries a password, and a password in ``argv`` is a password in every other process's
    ``ps``.  The flag is kept for a target that has no secret (a local container); the environment
    variable is the path for one that has (a managed instance).
    """
    source = args.source or os.environ.get(SOURCE_URL_VAR)
    target = args.target or os.environ.get(TARGET_URL_VAR)
    if not source or not target:
        raise SystemExit(
            "bench_db_targets: pass --source/--target or set "
            f"{SOURCE_URL_VAR} / {TARGET_URL_VAR}"
        )
    return source, target


# ── entry point ──────────────────────────────────────────────────────────────


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(__doc__ or "").strip().splitlines()[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def add_common(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--source",
            default=None,
            help=(
                "the DSN data is read from; falls back to $"
                + SOURCE_URL_VAR
                + ", so a password need not appear in the process arguments"
            ),
        )
        p.add_argument(
            "--source-label", default=None, help="name the source in the output"
        )
        p.add_argument(
            "--target",
            default=None,
            help="the DSN data is written to; falls back to $" + TARGET_URL_VAR,
        )
        p.add_argument(
            "--target-label", default=None, help="name the target in the output"
        )

    copy_cmd = sub.add_parser("copy", help="move a documented slice into the target")
    add_common(copy_cmd)
    copy_cmd.add_argument(
        "--plays",
        type=int,
        default=None,
        help="most recent N plays (default: all of them)",
    )
    copy_cmd.add_argument(
        "--tables",
        nargs="*",
        default=list(DEFAULT_TABLES),
        help=f"tables to copy, in order (default: {' '.join(DEFAULT_TABLES)})",
    )
    copy_cmd.add_argument(
        "--truncate",
        action="store_true",
        help="TRUNCATE each target table first (idempotent re-runs)",
    )

    compare_cmd = sub.add_parser(
        "compare", help="run H-2's benchmark against both sides"
    )
    add_common(compare_cmd)
    compare_cmd.add_argument("--iterations", type=int, default=BENCH.DEFAULT_ITERATIONS)
    compare_cmd.add_argument("--warmup", type=int, default=BENCH.DEFAULT_WARMUP)
    compare_cmd.add_argument(
        "--plays",
        type=int,
        default=None,
        help="the slice size being reported (documentation only; does not write)",
    )
    compare_cmd.add_argument(
        "--json", action="store_true", help="machine-readable output"
    )
    return parser


def _cmd_copy(args: argparse.Namespace) -> int:
    source_dsn, target_dsn = resolve_endpoints(args)
    source = _engine_for(source_dsn)
    target = _engine_for(target_dsn)
    for table in args.tables:
        total = count_rows(source, table)
        spec = plan_slice(total, args.plays, table=table)
        written = copy_slice(source, target, spec, truncate=args.truncate)
        print(f"copy: {table}: {spec.describe()} → {written:,} rows written")
    return 0


def _cmd_compare(args: argparse.Namespace) -> int:
    source_dsn, target_dsn = resolve_endpoints(args)
    source_label = args.source_label or _describe_dsn(source_dsn)
    target_label = args.target_label or _describe_dsn(target_dsn)
    source_engine = _engine_for(source_dsn)
    target_engine = _engine_for(target_dsn)

    source_run = BENCH.run_benchmark(
        source_engine, BENCH.QUERIES, iterations=args.iterations, warmup=args.warmup
    )
    target_run = BENCH.run_benchmark(
        target_engine, BENCH.QUERIES, iterations=args.iterations, warmup=args.warmup
    )

    source_spec = None
    target_spec = None
    if args.plays is not None:
        # ``compare`` does not write, but a reader still needs to know what slice the target was
        # left holding; it is read, not assumed.
        target_total = count_rows(target_engine, DEFAULT_SLICE_TABLE)
        target_spec = plan_slice(target_total, args.plays)

    if args.json:
        rows = comparison_rows(source_run, target_run)
        print(
            json.dumps(
                {
                    "source": {"label": source_label, "dsn": redact(source_dsn)},
                    "target": {"label": target_label, "dsn": redact(target_dsn)},
                    "iterations": args.iterations,
                    "warmup": args.warmup,
                    "rows": [
                        {
                            "key": row.key,
                            "source_p50_ms": row.source_p50_ms,
                            "source_p95_ms": row.source_p95_ms,
                            "target_p50_ms": row.target_p50_ms,
                            "target_p95_ms": row.target_p95_ms,
                            "delta_p95_ms": row.delta_p95_ms,
                            "speedup": row.speedup,
                            "source_verdict": row.source_verdict,
                            "target_verdict": row.target_verdict,
                        }
                        for row in rows
                    ],
                },
                indent=2,
                sort_keys=True,
            )
        )
        return 0

    for line in render_comparison(
        source_label=source_label,
        source_dsn=source_dsn,
        source_run=source_run,
        source_spec=source_spec,
        target_label=target_label,
        target_dsn=target_dsn,
        target_run=target_run,
        target_spec=target_spec,
        iterations=args.iterations,
        warmup=args.warmup,
    ):
        print(line)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if getattr(args, "iterations", 1) < 1:
        raise SystemExit("bench_db_targets: --iterations must be at least 1")
    if args.command == "copy":
        return _cmd_copy(args)
    return _cmd_compare(args)


if __name__ == "__main__":
    raise SystemExit(main())
