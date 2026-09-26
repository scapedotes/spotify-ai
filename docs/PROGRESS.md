# Progress reports

Running log, newest first. Each entry states what changed, what was **measured** afterwards, and
what is still **unverified** — the third list is the one that keeps this honest. Commits are on
`feat/personalization-learning-loop` unless noted.

---

## 2026-09-26 · Independent review of this documentation set, and the corrections it forced

**What happened.** A separate agent with **read-only** access (no writes, no git) was pointed at
this document set and told to attack it: verify every factual claim it could, then score the set
against a stated rubric. It ran ~62 minutes and 125 tool calls (86 API calls), 52 of its 54 shell
commands exiting 0, and returned a structured report.

**Score: 8.3/10** — accuracy 8, completeness 9, actionability 7.5, clarity 9, honesty 9.

**Claims it re-verified independently** (i.e. these numbers are now double-sourced): 1,225 tests
collected and passing; `listening_history` 271,613 / `tracks` 79,996 / `artists` 17,819 /
`albums` 41,836 / `track_features` 79,560 / `semantic_vibe_vectors` 229 / `cultural_references` 1;
25 tables, 69 indexes, 4 matviews, 260 MB, extensions `plpgsql` + `vector`; 54,064 distinct played
tracks; taste profile v12 (0.9965, 42,920 sample plays); the genre gap (1,620 played artists with
5+ plays and no genres); exactly 358 played tracks without features; 4 `status='error'` rows in
`learning_runs`; `/api/genres` → 401 and `/health` → 200; the two rate-limiter defects read out of
`security.py`; CI firing only on `master`/`main`; Cloud Run image `11dc1f9` (not a commit here),
default compute SA, empty IAM invoker policy, `maxScale=3`, timeout 3600; Cloud SQL `db-g1-small`
ZONAL with backups/PITR/deletion protection; the deployed env; and the deployed chat failure
(`boto3 is not installed`), the stale deployed `chat.js`, and the deployed favicon 404.

**Defects it found, and what was done about each:**

1. **Ten stale "Roadmap Pxx" pointers** in `known-issues.md` (and one in `deployment-status.md`),
   including one naming a **nonexistent P1-9** — the register is what an engineer works from, so
   every pointer landed on the wrong ticket. → All regenerated. A validator now extracts every
   roadmap cross-reference from `docs/` and `README.md` and checks it against the 71 items declared
   in `ROADMAP.md`: **100 references, 0 unresolved**. R-3 was extended to make that a test.
2. **P0-1 and KI-001 were wrong about the Vertex adapter.** They said `google_vertexai` was missing
   `invoke_with_tools`/streaming. It implements both (lines 107 and 192); the `NotImplementedError`
   fires only when the `vertexai` SDK is absent, and the image builds with `--extra gcp`, which pins
   `google-cloud-aiplatform>=1.73.0`. → Both corrected and P0-1 **re-scoped** from "implement the
   adapter" to "prove it at runtime, then set the provider". The proof exposed the two real defects:
   `system_prompt` is appended to `contents` as a bare string instead of being passed as a system
   instruction, and tool-call ids are synthesised from the function name
   (`id=getattr(fc, "name", "")`), which collides when two calls share a name.
3. **Nothing was committed** although the brief required it. → This commit.
4. **Mutable counters presented as fixed facts** (`conversation_memory` 18, `chat_messages` 28,
   `learning_runs` 97 — live values were 19, 30 and 106 within the hour). → Marked **~** and
   stamped with an as-of time in the README and the roadmap baseline.
5. **Two over-precise numbers in `memory-strategy.md`**: Hindsight's 1.08 GiB RSS (load-dependent;
   ~700 MiB idle) and "71 endpoints" (71 OpenAPI paths, 62 bank-scoped). → Both qualified.
6. **KI-017 had no owner**: eleven orphaned endpoints were to be disposed of, but no roadmap item
   did it. → New **P2-8** endpoint disposition sweep.
7. **P0-3 could not be verified as written** — its acceptance criterion required an uptime check
   that only P0-11 creates, and it offered IAP *or* a login page with no rule for choosing. →
   Dependency named and an explicit decision rule added (IAP while the audience is owner-only).
8. **The suite-timing claim (~2.2 min) did not reproduce** (the reviewer measured 173.6 s). →
   Restated as 2:15–2:54, host-load dependent.

