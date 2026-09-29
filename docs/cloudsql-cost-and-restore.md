# Cloud SQL: the in-place cost change (H-5) and the restore drill (H-7)

Measured 2026-09-29 and into 2026-09-30 (UTC) on branch `wip/H57`, against the
live instance `project-a6cd5f66-cb83-4cbd-a21:europe-north2:spotify-ai-db`.

**How to read this document.** Every number is tagged **measured** (a command was
run and its output recorded here) or **assumed** (a rate or estimate taken from
another document and *not* re-derived in this session). Each claim names the
command that produced it. Where a figure is an assumption it says so, and names
its source.

---

## Summary

| | Before | After | Effect |
|---|---|---|---|
| Instance tier | `db-g1-small` | `db-f1-micro` | **measured** — applied and verified |
| Instance cost, 24×7 | ≈ $25.55/month | ≈ $7.67/month | **assumed rates** (below); saving ≈ **$17.88/month** |
| Availability type | `ZONAL` (non-HA) | `ZONAL` (unchanged) | already non-HA; no HA line to remove |
| Disk | 20 GiB `PD_SSD` | unchanged | $3.40/month, unchanged |
| Backups / PITR | on, daily 02:00 UTC | unchanged | ≈ $2–4/month per `docs/deployment-status.md` |
| Activation policy | `ALWAYS` | `ALWAYS` (unchanged) | the overnight stop was **rejected — see H-5 §3** |
| `max_connections` | 50 | 25 | **measured** side effect of the tier |
| Restore of a backup into a scratch instance | — | **382 s / 397 s** (two runs) | **measured** |
| Row counts restored | — | 10/10 tables exact match | **measured** |

---

## H-5 — Cloud SQL made cheaper in place

### 1. The measured cost driver (before)

Command:

```
gcloud sql instances describe spotify-ai-db \
    --project=project-a6cd5f66-cb83-4cbd-a21 \
    --format='value(settings.tier,settings.availabilityType,settings.dataDiskSizeGb,settings.dataDiskType,settings.backupConfiguration.enabled,settings.backupConfiguration.startTime,settings.backupConfiguration.pointInTimeRecoveryEnabled,state,region,databaseVersion,settings.activationPolicy,settings.edition)'
```

Output (**measured**, 2026-09-29T22:07Z):

```
db-g1-small  ZONAL  20  PD_SSD  True  02:00  True  RUNNABLE  europe-north2  POSTGRES_17  ALWAYS  ENTERPRISE
```

So the driver is a **24×7 shared-core `db-g1-small`, non-HA already, on 20 GiB
PD_SSD, with daily automated backups + PITR on.** The two levers H-5 names:

* **tier** — `db-g1-small` → `db-f1-micro`, and
* **activation policy** — stop it overnight.

The instance is **already non-HA (`ZONAL`)**, so there is no HA line to remove;
and it is **already on the cheapest edition** (`ENTERPRISE`, not `ENTERPRISE_PLUS`).

### 2. The tier change — applied

Current tier recorded before the change: **`db-g1-small`**.
The exact command to restore it (recorded before touching anything, and the undo
if this change is ever reversed):

```
gcloud sql instances patch spotify-ai-db --tier=db-g1-small \
    --project=project-a6cd5f66-cb83-4cbd-a21
```

The change applied (**measured**):

```
gcloud sql instances patch spotify-ai-db \
    --project=project-a6cd5f66-cb83-4cbd-a21 --tier=db-f1-micro --quiet
# real 5m59.917s; returned "Patching Cloud SQL instance...done."
```

Verified afterwards (**measured**):

```
gcloud sql instances describe spotify-ai-db --project=project-a6cd5f66-cb83-4cbd-a21 \
    --format='value(settings.tier,settings.availabilityType,state,settings.activationPolicy)'
# db-f1-micro   ZONAL   RUNNABLE   ALWAYS
```

The restart was ~6 minutes and the instance came back `RUNNABLE` with the database
intact (row counts re-read below). **No scheduled job errored across the change:**
every `learning_runs` row after 20:00 UTC is `success` (25 rows), and the 5
`error` rows in the last 24 h are all from *before* the change (latest
2026-09-29T18:17:59Z) — command:

```
select status, count(*) from public.learning_runs
 where started_at >= '2026-09-29T20:00:00Z' group by 1;   -- success | 25
select id, kind, started_at from public.learning_runs
 where status='error' order by started_at desc limit 6;    -- newest 18:17:59Z
```

