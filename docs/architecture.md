# Architecture

What the pieces are, how a request gets through them, where data lives, what the two environments
are, and which invariants a change must not break.

Written for roadmap item **I-7**. Everything here was read from the code in this repository or
queried from the live database on **2026-09-27**; the few claims that come from another document
instead are marked **carried** (not re-verified here). Where a number matters it is either measured
here or labelled unverified — the rule this repository holds itself to is the one
`tests/test_doc_freshness.py` enforces, and `docs/` is scanned by `scripts/check_doc_refs.py`.

---

## 1. What runs

One Python package, `src/spotify_ai/`, with five entry points:

| Entry point | Command | What it is |
|---|---|---|
| Web application | `uv run uvicorn spotify_ai.api.main:create_app --factory` | The FastAPI app: Jinja2 pages, HTMX fragments, JSON/SSE APIs |
| CLI | `uv run spotify-ai <command>` | Analytics, import, enrichment, cloud export and the headless job runner |
| Cloud Run Jobs | `spotify-ai job {ingest,enrich,taste,snapshots,vibe-backfill,cost}` | The same learning loop, one job per invocation, so background work does not need a live web instance. `cost` is the budget check (roadmap H-8) |
| Importers | `uv run python scripts/*.py` | Archive import, backfills, reconciliation — operator-run, not scheduled |
| Smoke tests | `uv run python smoke/test_deployed.py --tag <sha>` | Post-deploy checks against the live service |

The app factory is `spotify_ai/api/main.py:create_app`. Routers are attached there and there only —
a new router that is not added in `create_app` is not served.

**Router map** (`create_app`, in attach order):

| Router | Prefix | Surface |
|---|---|---|
| `analytics_routes` | `/api` | `/api/stats`, `/api/history`, `/api/top/*`, `/api/system/status` … |
| `ai/routes` | `/api/chat` | `POST /api/chat/query` (SSE), `POST /api/chat/recommend`, `GET /api/chat/history` |
| `compatibility_routes` | `/api/compatibility` | track/artist compatibility |
| `cultural_routes` | `/api/cultural` | cultural context |
| `enrich_routes` | `/api` | enrichment status and triggers |
| `gdpr_routes` | `/api/gdpr` | export / delete-my-data |
| `insight_routes` | `/api/insights` | mood journey, sessions, drift, semantic vibe search |
| `quiz_routes` | `/api/quiz` | the vibe quiz |
| `recommend_routes` | `/api/recommend` | taste-ranked recommendations + feedback |
| `web/routes` | *(none)* | fragments and small helpers |
| `web/pages` | *(none)* | every HTML page: `/`, `/dashboard`, `/chat`, `/onboarding`, `/insights`, `/recommend`, `/memory`, `/explore`, `/visualizer`, `/cultural`, `/compatibility`, `/quiz`, `/system-status`, `/demo/components` |
| `api/session` | *(none)* | `/signin`, `/api/session/login`, `/api/session/logout` |
| `spotify_routes` | `/api/spotify` (+ root) | OAuth bridge, sync triggers, the root `/login`/`/callback` redirects |
| `system_routes` | `/api/system` | telemetry |
| `taste_routes` | `/api/taste` | taste profile and snapshots |
| `ui_routes` | `/api` | UI helper actions |
| `visualizer_routes` | `/api/visualizer` | visualiser data |
| *(inline in `create_app`)* | — | `GET /health` |

**At boot** (`_lifespan`, `main.py`): the app verifies the database with a `SELECT 1` (non-fatal —
on failure it sets `db_available = false` and runs degraded), builds the shared chat services
(`app.state.chat_services = create_chat_services()` — on failure chat is disabled, the rest works),
then starts `BackgroundScheduler` and `LearningScheduler`. At shutdown the schedulers stop and the
async engine is disposed. Background work never starts the app: the jobs entry point calls the same
scheduler code with `spotify-ai job <name>`.

## 2. How a request flows

Middleware is added in this order in `create_app`: `CORSMiddleware`, then `AuthRateLimitMiddleware`,
then `SessionAuthMiddleware`, then the correlation middleware. Starlette runs the *last added*
outermost, so the inbound order is:

```
request
  │
  ├─ correlation middleware      request id + access log
  ├─ SessionAuthMiddleware       signed session cookie; redirect to /signin (pages) or 401 (API)
  ├─ AuthRateLimitMiddleware     API key check + per-(category, client) token buckets
  ├─ CORSMiddleware              configured origins
  ▼
route → service → SQLAlchemy session → Cloud SQL / Postgres
  ▼
response
```

Each layer is opt-in-by-configuration, and each says so in its own module:

