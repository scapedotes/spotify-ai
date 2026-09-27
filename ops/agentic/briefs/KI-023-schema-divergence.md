# KI-023: the live schema and a from-scratch rebuild disagree

Registered 2026-09-27 and still open. Live schema hash `03231a62...` vs a from-scratch rebuild
`6cf39e43...`: 9 columns are `real` on the live database and `double precision` from scratch, and 3
unique constraints exist live only, because `ADD COLUMN IF NOT EXISTS` races the ORM bootstrap. The
drift guard cannot see any of it, because its golden hash was taken FROM the live database.

Two halves, and the first one is a real operational trap:
1. `scripts/apply_migrations.py`'s first live invocation must be `--baseline` or it re-runs `008` and
   drops and recreates `conversation_memory.memory_vector`. Make that impossible or loudly refused
   rather than documented: a first run that would destroy a populated column must refuse and name the
   flag (the file already has an `adoption_refusal()` seam for a related case - follow it).
2. Reconcile the divergence honestly: decide, per difference, which side is correct (the ORM models
   are the intent; the live database is the history), make a fresh rebuild and the live database
   converge or record exactly why they cannot, and make the drift guard able to see the difference
   it was blind to (a golden hash that was never measured from the live database is not a guard).

Ownership: `scripts/apply_migrations.py`, `migrations/**`, `tests/test_migrations.py`,
`docs/known-issues.md` (the KI-023 entry only), and a new focused test file if you need one. Do NOT
change the live database's data. Nothing else.

Evidence required: a run of the migration path that demonstrates the refusal (real command, real
output) and a run that shows the safe path succeeding; the two schema hashes after your change, and
what still differs and why; the exact counts of columns/constraints that still diverge.
