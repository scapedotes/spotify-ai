#!/usr/bin/env python3
"""Inspect PostgreSQL planner-stat staleness, missing-data coverage, and run ANALYZE.

Read-only by default. Pass ``--analyze`` to execute ``ANALYZE`` across core tables
(or combine ``--analyze --dry-run`` to preview which tables would be analyzed).

Usage:
    uv run python scripts/db_health_and_analyze.py
    uv run python scripts/db_health_and_analyze.py --json
    uv run python scripts/db_health_and_analyze.py --analyze --dry-run
    uv run python scripts/db_health_and_analyze.py --analyze
"""

import argparse
import asyncio
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
import json
import sys
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.db.session import async_session_factory

#: Core application tables monitored for planner-stat staleness and ``ANALYZE``.
CORE_TABLES: tuple[str, ...] = (
    "listening_history",
    "tracks",
    "albums",
    "artists",
    "track_features",
    "semantic_vibe_vectors",
    "user_playlists",
    "playlist_tracks",
    "conversation_memory",
    "saved_tracks",
    "chat_messages",
)

#: Absolute modified-row threshold above which an analyzed table is considered stale.
STALE_MOD_ABS_THRESHOLD: int = 1000

#: Relative modified-row ratio above which an analyzed table is considered stale.
STALE_MOD_RATIO_THRESHOLD: float = 0.10


@dataclass(frozen=True)
class CoverageQuerySpec:
    """Specification for one missing-data coverage check."""

    metric: str
    sql: str


#: Core missing-data coverage checks matching the data-completeness audit.
COVERAGE_SPECS: tuple[CoverageQuerySpec, ...] = (
    CoverageQuerySpec(
        metric="tracks.image_url",
        sql=(
            "SELECT COUNT(*) AS total, "
            "COUNT(*) FILTER (WHERE image_url IS NULL OR BTRIM(image_url) = '') AS missing "
            "FROM tracks"
        ),
    ),
    CoverageQuerySpec(
        metric="track_features",
        sql=(
            "SELECT COUNT(*) AS total, "
            "COUNT(*) FILTER (WHERE tf.track_id IS NULL) AS missing "
            "FROM tracks t "
            "LEFT JOIN track_features tf ON tf.track_id = t.id"
        ),
    ),
    CoverageQuerySpec(
        metric="semantic_vibe_vectors",
        sql=(
            "SELECT COUNT(*) AS total, "
            "COUNT(*) FILTER (WHERE sv.track_id IS NULL OR sv.semantic_vibe_vector IS NULL) AS missing "
            "FROM tracks t "
            "LEFT JOIN semantic_vibe_vectors sv ON sv.track_id = t.id"
        ),
    ),
    CoverageQuerySpec(
        metric="artists.genres",
        sql=(
            "SELECT COUNT(*) AS total, "
            "COUNT(*) FILTER ("
            "  WHERE genres IS NULL "
            "     OR jsonb_typeof(genres) != 'array' "
            "     OR jsonb_array_length(genres) = 0"
            ") AS missing "
            "FROM artists"
        ),
    ),
    CoverageQuerySpec(
        metric="user_playlists.total_duration_ms",
        sql=(
            "SELECT COUNT(*) AS total, "
            "COUNT(*) FILTER (WHERE total_duration_ms IS NULL OR total_duration_ms <= 0) AS missing "
            "FROM user_playlists"
        ),
    ),
    CoverageQuerySpec(
        metric="conversation_memory.memory_vector",
        sql=(
            "SELECT COUNT(*) AS total, "
            "COUNT(*) FILTER (WHERE memory_vector IS NULL) AS missing "
            "FROM conversation_memory"
        ),
    ),
)

_PG_STAT_TABLES_SQL = text(
    """
    SELECT
        relname AS table_name,
        COALESCE(n_live_tup, 0) AS n_live_tup,
        COALESCE(n_dead_tup, 0) AS n_dead_tup,
        COALESCE(n_mod_since_analyze, 0) AS n_mod_since_analyze,
        last_analyze,
        last_autoanalyze
    FROM pg_stat_user_tables
    WHERE schemaname = 'public'
      AND relname = ANY(:tables)
    ORDER BY relname
    """
)


@dataclass(frozen=True)
class TableStat:
    """Planner statistics summary for one PostgreSQL user table."""

    table_name: str
    n_live_tup: int
    n_dead_tup: int
    n_mod_since_analyze: int
    last_analyze: str | None
    last_autoanalyze: str | None
    stale: bool


@dataclass(frozen=True)
class CoverageMetric:
    """Missing-data coverage summary for one tracked table or column."""

    metric: str
    total: int
    present: int
    missing: int
    missing_pct: float
    coverage_pct: float
    error: str | None = None