### 3. Why the overnight stop was **not** applied

H-5's own *Why* column warns that Cloud Scheduler triggers already fire often
enough that an overnight stop would produce errored `learning_runs` rows that
**A-9** alerts on. (The roadmap says "four … at 30-minute cadence"; the measured
set below is four jobs, one of them half-hourly and one hourly, so the argument
holds a fortiori.) The cadence that actually exists today (**measured**):

```
gcloud scheduler jobs list --location=europe-west1 \
    --project=project-a6cd5f66-cb83-4cbd-a21 \
    --format='table(name.basename(), schedule, state)'
# spotify-ai-enrich     0 * * * *     ENABLED
# spotify-ai-ingest     */30 * * * *  ENABLED
# spotify-ai-snapshots  30 4 * * *    ENABLED
# spotify-ai-taste      0 4 * * *     ENABLED
```

`ingest` fires **every 30 minutes, all day**, and `enrich` **every hour at :00**.
The database is touched at **:00 and :30 of every hour, 24/7** — there is no
overnight window to stop in.

The guard is scripted, not a hand-run command:
**`deploy/gcp/cloudsql_schedule.sh check`** reads the live scheduler jobs, feeds
their crons to **`scripts/cloudsql_quiet_window.py`**, and **refuses (exit 2)** a
stop window that would skip a job. Its arithmetic is covered by
`tests/test_cloudsql_quiet_window.py`. Measured result on the live job set:

```
uv run python scripts/cloudsql_quiet_window.py \
    --job ingest='*/30 * * * *' --job enrich='0 * * * *' \
    --job taste='0 4 * * *' --job snapshots='30 4 * * *' --window 23:00-06:00
# longest quiet gap: 29 minutes
# COLLISION  ingest ... fires inside 23:00-06:00: ...
# COLLISION  enrich ...
# refusing 23:00-06:00: the stop window would skip 4 scheduled job(s)
```

**Longest quiet gap across a whole day: 29 minutes.** No stop schedule is worth
scheduling around a 29-minute gap, and every longer window would skip jobs and
fire the A-9 alert nightly — the exact failure H-5 exists to avoid. **The
settings-only change (tier alone) is therefore the cheapest defensible setting,
and the schedule half was deliberately not applied.** `stop`/`start` remain in the
script so the operation is reproducible rather than hand-run, but nothing calls
them on a timer.

> Interaction with `docs/cost-ladder.md`: rung 1 there is priced as
> `db-f1-micro` *stopped 8 h a night* (≈ $5.11/month instance). That overnight
> stop is **measured infeasible** here, so the honest rung-1 instance line is the
> 24×7 figure (≈ $7.67/month), not the stopped one. The document is the
> orchestrator's to update.

### 4. Does `db-f1-micro` hold the workload? — measured

The H-5 row's stated risk was "0.6 GB may be too small for the HNSW index". The
index is tiny (**measured**):

```
select indexname, pg_size_pretty(pg_relation_size(indexname::regclass))
  from pg_indexes where tablename='semantic_vibe_vectors';
# idx_semantic_vibe_vector | 416 kB
# semantic_vibe_vectors_pkey | 40 kB
```

The whole database is **310 MB** with **497** `semantic_vibe_vectors` rows
(**measured**), so the vector index is ~0.1 % of RAM. On `db-f1-micro` the server
reports (**measured**):

```
show max_connections;   -- 25   (was 50 on db-g1-small)
show shared_buffers;    -- 128MB
```

**The H-2 benchmark, same fixture, before and after** — command (identical but for
`--label`):

```
env -u PYTHONPATH -u DATABASE_URL PYTHONPATH=$PWD/src \
  uv run --no-sync python scripts/bench_db.py --label "…" --json
```