**Still unverified after this review** (unchanged by it): the export and OAuth flows were not
re-exercised end to end; the "165,472-byte dashboard" figure was not re-measured; the ReccoBeats
claim is audit-reported only and is now labelled as such in the README; the counterfactual test
claims in this log ("4 of 5 fail against the previous `chat.js`") cannot be re-run without
reverting code.

---

## 2026-09-26 · Documentation and deployment audit (no code changed)

**Scope.** A read-only audit of the repository, the live database and the live Google Cloud
deployment, followed by this documentation set. No application code was modified in this entry.

**Method.** Four probes, all reproducible:
`scratch/audit_app.py` (13 pages in Chromium: console + failed subresources),
`scratch/audit_routes.py` (the running server's own OpenAPI: 71 paths, 49 parameterless GETs called),
`scratch/audit_db.py` (row counts, matviews, extensions, gaps), plus `gcloud`/HTTPS probes of the
deployed service.

**Measured findings.**

- **13/13 pages load clean** in Chromium: no failed subresource, no console error.
- **Route sweep:** 71 documented paths; 49 parameterless GETs called; the only non-200s are
  deliberate (401 for key-protected admin/API surfaces, 422 for endpoints that require parameters)
  plus 429s caused by the audit's own 49-request burst.
- **Database:** 271,613 plays (2009-02-17 → 2026-09-25), 54,064 distinct tracks, 79,996 tracks,
  17,819 artists, 25 tables, 69 indexes, 4 matviews all populated, extensions `plpgsql` + `vector`,
  260 MB.
- **The deployed app is not the app in this repository.** Cloud Run revisions are from
  `2026-09-26T05:23/05:29Z` with image tag `11dc1f9` — *not a commit in this repo*; the deployed
  `chat.js` predates the renderer fix; `/favicon.ico` 404s.
- **The deployed chat cannot answer anything.** `POST /api/chat/query` → `HTTP 200` with the answer
  text `Failed to generate a SQL query: boto3 is not installed…` (root cause: `LLM_PROVIDER=proxy`
  is unreachable from Cloud Run; the failover lands on the Bedrock adapter, which the `--extra gcp`
  image does not install).
- **There is no human access path.** Anonymous → 403 (no IAM invoker bindings); identity token →
  200 with a dashboard rendering real numbers (271,613 plays).
- **Two real defects found in the limiter** (`api/security.py`): one bucket per IP serves three
  different category limits, and the client address is read without forwarded-header handling, so
  behind Cloud Run the per-IP budget becomes a single global one.
- **Coverage gaps:** 229 vibe vectors for 79,996 tracks; 1 cultural reference; 18 memory rows;
  1,620 played artists with no genres (Spotify returns none); 358 played tracks without features.
- **CI has never run for this work** (workflow fires only on `master`/`main`).

**Deliverables (this entry).** `docs/known-issues.md` (20 numbered issues + a "checked, not a
defect" table), `docs/deployment-status.md` (live GCP state and cost), `docs/memory-strategy.md`
(memory decision record incl. the Hindsight/VM question), `ROADMAP.md` v2 (Phases 0–7 with
acceptance criteria), `README.md` (rewritten), `docs/roadmap-history.md` (v1 preserved verbatim).

**Unverified after this entry.** The interactive actions of the quiz, visualizer and cultural pages
(they load clean; their buttons have not been driven). The deployed `/api/export` and the deployed
memory browser (both need the stale revision replaced first).

---

## 2026-09-26 · UI repair: pages that could not reach their own endpoints, and a chat that could not answer

Commits: `662c84c`, `8e8376f`, `ed45957`, `a7bc036`.

**What was broken, and how it was found.** By driving the pages in a real browser rather than
reading them:

1. **Eleven page-owned endpoints answered 401 to the pages that ship them** — the middleware's
   `UI_API_PREFIXES` allowlist had been grown one page at a time, and chat, quiz, compatibility,
   cultural, visualizer, export, the Spotify playlist buttons and cache-flush were never added.
   Chat was completely dead.
2. **The chat pipeline rejected any session that had memories**: the injector prepended a message
   with role `memory_context`, which no provider accepts, so Gemini answered
   `400 INVALID_ARGUMENT … valid role: user, model`. Fixed at the source (role `system`) and in the
   adapter (system entries folded into the instruction, unknown roles coerced with a warning).
3. **The chat renderer could never display an answer**: `chat.js` declared its stream state inside
   the `try` block while the event handler was declared outside it, so every event threw
   `ReferenceError` into a `catch` that swallowed it silently. Found only after making that catch
   log.
4. **`/api/export` was dead** (503): the route called `AnalyticsService.export_history`, which did
   not exist. Implemented query + schema + service method.
5. **The memory browser** removed a row without updating the count or paging; now it reloads and
   steps back when a page empties.
6. **Genre views** ignored the requested period; `/explore`'s genre list was pinned to 30 days.
7. **`/favicon.ico` 404'd on every page**, burying real console errors.

**Tests.** `TestEveryPageCallIsAllowed` scans templates and static JS for `/api` literals and fails
naming the offending call — against the old allowlist it reports 17 dead calls across 7 pages.
`tests/test_chat_page_playwright.py` drives real Chromium against a network-stubbed SSE stream;
**4 of its 5 tests fail against the previous `chat.js`**. `tests/test_memory_page_playwright.py`
(7 tests) covers the paging/delete behaviour, 2 of them failing against the old template.

**Measured after:** full suite **1,225 passed**, exit 0, ~2.2 min; export verified with 100 real
rows; chat verified in-browser with a real answer and SQL block.

**Corrections recorded against earlier claims.** The dashboard's live refresh was *already working*
(an 8-second observation of a 30-second poll had produced a false "it's static" conclusion, and the
apparent total discrepancy was the documented 300 s analytics cache over a mid-import table).
`/blend` 404 and the two "missing" API paths were artifacts of my own probes.

---

## 2026-09-26 · The suite could not finish, and the learning loop was not learning

Commits: `02a3753`, `c0861e0`, `3e6091a`, `a8266bd`, `34c623c`, `a07b54b`, `9470503`, `8e3ada2`.

- **Deadlock** in `core/key_management.py`: `DummyKeyProvider.get_key` called `is_key_rate_limited`
  while holding a non-reentrant lock, and `record_usage` called `penalize_key` the same way. The
  suite hung in `futex_do_wait`; fixed with a reentrant lock and regression tests per path.
- **`LearningScheduler.stop()` raised `AttributeError`** because `_tick_count` only existed inside
  the loop; initialized in `__init__` with lifespan tests.
- **`conftest.py` pins** now keep a developer `.env` out of the suite (API key, broker vars,
  scheduler flag); `CLOUD_PROVIDER` deliberately not pinned because it drives the DSN.
- **pytest-timeout (180 s)** added so a deadlock fails instead of hanging.
- **Enrichment was fabricating rows** and not writing; fixed so the passes write real data
  (`34c623c`).
- **The genre backfill ranked by library size instead of plays**, silently skipping 1,498 artists
  with ≥5 plays; fixed to join `listening_history` (`8e3ada2`), after which the backfill drained
  1,552 artists and the taste profile reached v12 (confidence 0.9965).
- **Recommendations** got taste-ranked picks with explanations and a closed feedback loop
  (`a07b54b`); **insights** got mood journey, session analytics, drift series and semantic vibe
  search (`a8266bd`).

---

## 2026-09-26 · Data foundation

Commits: `734c30b` → `3a55559`.

- Imported the full 2009–2026 listening archive and reconciled two export generations whose
  timestamp bases differ (the trap is documented in `docs/data-import-status.md`).
- Backfilled audio features (99.45 % coverage today) and track durations; derived per-track metrics.
- Imported account data: 796 playlists / 273,940 playlist rows, 7,928 saved tracks, 143 followed
  artists.
- Recorded the accepted feature gap and the data-protection setup (Cloud SQL backups, PITR,
  deletion protection, off-instance dump in a bucket).

---

## Standing state after these entries

| Area | Verified | Unverified |
|---|---|---|
| Test suite | 1,225 passed, exit 0, ~2.2 min | CI has never run it (KI-013) |
| Local app | 13/13 pages clean in Chromium; chat answers with SQL | Quiz/visualizer/cultural *actions* |
| Data | Counts above, measured live | — |
| Deployment | Ready; analytics + pages work with an identity token | Chat broken; image stale; no browser access (KI-001…KI-003) |
| Memory | Schema + taste model healthy | Coverage and retrieval quality (KI-009, KI-016) |
