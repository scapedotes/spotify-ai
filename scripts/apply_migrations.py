"""Ordered, idempotent, re-runnable migration runner and schema-drift guard.

Roadmap item **I-11**: *database discipline*.  The runner owns three guarantees:

1. **Ordered & recorded.**  A ``schema_migrations`` ledger table records one row
   per applied file (filename, checksum, statement count, applied_at).  Only
   files absent from the ledger are applied, so a second run is a no-op.
2. **Interrupt-safe.**  Every file is applied inside a single transaction
   together with its ledger row.  If the process dies (or a statement raises)
   halfway through a file, the transaction aborts: the DDL rolls back *and* no
   ledger row is written, so a partial migration never claims success and the
   next run retries it from the top.
3. **Drift-guarded.**  :func:`schema_hash` delegates to ``scripts/env_check.py``
   (roadmap A-3) and :func:`drift_lines` names the exact relation, column, index
   or constraint that differs from the recorded golden schema.

Where the ledger lives
----------------------
``migrations.schema_migrations`` — a dedicated ``migrations`` schema, *not*
``public``.  ``env_check``'s schema hash covers ``public`` only, so keeping the
bookkeeping out of ``public`` means creating the ledger cannot, by itself, look
like schema drift.

The ordering rule (why ``001_rollback.sql`` and ``001b_…`` behave as they do)
---------------------------------------------------------------------------
A file in ``migrations/`` is one of two things, decided by its name alone:

* **Forward migration** — ``<number><suffix>_<slug>.sql`` where ``<number>`` is
  one or more digits and ``<suffix>`` is zero or more lowercase letters
  (``001_schema_expansion.sql``, ``001b_backfill_feature_vector.sql``).
  These are applied by the runner.
* **Rollback** — any name ending in ``_rollback.sql``.  A rollback is a manual,
  operator-invoked undo of a forward file; the runner **never** applies one and
  they are excluded from the forward plan before any other parsing happens.

Forward files are sorted by ``(int(number), suffix, filename)``.  The integer is
the major order; the letter suffix breaks ties inside the same number; the
filename is the final, deterministic tie-breaker.  So ``001`` < ``001b`` <
``002`` — the ``b`` file is a data migration that must run immediately after the
``001`` schema file and before ``002``, and the sort key encodes exactly that.
:func:`migration_plan` asserts the rule instead of trusting it: an unrecognised
``.sql`` name is a hard error, not a silently skipped file.

Bootstrapping an existing database
----------------------------------
The ledger did not exist before I-11, so the first run against an already-migrated
database must *record* the files as applied without executing them::

    uv run python scripts/apply_migrations.py --baseline
    uv run python scripts/apply_migrations.py            # now a no-op

``--baseline`` is refused unless the ledger is empty.  Applying without it to a
database whose ledger is empty would re-run files such as ``008`` (which drops
and recreates a column); the operator is expected to baseline a database that
already carries the migrations.

Usage::

    uv run python scripts/apply_migrations.py              # apply pending
    uv run python scripts/apply_migrations.py --status     # ledger vs plan
    uv run python scripts/apply_migrations.py --dry-run    # list pending only
    uv run python scripts/apply_migrations.py --baseline   # record, do not run
    uv run python scripts/apply_migrations.py --check-drift
    uv run python scripts/apply_migrations.py --record-hash
"""

import argparse
import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, text

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from spotify_ai.db.session import sync_engine

ROOT = Path(__file__).resolve().parent.parent
MIGRATIONS_DIR = ROOT / "migrations"

#: The ledger lives in its own schema so it is invisible to env_check's public
#: schema hash and can never masquerade as drift.
LEDGER_SCHEMA = "migrations"
LEDGER_TABLE = f"{LEDGER_SCHEMA}.schema_migrations"

ROLLBACK_SUFFIX = "_rollback.sql"
#: Forward migrations only: leading integer, optional lowercase letter suffix, slug.
FORWARD_NAME_RE = re.compile(
    r"^(?P<number>\d+)(?P<suffix>[a-z]*)_(?P<slug>[^/]+)\.sql$"
)