| Query (target p95) | `db-g1-small` p95 | `db-f1-micro` p95 | Δ | Verdict |
|---|---:|---:|---:|---|
| dashboard.top_artists_30d (500) | 120.2 ms | 120.7 ms | +0.4 % | PASS |
| dashboard.top_tracks_30d (500) | 154.8 ms | 177.8 ms | +14.9 % | PASS |
| dashboard.total_unique_artists (1000) | 233.6 ms | 316.8 ms | +35.6 % | PASS |
| dashboard.daily_trend_30d (500) | 185.8 ms | 128.0 ms | −31.1 % | PASS |
| dashboard.hourly_patterns (500) | 88.7 ms | 77.2 ms | −13.0 % | PASS |
| dashboard.platform_breakdown (500) | 103.7 ms | 289.3 ms | +179.1 % | PASS |
| insights.stats_home_genres_30d (1000) | 115.0 ms | 120.1 ms | +4.4 % | PASS |
| insights.mood_map_30d (1000) | 120.4 ms | 111.9 ms | −7.1 % | PASS |
| insights.tempo_breakdown_30d (1000) | 115.3 ms | 91.2 ms | −20.8 % | PASS |
| **explore.search_catalog (200)** | **315.1 ms** | **417.3 ms** | **+32.5 %** | **BREACH** |

**9/10 PASS on both tiers; the single BREACH is pre-existing, not caused by the
change** — `explore.search_catalog` breaks its own 200 ms target on `db-g1-small`
too (E-9's target sits below the WSL→proxy→Cloud SQL round-trip floor, **measured**
p95 82.6 ms before / 139.8 ms after). No query moved out of its band because of the
tier; the `bench_db.py` exit code is 1 on both runs for the same one row.

**The app's DB-dependent tests, against `db-f1-micro`** — the `live_engine` suite:

```
env -u PYTHONPATH -u DATABASE_URL PYTHONPATH=$PWD/src \
  uv run --no-sync pytest -q -p no:cacheprovider \
  tests/test_playlist_covers.py tests/test_schema_reconciliation.py \
  tests/test_memory_recall_fixture.py tests/test_playlist_transfer.py \
  tests/test_playback_history.py tests/test_g_1_discover_daily.py \
  tests/test_memory_retrieval.py tests/test_migrations.py \
  tests/test_data_lifecycle.py tests/test_chat_thread.py tests/test_lyrics_cache.py \
  tests/test_top_artists_panel.py tests/test_listening_sessions.py \
  tests/test_genre_bars.py tests/test_mood_map.py tests/test_bench_db.py
# 630 passed, 2 warnings, 3 errors in 322.84s
```

The 3 errors are an async event-loop flake in `test_top_artists_panel.py`
(`RuntimeError: … attached to a different loop`), not a database failure: the file
**passes 65/65 in isolation** (`… -q -p no:cacheprovider tests/test_top_artists_panel.py`
→ `65 passed in 4.67s`). So every DB-dependent test passes against `db-f1-micro`.

### 5. The monthly saving (assumed rates)

The per-hour rates are **assumed** — taken from `docs/cost-ladder.md` (recorded
2026-09-28, originally read off the Cloud SQL pricing page) and not re-derived
here:

| Term | Rate (assumed) | Monthly at 730 h |
|---|---|---|
| `db-g1-small` | $0.035 / instance-hour | $25.55 |
| `db-f1-micro` | $0.0105 / instance-hour | $7.67 |
| SSD 20 GiB | $0.000232877 / GiB-hour | $3.40 |
| Backups (used) | $0.08 / GiB-month | ≈ $2–4 |

**Instance-line saving: $25.55 − $7.67 = $17.88/month.** The full DB line goes
from ≈ **$30.95–32.95/month** (instance + SSD + $2–4 backups) to ≈
**$13.07–15.07/month**. Storage and backups are unchanged (the disk cannot be
shrunk, and reducing backups would weaken H-7).

**These monthly figures are arithmetic on assumed rates; the tier they price is
measured.** The measurement is the point; the dollars are the estimate.

---

## H-7 — the timed backup-and-restore drill

A restore into a throw-away instance, timed end to end, with the restored data
verified against the live counts. Every figure below is **measured**. The whole
procedure is one script — **`deploy/gcp/cloudsql_restore_drill.sh`** — which takes
the backup, creates the throw-away instance, restores it, diffs the counts and
deletes the instance; the commands it runs are spelled out below so the drill can
be read without executing it.

### What was done

