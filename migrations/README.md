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
014_genre_provenance.sql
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
uv run python scripts/apply_migrations.py --allow-destructive  # run even though it drops populated data
uv run python scripts/apply_migrations.py --check-drift
uv run python scripts/apply_migrations.py --check-drift --skip-rebuild  # live half only
uv run python scripts/apply_migrations.py --record-hash # regenerate both golden files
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

### The destructive-run guard

Adopting the runner on a populated database is refused **when it would actually
destroy data**, not merely because the schema is populated: the runner scans the
pending files for `DROP TABLE`, `DROP COLUMN` and `TRUNCATE` whose target exists
and holds rows, and stops with the offending file, the object and its row count,
naming `--baseline`. `bootstrap_schema.py` also leaves a populated schema behind
on a **fresh** database, where those same statements hit empty tables — that is
why the check is precise; refusing the whole class would make a rebuild
impossible. `--allow-destructive` is the explicit override for a loss that is
actually intended. `DO $$ … $$` blocks are skipped (their intent is procedural).

## Schema-drift guard

`scripts/env_check.py` computes the SHA-256 schema hash over every base table,
materialized view, column, index and constraint in `public`. The golden files:

* `expected_schema_hash.txt` — the hash recorded **from live**.
* `expected_schema.json` — the live portrait, used to **name** a difference
  (relation / column / index / constraint) instead of a bare "hashes differ".
* `expected_rebuild_hash.txt` — the hash recorded **from a from-scratch rebuild**
  (ORM bootstrap plus every migration, built into a throw-away database).
* `known_schema_differences.json` — the reviewed live-vs-rebuild differences the
  guard tolerates, each naming a column *and* the exact fields, each with a reason.

`--check-drift` fails loudly, naming what differs, on **either** class of drift:
live moving away from the recorded live hash, *or* a from-scratch rebuild no
longer reproducing live (beyond `known_schema_differences.json`). The rebuild half
is why the guard can see the KI-023 divergence at all — a guard that only compares
live to a hash recorded from live can never fail for it. If the rebuild cannot be
built (no `CREATEDB`), the check fails with "REBUILD PARITY NOT CHECKED" rather
than passing silently; `--skip-rebuild` accepts that blindness explicitly.
Regenerate the golden files with `--record-hash` (live **and** rebuild) **only**
after an intentional, reviewed schema change.

### Reconciling a rebuild with live (`013`)

`013_reconcile_schema_divergence.sql` is the one deliberate exception to "a new
migration only ever adds": it converges a from-scratch rebuild onto the live
schema — narrowing eight `double precision` columns to `real` and (re)creating
three uniqueness guarantees that the ORM bootstrap shadowed. Every statement is
guarded, so it is a **no-op on live** (where those definitions already hold) and
does the work only on a rebuild. The one difference it cannot converge — the
ordinal position of `conversation_memory.memory_vector`, a ghost slot from a
column dropped out of band on live — is recorded, with its reason, in
`known_schema_differences.json`.

`tests/test_migrations.py` drives the runner against a fresh schema and an
already-applied schema, exercises an interrupted migration and a drifted schema,
and asserts the golden files are internally consistent — all inside rolled-back
transactions or scratch schemas, so no real data is written.
`tests/test_schema_reconciliation.py` proves the KI-023 halves: the first live run
is refused, and a from-scratch rebuild matches live within the recorded
difference (it builds the rebuild in a throw-away database that teardown drops).

### Migrations outside `public` (`014`)

`014_genre_provenance.sql` creates the ``genre`` schema, the second genre
source's provenance table and its lookup cache (roadmap **F-13**). Those tables
are deliberately *not* in ``public``, for the same reason the ledger is not: the
schema hash and the drift guard's live-vs-rebuild comparison cover ``public``
only, so this item's schema cannot make two items landing in parallel against
one database look like drift to each other. The ORM mirrors it — the models
carry ``schema="genre"`` and a ``before_create`` hook creates the schema — so
``Base.metadata.create_all`` (bootstrap, and the drift guard's rebuild half) and
a migrated database still agree.