EXPECTED_HASH_FILE = MIGRATIONS_DIR / "expected_schema_hash.txt"
EXPECTED_PORTRAIT_FILE = MIGRATIONS_DIR / "expected_schema.json"


# ── naming: the ordering rule, asserted ─────────────────────────────────────


def _sort_key(path: Path) -> tuple[int, str, str]:
    """Sort forward files by ``(number, suffix, filename)`` — see the module docstring."""
    match = FORWARD_NAME_RE.match(path.name)
    if match is None:
        raise ValueError(f"unrecognised migration filename: {path.name}")
    return (int(match.group("number")), match.group("suffix"), path.name)


def rollback_files(migrations_dir: Path = MIGRATIONS_DIR) -> list[str]:
    """Every ``*_rollback.sql`` file, sorted.  These are never in the forward plan."""
    return sorted(
        p.name for p in migrations_dir.glob("*.sql") if p.name.endswith(ROLLBACK_SUFFIX)
    )


def migration_plan(migrations_dir: Path = MIGRATIONS_DIR) -> list[Path]:
    """The ordered forward plan: every ``.sql`` file except rollbacks, sorted.

    Excluding rollbacks *first* means ``001_rollback.sql`` is never parsed against
    the forward-name pattern (whose slug would otherwise match ``rollback``), and a
    file that matches neither shape raises rather than being skipped in silence.
    """
    forward = [
        path
        for path in migrations_dir.glob("*.sql")
        if not path.name.endswith(ROLLBACK_SUFFIX)
    ]
    for path in forward:
        if FORWARD_NAME_RE.match(path.name) is None:
            raise ValueError(
                f"unrecognised migration filename: {path.name} "
                "(expected <number><suffix>_<slug>.sql, or *_rollback.sql)"
            )
    return sorted(forward, key=_sort_key)