@dataclass(frozen=True)
class HealthReport:
    """Complete DB health, planner-staleness, and coverage report."""

    mode: str
    tables: list[TableStat]
    stale_table_count: int
    coverage: list[CoverageMetric]
    analyzed_tables: list[str]
    planned_analyze_tables: list[str]

    def to_dict(self) -> dict[str, Any]:
        """Serialize the report to a JSON-friendly dictionary."""
        return {
            "mode": self.mode,
            "stale_table_count": self.stale_table_count,
            "tables": [asdict(item) for item in self.tables],
            "coverage": [asdict(item) for item in self.coverage],
            "analyzed_tables": list(self.analyzed_tables),
            "planned_analyze_tables": list(self.planned_analyze_tables),
        }


def _format_timestamp(value: Any) -> str | None:
    """Convert a timestamp returned by Postgres into an ISO-8601 string or None."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def is_table_stale(
    n_live_tup: int,
    n_mod_since_analyze: int,
    last_analyze: Any,
    last_autoanalyze: Any,
) -> bool:
    """Return True when planner stats are missing or significantly behind writes."""
    if last_analyze is None and last_autoanalyze is None:
        return True
    if n_mod_since_analyze >= STALE_MOD_ABS_THRESHOLD:
        return True
    if (
        n_live_tup > 0
        and (n_mod_since_analyze / n_live_tup) >= STALE_MOD_RATIO_THRESHOLD
    ):
        return True
    return False


def compute_coverage_metric(
    metric: str,
    total: int,
    missing: int,
    error: str | None = None,
) -> CoverageMetric:
    """Build a :class:`CoverageMetric` with clamped counts and percentages."""
    safe_total = max(0, int(total))
    safe_missing = min(safe_total, max(0, int(missing)))
    present = safe_total - safe_missing
    if safe_total == 0:
        missing_pct = 0.0
        coverage_pct = 0.0 if error else 100.0
    else:
        missing_pct = round((safe_missing / safe_total) * 100.0, 2)
        coverage_pct = round((present / safe_total) * 100.0, 2)
    return CoverageMetric(
        metric=metric,
        total=safe_total,
        present=present,
        missing=safe_missing,
        missing_pct=missing_pct,
        coverage_pct=coverage_pct,
        error=error,
    )


def validate_tables(tables: Sequence[str]) -> list[str]:
    """Validate requested table names against :data:`CORE_TABLES`."""
    allowed = set(CORE_TABLES)
    validated: list[str] = []
    seen: set[str] = set()
    for name in tables:
        cleaned = name.strip()
        if not cleaned:
            continue
        if cleaned not in allowed:
            raise ValueError(
                f"Unsupported table {cleaned!r}; expected one of: {', '.join(CORE_TABLES)}"
            )
        if cleaned not in seen:
            seen.add(cleaned)
            validated.append(cleaned)
    return validated


async def fetch_table_stats(
    session: AsyncSession,
    tables: Sequence[str] = CORE_TABLES,
) -> list[TableStat]:
    """Read ``pg_stat_user_tables`` staleness stats for *tables*."""
    target_tables = validate_tables(tables)
    if not target_tables:
        return []
    result = await session.execute(_PG_STAT_TABLES_SQL, {"tables": target_tables})
    stats: list[TableStat] = []
    for row in result.mappings().all():
        n_live = int(row.get("n_live_tup") or 0)
        n_dead = int(row.get("n_dead_tup") or 0)
        n_mod = int(row.get("n_mod_since_analyze") or 0)
        last_analyze = row.get("last_analyze")
        last_autoanalyze = row.get("last_autoanalyze")
        stats.append(
            TableStat(
                table_name=str(row["table_name"]),
                n_live_tup=n_live,
                n_dead_tup=n_dead,
                n_mod_since_analyze=n_mod,
                last_analyze=_format_timestamp(last_analyze),
                last_autoanalyze=_format_timestamp(last_autoanalyze),
                stale=is_table_stale(n_live, n_mod, last_analyze, last_autoanalyze),
            )
        )
    return stats


async def fetch_coverage_metrics(
    session: AsyncSession,
    specs: Sequence[CoverageQuerySpec] = COVERAGE_SPECS,
) -> list[CoverageMetric]:
    """Run read-only missing-data coverage queries across core tables."""
    metrics: list[CoverageMetric] = []
    for spec in specs:
        try:
            result = await session.execute(text(spec.sql))
            row = result.mappings().first()
            total = int(row["total"] or 0) if row is not None else 0
            missing = int(row["missing"] or 0) if row is not None else 0
            metrics.append(compute_coverage_metric(spec.metric, total, missing))
        except Exception as exc:  # noqa: BLE001
            await session.rollback()
            metrics.append(compute_coverage_metric(spec.metric, 0, 0, error=str(exc)))
    return metrics


async def analyze_tables(
    session: AsyncSession,
    tables: Sequence[str] = CORE_TABLES,
    *,
    dry_run: bool = False,
) -> tuple[list[str], list[str]]:
    """Run ``ANALYZE`` on validated *tables*, or return the planned list on dry-run.

    Returns ``(analyzed_tables, planned_tables)``.
    """
    target_tables = validate_tables(tables)
    if dry_run:
        return [], target_tables
    analyzed: list[str] = []
    for table_name in target_tables:
        await session.execute(text(f"ANALYZE {table_name}"))
        analyzed.append(table_name)
    await session.commit()
    return analyzed, []


async def collect_health_report(
    session: AsyncSession,
    *,
    run_analyze: bool = False,
    dry_run: bool = False,
    tables: Sequence[str] = CORE_TABLES,
) -> HealthReport:
    """Collect planner staleness, missing-data coverage, and optional ``ANALYZE``."""
    target_tables = validate_tables(tables)
    analyzed_tables: list[str] = []
    planned_analyze_tables: list[str] = []

    if run_analyze:
        analyzed_tables, planned_analyze_tables = await analyze_tables(
            session,
            target_tables,
            dry_run=dry_run,
        )
        mode = "dry-run" if dry_run else "analyze"
    else:
        mode = "dry-run" if dry_run else "read-only"

    table_stats = await fetch_table_stats(session, target_tables)
    coverage = await fetch_coverage_metrics(session)
    stale_count = sum(1 for item in table_stats if item.stale)

    return HealthReport(
        mode=mode,
        tables=table_stats,
        stale_table_count=stale_count,
        coverage=coverage,
        analyzed_tables=analyzed_tables,
        planned_analyze_tables=planned_analyze_tables,
    )


def format_text_report(report: HealthReport) -> str:
    """Render a human-readable CLI summary table for *report*."""
    lines: list[str] = [
        f"PostgreSQL Health & Coverage Report (mode={report.mode})",
        "=" * 72,
        "",
        f"Planner Stats (pg_stat_user_tables) — {report.stale_table_count} stale table(s):",
        f"{'Table':<24} {'n_live_tup':>12} {'mod_since':>11} {'last_analyze':<26} {'Status'}",
        "-" * 86,
    ]
    for stat in report.tables:
        last_ts = stat.last_analyze or stat.last_autoanalyze or "NEVER"
        status = "STALE" if stat.stale else "OK"
        lines.append(
            f"{stat.table_name:<24} {stat.n_live_tup:>12,} {stat.n_mod_since_analyze:>11,} "
            f"{last_ts:<26} {status}"
        )

    lines.extend(
        [
            "",
            "Core Missing-Data Coverage:",
            f"{'Metric':<36} {'Total':>10} {'Missing':>10} {'Missing %':>10} {'Coverage %':>11}",
            "-" * 82,
        ]
    )
    for item in report.coverage:
        if item.error:
            lines.append(f"{item.metric:<36} ERROR: {item.error}")
        else:
            lines.append(
                f"{item.metric:<36} {item.total:>10,} {item.missing:>10,} "
                f"{item.missing_pct:>9.2f}% {item.coverage_pct:>10.2f}%"
            )

    if report.analyzed_tables:
        lines.extend(["", f"ANALYZE executed on: {', '.join(report.analyzed_tables)}"])
    elif report.planned_analyze_tables:
        lines.extend(
            [
                "",
                f"DRY-RUN — would execute ANALYZE on: {', '.join(report.planned_analyze_tables)}",
            ]
        )

    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    """Construct the CLI argument parser."""
    parser = argparse.ArgumentParser(
        description=(
            "Inspect PostgreSQL pg_stat_user_tables staleness and core missing-data "
            "coverage. Read-only by default; pass --analyze to run ANALYZE."
        )
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Read-only preview mode; when combined with --analyze, prints planned tables without executing ANALYZE.",
    )
    parser.add_argument(
        "--analyze",
        action="store_true",
        help="Execute ANALYZE on core PostgreSQL tables (skipped when --dry-run is also set).",
    )
    parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Emit machine-readable JSON output to stdout.",
    )
    return parser


async def _run_async(args: argparse.Namespace) -> HealthReport:
    """Open an async DB session via ``async_session_factory`` and collect the report."""
    async with async_session_factory() as session:
        return await collect_health_report(
            session,
            run_analyze=bool(args.analyze),
            dry_run=bool(args.dry_run),
        )


def run_cli(argv: Sequence[str] | None = None) -> int:
    """Entry point for CLI execution."""
    parser = build_parser()
    args = parser.parse_args(argv)
    report = asyncio.run(_run_async(args))
    if args.as_json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        print(format_text_report(report))
    return 0


def main() -> None:
    """Run CLI and exit with its return code."""
    sys.exit(run_cli())


if __name__ == "__main__":
    main()
