# Hindsight persistence & fallback verification

Status: unit-verified in CI; live round-trip is opt-in and records the tested revision.

## What the unit suite proves (no network)

`uv run pytest -q tests/test_memory_hindsight.py`

- `store_memory` writes to Postgres (the local source of truth) first and returns the
  local id even when the Hindsight mirror fails.
- A successful write mirrors the memory with its memory id, session, type,
  sentiment, and mood tags.
- `recall_hybrid` reports `last_recall_source` and `last_fallback_reason`
  accurately for Hindsight success, cache hits, Hindsight HTTP errors, empty or
  unmappable Hindsight results, local-lane race wins, and total failure. Stale
  reasons from a previous call never leak into a later call.
- `MemoryInjector.recall_telemetry()` exposes only safe string fields and never
  leaks mock/non-string objects.

## Opt-in live round-trip

The live check uses an isolated, uniquely named bank
(`spotify-ai-verify-<token>`) and never writes to the owner's real bank. It
writes a unique fact, recalls it through `HindsightMemoryStore.recall_hybrid`,
prints the tested git revision, bank, recall source, and whether the token was
found, then attempts to delete the isolated bank. It prints no credentials or
URLs with secrets.

```bash
RUN_HINDSIGHT_INTEGRATION=1 \
HINDSIGHT_LIVE_URL=http://127.0.0.1:8888 \
uv run python scripts/verify_hindsight_recall.py
```

Or through pytest (skipped by default, so CI has no network dependency):

```bash
RUN_HINDSIGHT_INTEGRATION=1 \
HINDSIGHT_LIVE_URL=http://127.0.0.1:8888 \
uv run pytest -q tests/test_memory_hindsight_live.py -s
```

Expected output includes:

- `revision`: short SHA of `HEAD` when the check ran
- `recall_source`: `hindsight` on success
- `token_found`: `true`
- `ok`: `true`

For deployment verification notes: record the printed `revision` and
`recall_source` alongside the run date and target environment. Do not mark a
deployment as verified against a revision until that live check has passed on
that revision.
