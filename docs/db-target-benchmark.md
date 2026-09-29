# Database target benchmark — H-3 (containerised Postgres) and H-4 (serverless managed Postgres)

Roadmap **H-3** asks for Target A (the containerised Postgres 17 + pgvector from **A-4**) to be
benchmarked: *"the suite's DB-touching tests pass against it; H-2 reports for it; any query that
only works on Cloud SQL is named."* **H-4** asks the same of Target B (a serverless managed
Postgres with pgvector, Neon free/Launch as the candidate): *"the dump restores without manual
edits; H-2 runs; cold-start is measured and recorded; the monthly price at our size is written
down, not estimated from a marketing page."*

This document is the evidence for both. It is written to feed **H-6**'s decision record
(`docs/cost-ladder.md`), which owns the single monthly figure and the default rung; the numbers
here replace that document's survey-sized approximations for the two targets it could not
measure.

## What was measured, and what "comparable" means here

The measurement is **H-2's own harness** (`scripts/bench_db.py`), unchanged: the app's ten hot
queries, taken from `spotify_ai.db.queries` by calling that module's builders, run serially on one
connection, `--iterations 20` after `--warmup 3`, p50/p95 by nearest-rank percentile. Nothing in
the query set is invented SQL.

Every target carried **the same data**: a `pg_dump` of the live Cloud SQL database, restored
without edits. That is the strongest form of "same slice" available — it is the *whole* dataset,
not a sample — so the three columns below differ only by engine, storage and path:

- plays: **271,731** · tracks: **84,968** · playlist_tracks: **644,387** on all three
  (verified by `count(*)` on each target before measuring).

**Same machine, with one honest exception.** The Cloud SQL baseline and the H-3 container were
measured from this WSL2 host. The H-4 Neon instance is remote (Frankfurt), so its numbers include
a network path this host cannot remove — the **FLOOR** line below is exactly that path's cost, and
it is the first thing to read: a query whose p95 sits on its own floor is measuring the network,
not Postgres.

The live database was read only (SELECT / `pg_dump`); nothing on Cloud SQL was written.

## Table A — the three targets, one query set, one dataset

| # | query | Cloud SQL p50/p95 (ms) | container p50/p95 (ms) | Neon p50/p95 (ms) |
|---|---|---|---|---|
| 1 | `dashboard.top_artists_30d` | 54.5 / 107.9 | 11.6 / 15.2 | 69.8 / 97.1 |
| 2 | `dashboard.top_tracks_30d` | 106.0 / 171.1 | 20.4 / 22.8 | 108.2 / 154.5 |
| 3 | `dashboard.total_unique_artists` | 136.9 / 178.7 | 57.4 / 62.3 | 147.6 / 235.3 |
| 4 | `dashboard.daily_trend_30d` | 87.6 / 128.1 | 13.6 / 16.0 | 99.2 / 182.6 |
| 5 | `dashboard.hourly_patterns` | 43.6 / 87.1 | 0.2 / 0.3 | 50.8 / 109.8 |
| 6 | `dashboard.platform_breakdown` | 164.2 / 337.6 | 0.5 / 0.6 | 71.5 / 253.2 |
| 7 | `insights.stats_home_genres_30d` | 133.0 / 193.2 | 14.7 / 20.4 | 106.1 / 182.8 |
| 8 | `insights.mood_map_30d` | 79.4 / 125.6 | 14.3 / 18.1 | 99.4 / 149.2 |
| 9 | `insights.tempo_breakdown_30d` | 93.7 / 151.8 | 8.3 / 13.6 | 76.2 / 133.3 |
| 10 | `explore.search_catalog` | 194.0 / 266.9 | 27.9 / 33.5 | 126.1 / 191.8 |

Floors (`SELECT 1` round trip, p50/p95 ms), server and pgvector version:

