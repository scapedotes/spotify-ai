# The performance budget — ten queries, one number each

**Status:** named, measured against the live target on **2026-09-28**, and machine-checked. This is
the document **H-1** asks for — the ten queries and the pages that run them, a p95 target for each,
and the concurrency assumption they were measured under — and the numbers in [The ten](#the-ten) are
not prose: `scripts/bench_db.py` **reads this file** for the targets it judges, so there is exactly
one place a target lives and no way for the benchmark and this document to disagree. A row added to the benchmark without a row here fails at import; a row
here without a benchmark entry fails the same way.

**What it answers.** The owner's question is *"if the time comes, can we move to something cheaper
without a substantial loss of performance?"* Until "a substantial loss" is a number, that question
cannot be answered — and the whole Phase H ladder (**H-2**'s benchmark, **H-3**/**H-4**/**H-5**'s
three targets, **H-6**'s decision record) is gated on it. This is the number: **ten queries, ten p95
targets, one concurrency assumption, one command per row.**

**What it does not answer.** Anything measured through an HTTP request — the paint, the cold
start, the deployed URL. Those are **A-13**'s (Cloud Run `minScale=0`) and the deployment half of
this campaign; this budget stops at the database call the app makes. See
[What this budget is not](#what-this-budget-is-not).

---

## The concurrency assumption

**Single user, ≤ 3 tabs.** Every target below is a p95 for one query running on one connection;
the benchmark measures the ten **serially on a single connection**, which is the shape the database
actually sees:

* The app has one owner — one Spotify account, one signed session cookie. There is no second user
  to size for.
* One page's queries run **serially on one session** (`AnalyticsService._fetch_all`): a page load is
  not its statements fired concurrently.
* Three tabs therefore mean at most **three page loads in flight**, and the pool is sized well past
  that already — `db_pool_size=20` + `db_max_overflow=10` per instance, derived for a fleet of three
  Cloud Run instances against `max_connections=100` (roadmap **I-6**), i.e. this assumption is
  *cheaper* than the deployment's own worst case.
* A tab that re-renders does not re-run these queries: the analytics cache is 300 s, so the second
  and third tab within five minutes are cache reads.

**The limitation, stated rather than hidden.** The benchmark measures one query at a time, so a
query that runs *while two other page loads are in flight* may be slower than these numbers — the
database serialises what the pool does not, and a shared-core instance's CPU is not guaranteed
(that is exactly the variance **H-6** recorded: the same statement at 3.8 s p50 and 10.3 s max in
one 25-run sample). A target that passes here and fails under three concurrent readers is a real
risk this budget does not cover; what would close it is a three-client concurrency run of the same
ten statements, which belongs to **H-2**'s script rather than to this document.

---

## The ten

Each row is one query the app really sends — built by `spotify_ai.db.queries`'s own builders, never
copied — with the page that runs it and the provenance of its target. **The table's shape is
parsed by `scripts/bench_db.py`** (`#`, backticked key, page, target in ms, provenance): keep five
columns and a plain number in the fourth.

| # | query key | page | target p95 ms | where the target comes from |
|---|---|---|---|---|
| 1 | `dashboard.top_artists_30d` | / (dashboard) | 500 | the page's first paint waits on it — the 0.5 s band of the app's own latency histogram |
| 2 | `dashboard.top_tracks_30d` | / (dashboard) | 500 | same shape as the artist leaderboard, same first paint — 0.5 s band |
| 3 | `dashboard.total_unique_artists` | / (dashboard) | 1000 | a lifetime `DISTINCT` over the whole play → track → artist join — the 1.0 s band |
| 4 | `dashboard.daily_trend_30d` | / (dashboard) | 500 | materialized-view read on the first paint — 0.5 s band |
| 5 | `dashboard.hourly_patterns` | / (dashboard) | 500 | 24-row materialized view, first paint — 0.5 s band |
| 6 | `dashboard.platform_breakdown` | / (dashboard) | 500 | materialized-view read, first paint — 0.5 s band |
| 7 | `insights.stats_home_genres_30d` | /insights (stats home) | 1000 | `jsonb_array_elements` lateral over the window — 1.0 s band |
| 8 | `insights.mood_map_30d` | /insights (C-3 mood map) | 1000 | one row per feature-bearing track in the window — 1.0 s band |
| 9 | `insights.tempo_breakdown_30d` | /insights (C-8 tempo) | 1000 | full-window feature join, the mood map's class — 1.0 s band |
| 10 | `explore.search_catalog` | /explore (search box) | 200 | **E-9**'s own stated acceptance criterion: `< 200 ms on the deployed app` |

**The bands are the application's, not invented here.** 0.5 s and 1.0 s are two of the
`LATENCY_BUCKETS` in `spotify_ai.observability.metrics` (0.005 … 30 s), so a target and the metric
that will be read beside it name the same duration. The **0.25 s band is deliberately unused** for
the nine database-bound rows: on the path this is measured through (WSL → Cloud SQL Auth Proxy →
Cloud SQL) the empty-round-trip floor alone reaches a 256 ms p95, and a target below the path's own
floor is a target on the network, not on the query. Only the search row sits under it, because that
number is **E-9**'s — a product promise made about a page the owner uses, not a band chosen here —
and the consequence is recorded in [The actuals](#the-actuals-2026-09-28) rather than smoothed away.

### Each row's reproducible measurement

One command measures one row; the same command without `--only` measures all ten. `--only` is
repeatable. The full form, once:

```bash
PYTHONPATH=$PWD/src uv run --no-sync python scripts/bench_db.py \
    --only <query-key> --label "<target name>"
```

so the ten rows' own commands are:

```bash
PYTHONPATH=$PWD/src uv run --no-sync python scripts/bench_db.py --only dashboard.top_artists_30d --label "<target>"
PYTHONPATH=$PWD/src uv run --no-sync python scripts/bench_db.py --only dashboard.top_tracks_30d --label "<target>"
PYTHONPATH=$PWD/src uv run --no-sync python scripts/bench_db.py --only dashboard.total_unique_artists --label "<target>"
PYTHONPATH=$PWD/src uv run --no-sync python scripts/bench_db.py --only dashboard.daily_trend_30d --label "<target>"
PYTHONPATH=$PWD/src uv run --no-sync python scripts/bench_db.py --only dashboard.hourly_patterns --label "<target>"
PYTHONPATH=$PWD/src uv run --no-sync python scripts/bench_db.py --only dashboard.platform_breakdown --label "<target>"
PYTHONPATH=$PWD/src uv run --no-sync python scripts/bench_db.py --only insights.stats_home_genres_30d --label "<target>"
PYTHONPATH=$PWD/src uv run --no-sync python scripts/bench_db.py --only insights.mood_map_30d --label "<target>"
PYTHONPATH=$PWD/src uv run --no-sync python scripts/bench_db.py --only insights.tempo_breakdown_30d --label "<target>"
PYTHONPATH=$PWD/src uv run --no-sync python scripts/bench_db.py --only explore.search_catalog --label "<target>"
```

Every one of the ten keys above is a key the benchmark accepts; a typo in this file is a failing
test, not a broken command (`tests/test_performance_budget.py`).

---

## The actuals, 2026-09-28

Measured on the target the app itself is pointed at — Cloud SQL `db-g1-small` (PostgreSQL 17.11,
pgvector 0.8.5) through the Cloud SQL Auth Proxy on `127.0.0.1:5432` — with the benchmark's own
defaults (20 measured runs after 3 discarded, 20 floor probes), **three times, back to back**, from
this WSL host. Nothing was resized, restarted or reconfigured to produce these numbers; they are the
status quo. The runs' own dataset line: 271,640 plays / 84,195 tracks / 79,560 track features /
636,229 playlist tracks, newest play 2026-09-28. That dataset **moves under the suite**: it read
271,629 plays when this item started, the three runs agree on 271,640, and a `--json` probe an hour
later read 271,664 / 84,199 — the suite writes plays to the shared database as it runs. So the row
counts are read beside a p95, never as a constant, and a re-run's absolute numbers move with the
instance's mood as much as with its own data.

| # | query | rows | r1 p50 | r1 p95 | r2 p50 | r2 p95 | r3 p50 | r3 p95 | target | verdict |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | `dashboard.top_artists_30d` | 10 | 250.7 | 298.1 | 251.0 | 297.2 | 469.0 | 786.0 | 500 | BREACH ×1 |
| 2 | `dashboard.top_tracks_30d` | 10 | 467.0 | 721.5 | 508.9 | 990.1 | 744.8 | 1018.6 | 500 | **BREACH ×3** |
| 3 | `dashboard.total_unique_artists` | 1 | 1001.8 | 1458.1 | 1262.7 | 1776.0 | 1267.5 | 2281.7 | 1000 | **BREACH ×3** |
| 4 | `dashboard.daily_trend_30d` | 5 | 454.8 | 730.4 | 698.7 | 1478.9 | 542.7 | 792.7 | 500 | **BREACH ×3** |
| 5 | `dashboard.hourly_patterns` | 24 | 162.4 | 278.1 | 63.6 | 236.3 | 110.4 | 236.2 | 500 | PASS ×3 |
| 6 | `dashboard.platform_breakdown` | 303 | 218.6 | 320.3 | 224.0 | 301.0 | 206.8 | 267.3 | 500 | PASS ×3 |
| 7 | `insights.stats_home_genres_30d` | 19 | 455.6 | 507.5 | 551.5 | 1035.8 | 666.7 | 1732.0 | 1000 | **BREACH ×2** |
| 8 | `insights.mood_map_30d` | 41 | 278.3 | 736.9 | 481.1 | 777.4 | 473.1 | 731.1 | 1000 | PASS ×3 |
| 9 | `insights.tempo_breakdown_30d` | 4 | 248.3 | 281.5 | 247.8 | 324.8 | 293.0 | 731.9 | 1000 | PASS ×3 |
| 10 | `explore.search_catalog` | 20 | 789.8 | 1003.5 | 1022.5 | 1768.1 | 1256.0 | 2055.2 | 200 | **BREACH ×3** |

**The floor on this path, run by run** (20 `SELECT 1` round trips each, printed beside the table):
p95 **256.0 ms** (p50 91.0, min 15.9, max 311.1), then **269.1 ms** (p50 158.7, min 17.1, max 307.2),
then **290.8 ms** (p50 203.6, min 19.3, max 477.4). A p95 in this table that is near its own run's
floor is a p95 of the *path*, and rows 5 and 6 (0.8–1.3× the floor) are exactly that, in every run.

**Per page, Σ p95** (the service runs them serially and the cache is 300 s, so this is a cold
render), as the range over the three runs: `/ (dashboard)` 6 queries → **3,806.6 → 5,382.4 ms**;
`/insights (stats home)` → **507.5 → 1,732.0 ms**; `/insights (C-3 mood map)` → **731.1 → 777.4 ms**;
`/insights (C-8 tempo)` → **281.5 → 731.9 ms**; `/explore (search box)` → **1,003.5 → 2,055.2 ms**.

### What the runs found: four of ten breach — then five, then six

Same command, same fixture, same instance, three times. **Four of ten rows breach in run 1, five in
run 2, six in run 3**, and the table above says which ones — this is a result about the current rung,
and it is the honest entry:

* **Rows 2, 3, 4 and 10 breach in all three runs.** Rows 2–4 are the dashboard's heaviest
  aggregates — a full-window join per page load — and miss by 1.4–2.3×. `db-g1-small` is a
  shared-core instance with 1.7 GB and no CPU guarantee; **H-6** measured the same class of statement
  at a 10.3 s worst on the same instance.
* **Row 10 misses, and cannot not miss on this path.** Its target is **E-9**'s 200 ms *product*
  number while the path's own floor p95 is 256–291 ms, so even an instant query reports a breach
  through the proxy. The same statement in a local container at one CPU is **40 ms** (**H-6**'s
  probe, same term, same SQL), and **E-9**'s own SQL comments name the cause — unindexed `name`
  columns. The row stays at 200 ms because the budget is the promise, not the measurement:
  **this row's verdict is only authoritative on a target whose floor is under 200 ms** (the
  container, a serverless target, or the deployed app).
* **Rows 1, 5, 6, 7 and 9 straddle their targets** — they pass or breach depending on the run
  (row 1: 298.1 → 786.0 ms against 500; row 7: 507.5 → 1,732.0 ms against 1000), and only **row 8
  passed in all three runs**. Rows 5 and 6 track the floor (0.8–1.3× it), so they flip when the
  floor moves under them: a `--only` probe later the same hour measured the floor's p95 at 498.6 ms
  (p50 206.6) and recorded *both* of them breaching, at 544.8 and 719.5 ms — rows that passed in all
  three full runs.
* **The instrument's precision is stated here rather than left for a reader to discover.** The
  floor's own p50 moved 91.0 → 203.6 ms across three identical runs, so a row whose p95 sits within
  roughly 2× of its target will flip its verdict run to run, and a breach count of "4 of 10" means
  "four rows are far enough outside to be stable, five more have flipped at least once, and one has
  not". What would make
  the verdict stable, in order of cost: judge a row's p95 against the same run's floor rather than
  against an absolute number; take the per-row median of three runs; or benchmark on a target whose
  floor is sub-millisecond (the local container, where **H-6** measured 40–322 ms for the same
  eleven statements and every verdict is decided by the query). **H-2**'s script is the place for
  any of those, not this document.

**Consequence for the ladder, stated once.** A cheaper target is acceptable when it keeps the ten
rows at or under these targets; **H-5**'s `db-f1-micro` run and **H-4**'s serverless run are judged
against exactly this table, and this document is *not* evidence that the current rung meets its own
budget — it is evidence that four rows miss it in every run, which is **H-6**'s decision to weigh.
What would close them: indexes on `tracks.name`/`artists.name` for row 10 (**E-9**'s own remedy), and
either a CPU-guaranteed instance or a cheaper engine for rows 2–4 — the container's 40–322 ms
suggests a cheaper engine is not the slower one here.

---

## How to re-run

```bash
# all ten, against the app's own database (the .env DSN: Cloud SQL through the proxy)
PYTHONPATH=$PWD/src uv run --no-sync python scripts/bench_db.py --label "Cloud SQL db-g1-small"

# a candidate target, seeded first from A-4's committed fixture
PYTHONPATH=$PWD/src uv run --no-sync python scripts/bench_db.py \
    --database-url "postgresql://spotify:***@127.0.0.1:5433/spotify" \
    --label "Target A — compose postgres 17 + pgvector" --seed

# machine-readable, for a regression gate
PYTHONPATH=$PWD/src uv run --no-sync python scripts/bench_db.py --json
```

20 measured runs after 3 discarded ones per query at the defaults; `--iterations`/`--warmup` change
that, and the floor is probed at most 50 times whatever they say. **Exit status: `0`** when all ten
are at or under target, **`1`** when any row breaches or fails to run (the table is printed first —
a failing run still produces its evidence), **`2`** when the target could not be reached at all.
`--no-fail-on-breach` measures without the gate. **The first line names which of
`--database-url` / `$DATABASE_URL` / `.env` supplied the DSN**, because an inherited `DATABASE_URL`
in a shell beats the `.env` and a run that measured the wrong database has to say so.

`p50`/`p95` are **nearest-rank percentiles of measured samples** — never an interpolation, never an
estimate — so every number in this document was observed. At n = 20 the p95 is the 19th value, which
the output states.

---

## What this budget is not

* **Not an HTTP budget.** These are database calls, timed client-side on this host. The request
  layer, the template render and the paint are not in it, and nothing here bounds a cold start
  (**A-13**'s item) or a page's total time-to-first-byte on the deployed URL.
* **Not a page-level budget.** The Σ p95 per page is printed and recorded above as a reading, not as
  a target: the sum of ten p95s is not a p95 of the page, and naming it as one would be arithmetic
  pretending to be measurement. A page budget needs a cold-cache HTTP measurement, which is a
  different instrument.
* **Not compared across paths.** A floor of 256–291 ms is a fact about WSL → proxy → Cloud SQL. Numbers
  from this document are comparable with a re-run **on the same path**; the same statement in a
  local container lives in a different regime (**H-6** recorded 40–322 ms for the same eleven
  statements), and both are honest.
* **Not a target for the data.** Row counts are whatever the fixture or the live database holds; the
  benchmark prints them beside the table so a p95 is never read against an unknown dataset size.
* **Not deployed-URL verified.** Everything here was measured locally, through the app's own
  connection path. The roadmap's "verified on the deployed URL" half stays open and is not claimed.

---

## How this document is kept true

* `scripts/bench_db.py` **parses** [The ten](#the-ten) and refuses to run if the table and its own
  registry disagree — a missing row, an extra row, a duplicate key, a non-numeric or non-positive
  target, or a different order stops the run with the mismatch named. The benchmark and this
  document cannot drift.
* `tests/test_performance_budget.py` fails if any of the following stops being true: this file
  exists; the concurrency assumption above states a single user and at most three tabs; the table
  has ten rows; every row carries a target and its provenance; every row's key is one the benchmark
  accepts with `--only`; the pages here match the pages the benchmark reports; the nine
  database-bound targets are inside the histogram bands and only the search row is under the 250 ms
  the path's floor makes unusable; the measured section carries the floor and a date; and every
  relative link and internal anchor resolves.
* [`docs/cost-ladder.md`](cost-ladder.md) (**H-6**) records that when this budget and **H-2**'s
  benchmark land, its p95 columns should be replaced by this benchmark's output for every rung.
  That supersession is H-6's to perform; this document supplies the instrument and the targets.