```
# 1. live counts captured at 2026-09-29T22:21:40Z (see the table below)
# 2. on-demand backup
gcloud sql backups create --instance=spotify-ai-db \
    --project=project-a6cd5f66-cb83-4cbd-a21 \
    --description="H-7 restore drill on-demand" --async
#    → backup id 1790720506111, windowStartTime 2026-09-29T22:21:46.111Z, SUCCESSFUL

# 3. scratch instance (the cheaper target)
gcloud sql instances create spotify-ai-restore-drill \
    --project=project-a6cd5f66-cb83-4cbd-a21 --region=europe-north2 \
    --database-version=POSTGRES_17 --tier=db-f1-micro --edition=ENTERPRISE \
    --storage-size=20 --storage-type=SSD --availability-type=zonal --no-backup --quiet

# 4. THE RESTORE (timed)
gcloud sql backups restore 1790720506111 \
    --restore-instance=spotify-ai-restore-drill \
    --backup-instance=spotify-ai-db \
    --project=project-a6cd5f66-cb83-4cbd-a21 --async

# 5. verify through the proxy, then remove everything
gcloud sql instances delete spotify-ai-restore-drill \
    --project=project-a6cd5f66-cb83-4cbd-a21 --quiet
```

A scratch-only `postgres` password was set during manual setup and kept in a 0600
file that was removed afterwards; the verification itself used the app's own
`spotify_ai` credential from `.env`. No secret was printed.

### The timings (measured)

The drill was run **twice**: once by hand (the commands above, to measure each
step in isolation) and once by the script, to prove the script itself performs a
verified restore. Both are real runs of the same procedure:

| Run | Scratch create | **Backup → restored** | Scratch delete |
|---|---:|---:|---:|
| Manual (backup `1790720506111`, window 22:21:46Z) | 4 m 38.2 s | **382 s (6 m 22 s)** — 22:27:46Z → 22:34:08Z | 2 m 36.6 s |
| Script `deploy/gcp/cloudsql_restore_drill.sh` (backup `1790721992545`, window 22:46:32Z) | 239 s (3 m 59 s) | **397 s (6 m 37 s)** — 22:52:25Z → 22:59:02Z | (auto, in-script) |

**A full restore of this database into a fresh instance is ≈ 380–400 s (about
6.5 minutes); from `instance create` to a verified, running copy it is ≈ 11–14
minutes.** The script's run ended in `==> VERIFIED: every table matches` (exit 0)
and deleted its own scratch instance.

### The verification (measured — 10/10 exact)

Counts read on the restored instance with
`psql -h 127.0.0.1 -p 5433 -U spotify_ai -d spotify` through a Cloud SQL proxy
bound to the scratch instance, against the live counts captured at
2026-09-29T22:21:40Z:

| Table | Live @22:21:40Z | Restored | Match |
|---|---:|---:|:--:|
| `listening_history` | 271,731 | 271,731 | ✅ |
| `tracks` | 84,968 | 84,968 | ✅ |
| `playlist_tracks` | 644,387 | 644,387 | ✅ |
| `track_features` | 79,560 | 79,560 | ✅ |
| `albums` | 45,244 | 45,244 | ✅ |
| `artists` | 20,223 | 20,223 | ✅ |
| `semantic_vibe_vectors` | 497 | 497 | ✅ |
| `user_playlists` | 1,829 | 1,829 | ✅ |
| `saved_tracks` | 7,932 | 7,932 | ✅ |
| `followed_artists` | 143 | 143 | ✅ |

Also verified **measured** on the restored instance: all 4 matviews
(`artist_affinity`, `daily_listening`, `hourly_patterns`, `platform_usage`),
`pgvector 0.8.5`, the HNSW index `idx_semantic_vibe_vector`, and
`pg_database_size` = **310 MB** — identical to live.

The app's own credential (`spotify_ai`, env var `GCP_PASSWORD`) connects to the
restored instance — i.e. a restored copy behaves like the source, not just
byte-wise but for the app's login path.

**The script's run re-verified the same thing with fresh counts** (271,734 plays
at 22:46Z, four more than the manual run an hour earlier), also 10/10 exact — so
the match is not a one-off of a particular snapshot.

### Teardown

`spotify-ai-restore-drill` **deleted** (2 m 36.6 s). A final
`gcloud sql instances list` shows **only `spotify-ai-db`**.

---

## Runbook — re-running either half