* **The session gate is off unless `SESSION_SECRET` *and* `SESSION_PASSWORD` are both set.**
  `/health` and `/static/` are the only session-exempt paths (`api/session.py`;
  `tests/test_session_auth.py` asserts that exact set, so widening it fails). A half-set pair logs a
  warning naming the missing variable rather than locking the door.
* **The API key is off when `API_KEY` is empty.** When it is set, `/api/*` needs it — except the
  endpoints the app's own pages call, which must prove same-origin with `Sec-Fetch-Site`
  (`UI_API_PREFIXES` / `UI_ACTION_API_PATHS` in `api/security.py`). That is why a bare `curl` to an
  `/api/*` path can get `401` while the same call from a rendered page succeeds.
* **Rate limits** are per `(category, client)` with a bounded LRU map, and only trust forwarded
  headers when `RATE_LIMIT_TRUST_FORWARDED_HEADERS` is set.

### The three real flows

1. **Page (SSR).** `GET /dashboard` → `web/pages.py` → `AnalyticsService` (async session) → cached
   aggregate queries → Jinja2 template. Pages render in a **degraded mode** when the database is
   unreachable: the handler detects it, substitutes empty summaries and the page still returns 200
   (`_db_offline`, `_empty_dashboard` in `web/pages.py`).
2. **Fragment (HTMX).** The page loads, then requests a partial (`/dashboard/genres`,
   `/dashboard/streak`, `/explore/chart`) which renders a small template fragment. A page must
   never call an API path that is not in the allowlist above — `TestEveryPageCallIsAllowed` in
   `tests/test_api_security.py` scans the templates and static JS for `/api` literals and fails
   naming the offender.
3. **Chat (SSE).** `POST /api/chat/query` → intent classifier → one handler in `ai/handlers/` →
   the NL→SQL engine (`ai/sql_engine.py`) or a direct service → a `Server-Sent Events` stream whose
   events include the generated `sql` alongside the prose answer. `smoke/test_deployed.py` asserts
   that `sql` event exists and that no rail-error text appears anywhere in the stream — that is the
   shape the original `boto3` leak took (KI-001).

### The deep-link round trip

Every external Spotify action is one anchor carrying **two** addresses, and `web/deep_links.py` is
the only place either shape is written down:

| On the anchor | Shape | What it is for |
|---|---|---|
| `href` | `https://open.spotify.com/track/<id>` | the **fallback**: the half a client with no script, and a device with no URI handler, actually follows |
| `data-spotify-uri` | `spotify:track:<id>` | the native app — on a phone the whole point of the action |

`templates/_macros.html` renders the pair on the shared row (`**B-6**`), and `web/pages.py` hands the
builder to the Jinja environment as `spotify_link(...)`, so no template spells a scheme or an origin
itself. `static/js/deep-link.js`, loaded by `base.html` on every page, takes the click to the URI
first and falls back to the `href` when the handoff was not taken: no window blur and no hidden
document after its timeout means this device has no handler for the scheme. The binding is delegated
on the document, so rows that arrive later (an HTMX fragment, the search field's list, a for-you
card) are covered by marking the anchor — nothing else. A track with no genuine Spotify id (the
synthetic `local:`/UUID identities the import left behind, KI-027) has neither half: the action
collapses to `https://open.spotify.com/search/<name artist>` and carries no URI at all.

`tests/test_deep_links.py` holds the two halves together: it executes the browser rule under node,
reads the pair back out of rendered pages, and asserts the ids agree — the URI and the web link must
name the same track.

## 3. Where the data lives

| Store | Holds | Notes |
|---|---|---|
| **Cloud SQL for PostgreSQL 17 + pgvector** | Everything the product reads: 25 tables in `public`, 4 materialised views (all populated), 69 indexes of which **4 are HNSW** vector indexes, extensions `plpgsql` + `vector` | The single source of truth. Measured 2026-09-27. |
| **`migrations.schema_migrations`** | The migration ledger | A dedicated schema on purpose: `scripts/env_check.py`'s schema hash covers `public` only, so creating the ledger can never itself look like schema drift |
| **Cloud Storage / S3-style bucket** | Durable exports (`exports/listening_history_<ts>.csv`, `exports/analytics_summary_<ts>.json`), written under the configured prefix (`spotify-ai/` by default) | Written through `cloud/s3.py`; downloads are time-limited signed URLs, never public objects |
| **Appwrite** | The Spotify OAuth token pair and the PKCE exchange | Reached by the app through `services/appwrite_broker.py`; the Postgres `spotify_tokens` row is the fallback |
| **Secret Manager (cloud) / `.env` (local)** | Credentials | Never in the tree; see `README.md` for the key names |
| **Redis** (optional, `docker-compose.yml`) | Available for local runs | Not required by the dev stack or the suite |

