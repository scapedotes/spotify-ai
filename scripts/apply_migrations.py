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

``--baseline`` is refused unless the ledger is empty.  Applying *without* it is
refused whenever a pending file would drop a column or table that currently
holds rows -- which is exactly what a first live run would do, because ``008``
drops and recreates ``conversation_memory.memory_vector``.  The refusal names the
``--baseline`` flag.  The check is precise rather than "refuse every populated
schema": ``scripts/bootstrap_schema.py`` also leaves a populated schema behind on
a **fresh** database, where those statements hit empty tables and must be
allowed.  ``--allow-destructive`` exists for the operator who truly intends the
data loss.

Schema-drift guard, two halves
------------------------------
The guard compares live against **two** golden hashes, because one is not enough:

* ``expected_schema_hash.txt`` -- recorded *from live*, catches live drifting
  away from the reviewed schema; and
* ``expected_rebuild_hash.txt`` -- recorded *from a from-scratch rebuild*, which
  is what makes the guard able to see the other class of drift: the ORM plus the
  migrations, applied from scratch, no longer reproducing the intended schema.
  A guard that only ever compares live to a hash recorded from live is blind to
  that by construction.

``--check-drift`` runs both.  The tiny set of live-vs-rebuild differences that
are deliberate and irreducible is recorded in ``known_schema_differences.json``;
anything outside that set fails.

Usage::

    uv run python scripts/apply_migrations.py              # apply pending
    uv run python scripts/apply_migrations.py --status     # ledger vs plan
    uv run python scripts/apply_migrations.py --dry-run    # list pending only
    uv run python scripts/apply_migrations.py --baseline   # record, do not run
    uv run python scripts/apply_migrations.py --allow-destructive  # override the data-loss refusal
    uv run python scripts/apply_migrations.py --check-drift        # live + rebuild parity
    uv run python scripts/apply_migrations.py --check-drift --skip-rebuild
    uv run python scripts/apply_migrations.py --record-hash        # live and rebuild goldens
