# Migrations

SQL files applied by `scripts/apply_migrations.py` (roadmap **I-11**). The runner
is ordered, idempotent and re-runnable; this file records the naming and ordering
rule the runner enforces.

## Ordering rule

A file in this directory is one of two things, decided by its name alone:

| Shape | Example | Applied by the runner? |
|---|---|---|
| Forward migration: `<number><suffix>_<slug>.sql` | `003_enrichment_ensure_columns.sql` | **Yes**, in order |
| Rollback: `*_rollback.sql` | `001_rollback.sql` | **No** — manual undo only |

* `<number>` is one or more digits (the major order).
* `<suffix>` is zero or more lowercase letters; it breaks ties inside the same
  number.
* The filename is the final, deterministic tie-breaker.

Forward files sort by `(int(number), suffix, filename)`. Therefore:

```
001_schema_expansion.sql   ← the schema file
001b_backfill_feature_vector.sql   ← a *data* migration, must run right after 001
002_memory_freshness_index.sql
…
012_artist_spotify_id.sql
```

`001` < `001b` < `002`. The `b` suffix encodes "after 001, before 002" — the file
is named `001b_…` precisely because its `UPDATE` depends on the columns `001`
adds and `002` must not run first.

**Rollbacks are excluded before any other parsing.** A name ending in
`_rollback.sql` (`001_rollback.sql`, `008_rollback.sql`, `010_rollback.sql`) is a
manual, operator-invoked undo of its forward file. The runner never applies one
and never records one in the ledger. A file matching neither shape is a hard
error, not a silently skipped file.

`migration_plan()` (`scripts/apply_migrations.py`) asserts all of this, and
`tests/test_migrations.py::TestOrderingRule` re-asserts it against the files on
disk.

## Ledger

Applied files are recorded in `migrations.schema_migrations` (filename, checksum,
statement count, `applied_at`). The ledger lives in its own **`migrations`**
schema, not `public`: `scripts/env_check.py`'s schema hash covers `public` only,
so creating the ledger can never itself look like schema drift.

* Only files **absent from the ledger** are applied → a second run is a no-op.
* Each file is applied **in one transaction with its ledger row** → an
  interrupted run leaves neither partial DDL nor a false ledger row.
* An already-applied file whose bytes changed is a hard error (checksum guard).

## Operations

```bash
uv run python scripts/apply_migrations.py              # apply pending (in order)
uv run python scripts/apply_migrations.py --status     # ledger vs plan
uv run python scripts/apply_migrations.py --dry-run    # list pending, apply none
uv run python scripts/apply_migrations.py --baseline   # record as applied, do NOT run
uv run python scripts/apply_migrations.py --check-drift
uv run python scripts/apply_migrations.py --record-hash # regenerate the golden files
```

### Bootstrapping a database that predates I-11

The ledger did not exist before I-11. A database that already carries the
migrations must be **baselined** once, so the runner records them without
re-executing them (re-running `008` would drop and recreate a column):

```bash
uv run python scripts/apply_migrations.py --baseline   # once, ledger empty
uv run python scripts/apply_migrations.py              # now a no-op
```

`--baseline` is refused unless the ledger is empty.

## Schema-drift guard

`scripts/env_check.py` computes the SHA-256 schema hash over every base table,
materialized view, column, index and constraint in `public`. The golden files:

* `expected_schema_hash.txt` — the recorded hash.
* `expected_schema.json` — the recorded portrait, used to **name** a difference
  (relation / column / index / constraint) instead of a bare "hashes differ".

`--check-drift` fails loudly, naming what differs, when the live schema moves away
from the golden hash. Regenerate the golden files with `--record-hash` **only**
after an intentional, reviewed schema change.

`tests/test_migrations.py` drives the runner against a fresh schema and an
already-applied schema, exercises an interrupted migration and a drifted schema,
and asserts the golden files are internally consistent — all inside rolled-back
transactions or scratch schemas, so no real data is written.