```
# H-5: the guard (no side effects, exit 2 if a window would skip a job)
deploy/gcp/cloudsql_schedule.sh check                      # longest quiet gap
deploy/gcp/cloudsql_schedule.sh check --window 23:00-06:00 # refuses
deploy/gcp/cloudsql_schedule.sh status

# H-5: the (reversible) cost change
gcloud sql instances patch spotify-ai-db --tier=db-f1-micro   # undo: --tier=db-g1-small

# H-5: the benchmark, one command per target
env -u PYTHONPATH -u DATABASE_URL PYTHONPATH=$PWD/src \
  uv run --no-sync python scripts/bench_db.py --label "Cloud SQL <tier>" --json

# H-7: the whole drill, as one script
deploy/gcp/cloudsql_restore_drill.sh             # new on-demand backup, timed, verified, torn down
deploy/gcp/cloudsql_restore_drill.sh --latest    # reuse the newest existing backup
deploy/gcp/cloudsql_restore_drill.sh --keep      # leave the scratch instance for inspection
```

`deploy/gcp/cloudsql_schedule.sh stop` / `start` wrap
`gcloud sql instances patch … --activation-policy=NEVER|ALWAYS` when an operator
genuinely needs to park the instance; nothing schedules them.

---

## What was left behind on GCP

* **The intended change only:** the live instance's tier is now `db-f1-micro`
  (was `db-g1-small`), everything else unchanged (non-HA, 20 GiB SSD, backups +
  PITR on, activation policy `ALWAYS`).
* The on-demand backup `1790721992545` (the drill's own snapshot) **remains** in
  the instance's backup list as the drill's evidence; the two superseded
  on-demand backups taken during the manual run and an abandoned attempt were
  **deleted**. Automated backups and PITR are untouched.
* **Nothing else:** the scratch instance was deleted; the temporary proxy on port
  5433 was stopped; the temporary password file was removed.

## Status

- **Status: done** for both H-5 and H-7.
- **Measured:** the tier change, the benchmark before/after, the live-test result,
  the 29-minute quiet gap, the restore timings, and the 10/10 row-count match.
- **Assumed:** the $/hour rates and the resulting monthly dollar figures
  (`docs/cost-ladder.md`, 2026-09-28 — not re-derived here).
- **Not done, deliberately:** the overnight activation-policy schedule (measured
  infeasible — it would skip `ingest`/`enrich` and fire A-9 nightly); shrinking
  the disk (Cloud SQL cannot shrink); reducing backup retention (would weaken
  H-7).

## Observations (outside this item's scope — reported, not acted on)

1. **Shell environment silently retargets the app's DSN.** Two traps were hit
   here. An inherited `DATABASE_URL` (an unrelated AWS RDS host) beats `.env` in
   `bench_db.py` and fails outright
   (`NoSuchModuleError: Can't load plugin: sqlalchemy.dialects:postgres`). And an
   ambient `CLOUD_PROVIDER=aws` with `RDS_HOST=127.0.0.1`, `RDS_PORT=5433`,
   `RDS_DB=spotify_rebuild`, `RDS_USER=devuser` makes `Settings`/`dsn_for` build
   a **local** DSN (`127.0.0.1:5433/spotify_rebuild`) instead of the Cloud SQL
   one — a query can appear to succeed against the wrong database. Every command
   here therefore ran under `env -u PYTHONPATH -u DATABASE_URL` (and the psql
   checks pinned `-p 5432` explicitly). A shell-hygiene check, or a DSN print
   that names which provider won, would prevent a mis-read.
2. **A leaked throw-away test database.** `rebuild_91070bef2e24` (9.5 MB, 26
   tables) exists on the **live** instance. It predates this session — Cloud SQL
   logs show it present by 2026-09-29T00:01Z (and a same-named drop on
   2026-09-28T02:18Z), so it is pre-existing litter, not created here. Left in
   place (dropping a database is a mutation outside H-5/H-7 scope).
3. **`jobs.sh` describes more schedules than are enabled.** `jobs.sh` lists 8
   jobs; only 4 (`ingest`, `enrich`, `snapshots`, `taste`) are `ENABLED` in
   `europe-west1`. The H-5 cadence argument uses the live set, which is the
   authority.
4. **`postgres` on a restored instance is not a superuser** (`rolsuper = false`),
   so verification has to use the app's own `spotify_ai` role. Worth knowing for
   any future restore-based tooling.
5. **A restore drill must wait for a *new* backup id, not just any successful
   one.** The first version of `cloudsql_restore_drill.sh` polled for "the newest
   successful ON_DEMAND backup" and immediately re-restored a *previous* drill's
   backup; the verification step caught it as a count mismatch. The script now
   records the pre-existing ids and waits for one that is genuinely new (the
   comment in the script records why).