Materialised views: `daily_listening`, `artist_affinity`, `hourly_patterns`, `platform_usage` — all
refreshed through `db/matviews.py`, which the learning jobs call after ingest.

Vector stores, in the same database:

* `semantic_vibe_vectors` — one dense embedding per track for vibe similarity.
* `conversation_memory.memory_vector` — 768-d embeddings of remembered facts.
* `track_features.feature_vector` — a 12-d audio-feature vector, plus `feature_vector_norm` for
  cosine-normalised search.

Embeddings are computed **in-process** by `fastembed` (ONNX, 768-d) and baked into the image at
build time, so a cold start downloads nothing and an embedding costs no network call.

## 4. The two environments

There are two environments, they share one code path, one schema and one storage layout, and
`scripts/env_check.py` is the tool that proves they agree.

| | Local | Deployed |
|---|---|---|
| Where | This host (WSL) | Cloud Run, `europe-north2` |
| `CLOUD_PROVIDER` | `aws` in the throwaway stack (`scripts/dev_up.sh`) and in CI; the owner's own `.env` uses `google` | `google` |
| Database | Either the fixture container on `127.0.0.1:5433`, or the **same Cloud SQL instance** through the Cloud SQL Auth Proxy on `127.0.0.1:5432` — so the local app can be run against real data | `spotify-ai-db` on its private IP, reached over Direct VPC egress |
| Background work | In-process schedulers can be on | `LEARNING_SCHEDULER_ENABLED=false` and `ENRICHMENT_SCHEDULER_ENABLED=false`; four Cloud Run Jobs + Cloud Scheduler do it instead (**carried** from `docs/deployment-status.md`) |
| Credentials | `.env` | Secret Manager references |
| Storage | The same bucket layout, whichever provider is configured | GCS bucket `…-exports`, public access prevention enforced, a 30-day lifecycle on the export prefix |

**What "one storage layout" means.** The storage facade (`cloud/s3.py` over
`cloud/abstract/`) builds keys as `<prefix><key>` with `prefix` defaulting to `spotify-ai/`, and the
export writer always uses the same relative keys: `exports/listening_history_<ts>.csv` and
`exports/analytics_summary_<ts>.json`. The provider is a single choice of *where* the bucket is
(`CLOUD_STORAGE_PROVIDER`, defaulting to `CLOUD_PROVIDER`) — not a different layout. Provider
adapters exist for S3, Oracle, Alibaba, Azure and Google in `cloud/abstract/`.

**There is no local-filesystem storage provider.** `CLOUD_STORAGE_PROVIDER=local` is not merely
unimplemented — it raises `ValueError: Unsupported cloud storage provider: 'local'`, because
`Settings.get_storage_config()` has no branch for it and the factory rejects unknown providers. The
register's old "falls back to `/tmp`" note was wrong and was corrected (KI-005, in
`docs/deployment-status.md`). If you need exports without a cloud bucket, that is a missing feature,
not a fallback.

**How parity is checked.** `uv run python scripts/env_check.py --compare` prints both environments
side by side. Schema-shaped facts are compared **exactly** (base-table count, materialised-view count, the
`public` schema hash, the taste-profile version, the data anchor date); row counters are compared
with a tolerance of **one day of plays** — the play count of the newest day in `daily_listening` —
so a document that is one sync behind is inside tolerance and one that has drifted substantively is
not. `tests/test_doc_freshness.py` reuses that same tolerance rule rather than inventing a second
one, so a documented number and a parity check fail and pass together.

## 5. Invariants a change must not break

Each of these is enforced by something that runs, not by convention. Break one and a test or a
script fails; if you need to change the rule, change the enforcement point with it.

1. **Documented counts match the database.** Every count stated in `README.md`,
   `docs/memory-strategy.md`, `docs/deployment-status.md`, `docs/image-inspiration-inventory.md` and
   the roadmap is in the registry of `tests/test_doc_freshness.py` and compared against a live
   query — exact for schema-shaped facts and dates, one-day-of-plays tolerance for row counters, and
   percentage-point equivalents for coverage figures. `docs/PROGRESS.md` and
   `docs/roadmap-history.md` are excluded on purpose: their numbers are statements about a moment,
   and rewriting a log would falsify it. Counters the document itself marks with **~** and a
   timestamp are readings, not claims, and are not gated.
2. **Every document cross-reference resolves.** `scripts/check_doc_refs.py` (run by the same test)
   asserts that every `**A-1**`-style reference names an item the roadmap declares, that every
   relative `.md` link exists, that every register entry in `docs/known-issues.md` is cited by at
   least one roadmap item, and that the brief-coverage table parses. It must print
   `RESULT: PASS` from a clean checkout.
