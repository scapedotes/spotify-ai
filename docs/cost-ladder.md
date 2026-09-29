# The cost ladder — a decision record

**Status:** decided, with two rungs measured and one blocked. Every number below is either a rate
read from a provider's own pricing page on **2026-09-28** or a latency this item measured on this
machine that day; the command that produced each latency number is in
[How these numbers were measured](#how-these-numbers-were-measured). No figure here is an estimate
that was not first measured or written down in a document already in this repository, and nothing
in this file was produced by deploying, resizing or reconfiguring anything.

**What this answers.** The owner's question — *"~$50/month is a lot, and Cloud SQL is that line
item; if the time comes, can we move to something cheaper without a substantial loss of
performance?"* — as three rungs with measured latency, a dated price, the ops burden, the lock-in
surface and the one command that leaves each rung. It also carries **A-13**'s min-instances decision
and its monthly line (see [A-13](#a-13s-decision-and-its-monthly-line)), so the client-side
cold-start answer and the database-side answer live in one place.

**What this does not answer.** Roadmap **H-1**'s budget does not exist yet, and neither does **H-2**'s
benchmark (this item's probe is the stand-in — see below). So the p95 numbers here are *measured but
not yet judged against a target written down elsewhere*; where the repository already contains an
acceptance number (E-9's 200 ms search budget, `src/spotify_ai/db/queries.py`) the comparison is
made explicitly. Rung 2 has no measurement at all, and says so.

---

## The answer, in one screen

| Rung | What it is | Measured p95, worst of the eleven statements | Monthly price at our size (read 2026-09-28) | Ops burden | Lock-in surface |
|---|---|---|---|---|---|
| **1 — in place** | `db-g1-small` → `db-f1-micro`, activation-policy auto-stop overnight | **6,454 ms** on the live instance today; 1,247 ms for search. *(The `db-f1-micro` variant is **not measured** — resizing is a cloud mutation this item may not perform; **H-5** owns that run.)* | **≈ $14/month** for the whole stack (arithmetic below); the DB line alone ≈ $8.5 ($5.11 instance at 16 h/day + $3.40 SSD) | One tier patch and one schedule; nothing moves | **None new** — one `gcloud sql instances patch` undoes it |
| **2 — serverless managed** | Neon (free/Launch tier), pgvector supported | **not measured** — no account exists, and creating one is the owner's decision (owner of the run: **H-4**) | **$0/month** on the Free plan (304 MB against the plan's 500 MB, ~8 of 100 CU-hours); ↑ to Launch ≈ $0.90/month at our volume (0.11 storage + 0.79 compute) | A second provider, a dump/restore, an egress term, a cold start after 5 min idle | **High** — a third party holds the data; the exit is another dump |
| **3 — self-hosted small VM** | The containerised Postgres 17 + pgvector from **A-4**, on an `e2-small` | **322 ms** worst, 40 ms for search — measured in the same container capped at **1 CPU** on this host at the live row counts | **≈ $14.6/month** ($13–16 for the VM, per ROADMAP's **F-6** row; 20 GB standard disk is free under the 30 GiB-month allowance; egress < $0.10) | You own backups, PITR, upgrades, TLS and the network path from the app to the box | **Low on paper, high in practice** — no vendor, but no vendor's reliability engineer either |

**The default is rung 1** — `db-f1-micro`, activation policy stopped 8 h a night, `minScale=0`
(A-13 unchanged). It is the cheapest change with no data movement and an exit that is one command.

**The triggers that move the decision** (any one of them is a reason to walk down a rung):

1. **The measured monthly total exceeds $20** — the target ROADMAP states ("Cost stays boring.
   Target ≤ $20/month"). Rung 1 lands at ≈ $14, so this trigger fires only after a price rise or a
   new resource.
2. **Search p95 breaches E-9's 200 ms budget on the live instance.** It already does: 1,247 ms
   measured today. That is not a migration signal on its own — E-9's own SQL comments name the cause
   (unindexed `name` columns, a shared-core instance with no CPU headroom) — but it is the number
   that says *rung 1 as it stands today is not fast enough for the search surface* — and the next rung
   down is a smaller instance, not a faster one: `db-f1-micro` carries 0.6 GB where `db-g1-small`
   carries 1.7 GB.
3. **The measured monthly total exceeds $25 for two consecutive months** — the point at which rung 3
   (≈ $14.6) or rung 2 (≈ $0–1) is unambiguously cheaper than staying. Stated as "two months"
   because one month can carry a spike (a one-off import, an egress event).
4. **`db-f1-micro` fails its own measurement.** 0.6 GB of RAM for a 304 MB database whose pgvector
   indexes include a 768-d HNSW over `conversation_memory` (`docs/gcp-deployment-plan.md`,
   2026-09-26): **H-5** runs the probe against the smaller tier and the answer is
   `docs/cost-ladder.md`'s to record. If it fails, rung 1 is deleted from the ladder and the
   comparison becomes rung 2 vs rung 3.

**What would reverse it back up the ladder:** any single rung-1 or rung-2 measurement that breaches
the budget **H-1** will name, on more than one run, or a rung-3 restore that does not reproduce the
row counts (**H-7**'s drill). The ladder is not a one-way door: rungs 1 and 2 both end in a
`pg_dump` that the other can restore.

**Total monthly figure, as one number: ≈ $14/month** at the default rung — itemised, with each term's
source, under [The total, itemised](#the-total-itemised).

---

## How these numbers were measured

The probe is `scripts/measure_cost_ladder.py` (this item; **H-2**'s `scripts/bench_db.py` does not
exist and will supersede it). One fixed query set — the app's own SQL, imported from
`src/spotify_ai/db/queries.py`, plus the vector statement `insight_service` runs — timed against one
target per invocation.

```bash
# rung 1 — the live instance, through the proxy the app already uses
PYTHONPATH=$PWD/src uv run --no-sync python scripts/measure_cost_ladder.py --target app --runs 25

# rung 3 — the A-4 container, at the live row counts
PYTHONPATH=$PWD/src uv run --no-sync python scripts/measure_cost_ladder.py \
    --dsn postgresql://devuser:devpassword@127.0.0.1:5434/spotify --runs 25
```

| Property | Value |
|---|---|
| Statements | 11 (10 from `spotify_ai.db.queries`, 1 copied from `insight_service`) |
| Runs per statement | 25, after 2 warm-ups; p50/p95 by nearest rank |
| Unit | **client-side wall clock** (this WSL host), not server-side `EXPLAIN ANALYZE` — so every number includes the proxy/host hop and the host's own scheduling noise |
| Live target | Cloud SQL `db-g1-small`, POSTGRES_17 (server 17.11), pgvector 0.8.5, `max_connections` 50, 304 MB, 271,629 plays / 84,187 tracks / 19,646 artists / 79,560 `track_features` / 447 `semantic_vibe_vectors` — all read in the same runs |
| Container target | `pgvector/pgvector:pg17` (image 627,018,023 bytes), server 17.11, **pgvector 0.8.6**, 187 MB after the scale load, same eleven statements |

### What "the same fixture" means here, and the one place it is not met

The roadmap asks for "measured p95 (same fixture)" on every rung. What this record actually holds up
is **the same eleven statements, at the same row counts, on two targets** — and it is missing the
literal version on one side:

* **The fixture is A-4's `tests/fixtures/dev_fixture.csv`** (16 plays, 14 tracks; the file
  `scripts/dev_up.sh` seeds). The container was measured on it first — worst p95 **2.13 ms** — and
  that number is useless as a rung comparison, because 16 plays fit in a page cache. The container
  was therefore *also* measured at the live row counts (below).
* **The fixture cannot be loaded into Cloud SQL by this item**, and should not be: its rows are
  synthetic (`data_source=fixture`, `local:track:…` URIs), the live database is the one the campaign's
  tests read, and writing to it is outside this item's rules. So rung 1 is measured on the live data
  (271,629 plays) while the container is measured on generated rows at the same counts
  (`--scale-*`, marked `data_source='synthetic-scale'`, written only to a loopback target — the flag
  refuses any non-loopback DSN).
* **Consequence, stated plainly:** the two columns are the same *statement* and the same *row
  counts*, not the same *rows*. Two visible differences in the result counts are a direct
  consequence, and they are printed in the table so nobody has to trust this sentence: the container's
  mood map returns 21,641 rows against the live 40 (the generated `track_features` cover every
  synthetic track, the live ones cover a subset), and the container's search returns 0 rows because
  no synthetic track is called "weeknd". The live numbers are the honest ones for "our data"; the
  container numbers are the honest ones for "the engine, at this volume, on this host".
* **Closer than that requires either H-2/H-3 landing or an owner-approved scratch database.** What
  would close the gap: run the same probe against a scratch instance loaded with the fixture, or
  restore the fixture into the container and the live data into the container, and compare
  same-rows-to-same-rows.

### Variance, as measured

Spread is reported as **max ÷ p50 within the same 25-run sample per statement** — the only spread
metric the recorded runs carry — summarised as the median across the eleven statements, with the
worst row named:

| Target | Median spread | Worst spread | Worst single observation |
|---|---|---|---|
| Live `db-g1-small` | **1.76×** | 3.31× (unique counts) | **10,273.66 ms** — "unique counts over all dates", once, in a 25-run sample whose p50 is 3,761 ms |
| Container at our row counts | 1.61× | 4.42× (listening stats) | 1.08 ms |
| Container capped at 1 CPU | 1.59× | 111.08× (`hourly patterns`: 0.39 ms p50, one 43 ms spike) | 43.32 ms |
| Container on the fixture | 1.43× | 2.60× (search) | 2.13 ms |

The live instance's variance is the interesting one: the *same* query on the *same* data took 3.8 s at
the median and 10.3 s at the worst — a spread that no application-level cache can absorb, and a
direct consequence of a shared-core instance whose CPU is not guaranteed. The container's spread is
the shape you want on a page: sub-millisecond statements with occasional outliers in the tens of
milliseconds.

### The tables

| Surface | live p50 | live p95 | live max | container p50 | container p95 | container p95, 1 CPU cap | live ÷ container (p95) |
|---|---|---|---|---|---|---|---|
| home: top artists (30d) | 454.66 | 776.73 | 1288.25 | 37.94 | 48.43 | 46.72 | 16.6× |
| home: top tracks (30d) | 513.05 | 1466.09 | 1696.46 | 96.14 | 101.17 | 155.84 | 9.4× |
| insights: listening stats (all dates) | 498.51 | 775.86 | 878.56 | 0.63 | 0.96 | 1.04 | 746× |
| insights: mood map (30d) | 261.90 | 497.89 | 738.96 | 165.62 | 196.37 | 203.29 | 2.4× |
| insights: tempo breakdown (30d) | 254.26 | 307.69 | 337.80 | 30.97 | 76.11 | 78.19 | 3.9× |
| insights: hourly patterns | 190.83 | 253.00 | 263.90 | 0.34 | 0.51 | 0.51 | 496× |
| insights: daily trend (30d) | 477.29 | 731.80 | 1011.40 | 19.11 | 83.12 | 81.17 | 9.0× |
| insights: platform breakdown | 209.99 | 306.50 | 363.72 | 0.31 | 0.45 | 0.39 | 786× |
| explore: unique counts (all dates) | 3761.10 | 6454.14 | 10273.66 | 232.30 | 260.82 | 322.36 | 20.0× |
| explore: search_catalog('weeknd') | 976.54 | 1246.73 | 1328.61 | 42.36 | 50.83 | 40.26 | 31.0× |
| explore: vibe search (HNSW, 128d) | 241.47 | 300.73 | 311.68 | 0.94 | 1.20 | 1.38 | 218× |

*(milliseconds; n = 25 per cell. All eleven statements are slower on the live instance than in the
container capped at one CPU — that is the finding, not a rounding artefact.)*

Two things worth reading off it:

* **Search.** E-9's acceptance number is < 200 ms for a common artist name
  (`src/spotify_ai/db/queries.py`, the statement H-6 times as `search_catalog('weeknd')`). The live
  instance is at **1,247 ms p95**; the container is at **40 ms** with one CPU. E-9's own docstring
  already names the cause (no index on `tracks.name`/`artists.name`, plus the instance's CPU) — so
  this is not evidence that Cloud SQL is slow *as a product*, it is evidence that the rung we are on
  today is CPU-starved relative to the same schema on one local CPU.
* **The vector search is not the problem.** 128-d HNSW over 447 rows: 241 ms live, 1.2 ms in the
  container. If the ladder is walked for pgvector reasons, this row says don't.

---

## Rung 1 — in place: a smaller tier and an overnight stop

**What it is.** `db-g1-small` → `db-f1-micro` (0.6 GB RAM, shared core) and an activation policy that
stops the instance overnight; **H-5** owns the patch, the schedule gating and the wake job.

**Measured p95 (this item, 2026-09-28, 25 runs).** Live `db-g1-small`, 24/7, on our data:
worst **6,454 ms** (unique counts over all dates), median p95 **732 ms**, search **1,247 ms**, best
row 253 ms. The `db-f1-micro` variant is **not measured**: patching the tier is a cloud mutation this
item is explicitly forbidden from performing, and 0.6 GB against a 304 MB database with HNSW indexes
is exactly what **H-5**'s run exists to settle. **A number in this row would be an estimate, so there
is none.**

**Monthly price at our size.** List prices read from Google's Cloud SQL pricing page on
**2026-09-28** (the page's region selector is client-side; the shared-core table read is
`us-central1`, our instance is `europe-north2` — see the caveat below):

| Term | Rate read 2026-09-28 | At our size |
|---|---|---|
| `db-f1-micro` | $0.0105 / instance-hour | $7.67/month 24×7; **$5.11/month** stopped 8 h a day |
| `db-g1-small` (today) | $0.035 / instance-hour | $25.55/month 24×7 |
| SSD storage | $0.000232877 / GiB-hour | **$3.40/month** (20 GiB) |
| Backups (used) | $0.000109589 / GiB-hour | $0.08/GiB-month; the repository carries ≈ $2–4/month for the current instance (`docs/deployment-status.md`, 2026-09-26) |

Cross-check, not a coincidence: the repository's own figures — "instance ≈ $25–30, storage ≈ $3,
backups ≈ $2–4" and "`db-f1-micro` (≈ $9–10/month vs `db-g1-small`'s ≈ $25–30)"
(`docs/deployment-status.md` and the ROADMAP **H-5** row, both 2026-09-26) — reconcile with the rates
read two days later to within the rounding of those documents. Two independent sources, same number;
the region caveat is what keeps it from being exact.

**Caveat on the region.** Google's Cloud SQL pricing page renders per-region tables through a
client-side selector; the table read on 2026-09-28 carries the default region, `us-central1`, while
our instance runs in `europe-north2` (Stockholm). The shared-core rows are the ones quoted. Read the
Stockholm row before treating the monthly figure as exact.

**Ops burden.** Two changes, both reversible in place: one tier patch, one schedule. No data moves,
no dump is restored, no connection string changes. The one real hazard is already in the roadmap:
four Cloud Scheduler triggers run on a 30-minute cadence (`docs/deployment-status.md`), and **A-9**
alerts on `learning_runs.status='error'` — an overnight stop without gating the two 30-minute ingest
schedules wakes the owner with failures every night. **H-5**'s acceptance criterion is that gating,
proven by a scheduled stop that produces neither an errored run nor an alert.

**Lock-in surface.** Unchanged from today: Cloud SQL, a private IP, a proxy, Secret Manager. The
undo is `gcloud sql instances patch spotify-ai-db --tier=db-g1-small` (named, **not run** here;
this item runs no cloud CLI).

**The one command that moves to the next rung.** Leaving rung 1 means leaving the platform, and the
exit is a dump: `pg_dump` through the proxy to a file, `pg_restore` into the next rung's database,
then `scripts/env_check.py --compare` (**A-3**'s parity command, already in the repository) against
the new DSN to prove schema and row counts match, then a deploy that points the app at it. The timed
version of exactly this is **H-7**'s drill; this record names the path and has not walked it.

---

## Rung 2 — serverless managed Postgres (Neon)

**What it is.** The dump restored into Neon, the app pointed at it. Owner of the run: **H-4**.

**Measured p95: not measured, and that is the honest entry.** There is no Neon account, and creating
one is a third-party agreement the owner has not made. The probe takes a `--dsn`, so the moment an
account exists the measurement is one command:

```bash
PYTHONPATH=$PWD/src uv run --no-sync python scripts/measure_cost_ladder.py \
    --dsn "$NEON_DSN" --label "rung 2: Neon Launch" --runs 25
```

**Monthly price at our size.** List prices read from Neon's pricing page on **2026-09-28**:

| Term | Rate read 2026-09-28 | At our size (304 MB, single user) |
|---|---|---|
| Free plan | $0/month; 0.5 GB storage/project, 100 CU-hours/project, 5 GB egress; scale to zero after 5 min | **$0** — 304 MB of 500 MB, and a day of app use at 0.25 CU is ~7.5 CU-hours of the 100 (≈ 8 %) |
| Launch — compute | $0.106 / CU-hour (scale to zero after 5 min, can be disabled) | ≈ $0.79/month at 0.25 CU × 1 h/day × 30 |
| Launch — storage | $0.35 / GB-month | $0.11/month |
| Launch — instant restore / egress / extra branch | $0.20 per GB-month / 500 GB included then $0.10 per GB / $1.50 per branch-month | not needed at our size |

So the projected line is **$0/month on the Free plan, ≈ $0.90/month on Launch** — and the figure that
decides acceptability is not the price, it is the cold start after 5 minutes of suspension, on a
phone. Neon's own page says compute suspends automatically after inactivity, which is the same
mechanism KI-020 describes for Cloud Run, one layer down. **H-4**'s acceptance criteria require the
cold start to be measured and the monthly price to be written down *from the account*, not from this
page; both are open, and when they land the number belongs in this row.

**Ops burden.** A second provider: a dump/restore, a separate DSN with SSL and pooling, an egress
term, a cold start on both sides of the wire (Cloud Run *and* the database), and a plan limit that
suspends compute when hit. The free tier's suspension-on-limit behaviour is worth reading twice: a
month that overshoots 100 CU-hours stops the database until the next billing month.

**Lock-in surface.** Highest of the three rungs, and worth naming exactly: the data sits with a third
party, the exit is another `pg_dump`, and the roadmap's own rule for **H-4** is *keep the dump
off-provider* (`gs://…-db-backups`). The vendor-neutral part is that it is Postgres with pgvector —
the schema, the four materialized views and the three HNSW indexes are portable by construction; the
container at rung 3 is proof of that.

**The one command that moves to the next rung.** From rung 2 to rung 3, nothing is different from
rung 1 → rung 3: restore the dump into a database you own (the next section's day-1 command builds
one), point the app at it, then `scripts/env_check.py --compare`.

---

## Rung 3 — self-hosted small VM

**What it is.** The containerised Postgres 17 + pgvector that **A-4** already defines in
`docker-compose.yml`, on an `e2-small`.

**Measured p95 (this item, 2026-09-28, 25 runs).** The same eleven statements, in the same container,
against a database generated at the live row counts:

| What was measured | Worst p95 (of 11) | Worst p50 | Search p95 | Vibe search (HNSW) p95 |
|---|---|---|---|---|
| Container, host CPU | **261 ms** | 232 ms | 51 ms | 1.20 ms |
| Container, capped at **1 CPU** | **322 ms** | 245 ms | 40 ms | 1.38 ms |
| Container, on A-4's 16-play fixture | 2.13 ms | 0.82 ms | — | — |
| *(live `db-g1-small`, for comparison)* | 6,454 ms | 3,761 ms | 1,247 ms | 301 ms |

**What this row does not prove, stated before anyone reads it as more than it is.** The container ran
on *this WSL host*, not on an `e2-small`: an `e2-small` is two *shared* vCPUs, and the 1-CPU-capped
run is the conservative end of that bracket, but a shared vCPU is not the same silicon as a desktop
core. The number that would close this — the same probe, on the VM, during **H-7**'s restore drill —
is one command (`--dsn` at the VM) and one line in this table. Until then, treat "≈ 300 ms worst,
≈ 40 ms for search" as *the engine's number on a single ordinary CPU*, which is the claim the table
actually supports.

Two further properties are measured and matter for a VM: the image is **627,018,023 bytes** (pulled
once), and from `docker run` on a machine that already has the image to a bootstrapped, migrated,
fixture-seeded database took **4 seconds** (1 s to accept connections, 1 s to create 29 tables, 1 s
for 14 migrations/110 statements, 1 s to seed). Generating the live row counts took longer —
84,187 tracks in 3.0 s, 271,629 plays in 5.3 s, 79,560 feature rows in 18.8 s, 447 vibe vectors in
20.2 s, then the four materialized views — which is the honest cost of *rebuilding* this data rather
than restoring it: **restore the dump, never regenerate**. The extra six rows the counts show
(271,645 plays vs 271,629) are the fixture's own.

**Monthly price at our size.**

| Term | Source | At our size |
|---|---|---|
| `e2-small` VM | ROADMAP **F-6** row (2026-09-26): "a small VM (≈ $13–16/month, `e2-small`)" | **≈ $14.6/month** (midpoint, for the single total below) |
| 20 GB standard persistent disk | Compute Engine disk pricing, read 2026-09-28: standard provisioned space is free up to 30 GiB-month per account | **$0** |
| Egress (a few hundred MB/month) | `docs/deployment-status.md` (2026-09-26): < $0.10 | < $0.10 |

**Ops burden.** This is the rung where the bill goes down and the work goes up: backups and PITR
become something you configure and test, Postgres minor upgrades become yours, TLS terminates
somewhere you own, and the app needs a path to the box — either it moves onto the VM with the
database (the shape `scripts/dev_up.sh` builds locally) or Cloud Run needs a private route to it.
Neither exists today. `docs/memory-strategy.md` already argues the VM case from the other direction
(hosting the LLM proxy) and concludes Cloud Run is cheaper; this rung inherits that argument's
reasoning, not its conclusion.

**Lock-in surface.** Lowest on paper — Postgres on a disk you control, no vendor in the data path.
In practice the lock-in moves rather than disappears: to your own maintenance. The dump that leaves
is the same dump as every other rung.

**The one command that moves to the next rung** (and builds the target):

```bash
bash scripts/dev_up.sh --no-serve     # container + 29 tables + 14 migrations + fixture
```

The four steps it performs were timed by hand on 2026-09-28 and took **4 seconds** in total (1 s to
accept connections, 1 s for 29 tables, 1 s for 14 migrations/110 statements, 1 s for the fixture) —
`dev_up.sh` itself is the wrapper, and `README.md` still records it as not executed in this
repository state, so the measured claim is about the steps, not about the script.

Then restore the dump into it, point the app at it, and prove parity with
`scripts/env_check.py --compare` before the old database is switched off. The restore-and-time half
is **H-7**'s item; it has not been rehearsed.

---

## A-13's decision and its monthly line

**A-13 is measured (2026-09-30).** The cold start from `minScale=0` is **4.1–5.3 s** (two samples,
mean 4.7 s) against **0.13–0.30 s** warm, timed on the deployed URL with
`curl -w '%{time_total}'` and confirmed by Cloud Run's own `Starting new instance. Reason:
AUTOSCALING` log line; the method, the commands and the log are recorded in
`docs/deployment-status.md` (§ *A-13 · the measured cold start*). What H-6 owes it is the
**decision and its price**, in the same place as the database question.

**Decision: `minScale=0` stays.** The measured penalty is 4–5 s on the *first* interaction after an
idle period — not on every request, because a session then keeps the instance warm — and paying for
warmth is not justified by any measurement that exists today, and it would break the ≤ $20/month
target on its own. The deployed shape is
`--cpu=2 --memory=2Gi --concurrency=40 --min-instances=0 --max-instances=3 --timeout=3600`
(`deploy/gcp/cloudbuild.yaml`), and the repo's own deployment plan already describes request-based
billing for this service (`docs/gcp-deployment-plan.md`: "CPU is throttled to ~0 between requests").

**Its monthly line,** computed from the Cloud Run rates read on **2026-09-28** (per-vCPU-second and
per-GiB-second, 730 h = 2,628,000 s), at the deployed shape:

| Configuration | Rate basis | CPU | Memory | ≈ / month |
|---|---|---|---|---|
| 2 vCPU / 2 GiB, one warm instance | request-based, **idle** min-instance rates ($0.0000025/vCPU-s, $0.0000025/GiB-s) | $13.14 | $13.14 | **≈ $26** |
| 2 vCPU / 2 GiB, one warm instance | instance-based rates ($0.000018/vCPU-s, $0.000002/GiB-s) | $94.61 | $10.51 | **≈ $105** |
| 1 vCPU / 512 MiB, one warm instance (after downsizing the shape) | request-based, idle | $6.57 | $3.29 | **≈ $10** |

The free tier offsets at most ≈ **$1.35** of that — 180,000 vCPU-seconds + 360,000 GiB-seconds per
billing account per month, the repository's own figure (`docs/gcp-deployment-plan.md`, 2026-09-26) —
so the cheapest reading of a warm instance at the deployed shape is **≈ $25/month**, and that is
still over the ≤ $20/month target on its own.

**The trigger that flips it:** A-13's own measurement — **now taken (4.1–5.3 s from zero)**, and it
has not flipped the default, because the budget that would have to be breached does not yet bound a
cold start. When a page budget that **H-1** sets names a cold-start figure, buy warmth only if the
measured 4–5 s exceeds it. In that case downsize the service to
1 vCPU / 512 MiB first (≈ $10/month idle) and re-measure, because the deployed shape's warm price
(≈ $26–105/month) is larger than every database line on this ladder. **H-6 does not set the
cold-start threshold** — inventing one here would be exactly the "decision without numbers" the
roadmap is trying to retire, and `docs/performance-budget.md` (H-1) says in terms that it does *not*
bound a cold start. A-13 records the measured cold start in
`docs/deployment-status.md`; H-1 writes the budget; this table prices the two options.

The now-playing poll interval A-13 also asks for (a phone unlocked dozens of times a day must not
wake an instance each time) is **30 s, gated on the tab being visible** — stated, and priced here as
zero: a locked or backgrounded phone sends nothing at all, so the strip never wakes an instance while
the owner is not using the app, and the first refresh after an unlock is the request the owner's own
action already requires. The interval and that reasoning are recorded with the measurement in
`docs/deployment-status.md`.

---

## The total, itemised

Every term below is a rate read on **2026-09-28** or a figure already in this repository; where a
repository figure is a range, the midpoint is used and marked.

| Term | Today (`db-g1-small`, 24×7, `minScale=0`) | Default rung 1 (`db-f1-micro`, stopped 8 h/night, `minScale=0`) |
|---|---|---|
| Cloud SQL instance | $25.55 | **$5.11** |
| Cloud SQL SSD (20 GiB) | $3.40 | $3.40 |
| Cloud SQL backups | $3.00 *(midpoint of the repo's ≈ $2–4)* | $3.00 *(same range, same midpoint)* |
| Cloud Run (one person, scales to zero) | $1.00 *(midpoint of the repo's ≈ $0–2)* | $1.00 |
| Artifact Registry (one image) | $0.15 | $0.15 |
| Cloud Storage / Secret Manager / Scheduler / Logging | $1.00 *(the repo's "< $1", rounded up)* | $1.00 |
| Egress | $0.10 | $0.10 |
| **Total** | **≈ $34/month** | **≈ $14/month** |

*Arithmetic:* `5.11 + 3.40 + 3.00 + 1.00 + 0.15 + 1.00 + 0.10 = 13.76` → **≈ $14/month**. The
repository's own total for today's configuration is "≈ $35–45/month" (`docs/deployment-status.md`,
2026-09-26), which brackets the ≈ $34 the list-price arithmetic gives; the difference is the midpoints
above and the storage tier those documents assume. Both readings agree on the two facts that matter:
**Cloud SQL is the line item**, and the lean rung takes it from ≈ $25 to ≈ $5.

Paying for a warm Cloud Run instance instead — **A-13**'s alternative — adds **≈ $25/month**
(2 vCPU / 2 GiB idle at the request-based rate, after the free tier) to whichever column it is added
to: **≈ $39/month** at the default rung (`13.76 + 24.93`), over the ≤ $20/month target. That is the
whole reason the default keeps `minScale=0`.

---

## What is measured, what is not, and what would settle it

| Claim in this record | Status | What settles it |
|---|---|---|
| Live `db-g1-small` p95, all eleven statements | **measured**, 25 runs, 2026-09-28 | re-run the command in [How these numbers were measured](#how-these-numbers-were-measured) |
| Container p95 at the live row counts, and at a 1-CPU cap | **measured**, 25 runs, 2026-09-28 | same command with `--dsn` |
| Container p95 on A-4's fixture | **measured**, 25 runs | same command, no `--scale-*` |
| `db-f1-micro` p95 (rung 1's target tier) | **not measured** — resizing is forbidden to this item | **H-5** (one benchmark run against the smaller tier) |
| Neon p95, cold start, account-level price (rung 2) | **not measured** — no account exists | **H-4**, then the `--dsn` command above |
| VM p95 on an `e2-small` | **not measured** — no VM exists; the 1-CPU cap is the conservative stand-in | **H-7**'s restore drill, then the `--dsn` command |
| Same-fixture comparison across rungs | **not met** — same statements and row counts, different rows | **H-2**/**H-3**, or a scratch database the owner approves |
| Cold start from `minScale=0` | **measured** — 4.1–5.3 s from zero (2 samples, mean 4.7 s) vs 0.13–0.30 s warm, 2026-09-30, revision `spotify-ai-00012-hj9` | `docs/deployment-status.md` § *A-13 · the measured cold start* (re-run its two commands) |
| The ≤ $20/month target | **arithmetic only** — no billing read exists | **H-8**'s budget alerts and the digest's monthly cost line |
| Region-exact Cloud SQL prices (Stockholm) | read from the page's default region (`us-central1`) | read the `europe-north2` row of Google's pricing page |

---

## A note on this document's own numbers

This is a **dated measurement log**, not a live claim: every figure above carries the date it was
read or measured, and none of them is re-asserted against the database on every test run. It is
therefore deliberately outside the claim registry that `tests/test_doc_freshness.py` gates (the same
reason `docs/deployment-status.md`, `docs/data-import-status.md` and `docs/gcp-deployment-plan.md`
are records rather than claims). What *is* gated is this document's structure and its cross-references:
`tests/test_cost_ladder.py` asserts the rungs, the required fields, the single total and the A-13
section are present, `scripts/check_doc_refs.py` resolves every item reference and link in it, and the
probe's own statistics are unit-tested offline.

**Supersession.** When **H-1**'s budget and **H-2**'s benchmark land, the p95 columns here should be
replaced by that benchmark's output for every rung, and `scripts/measure_cost_ladder.py` deleted.
This document is the decision; it is not the permanent instrument.
