# Running it locally

The exact sequence, from a clean checkout to a running app, a passing test suite and a recorded
end-to-end journey. Every command and every output below was run on **2026-09-27** while writing
this document unless it is marked otherwise; where a step could not be run in that session it says
so in place rather than pretending.

Related: [`README.md`](../README.md) for what the project is, [`docs/architecture.md`](architecture.md)
for how it is put together. `docs/` and `README.md` are scanned by `scripts/check_doc_refs.py`, so
the relative links here are checked, not decorative.

---

## 0. Install

```bash
uv sync
```

`requires-python = ">=3.14"` and `.python-version` pin the interpreter; `uv` fetches it. `uv run …`
never needs an activated virtualenv, and no other Python on the machine is used.

Optional extras, only when you need the cloud adapters (the storage and model SDKs):

```bash
uv sync --extra gcp      # google-cloud-storage, google-cloud-aiplatform
uv sync --extra aws      # boto3
uv sync --ai             # the NLP stack: pandas, numpy, scikit-learn, statsmodels, vaderSentiment, textblob
```

`scripts/ci.sh` documents the combination CI mirrors
(`--extra aws --extra oracle --extra gcp --extra alibaba --extra ai`): a bare `uv sync` leaves the
cloud-adapter tests unable to import their SDKs, and `--all-extras` pulls the multi-GB CUDA torch
stack for a package nothing imports (KI-013).

## 1. Get a PostgreSQL 17 + pgvector database

### Option A — the throwaway stack (no `.env`, no cloud, no proxy)

```bash
bash scripts/dev_up.sh              # database → schema → migrations → fixture → serve
bash scripts/dev_up.sh --no-serve   # same, but stop before uvicorn
```

It starts `pgvector/pgvector:pg17` via [`docker-compose.yml`](../docker-compose.yml) on host port
**5433** (`DEV_DB_PORT` overrides), waits for `pg_isready`, creates the base schema, applies
`migrations/`, loads `tests/fixtures/dev_fixture.csv`, then serves on
**http://127.0.0.1:8765**. The container's credentials are the committed dev values
(`devuser` / `devpassword`, database `spotify`) — that is safe precisely because the port is not
5432 and the data is only the fixture.

**Not run while writing this:** `scripts/dev_up.sh` needs `docker`, which this session is not allowed
to invoke. It is documented from the script itself; the individual steps it composes are exercised by
the test suite (`tests/test_dev_up.py`, `tests/test_import_script.py`).

Turning it off:

```bash
docker compose -f docker-compose.yml down -v      # -v also drops the fixture volume
```

### Option B — the real database through the Cloud SQL Auth Proxy

Cloud SQL has a private IP, so the local route is the proxy on **127.0.0.1:5432**:

```bash
cloud-sql-proxy --credentials-file <service-account.json> --port 5432 \
  project-a6cd5f66-cb83-4cbd-a21:europe-north2:spotify-ai-db
```

and a `.env` next to the checkout (`cp .env.example .env` and fill it in). The DSN is derived from
`CLOUD_PROVIDER` **only** — `spotify_ai.config.settings.dsn_for()` is the single description of a
connection string, and both engines plus the anchor probe are built from it. With `google` it is
built from `GCP_HOST` / `GCP_PORT` / `GCP_DB` / `GCP_USER` / `GCP_PASSWORD` (set `GCP_HOST=127.0.0.1`
to go through the proxy), with `aws` from the `RDS_*` equivalents, with `oracle`/`alibaba` from their
own sections. Secrets stay in `.env` (gitignored) or Secret Manager — never in a document, never in a
commit, and never echoed to a terminal you are sharing.

> **`DATABASE_URL` is not read by the app.** An older `.env` in this checkout still carries a
> `DATABASE_URL` pointing at a dead Heroku instance (roadmap KI-NEW-1 / A13). It is inert: nothing
> in `src/` consults it, so `psql "$DATABASE_URL"` hanging does not mean the app cannot reach its
> database. Read the DSN the app actually uses with `uv run python -c "from spotify_ai.config.settings import Settings, dsn_for; print(dsn_for(Settings(), async_driver=False))"`,
> and delete the stale line locally if it keeps misleading you.