def checksum(path: Path) -> str:
    """SHA-256 of the file's bytes, so an edited-after-apply file is detectable."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ── SQL splitting (unchanged from the original runner) ──────────────────────


def split_sql(text_: str) -> list[str]:
    """Split SQL into individual statements.

    Respects single-quoted strings (with ``''`` escaping), dollar-quoting, and
    block/line comments so semicolons inside literals are not split on.  Strips
    ``BEGIN``/``COMMIT``/``ROLLBACK`` because the runner owns the transaction.
    """
    no_blocks = re.sub(r"/\*.*?\*/", "", text_, flags=re.DOTALL)

    statements: list[str] = []
    current: list[str] = []
    i = 0
    n = len(no_blocks)

    while i < n:
        ch = no_blocks[i]

        if ch == "-" and i + 1 < n and no_blocks[i + 1] == "-":
            while i < n and no_blocks[i] != "\n":
                i += 1
            continue

        if ch == "'":
            current.append(ch)
            i += 1
            while i < n:
                current.append(no_blocks[i])
                if no_blocks[i] == "'":
                    if i + 1 < n and no_blocks[i + 1] == "'":
                        i += 1
                        current.append(no_blocks[i])
                    else:
                        break
                i += 1

        elif ch == "$":
            tag_start = i
            i += 1
            while i < n and no_blocks[i] != "$":
                i += 1
            if i < n:
                tag_end = i
                tag = no_blocks[tag_start : tag_end + 1]
                current.append(tag)
                i += 1
                while i < n:
                    if no_blocks[i] == "$" and no_blocks[i : i + len(tag)] == tag:
                        current.append(tag)
                        i += len(tag) - 1
                        break
                    current.append(no_blocks[i])
                    i += 1

        elif ch == ";":
            stmt = "".join(current).strip()
            if stmt and stmt.upper() not in ("BEGIN", "COMMIT", "ROLLBACK", ""):
                statements.append(stmt)
            current = []

        else:
            current.append(ch)

        i += 1

    if current:
        stmt = "".join(current).strip()
        if stmt and stmt.upper() not in ("BEGIN", "COMMIT", "ROLLBACK", ""):
            statements.append(stmt)

    result: list[str] = []
    for stmt in statements:
        clean = re.sub(r"--[^\n]*", "", stmt).strip()
        if clean and clean != ";":
            result.append(stmt)
    return result


# ── the ledger ──────────────────────────────────────────────────────────────


def ensure_ledger(conn: Any) -> None:
    """Create the ledger schema and table if missing."""
    conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {LEDGER_SCHEMA}"))
    conn.execute(
        text(
            f"CREATE TABLE IF NOT EXISTS {LEDGER_TABLE} ("
            "  filename   TEXT PRIMARY KEY,"
            "  checksum   TEXT NOT NULL,"
            "  statements INTEGER NOT NULL,"
            "  applied_at TIMESTAMPTZ NOT NULL DEFAULT now()"
            ")"
        )
    )


def ledger_exists(conn: Any) -> bool:
    """True when the ledger table is present.  Read-only; creates nothing."""
    return (
        conn.execute(
            text("SELECT to_regclass(:table)"), {"table": LEDGER_TABLE}
        ).scalar()
        is not None
    )


def read_applied(conn: Any) -> dict[str, str]:
    """``{filename: checksum}`` for every row the ledger holds — or ``{}``.

    Read-only: a status or dry-run command must not create the ledger as a side
    effect of asking what is applied.  :func:`ensure_ledger` is called on the
    paths that actually write.
    """
    if not ledger_exists(conn):
        return {}
    rows = conn.execute(
        text(f"SELECT filename, checksum FROM {LEDGER_TABLE} ORDER BY filename")
    ).all()
    return {row[0]: row[1] for row in rows}


def checksum_mismatches(plan: list[Path], applied: dict[str, str]) -> list[str]:
    """Files that were applied with a different checksum than they now hold."""
    return [
        path.name
        for path in plan
        if path.name in applied and applied[path.name] != checksum(path)
    ]


def apply_migration(conn: Any, path: Path) -> int:
    """Apply one migration atomically and record it in the ledger.

    The statements and the ledger ``INSERT`` share one transaction (a savepoint
    when the caller already holds a transaction, which is how the tests run inside
    a rolled-back outer transaction).  Either all of it commits or none does — the
    reason an interrupted migration cannot leave the ledger claiming success.
    """
    statements = split_sql(path.read_text())
    digest = checksum(path)
    scope = conn.begin_nested() if conn.in_transaction() else conn.begin()
    with scope:
        for statement in statements:
            conn.execute(text(statement))
        conn.execute(
            text(
                f"INSERT INTO {LEDGER_TABLE} (filename, checksum, statements) "
                "VALUES (:filename, :checksum, :statements)"
            ),
            {"filename": path.name, "checksum": digest, "statements": len(statements)},
        )
    return len(statements)


# ── schema portrait + drift guard ───────────────────────────────────────────


def schema_portrait(conn: Any) -> dict[str, Any]:
    """Every relation, column, index and constraint in ``public``.

    Mirrors ``scripts/env_check.py``'s portrait exactly so that
    :func:`portrait_hash` over this structure equals ``env_check._schema_hash``
    (a test asserts that equivalence).  ``env_check`` is the authority for the
    hash; this replica exists because ``env_check`` only exposes the digest, and
    naming a difference needs the structure.
    """
    relnames = (
        "SELECT relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind = :kind ORDER BY 1"
    )
    return {
        "tables": conn.execute(text(relnames), {"kind": "r"}).scalars().all(),
        "matviews": conn.execute(text(relnames), {"kind": "m"}).scalars().all(),
        "columns": [
            list(row)
            for row in conn.execute(
                text(
                    "SELECT table_name, column_name, data_type, is_nullable, ordinal_position "
                    "FROM information_schema.columns WHERE table_schema = 'public' "
                    "ORDER BY table_name, ordinal_position"
                )
            ).all()
        ],
        "indexes": [
            list(row)
            for row in conn.execute(
                text(
                    "SELECT t.relname, i.relname, pg_get_indexdef(ix.indexrelid) "
                    "FROM pg_index ix "
                    "JOIN pg_class i ON i.oid = ix.indexrelid "
                    "JOIN pg_class t ON t.oid = ix.indrelid "
                    "JOIN pg_namespace n ON n.oid = t.relnamespace "
                    "WHERE n.nspname = 'public' ORDER BY t.relname, i.relname"
                )
            ).all()
        ],
        "constraints": [
            list(row)
            for row in conn.execute(
                text(
                    "SELECT con.conrelid::regclass::text, con.conname, con.contype "
                    "FROM pg_constraint con "
                    "JOIN pg_namespace n ON n.oid = con.connamespace "
                    "WHERE n.nspname = 'public' AND con.contype IN ('p', 'f', 'u', 'c') "
                    "ORDER BY 1, 2"
                )
            ).all()
        ],
    }


def portrait_hash(portrait: dict[str, Any]) -> str:
    """SHA-256 of a portrait, matching ``env_check._schema_hash``'s encoding."""
    blob = json.dumps(portrait, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


def _env_check() -> Any:
    """Import ``scripts/env_check.py`` (roadmap A-3) for its authoritative hash."""
    path = ROOT / "scripts" / "env_check.py"
    spec = importlib.util.spec_from_file_location("env_check", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot import {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("env_check", module)
    spec.loader.exec_module(module)
    return module


def schema_hash(conn: Any) -> str:
    """The live schema hash, delegated to ``env_check`` so there is one authority."""
    return _env_check()._schema_hash(conn)


def expected_hash(path: Path = EXPECTED_HASH_FILE) -> str:
    """The recorded golden hash.  Absent file is an explicit error, never green."""
    if not path.exists():
        raise FileNotFoundError(
            f"{path} is missing — record it with "
            "`uv run python scripts/apply_migrations.py --record-hash` after an "
            "intentional schema change"
        )
    return path.read_text().strip()


def load_expected_portrait(path: Path = EXPECTED_PORTRAIT_FILE) -> dict[str, Any]:
    """The recorded golden portrait used to name a drift."""
    return json.loads(path.read_text())


def drift_lines(live: dict[str, Any], expected: dict[str, Any]) -> list[str]:
    """Human-readable differences between a live portrait and the golden one.

    Names the differing relation, column, index or constraint — never a bare
    "hashes differ" — so a failure is actionable without a manual diff.
    """
    lines: list[str] = []

    for kind, label in (("tables", "relation"), ("matviews", "materialized view")):
        live_names, expected_names = set(live[kind]), set(expected[kind])
        lines.extend(
            f"{label} missing from live: {name}"
            for name in sorted(expected_names - live_names)
        )
        lines.extend(
            f"{label} unexpected in live: {name}"
            for name in sorted(live_names - expected_names)
        )

    live_cols = {(row[0], row[1]): row for row in live["columns"]}
    expected_cols = {(row[0], row[1]): row for row in expected["columns"]}
    lines.extend(
        f"column missing from live: {table}.{column}"
        for table, column in sorted(set(expected_cols) - set(live_cols))
    )
    lines.extend(
        f"column unexpected in live: {table}.{column}"
        for table, column in sorted(set(live_cols) - set(expected_cols))
    )
    for key in sorted(set(live_cols) & set(expected_cols)):
        if live_cols[key] != expected_cols[key]:
            lines.append(
                f"column differs: {key[0]}.{key[1]} "
                f"live={live_cols[key][2:]} expected={expected_cols[key][2:]}"
            )

    live_idx = {(row[0], row[1]): row for row in live["indexes"]}
    expected_idx = {(row[0], row[1]): row for row in expected["indexes"]}
    lines.extend(
        f"index missing from live: {table}.{index}"
        for table, index in sorted(set(expected_idx) - set(live_idx))
    )
    lines.extend(
        f"index unexpected in live: {table}.{index}"
        for table, index in sorted(set(live_idx) - set(expected_idx))
    )
    for key in sorted(set(live_idx) & set(expected_idx)):
        if live_idx[key][2] != expected_idx[key][2]:
            lines.append(f"index definition differs: {key[0]}.{key[1]}")

    live_con = {(row[0], row[1]): row for row in live["constraints"]}
    expected_con = {(row[0], row[1]): row for row in expected["constraints"]}
    lines.extend(
        f"constraint missing from live: {table}.{name} ({kind})"
        for table, name, kind in (
            (row[0], row[1], row[2]) for row in expected["constraints"]
        )
        if (table, name) not in live_con
    )
    lines.extend(
        f"constraint unexpected in live: {table}.{name} ({kind})"
        for table, name, kind in (
            (row[0], row[1], row[2]) for row in live["constraints"]
        )
        if (table, name) not in expected_con
    )
    for key in sorted(set(live_con) & set(expected_con)):
        if live_con[key] != expected_con[key]:
            lines.append(f"constraint differs: {key[0]}.{key[1]}")
    return lines


def record_hash(conn: Any) -> str:
    """Write the current schema's hash and portrait as the golden files."""
    portrait = schema_portrait(conn)
    digest = portrait_hash(portrait)
    EXPECTED_PORTRAIT_FILE.write_text(
        json.dumps(portrait, sort_keys=True, indent=1) + "\n"
    )
    EXPECTED_HASH_FILE.write_text(digest + "\n")
    return digest


def check_drift(conn: Any) -> list[str]:
    """Return the drift lines for *conn* against the golden files ([] when in sync)."""
    golden_hash = expected_hash()
    if schema_hash(conn) == golden_hash:
        return []
    return drift_lines(schema_portrait(conn), load_expected_portrait())


# ── the run ─────────────────────────────────────────────────────────────────


def schema_is_populated(conn: Any) -> bool:
    """True when ``current_schema()`` already holds user tables.

    This is how the runner spots a database that was migrated *before* the
    ledger existed: the ledger's own schema is never searched (I-11 keeps it
    outside the drift hash and outside the application schema), so an empty
    ledger plus real tables means "adopt me", not "apply everything again".
    """
    count = conn.execute(
        text(
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_schema = current_schema() "
            "AND table_type = 'BASE TABLE'"
        )
    ).scalar()
    return bool(count)


def adoption_refusal(conn: Any, applied: dict[str, str]) -> str | None:
    """The message refusing to re-migrate a populated, unledgered database.

    ``None`` means "safe to apply".  Without this guard, adopting the runner on
    an existing deployment re-runs every migration file against live tables -
    the exact accident the ordering work exists to prevent.
    """
    if applied or not schema_is_populated(conn):
        return None
    return (
        "refusing to apply: this database already has tables but no migration "
        "ledger has ever been written, so every file would re-run against live "
        "data.  Adopt the ledger once, without executing anything:\n"
        "    uv run python scripts/apply_migrations.py --baseline\n"
        "or inspect the plan first with --dry-run / --status."
    )


def run(
    engine: Engine,
    migrations_dir: Path = MIGRATIONS_DIR,
    *,
    baseline: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Apply every pending migration in order; return a summary of the run.

    Raises ``RuntimeError`` when the ledger is non-empty but ``--baseline`` was
    requested, or when an already-applied file's checksum no longer matches.
    """
    plan = migration_plan(migrations_dir)
    summary: dict[str, Any] = {
        "plan": [path.name for path in plan],
        "rollbacks": rollback_files(migrations_dir),
        "applied": [],
        "baselined": [],
        "pending": [],
        "statements": 0,
        "dry_run": dry_run,
    }

    with engine.connect() as conn:
        with conn.begin():
            applied = read_applied(conn)

        mismatched = checksum_mismatches(plan, applied)
        if mismatched:
            raise RuntimeError(
                "these migrations were applied but their files have since changed: "
                + ", ".join(mismatched)
            )

        pending = [path for path in plan if path.name not in applied]
        summary["pending"] = [path.name for path in pending]

        refusal = adoption_refusal(conn, applied)
        if refusal and not (baseline or dry_run):
            raise RuntimeError(refusal)

        if baseline:
            if applied:
                raise RuntimeError(
                    "refusing --baseline: the ledger already holds "
                    f"{len(applied)} row(s)"
                )
            with conn.begin():
                ensure_ledger(conn)
                for path in pending:
                    conn.execute(
                        text(
                            f"INSERT INTO {LEDGER_TABLE} (filename, checksum, statements) "
                            "VALUES (:filename, :checksum, :statements)"
                        ),
                        {
                            "filename": path.name,
                            "checksum": checksum(path),
                            "statements": len(split_sql(path.read_text())),
                        },
                    )
            summary["baselined"] = summary["pending"]
            summary["pending"] = []
            return summary

        if dry_run or not pending:
            return summary

        with conn.begin():
            ensure_ledger(conn)
        for path in pending:
            summary["statements"] += apply_migration(conn, path)
            summary["applied"].append(path.name)
        return summary


def _print_summary(summary: dict[str, Any]) -> None:
    if summary.get("rollbacks"):
        print(
            "  [rollbacks] excluded from the plan (manual undo only): "
            + ", ".join(summary["rollbacks"])
        )
    if summary.get("baselined"):
        for name in summary["baselined"]:
            print(f"── {name} ──")
            print("  → baselined (recorded, not executed)")
        print(f"\nBaselined {len(summary['baselined'])} migration(s).\n")
        return
    if summary.get("applied"):
        for name in summary["applied"]:
            print(f"── {name} ──")
        print(
            f"  → {len(summary['applied'])} migration(s), "
            f"{summary['statements']} statements applied"
        )
    else:
        print("── dry run ──" if summary.get("dry_run") else "── no changes ──")
        print(
            f"  → 0 applied, 0 statements; {len(summary['plan'])} in the plan, "
            f"{len(summary.get('pending', []))} pending"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Ordered, idempotent migration runner (I-11)."
    )
    parser.add_argument(
        "--status", action="store_true", help="show the ledger against the plan"
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="list pending migrations, apply none"
    )
    parser.add_argument(
        "--baseline",
        action="store_true",
        help="record files as applied without running them",
    )
    parser.add_argument(
        "--check-drift",
        action="store_true",
        help="compare the live schema to the golden hash",
    )
    parser.add_argument(
        "--record-hash",
        action="store_true",
        help="write the current schema as the golden files",
    )
    args = parser.parse_args(argv)

    if args.record_hash:
        with sync_engine.connect() as conn:
            with conn.begin():
                digest = record_hash(conn)
        print(f"recorded golden schema hash {digest}")
        return 0

    if args.check_drift:
        with sync_engine.connect() as conn:
            with conn.begin():
                lines = check_drift(conn)
        if lines:
            print("SCHEMA DRIFT — the live schema differs from the golden hash:")
            for line in lines:
                print(f"  {line}")
            return 1
        print(f"schema matches the golden hash {expected_hash()}")
        return 0

    if args.status:
        plan = migration_plan()
        with sync_engine.connect() as conn:
            with conn.begin():
                applied = read_applied(conn)
        print(f"plan: {len(plan)} forward migration(s)")
        for path in plan:
            mark = "applied" if path.name in applied else "pending"
            print(f"  [{mark}] {path.name}")
        print("rollbacks (never applied by the runner): " + ", ".join(rollback_files()))
        return 0

    summary = run(sync_engine, baseline=args.baseline, dry_run=args.dry_run)
    _print_summary(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