"""

import argparse
import hashlib
import importlib.util
import json
import re
import sys
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, text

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

#: Golden hash of a *from-scratch rebuild* (ORM bootstrap + every migration),
#: recorded separately from the live hash.  The drift guard was blind because it
#: only ever compared live against a hash recorded from live; this pins the other
#: half, so the guard fails when a rebuild stops reproducing the intended schema.
EXPECTED_REBUILD_HASH_FILE = MIGRATIONS_DIR / "expected_rebuild_hash.txt"

#: Reviewed, deliberately-tolerated differences between live and a rebuild (a
#: golden hash that must diverge for a recorded historical reason).  A guard that
#: cannot tolerate them would cry wolf forever; a guard that ignores them silently
#: would be blind again, so each entry names the exact column *and* fields.
ACCEPTED_DIFFS_FILE = MIGRATIONS_DIR / "known_schema_differences.json"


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


#: Column fields the portrait records, by index into a ``columns`` row.
_COLUMN_FIELDS = {"data_type": 2, "is_nullable": 3, "ordinal_position": 4}


def load_accepted_differences(
    path: Path = ACCEPTED_DIFFS_FILE,
) -> list[dict[str, Any]]:
    """Reviewed, recorded live-vs-rebuild differences the guard must tolerate."""
    if not path.exists():
        return []
    return json.loads(path.read_text()).get("accepted", [])


def expected_rebuild_hash(path: Path = EXPECTED_REBUILD_HASH_FILE) -> str | None:
    """The recorded from-scratch rebuild hash, or ``None`` when not yet recorded."""
    if not path.exists():
        return None
    return path.read_text().strip()


def tolerated_drift(
    live: dict[str, Any],
    expected: dict[str, Any],
    accepted: list[dict[str, Any]],
) -> list[str]:
    """:func:`drift_lines` minus the reviewed live-vs-rebuild differences.

    A difference is dropped only when its column is in *accepted* **and** every
    field that differs is one the entry names.  So an accepted entry can never
    hide a new, different change on the same column: it tolerates a known
    historical artifact, not the column.
    """
    allowed = {
        (entry["table"], entry["column"]): set(entry.get("fields", []))
        for entry in accepted
        if entry.get("kind") == "column"
    }
    live_cols = {(row[0], row[1]): row for row in live["columns"]}
    expected_cols = {(row[0], row[1]): row for row in expected["columns"]}
    kept: list[str] = []
    prefix = "column differs: "
    for line in drift_lines(live, expected):
        if allowed and line.startswith(prefix):
            table, _, column = line[len(prefix) :].split()[0].partition(".")
            key = (table, column)
            left, right = live_cols.get(key), expected_cols.get(key)
            if key in allowed and left is not None and right is not None:
                fields = {
                    name
                    for name, index in _COLUMN_FIELDS.items()
                    if left[index] != right[index]
                }
                if fields <= allowed[key]:
                    continue
        kept.append(line)
    return kept


def build_rebuild_portrait(engine: Engine) -> tuple[dict[str, Any], str]:
    """Build a from-scratch database on the same server; return its portrait + hash.

    This is the half the drift guard was blind to.  Comparing live only against a
    hash recorded *from live* can never notice that the ORM bootstrap plus every
    migration produce a different schema when applied from scratch.  So the guard
    builds that rebuild for real: a throw-away database (ORM bootstrap, then every
    forward migration in order), the same portrait it hashes, dropped again in
    ``finally``.  Live data is never touched.
    """
    from spotify_ai.db.models import Base  # local import: heavy and optional

    url = engine.url
    name = f"rebuild_{uuid.uuid4().hex[:12]}"
    created = False
    try:
        with engine.execution_options(isolation_level="AUTOCOMMIT").connect() as admin:
            admin.exec_driver_sql(f'CREATE DATABASE "{name}"')
            created = True
        tmp = create_engine(url.set(database=name))
        try:
            with tmp.begin() as conn:
                conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            Base.metadata.create_all(tmp)
            with tmp.begin() as conn:
                ensure_ledger(conn)
            with tmp.connect() as conn:
                for path in migration_plan():
                    apply_migration(conn, path)
                    conn.commit()
            with tmp.connect() as conn:
                portrait = schema_portrait(conn)
        finally:
            tmp.dispose()
        return portrait, portrait_hash(portrait)
    finally:
        if created:
            with engine.execution_options(
                isolation_level="AUTOCOMMIT"
            ).connect() as admin:
                admin.exec_driver_sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def rebuild_drift(
    engine: Engine,
    portrait: dict[str, Any] | None = None,
    digest: str | None = None,
) -> list[str]:
    """Drift between live and a *from-scratch rebuild* — the class the old guard missed.

    Two questions, both about the rebuild: does it still match the hash recorded
    from it, and does live agree with it everywhere except the recorded, reviewed
    differences?  Either failing is drift.
    """
    if portrait is None or digest is None:
        portrait, digest = build_rebuild_portrait(engine)

    lines: list[str] = []
    recorded = expected_rebuild_hash()
    if recorded is not None and digest != recorded:
        lines.append(
            "a from-scratch rebuild no longer matches the recorded rebuild hash "
            f"(recorded {recorded[:12]}..., rebuilt {digest[:12]}...)"
        )
    with engine.connect() as conn:
        live = schema_portrait(conn)
    lines.extend(tolerated_drift(live, portrait, load_accepted_differences()))
    return lines


def record_rebuild_hash(engine: Engine) -> str:
    """Build a from-scratch rebuild and write its hash as the rebuild golden."""
    _portrait, digest = build_rebuild_portrait(engine)
    EXPECTED_REBUILD_HASH_FILE.write_text(digest + "\n")
    return digest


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


def adoption_refusal(
    conn: Any, applied: dict[str, str], pending: list[Path]
) -> str | None:
    """The message refusing a run that would destroy populated data.

    ``None`` means "safe to apply".  This is the trap the runner exists to close:
    live is migrated but was never ledgered, so an unconditional first run
    re-executes ``008`` — which drops and recreates
    ``conversation_memory.memory_vector`` — and the ``001b`` backfill.

    The check is deliberately *precise*, not "any populated schema is refused".
    A populated schema is also what ``scripts/bootstrap_schema.py`` leaves behind
    on a fresh database, where those very statements hit **empty** tables and must
    be allowed; refusing the whole class would make a legitimate rebuild
    impossible.  So the refusal fires only when a pending statement would drop a
    column or table that currently holds rows.  ``applied`` only shapes the
    wording — a destructive *pending* file is refused whether or not a ledger
    exists.
    """
    hits = destructive_statements(conn, pending)
    if not hits:
        return None
    ledger_note = (
        "its migration ledger is empty"
        if not applied
        else f"its ledger records {len(applied)} file(s) and "
        f"{len(pending)} file(s) are pending"
    )
    detail = "\n".join(f"  - {hit}" for hit in hits)
    return (
        f"refusing to apply: this database already holds data ({ledger_note}), "
        "and adopting the runner would run these destructive statements against "
        f"live tables:\n{detail}\n"
        "Adopt the ledger once, without executing anything:\n"
        "    uv run python scripts/apply_migrations.py --baseline\n"
        "or inspect the plan first with --dry-run / --status.  If the data loss "
        "is intended, pass --allow-destructive."
    )


#: Statements that destroy stored data when their target holds rows.  ``ALTER ...
#: TYPE`` is deliberately *not* here: the reconciliation migration (013) narrows
#: ``double precision`` columns to ``real`` on an empty rebuild and is a no-op on
#: live, so it is safe and must be allowed to run.
_DROP_TABLE_RE = re.compile(
    r"^\s*(?:DROP\s+TABLE(?:\s+IF\s+EXISTS)?|TRUNCATE(?:\s+TABLE)?)\s+(?P<targets>.+?)\s*$",
    re.IGNORECASE | re.DOTALL,
)
_DROP_COLUMN_RE = re.compile(
    r"\bALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?P<table>[\w\".]+)\s+"
    r"DROP\s+COLUMN(?:\s+IF\s+EXISTS)?\s+(?P<column>[\w\".]+)",
    re.IGNORECASE,
)


def _ident(raw: str) -> str:
    """A bare identifier from a possibly double-quoted, possibly qualified token."""
    return raw.strip().strip('"').split(".")[-1]


def _regular_table_rows(conn: Any, name: str) -> int | None:
    """Row count of a *regular* table in ``current_schema()``, else ``None``.

    ``None`` for a missing relation and for a materialized view / index — a
    ``DROP TABLE`` there destroys nothing.
    """
    ident = _ident(name)
    relkind = conn.execute(
        text(
            "SELECT c.relkind FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = current_schema() AND c.relname = :name"
        ),
        {"name": ident},
    ).scalar()
    if relkind != "r":
        return None
    return int(conn.execute(text(f'SELECT count(*) FROM "{ident}"')).scalar())


def _column_present(conn: Any, table: str, column: str) -> bool:
    """True when the column exists, so ``DROP COLUMN IF EXISTS`` is a real drop."""
    return bool(
        conn.execute(
            text(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_schema = current_schema() "
                "AND table_name = :table AND column_name = :column"
            ),
            {"table": _ident(table), "column": _ident(column)},
        ).scalar()
    )


def destructive_statements(conn: Any, pending: list[Path]) -> list[str]:
    """Objects a *pending* migration would destroy even though they hold rows.

    One ``"<file> would destroy <object> (<n> row(s))"`` line per hit, in plan
    order.  ``DO $$ ... $$`` blocks are skipped: their intent is procedural, and
    the only one in the tree (``004``'s view-collision cleanup) drops empty tables
    that SQLAlchemy's ``create_all`` made by mistake, further guarded by
    ``relkind``.  The statements caught here are the plain ``DROP``\\ s that a
    rebuild runs harmlessly on empty tables but that would delete live data.
    """
    hits: list[str] = []
    for path in pending:
        for statement in split_sql(path.read_text()):
            if statement.lstrip()[:2].upper() == "DO":
                continue
            column_match = _DROP_COLUMN_RE.search(statement)
            if column_match:
                table = _ident(column_match.group("table"))
                column = _ident(column_match.group("column"))
                if _column_present(conn, table, column):
                    rows = _regular_table_rows(conn, table)
                    if rows:
                        hits.append(
                            f"{path.name} would DROP COLUMN {table}.{column}, "
                            f"and {table} holds {rows} row(s)"
                        )
                continue
            table_match = _DROP_TABLE_RE.match(statement)
            if table_match:
                for target in table_match.group("targets").split(","):
                    target = _ident(target)
                    if not target:
                        continue
                    rows = _regular_table_rows(conn, target)
                    if rows:
                        hits.append(
                            f"{path.name} would DROP/TRUNCATE {target}, "
                            f"which holds {rows} row(s)"
                        )
    return hits


def run(
    engine: Engine,
    migrations_dir: Path = MIGRATIONS_DIR,
    *,
    baseline: bool = False,
    dry_run: bool = False,
    allow_destructive: bool = False,
) -> dict[str, Any]:
    """Apply every pending migration in order; return a summary of the run.

    Raises ``RuntimeError`` when a pending file would drop a populated column or
    table (unless ``--baseline``, ``--dry-run`` or ``--allow-destructive``), when
    the ledger is non-empty but ``--baseline`` was requested, or when an
    already-applied file's checksum no longer matches.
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

        refusal = adoption_refusal(conn, applied, pending)
        if refusal and not (baseline or dry_run or allow_destructive):
            raise RuntimeError(refusal)

        # The guard's read-only queries autobegin a transaction on ``conn``; end
        # it so the write paths below can own their own transaction explicitly.
        conn.rollback()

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


# --- the object guard (J-2) -------------------------------------------------
# The drift guard above compares the *public* portrait, which is what makes it
# equal to ``env_check``'s hash.  That scope is why it could not see three whole
# schemas missing: ``covers``, ``studio`` and ``lyrics`` sit outside ``public``,
# so a migration whose objects were never created left the hash unchanged while
# the feature it backs answered 500 (F-4's lyrics pane).  This guard asks the
# other question — "does every object these files create exist?" — in every
# schema, and names the ones that do not.

CREATE_OBJECT = re.compile(
    r"^\s*create\s+(?:or\s+replace\s+)?"
    r"(schema|table|view|materialized\s+view|unique\s+index|index|extension|type)"
    r"\s+(?:if\s+not\s+exists\s+)?([\"\w\.]+)"
    r"((?:\s+on\s+[\"\w\.]+)?)",
    re.I | re.M,
)
ADD_COLUMN_OBJECT = re.compile(
    r"alter\s+table\s+(?:if\s+exists\s+)?([\"\w\.]+)\s+add\s+column\s+"
    r"(?:if\s+not\s+exists\s+)?([\"\w]+)",
    re.I,
)

#: A migration whose header says it belongs to another database is not this
#: database's to check.  Named rather than silently skipped.
OTHER_DATABASE_MARKER = re.compile(r"apply\s+only\s+to\s+(\w+)", re.I)


def _schema_object(name: str) -> tuple[str, str]:
    """``schema.object`` → both parts; a bare name → ``public``."""
    parts = [part.strip('"') for part in name.split(".")]
    if len(parts) >= 3:
        return parts[0], parts[1]
    if len(parts) == 2:
        return parts[0], parts[1]
    return "public", parts[0]


def created_objects(path: Path) -> list[tuple[str, str, str]]:
    """``(kind, schema, object)`` for every object *path* creates."""
    sql = re.sub(r"--.*", "", path.read_text())
    found: list[tuple[str, str, str]] = []
    for kind, name, on_clause in CREATE_OBJECT.findall(sql):
        kind = kind.lower()
        if "index" in kind:
            # An index lives in the schema of the table it is on; its own name is
            # what must exist, so the ON target is read only for the schema.
            target = on_clause.split()[-1] if on_clause.strip() else ""
            schema, _ = _schema_object(target) if target else ("public", "")
        else:
            schema, name = _schema_object(name)
        found.append((kind, schema, name.strip('"')))
    for table, column in ADD_COLUMN_OBJECT.findall(sql):
        schema, table_name = _schema_object(table)
        found.append(("column", schema, f"{table_name}.{column.strip('\"')}"))
    return found


def _object_exists(conn: Any, kind: str, schema: str, name: str) -> bool:
    if kind == "extension":
        return bool(
            conn.execute(
                text("SELECT 1 FROM pg_extension WHERE extname = :n"), {"n": name}
            ).first()
        )
    if kind == "schema":
        return bool(
            conn.execute(
                text("SELECT 1 FROM pg_namespace WHERE nspname = :n"), {"n": name}
            ).first()
        )
    if kind == "column":
        table, _, column = name.partition(".")
        return bool(
            conn.execute(
                text(
                    "SELECT 1 FROM information_schema.columns WHERE table_schema = :s "
                    "AND table_name = :t AND column_name = :c"
                ),
                {"s": schema, "t": table, "c": column},
            ).first()
        )
    relkinds = {
        "table": ["r", "p"],
        "view": ["v"],
        "materialized view": ["m"],
        "index": ["i"],
        "unique index": ["i"],
        "type": ["c", "e"],
    }.get(kind, ["r", "p", "v", "m", "i"])
    clause = (
        f"c.relkind = '{relkinds[0]}'"
        if len(relkinds) == 1
        else "c.relkind in (" + ", ".join(f"'{k}'" for k in relkinds) + ")"
    )
    return bool(
        conn.execute(
            text(
                "SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                f"WHERE n.nspname = :s AND c.relname = :t AND {clause}"
            ),
            {"s": schema, "t": name},
        ).first()
    )


def missing_objects(conn: Any, plan: list[Path]) -> tuple[list[str], list[str]]:
    """``(missing, foreign)`` — objects these files create that live does not hold.

    ``foreign`` names the migrations skipped because they belong to another
    database, so a caller can say *why* they were not checked instead of implying
    they passed.
    """
    missing: list[str] = []
    foreign: list[str] = []
    for path in plan:
        if OTHER_DATABASE_MARKER.search(path.read_text()):
            foreign.append(path.name)
            continue
        for kind, schema, name in created_objects(path):
            if not _object_exists(conn, kind, schema, name):
                missing.append(f"{path.name}: {kind} {schema}.{name}")
    return missing, foreign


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
        "--allow-destructive",
        action="store_true",
        help="apply even when a pending migration would drop populated data",
    )
    parser.add_argument(
        "--check-drift",
        action="store_true",
        help="compare live to the golden hash and to a from-scratch rebuild",
    )
    parser.add_argument(
        "--skip-rebuild",
        action="store_true",
        help="--check-drift: skip the rebuild comparison (leaves the guard blind)",
    )
    parser.add_argument(
        "--record-hash",
        action="store_true",
        help="write the live schema and a from-scratch rebuild as the golden files",
    )
    parser.add_argument(
        "--check-objects",
        action="store_true",
        help="J-2: every object the plan creates must exist, in every schema",
    )
    args = parser.parse_args(argv)

    if args.record_hash:
        with sync_engine.connect() as conn:
            with conn.begin():
                digest = record_hash(conn)
        print(f"recorded golden schema hash {digest}")
        rebuild_digest = record_rebuild_hash(sync_engine)
        print(f"recorded from-scratch rebuild hash {rebuild_digest}")
        return 0

    if args.check_drift:
        with sync_engine.connect() as conn:
            with conn.begin():
                live_lines = check_drift(conn)
        if live_lines:
            print("SCHEMA DRIFT — the live schema differs from the golden hash:")
            for line in live_lines:
                print(f"  {line}")
            return 1
        print(f"live schema matches the golden hash {expected_hash()}")
        if args.skip_rebuild:
            print(
                "WARNING: --skip-rebuild — live-vs-rebuild parity was NOT checked; "
                "the guard cannot see a rebuild that stopped reproducing live"
            )
            return 0
        try:
            rebuild_lines = rebuild_drift(sync_engine)
        except Exception as exc:  # noqa: BLE001 — any failure means "not checked"
            print(f"REBUILD PARITY NOT CHECKED: {exc}")
            print(
                "  the guard cannot see live-vs-rebuild drift — grant CREATEDB, or "
                "--skip-rebuild to accept that blindness explicitly"
            )
            return 1
        if rebuild_lines:
            print("REBUILD DRIFT — a from-scratch rebuild does not reproduce live:")
            for line in rebuild_lines:
                print(f"  {line}")
            return 1
        print(
            "a from-scratch rebuild matches live (within the recorded accepted "
            "differences)"
        )
        return 0

    if args.check_objects:
        plan = migration_plan()
        with sync_engine.connect() as conn:
            missing, foreign = missing_objects(conn, plan)
        if foreign:
            print(
                "not checked (belong to another database): " + ", ".join(foreign)
            )
        if missing:
            print("MISSING OBJECTS — the live database does not hold:")
            for line in missing:
                print(f"  {line}")
            return 1
        print(
            f"every object the {len(plan) - len(foreign)} checked migration(s) "
            "create exists in the live database"
        )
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

    summary = run(
        sync_engine,
        baseline=args.baseline,
        dry_run=args.dry_run,
        allow_destructive=args.allow_destructive,
    )
    _print_summary(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