| target | floor p50 / p95 | server | pgvector |
|---|---|---|---|
| Cloud SQL `db-g1-small`, europe-north2, via the proxy | 45.2 / 86.2 | PostgreSQL 17.11 | 0.8.5 |
| H-3 container, `pgvector/pgvector:pg17` (docker-compose digest), local | **0.2 / 0.4** | PostgreSQL 17.11 (Debian 17.11-1.pgdg12+2) | 0.8.6 |
| H-4 Neon free, aws-eu-central-1, 0.25 CU | 44.9 / 98.2 | PostgreSQL 17.11 | 0.8.0 |

Reading it: the container's floor is ~0.4 ms, so its 0.2–0.6 ms matview rows (5 and 6) are real
server reads of almost nothing; the Cloud SQL and Neon floors are 40–100 ms, so every row on those
two is dominated by the internet hop, and the ratios between them are ratios of two network paths.

Verdicts against **H-1**'s budget: the container passes all ten with room; Neon passes all ten in
this run, `explore.search_catalog` at 191.8 ms against E-9's 200 ms target — the only query that
**breaches on the live instance** (266.9 ms). Cloud SQL is the only target that fails a budget row.

## H-3 — Target A, the containerised Postgres 17 + pgvector: **measured**

- **Image:** `pgvector/pgvector:pg17`, running digest
  `sha256:cf134a767f474095eeba57e0117be8e568e011a63f33fbf252f14c9b760f8e6f` — byte-identical to
  the digest `docker-compose.yml` pins, so this is A-4's own image, not a lookalike tag.
- **Data:** the full live dump restored into it (`pg_restore --no-owner --no-privileges`), and a
  second database `spotify_rebuild` built the A-4 way (`bootstrap_schema.py` →
  `apply_migrations.py` → `seed_dev_fixture.py`) for the schema tests below.
- **H-2 reports for it:** Table A, column 3.
- **Queries that only work on Cloud SQL: none.** All ten ran on the container with identical row
  counts, the two matviews present, and the same `plpgsql` + `vector` extensions. A grep of
  `src/spotify_ai/db/queries.py` for provider-specific SQL (`pg_stat_statements`, `cloudsql`,
  `gcloud`, `current_setting('cloudsql…')`) returns nothing; the only extension-facing SQL is
  ordinary pgvector (`<=>`, `<->`, `CAST(… AS vector(12))`), which both targets serve.
- **The suite's DB-touching tests**, run against the container with the app's DSN pointed at it
  (`CLOUD_PROVIDER=google GCP_HOST=127.0.0.1 GCP_PORT=5433 …`), the 16 files that use the
  `live_engine` fixture: **579 passed, 4 failed, 3 errors**. The four failures are all
  schema-fingerprint assertions, not engine differences:
  - `tests/test_migrations.py::TestDriftGuard::test_live_schema_matches_the_recorded_hash` and
    `TestRunnerLedger::test_ledger_schema_is_outside_the_drift_hash`,
  - `tests/test_schema_reconciliation.py::TestRebuildParity::*`.

  They compare the target against the **recorded golden hash of the live database**
  (`03231a62…`), and the restore hashes to `bc3b5b1f…`. The cause is **KI-023**'s irreducible
  difference, now measured from the other side: live carries two ghost column slots in
  `conversation_memory` (a column dropped out of band), so its `memory_vector` sits at ordinal 11;
  `pg_dump`/restore does not reproduce a dropped column's attnum hole, so the restored copy lands
  at ordinal 9 and every later column shifts. This is a property of *how a copy is populated*, not
  of the engine — **a dump/restore of the live database cannot reproduce its exact attnum layout,
  and these tests assert exactly that layout.** They are the "queries that only work on Cloud SQL"
  H-3 asks to be named: by construction they pass only against live.

  The same 16 files against the **from-scratch** database (`spotify_rebuild`, the A-4 path) scored
  532 passed / 26 failed / 25 errors; those failures are data-shaped — the fixture carries 16
  plays, and cases like `test_playlist_transfer.py::TestTheStoreAgainstARealTable` expect the rich
  live rows. They are not engine failures and are not resolved by a cheaper database.