Quick check that the database you picked is the one the app will use:

```bash
uv run python scripts/env_check.py --local
```

It prints the resolved provider, the data anchor date, the taste-profile version, the schema hash and
the headline counters — all read live (the four materialised-view refresh watermarks are elided here
with `…`; the real output lists them):

```
local (5 plays on its newest day = tolerance Δ ≤ 1 day)
  refresh_daily_listening  2026-09-26
  …
  llm_provider             google_genai
  data_anchor_date         2026-09-26
  base_table_count         25
  matview_count            4
  schema_hash              03231a6210eca76631c63c1752e331f32e11020797c8aad2c641c34ebe0122d9
  taste_profile_version    14
  count_listening_history  271,618
  count_tracks             84,185
  count_track_features     79,560
  count_playlist_tracks    636,229
```

The other flags are mutually exclusive with `--local`: `--cloud` reads the cloud DSN from
`ENV_CHECK_CLOUD_DSN` (it never reads or rotates credentials itself, and exits non-zero naming the
missing variable rather than pretending to have compared anything), `--compare` prints both side by
side with verdicts — schema-shaped facts compared exactly, row counters within one day of plays — and
`--json` emits the local facts for a script. `uv run python scripts/env_check.py --help` is the
authority.

## 2. Migrations — and what the three flags mean

`scripts/apply_migrations.py` is the only thing that should change the schema. It records every
applied file in a ledger at **`migrations.schema_migrations`** (a dedicated schema, not `public`,
so the bookkeeping can never look like schema drift), each file inside a single transaction together
with its ledger row, and it sorts forward files by `(int(number), suffix, filename)` — so `001` <
`001b` < `002`. A file ending in `_rollback.sql` is a manual undo and is **never** applied by the
runner.

```bash
uv run python scripts/apply_migrations.py              # apply what is pending (idempotent)
uv run python scripts/apply_migrations.py --status     # the ledger against the plan; read-only
uv run python scripts/apply_migrations.py --dry-run    # list pending files; apply nothing
uv run python scripts/apply_migrations.py --baseline   # record the plan as applied, execute nothing
uv run python scripts/apply_migrations.py --check-drift
uv run python scripts/apply_migrations.py --record-hash
```

**`--status`** prints the plan with each file's ledger state. Measured against the live database
(which has never been baselined — its tables were created before the ledger existed):

```
plan: 13 forward migration(s)
  [pending] 001_schema_expansion.sql
  [pending] 001b_backfill_feature_vector.sql
  …
  [pending] 012_artist_spotify_id.sql
rollbacks (never applied by the runner): 001_rollback.sql, 008_rollback.sql, 010_rollback.sql
```

**`--dry-run`** lists the pending files and stops, even when the database would otherwise be refused:

```
  [rollbacks] excluded from the plan (manual undo only): 001_rollback.sql, 008_rollback.sql, 010_rollback.sql
── dry run ──
  → 0 applied, 0 statements; 13 in the plan, 13 pending
```

**`--baseline`** records the plan in the ledger **without executing any of it** and is refused when
the ledger is non-empty. It exists for exactly the case above: an already-migrated database that
predates the ledger. Running plain `apply_migrations.py` against such a database is refused, because
it would re-run files against live tables — `008` drops and recreates a column:

```
RuntimeError: refusing to apply: this database already has tables but no migration ledger has ever
been written, so every file would re-run against live data.  Adopt the ledger once, without
executing anything:
    uv run python scripts/apply_migrations.py --baseline
or inspect the plan first with --dry-run / --status.
```

So the order for an existing database is `--status` (look), `--baseline` (adopt), then a plain run
(no-op). For a database you are creating from scratch — Option A does this for you — plain runs are
the whole story.

`--check-drift` compares the live `public` schema against the committed golden hash and names the
exact difference when there is one:

```
uv run python scripts/apply_migrations.py --check-drift
schema matches the golden hash 03231a6210eca76631c63c1752e331f32e11020797c8aad2c641c34ebe0122d9
```

`--record-hash` rewrites `migrations/expected_schema_hash.txt` after an **intended** change; never
run it to silence a drift check you have not understood.