3. **The changelog names the deployed image.** `tests/test_changelog.py` requires the newest
   *released* entry's `app:<sha>` to equal the tag `docs/deployment-status.md` records as current,
   every cited commit to exist, and a "not in this history" claim to be true.
4. **The schema does not drift silently.** `scripts/apply_migrations.py --check-drift` compares the
   live `public` schema against `migrations/expected_schema_hash.txt` and names the exact relation,
   column, index or constraint that differs. Migrations are recorded in the ledger inside one
   transaction with their DDL; a rollback file (`*_rollback.sql`) is never applied by the runner.
5. **A migration run is refusal-first.** A populated database with an empty ledger is refused
   rather than re-migrated, and `--baseline` (record the plan without executing it) is refused when
   the ledger is non-empty. `--status` and `--dry-run` are read-only and must never create the
   ledger as a side effect. Details in `docs/running-locally.md`.
6. **The session gate cannot be half-enabled.** It requires `SESSION_SECRET` *and*
   `SESSION_PASSWORD`; the exempt path set is exactly `{"/health"}` + `/static/` and is asserted by
   `tests/test_session_auth.py`. `SESSION_TOKEN_VERSION` is the revocation switch; rotating
   `SESSION_SECRET` is the nuclear option and invalidates cookies *and* in-flight logins.
7. **The pages' API calls are allowlisted.** `TestEveryPageCallIsAllowed` fails on a template or
   script that calls an `/api` path missing from `UI_API_PREFIXES` / `UI_ACTION_API_PATHS`.
8. **Every page is in the journey.** `tests/e2e/journey_harness.py` holds the authoritative page
   list, and `tests/e2e/test_mobile_journey.py` asserts the recorded journey visited all of it. A
   page added to the router but not to the harness is a coverage gap the test names.
   `tests/test_mobile_journey.py` also pins a list of **known mobile defects** (horizontal overflow
   on `/chat`, `/explore`, `/compatibility`, `/system-status` at 390×844, measured 2026-09-27): a
   failure that is *not* on that list fails the journey, and an entry is deleted when the defect is
   fixed — so the list can only shrink.
9. **The design system's debt can only fall.** `tests/test_design_tokens.py` pins a ceiling on raw
   colour and spacing literals (273 colour, 925 spacing) outside the token files. The ratchet turns
   one way.
10. **The suite is deterministic and offline.** `tests/conftest.py` pins the API key off, the broker
    URL empty, the learning scheduler off and both session variables empty at import time. It
    deliberately does *not* pin `CLOUD_PROVIDER`, because the DSN derives from it. A test that
    reaches the network must take the `live` marker.
11. **The test suite has a per-test ceiling.** `timeout = 180` (thread method) in `pyproject.toml`
    turns a deadlock into a failure instead of a run that never ends.
12. **No `from __future__ import annotations` in repository Python, and no `# type: ignore`.** The
    code targets Python 3.14 with real runtime annotation semantics; the suite and the type gate
    depend on it.
13. **`uv run` is how Python runs here.** No ambient virtualenv is required or honoured.

## 6. Where a change belongs

| You are changing… | Put it in | Then check |
|---|---|---|
| An HTML page | `web/pages.py` + `web/templates/` | add it to the journey harness page list; re-run `TestEveryPageCallIsAllowed` |
| A JSON/SSE API | `api/<area>_routes.py` + a service | attach the router in `create_app` if it is new; if a page calls it, add the path to the allowlist |
| Business logic | `services/` | keep it out of the router |
| The schema | a new `migrations/NNN_*.sql` forward file | run the runner, then `--record-hash`; never edit an applied file (the checksum guard refuses) |
| The AI rail, intent or memory | `ai/` (handlers, router, memory), `enrichment/` for the passes | the smoke test's `sql`-event and rail-error assertions |
| Styling | design tokens first, `web/static/` second | the literal ceiling |
| A Spotify link | `web/deep_links.py`, then the anchor it is rendered on | `uv run pytest -q tests/test_deep_links.py` (the pair, both ways round) |
| A documented number | the document | `uv run pytest -q tests/test_doc_freshness.py` |
| Anything that ships | `CHANGELOG.md` under *Unreleased* | `uv run pytest -q tests/test_changelog.py` |

Longer-form companions: `docs/database-architecture.md` (schema detail), `docs/memory-strategy.md`
(memory decisions), `docs/personalization-learning-loop.md` (the learning loop),
`docs/gcp-deployment-plan.md` (cloud), `docs/known-issues.md` (every open defect with its owner).
`ARCHITECTURE.md` at the repository root is an earlier, longer subsystem map: read it for narrative,
not for counts, which predate the current tree.