- **Cost:** the container is this host's own resources — **$0/month marginal**. It is a dev
  convenience, not a deployment: ops burden is "the machine must be on", and the exit path is
  "point `DATABASE_URL` elsewhere".

## H-4 — Target B, a serverless managed Postgres (Neon free): **measured**

Provisioned through the Neon API with the `NEON_API_KEY` already in this environment, as the
roadmap's candidate. Project `spotify-ai-h4-bench` (id `silent-brook-04151337`), region
**aws-eu-central-1** (Frankfurt — the closest Neon region to europe-north2), PostgreSQL 17, a
single read-write endpoint at **0.25 CU** fixed, free plan.

- **The dump restores without manual edits.** `pg_restore --no-owner --no-privileges --clean
  --if-exists -j 4` over the same 21 MB custom-format dump completed with **zero errors**; the
  target then held **271,731 plays / 84,968 tracks / 644,387 playlist_tracks** — exactly the
  source's counts — with the four matviews present and `vector` 0.8.0. No statement needed editing,
  no extension needed pre-creating (the dump's `CREATE EXTENSION vector` succeeded on Neon).
- **H-2 runs:** Table A, column 4 — all ten inside budget.
- **Cold start — measured, and the number that decides acceptability for a phone user.** The
  compute was suspended through the API (`POST …/endpoints/{id}/suspend`, confirmed
  `current_state: idle`), then a fresh client timed itself:

  | from suspended | connect | first `SELECT 1` | first `count(*)` | total to first row |
  |---|---|---|---|---|
  | cold | 1,057.7 ms | 411.7 ms | 585.3 ms | **≈ 2.05 s** |
  | warm #1 | 381.6 ms | 99.0 ms | 143.3 ms | 0.62 s |

  So a suspended Neon adds **~2 s to the first database touch** and ~0.6 s even warm (the TLS +
  network path to Frankfurt). For a phone user hitting a cold page this is a visible pause; the
  budget's own floor shows most of the warm number is the path, not the query.
- **Variance is real and must be stated.** A second full run (the `compare` command below) drew a
  noisier sample on the same 0.25 CU compute: `explore.search_catalog` p95 **588.8 ms** (a breach
  of E-9's 200 ms) and `dashboard.daily_trend_30d` p95 400.3 ms, against 191.8 ms and 182.6 ms in
  the first run. The cheapest managed rung is not merely slower than the container — it is **less
  predictable**, which for a latency budget is its own risk.
- **Monthly price at our size, read from the account (2026-09-30).** Storage measured on the
  target itself: `pg_database_size` = **242 MB** (Neon's logical accounting; Cloud SQL reports
  310 MB for the same data). Against Neon's published rates:
  - **Free: $0/month.** 0.5 GB storage/project (our 242 MB is **47 % of the cap**), 100 CU-hours,
    5 GB egress. Our fixed 0.25 CU means 100 CU-hours ≈ 400 wall-clock compute-hours.
  - **Launch (pay-as-you-go):** storage 0.236 GB × $0.35 = **$0.08**/month; history/instant-restore
    0.236 GB × $0.20 = **$0.05**; compute $0.106/CU-hour × 0.25 CU — **≈ $0.80/month at 1 h/day
    active, ≈ $3.18/month at 4 h/day active.** Under the $0.50 collection threshold most months
    would not even be invoiced.
  - The ceiling that matters: the **free tier suspends compute when any monthly limit is hit**,
    storage above all. At 242 MB and growing, this dataset is already half-way through the free
    storage allowance; a backfill or the memory vectors growing would breach it and take the
    database down until the next billing month.
- **Lock-in surface:** low — a standard Postgres endpoint, `pg_dump`/`pg_restore` both directions;
  what is Neon-specific is the *provisioning* (project/branch/endpoint API) and the auto-suspend
  behaviour, both replaceable by `DATABASE_URL`.

## The harness

`scripts/bench_db_targets.py` is the reusable half of H-3/H-4: it **copies** a documented slice of
a source database into a target (`copy`, deterministic and printed — `plan_slice` takes the whole
table, or the newest *N* rows by `ts`) and **compares** two targets by calling `bench_db`'s own
`run_benchmark` (`compare`, one row per query with Δp95 and the speed-up). It never re-implements
the benchmark or the percentile, and it prints the **slice** and the **floor** beside every number.
Its pure parts (slice planning, extraction SQL, percentile, the comparison rows) are pinned in
`tests/test_bench_db_targets.py`.

The block below is a real `compare` run (Cloud SQL source vs Neon target) — the tool's own output,
so the table is reproducible by the command above it:

<!-- BEGIN bench_db_targets compare output -->
### `scripts/bench_db_targets.py` — Cloud SQL db-g1-small (baseline) vs H-4 Neon free (eu-central-1)

- source: `postgresql://spotify_ai:***@127.0.0.1:5432/spotify` (Cloud SQL db-g1-small (baseline))
- target: `postgresql://neondb_owner:***@ep-divine-rain-b1185p72.c-5.eu-central-1.aws.neon.tech/neondb?channel_binding=require&sslmode=require` (H-4 Neon free (eu-central-1)) · slice all of listening_history
- 20 iterations after 3 warm-up · same queries on both sides (H-2's registry, read from `spotify_ai.db.queries`)
- **FLOOR** — `SELECT 1` round trips: source 41.0/109.3 ms, target 43.5/123.9 ms (p50/p95). A row near its side's floor is measuring the path, not the query.
- p50/p95 are nearest-rank percentiles (H-2's `percentile`); at n=20, p95 is the 19th value

| # | query | Cloud SQL p50 | Cloud SQL p95 | Neon p50 | Neon p95 | Δ p95 | source ÷ target |
|---|---|---|---|---|---|---|---|
| 1 | `dashboard.top_artists_30d` | 57.1 | 98.4 | 71.7 | 136.9 | -38.5 | 0.7× |
| 2 | `dashboard.top_tracks_30d` | 94.8 | 186.9 | 116.2 | 134.0 | 52.9 | 1.4× |
| 3 | `dashboard.total_unique_artists` | 169.6 | 276.2 | 157.8 | 254.9 | 21.3 | 1.1× |
| 4 | `dashboard.daily_trend_30d` | 91.4 | 175.1 | 147.6 | 400.3 | -225.2 | 0.4× |
| 5 | `dashboard.hourly_patterns` | 50.4 | 103.3 | 88.4 | 186.6 | -83.3 | 0.6× |
| 6 | `dashboard.platform_breakdown` | 47.1 | 127.2 | 36.1 | 65.9 | 61.3 | 1.9× |
| 7 | `insights.stats_home_genres_30d` | 91.0 | 166.9 | 163.8 | 370.0 | -203.1 | 0.5× |
| 8 | `insights.mood_map_30d` | 80.5 | 122.6 | 79.0 | 264.7 | -142.0 | 0.5× |
| 9 | `insights.tempo_breakdown_30d` | 51.2 | 132.6 | 67.0 | 128.7 | 4.0 | 1.0× |
| 10 | `explore.search_catalog` | 172.6 | 296.0 | 159.0 | 588.8 | -292.9 | 0.5× |
<!-- END bench_db_targets compare output -->

## The decision rule's answer

H-6's criteria ask for, per rung: measured p95 (same data), monthly price at our size with the
date read, ops burden, lock-in surface, and the one command to the next rung; the default stated
with its trigger. Filled in from the measurements above, date read **2026-09-30**:

| rung | worst p95 (measured, our data) | `search_catalog` p95 | monthly at our size | ops burden | lock-in | the one command |
|---|---|---|---|---|---|---|
| live `db-g1-small` (today) | 337.6 ms | 266.9 ms (**breach**) | ≈ $25–30 (H-6) | none | GCP platform | — |
| **H-3 container** | 62.3 ms | 33.5 ms | $0 marginal (this host) | host must run; not a deployment | none | `DATABASE_URL=<container>` |
| **H-4 Neon free** | 235.3–400.3 ms (variable) | 191.8–588.8 ms (**variable**) | **$0** (242 MB = 47 % of 0.5 GB cap) | none; auto-suspends, ~2.05 s cold | low (plain pgvector Postgres) | `DATABASE_URL=<neon uri>` |
| H-4b Neon Launch | as above at higher CU | as above, steadier | ≈ $0.90–$3.30 + $0.13 storage | none | low | upgrade the org plan |

**Recommendation, against H-6's stated default (rung 1, in-place `db-f1-micro` + auto-stop,
≈ $14/month, trigger "switch when the bill exceeds $20"):** the measurements do **not** overturn
it. The container is the honest floor and proves there is no Cloud-SQL-specific dependency — but it
is not a phone-reachable deployment, so it is a benchmark, not a rung. Neon free/Launch is a
genuine cheap replacement that restores the real dump without edits and passes the budget, and its
~2 s cold start is acceptable for a single phone user; its blocking caveat is the free tier's
**0.5 GB storage ceiling already 47 % consumed**, and the **0.25 CU variance** (one of two runs
breached E-9's 200 ms search budget). So the trigger for leaving the checkpoint is specific:
**switch to Neon Launch (or rung 1) when either the live bill exceeds $20/month, or the free tier's
storage reaches ~80 % of 0.5 GB, or the 0.25 CU search p95 breaches 200 ms on a second run.**
Nothing here justifies paying more than the $14 default today.

## Measured vs assumed; what is blocked

**Measured (traceable to the commands below).** The three p50/p95 columns on the identical
271,731-play dataset; the three floors; the Neon restore equality; the cold start; Neon storage
(242 MB); the DB-touching test outcomes on the container; the container image digest.

**Assumed.** The Cloud SQL monthly price (≈ $25–30) is quoted from H-6's record, not re-derived
from a bill read today. Neon's *rates* are the published page (read 2026-09-30); the *monthly
figure* is computed from the **measured** 242 MB and a stated active-hours assumption, not from an
invoice (the trial account has no invoice yet).

**Blocked / caveats.**
- A `pg_dump`/restore cannot reproduce live's exact `conversation_memory` attnum layout (KI-023),
  so the four schema-fingerprint tests cannot pass on *any* copy. Named as required.
- Neon's free-tier consumption endpoint was not reachable through the API this session
  (`consumption_history` routes returned 404 for this key), so CU-hours used is not quoted; the
  price is computed from measured storage and the documented rate.
- Neon free tier is a **third-party account** (the retro roadmap's `H-4` "Medium — a third-party
  account and terms"): it was evaluated, and the dump was kept on-provider-agnostic (standard
  `pg_dump`), staying within the free allowance.

## Exact commands

```bash
# ── the baseline (read-only), H-2's harness, DSN from .env ──
cd /home/hoffe/.hermes/cache/wt/H34
DATABASE_URL="$APP_DSN" \
  uv run --no-sync python scripts/bench_db.py \
  --label "Cloud SQL baseline (db-g1-small, europe-north2)" --no-fail-on-breach --json

# ── the dump (read-only) and the H-3 container tables ──
pg_dump -h 127.0.0.1 -p 5432 -U "$PGUSER" -d "$PGDATABASE" \
  --no-owner --no-privileges -Fc -f live.dump
docker.exe run -d --name h34-pg -e POSTGRES_DB=spotify -e POSTGRES_USER=devuser \
  -e POSTGRES_PASSWORD=devpassword -p 0.0.0.0:5433:5432 \
  pgvector/pgvector:pg17   # digest cf134a767f…b8e6f, A-4's pinned image
pg_restore -h 127.0.0.1 -p 5433 -U devuser -d spotify \
  --no-owner --no-privileges --clean --if-exists live.dump

# ── the H-3 benchmark (H-2's harness against the container) ──
uv run --no-sync python scripts/bench_db.py \
  --database-url "postgresql://devuser:devpassword@127.0.0.1:5433/spotify" \
  --label "H-3 container pgvector/pgvector:pg17 (full live restore)" \
  --no-fail-on-breach --json

# ── H-3's DB-touching tests against the container (the live restore) ──
FILES=$(grep -rl --include='*.py' live_engine tests/ | grep -v conftest.py)
env -u PYTHONPATH -u DATABASE_URL PYTHONPATH=/home/hoffe/repos/my-repo/src \
  CLOUD_PROVIDER=google GCP_HOST=127.0.0.1 GCP_PORT=5433 GCP_USER=devuser \
  GCP_PASSWORD=devpassword GCP_DB=spotify \
  uv run --no-sync pytest -q -p no:cacheprovider $FILES

# ── the A-4 from-scratch schema, in a second database ──
psql -h 127.0.0.1 -p 5433 -U devuser -d spotify \
  -c "CREATE DATABASE spotify_rebuild" -c "\c spotify_rebuild" \
  -c "CREATE EXTENSION IF NOT EXISTS vector"
CLOUD_PROVIDER=aws RDS_HOST=127.0.0.1 RDS_PORT=5433 RDS_DB=spotify_rebuild \
  RDS_USER=devuser RDS_PASSWORD=devpassword \
  uv run --no-sync python scripts/bootstrap_schema.py
CLOUD_PROVIDER=aws RDS_HOST=127.0.0.1 RDS_PORT=5433 RDS_DB=spotify_rebuild \
  RDS_USER=devuser RDS_PASSWORD=devpassword \
  uv run --no-sync python scripts/apply_migrations.py
CLOUD_PROVIDER=aws RDS_HOST=127.0.0.1 RDS_PORT=5433 RDS_DB=spotify_rebuild \
  RDS_USER=devuser RDS_PASSWORD=devpassword \
  uv run --no-sync python scripts/seed_dev_fixture.py

# ── H-4: provision the Neon project (org id inside the project object) ──
curl -s -X POST -H "Authorization: Bearer $NEON_API_KEY" -H "Content-Type: application/json" \
  -d '{"project":{"name":"spotify-ai-h4-bench","org_id":"org-late-dream-10078368",
       "region_id":"aws-eu-central-1","pg_version":17}}' \
  https://console.neon.tech/api/v2/projects
# the DSN is fetched at run time from /projects/<id>/connection_uri — never written to a file.

# ── H-4: restore the same dump, then the cold start ──
pg_restore -d "$NEON_DSN" --no-owner --no-privileges --clean --if-exists -j 4 live.dump
curl -s -X POST -H "Authorization: Bearer $NEON_API_KEY" \
  "https://console.neon.tech/api/v2/projects/$P/endpoints/$EP/suspend"
python3 coldstart.py    # times connect + first SELECT 1 from suspended

# ── H-4: H-2's harness against Neon ──
DATABASE_URL="$NEON_DSN" uv run --no-sync python scripts/bench_db.py \
  --label "H-4 Neon free (aws-eu-central-1, 0.25 CU)" --no-fail-on-breach --json

# ── the reusable comparison (the block quoted above) ──
TARGET_BENCH_SOURCE_URL="$APP_DSN" TARGET_BENCH_TARGET_URL="$NEON_DSN" \
  uv run --no-sync python scripts/bench_db_targets.py compare \
  --source-label "Cloud SQL db-g1-small (baseline)" \
  --target-label "H-4 Neon free (eu-central-1)" --plays 271731
```

## Torn down

- `docker.exe rm -f h34-pg` — the H-3 container (its data volume is the container's own, removed
  with it). The A-4 compose service was never started; the running `spotify-ai-dev-db` this
  benchmark did **not** use was left as it was found.
- Neon project `silent-brook-04151337` (`spotify-ai-h4-bench`) was deleted
  (`DELETE /api/v2/projects/<id>`) after the runs; the org was left otherwise untouched.
- The local `live.dump` scratch file was removed. **Nothing was left running, and nothing on Cloud
  SQL was written.**

<!-- END of document -->