If a migration file's checksum no longer matches what the ledger recorded, the runner refuses loudly
(`these migrations were applied but their files have since changed`) — applied migrations are
immutable here; add a new file instead.

## 3. Run the app

```bash
uv run uvicorn spotify_ai.api.main:create_app --factory --host 127.0.0.1 --port 8765
```

There is no `--reload`, on purpose: template, CSS and Python edits need a restart. On startup the app
verifies the database (a failure is non-fatal — it runs degraded), builds the shared chat services
(a failure disables chat, the rest works), and starts the two schedulers if their flags are on.

Health and the first thing a browser does, measured with this exact command:

```bash
curl -s http://127.0.0.1:8765/health
# {"status": "ok", "db_available": true, "ai_available": true}
```

| Request | Answer | Why |
|---|---|---|
| `GET /` | `303 → /onboarding` | The first-run screen (B-9) owns the app until it is dismissed; dismissing writes a feedback-flagged row, after which `/` renders the dashboard |
| `GET /onboarding` | `200` | The screen itself |
| `GET /dashboard`, `/chat`, `/insights`, `/memory`, `/recommend`, `/explore`, `/visualizer`, `/cultural`, `/compatibility`, `/quiz`, `/system-status` | `200` | Measured; the journey suite below visits the whole list |
| `GET /demo/components` | `200` | The component gallery, both themes |
| `GET /api/stats?from_date=…&to_date=…` | `401` with `API_KEY` set | The API key gate; a page passes it via the same-origin exemption, a bare `curl` does not |

### Turning the browser session gate on

The gate is **off** until both halves are set, so a local run needs no login by default:

```bash
SESSION_SECRET=<any-long-random-string> SESSION_PASSWORD=<the-password-you-will-type> \
  uv run uvicorn spotify_ai.api.main:create_app --factory --host 127.0.0.1 --port 8765
```

Measured with the pair set on port 8767:

| Request | Answer |
|---|---|
| `GET /dashboard` | `302 → /signin?next=/dashboard` |
| `GET /signin` | `200` |
| `GET /health` | `200` (exempt, by design: the uptime check must never need a login) |
| `GET /api/stats` | `401` (the API-key gate is independent of the session) |

Break the pair — set one and not the other — and the app logs a warning naming the missing variable
and stays open, rather than locking you out of your own machine. `SESSION_SECRET` is a name this
host's shared shell environment already sets, which is the reason for that rule. To revoke sessions,
raise `SESSION_TOKEN_VERSION`; rotating `SESSION_SECRET` invalidates every issued cookie *and* every
in-flight login.

## 4. Run the tests

```bash
uv run ruff format && uv run ruff check --fix     # gates on anything you wrote
uv run pytest -q --tb=short --ignore=tests/e2e    # the unit/integration suite
uv run pytest -q tests/e2e                        # the browser suites (skips without Chromium)
bash scripts/ci.sh                                # everything scripts/ci.sh knows, in order
bash scripts/ci.sh --only pytest                  # one step; --skip <step> inverts it; --dry-run prints
```

`tests/conftest.py` pins the environment at import time so your `.env` and shell cannot change what
the tests exercise: the API key is off, the broker URL empty, the learning scheduler disabled, and
both session variables empty. `CLOUD_PROVIDER` is deliberately **not** pinned, because the DSN
derives from it — tests that need a particular storage provider pin `CLOUD_STORAGE_PROVIDER`
themselves. A per-test timeout of 180 s turns a deadlock into a failure.

Which tests need what:

| Marker / path | Needs | Behaviour without it |
|---|---|---|
| default suite (`--ignore=tests/e2e`) | the installed deps; a database only for the documented-count checks | runs; those checks skip with the connection error as their reason when the database is unreachable |
| `-m live` | real external services (Cloud SQL, Genius, NewsAPI…) | not selected by default |
| `tests/e2e` | an installed Chromium + a server on `:8765` | tests skip themselves with the reason (`no Chromium for Playwright: run uv run playwright install chromium …`) |
| `tests/e2e/test_mobile_journey.py::test_full_journey_390x844` | `APP_BASE_URL` (and `SESSION_PASSWORD` if the target's gate is on) | skips: `APP_BASE_URL is not configured: no deployed URL to run the journey against` |

Collected counts in this checkout, measured with `-p no:cacheprovider`:

```
uv run pytest -q -p no:cacheprovider --collect-only --ignore=tests/e2e   → 1785 tests collected
uv run pytest -q -p no:cacheprovider --collect-only tests/e2e            →   51 tests collected
```

The collected count depends on which extras are installed (see step 0). **A full pass/skip count is
not restated here**: running the whole suite is outside this document's session, and `--collect-only`
is not a result. The latest recorded run lives in [`docs/PROGRESS.md`](PROGRESS.md).

## 5. The end-to-end journey

`tests/e2e/test_mobile_journey.py` is the recorded journey: it signs in if asked to, walks every page
of the app on a **390×844** device profile, asks the chat a question, and **fails** on a console
error, a failed subresource or horizontal overflow. It runs against whatever `APP_BASE_URL` names —
the local server or the deployed URL — and skips with a reason when it is unset. The same file
carries self-tests that prove the harness *catches* each of those three failures against deliberately
broken fixture pages, so a green journey is not a harness that passes everything.

```bash
# against a local server on 8765 (which the suite starts for itself)
uv run pytest -q tests/e2e/test_mobile_journey.py

# against a running target, with its session gate configured
APP_BASE_URL=http://127.0.0.1:8765 SESSION_PASSWORD=<the-password> \
  uv run pytest -q tests/e2e/test_mobile_journey.py::test_full_journey_390x844

# the harness' own proof, no server and no target needed
uv run pytest -q tests/e2e/test_mobile_journey.py -k harness      # 4 passed, 1 deselected
```

* `APP_BASE_URL` — where the journey points. Unset is a skip, never a failure.
* `SESSION_PASSWORD` — the password to type into `/signin` when the target has the gate on. With it
  set, the journey must end signed in or it fails; without it, the run must record an advisory that
  there was no `SESSION_PASSWORD` and stay signed out.
* `PLAYWRIGHT_CHROMIUM_PATH` — point at a specific Chromium binary if the automatic resolution
  (Playwright's registry, then the newest `chromium-*` build on disk) is not what you want.

Whatever it finds, the run writes an artifact next to the suite
(`tests/e2e/artifacts/`), which is where the per-page findings come from.

## 6. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `uv run pytest` skips the count checks with "database unreachable" | No database at the DSN the environment resolves | Start the proxy (Option B) or `bash scripts/dev_up.sh --no-serve` (Option A), then re-run. The skip prints the connection error as its reason. |
| `curl` to `/api/…` returns `401` | `API_KEY` is set; `curl` cannot prove same-origin | Send `X-API-Key: <value>`, or check the page in a browser |
| `GET /` returns `303` to `/onboarding` | The first-run screen has not been dismissed yet (B-9) | Open the page and dismiss it; the flag is stored in `app_feedback` |
| `GET /dashboard` returns `302` to `/signin?next=…` | `SESSION_SECRET` and `SESSION_PASSWORD` are both set (the gate is on) | Sign in, or unset one of them |
| A page returns `200` but renders empty | The database is unreachable and the page fell back to degraded mode | Check `GET /health` — `db_available` says which |
| `refusing to apply: this database already has tables but no migration ledger` | A populated database the runner has never seen | `--status`, then `--baseline`, then a plain run (see step 2) |
| `these migrations were applied but their files have since changed` | An applied migration was edited | Restore it; put the change in a new forward file |
| `refusing --baseline: the ledger already holds N row(s)` | The ledger is not empty | Nothing to adopt; run `--status` and apply what is pending |
| `scripts/apply_migrations.py --check-drift` reports a difference | The live schema is not the committed golden hash | Decide which is wrong. If the schema is intended, `--record-hash`; otherwise write the migration that restores it |
| e2e files skip with "no Chromium for Playwright" | No browser installed | `uv run playwright install chromium` |
| `scripts/reconcile_history.py` raises `FileNotFoundError` | It reads a duplicate-id list from a scratch path that is not committed | Expected as committed — see [`README.md`](../README.md); the reconciliation it performed is recorded there |
| `Spotify API 403` on `/v1/audio-features` | Spotify restricts that endpoint for this client | Not a local misconfiguration; see the feature-gap note in [`README.md`](../README.md) |