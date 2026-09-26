# Roadmap v2 — Spotify AI Analytics

Status: **2026-09-26**. This replaces the phase list of v1 (preserved verbatim in
`docs/roadmap-history.md`). Every "current state" claim below is measured — the evidence lives in
`docs/known-issues.md` (defects, with repro commands), `docs/deployment-status.md` (live Google
Cloud state) and `docs/memory-strategy.md` (the memory decision).

## 0. How to read this, and what it optimises for

Five principles decide what gets built and in what order:

1. **Deployed-or-it-didn't-happen.** A feature is done when it works on the deployed URL, not on
   localhost. Today the deployment is ~10 hours stale and its chat cannot answer anything (KI-001,
   KI-002) — that is the highest-value work in the repository.
2. **No silent failure.** The bugs that hurt most here were all quiet: a swallowed `catch` in the
   chat renderer, a 401 that looked like a broken page, a job that errored into a table nobody read.
   Every phase below therefore carries an acceptance criterion that *fails loudly*.
3. **One store, one truth.** Postgres holds the data, the memory and the taste model. New stores are
   added only when a measured need beats the cost of keeping them consistent (`docs/memory-strategy.md`).
4. **Small, verifiable increments.** Each item below is sized to land as one commit with a test that
   would have failed before it. Effort units are planning estimates, not commitments: **1 h**/**2 h**
   is one sitting, **1 session** is 2–3 h of focused work including its tests, **1–2 sessions**
   marks work whose shape is genuinely uncertain.
5. **Cost stays boring.** Target ≤ **$45/month** until the app has users other than its owner.

### The north star

> The owner opens a private URL in a browser, signs in, and gets a fast personal listening
> intelligence app whose chat answers questions with real SQL over real data, whose memory grows
> with use, and whose numbers are never wrong — and it keeps working when nobody is looking.

### Baseline, measured 2026-09-26

| Dimension | Today |
|---|---|
| Data | 271,613 plays, 2009-02-17 → 2026-09-25, 54,064 distinct tracks, 79,996 tracks, 17,819 artists, 260 MB |
| Tests | **1246 passed, 13 skipped** (coverage 71 %) with the optional SDKs installed, **plus 46 browser e2e tests that now actually run** — re-measured 2026-09-26. Earlier figures were environment artefacts: 1,225 did not reproduce, and 1,219 was a venv where the extras had been installed by hand (a bare `uv sync` cannot even import 115 of the tests — KI-013) |
| CI | Configured for every branch as of P0-9 (coverage published, `tests/e2e` in its own job) — but **no Actions job has ever executed in this repository**: all 7 runs are refused before their first step over the account's Actions billing (KI-013). `scripts/ci.sh` mirrors the gates locally |
| Local dev | Working: 13/13 pages load with no console error and no failed subresource; suite green |
| Deployed | Cloud Run service Ready, analytics + pages work with an identity token; **chat broken**; stale image; no human access path; schedulers dormant (KI-001…KI-006) |
| Memory | ~18 memory rows (mutable — see the README's as-of note), 229/79,996 vibe vectors, 1 cultural reference, taste model v12 (conf. 0.9965) |
| Cost | ≈ $35–45/month, dominated by Cloud SQL (breakdown in `docs/deployment-status.md`) |

---

## Phase 0 — Make the deployed app actually work (the only P0)

Exit criteria for the whole phase: **a person with no terminal can open the app, sign in, ask the
chat a question, get an answer with real numbers, and trigger a background job that demonstrably
ran.** Nothing else in this roadmap starts before this phase is done.

| # | Item | Why | Acceptance criteria | Effort | Risk |
|---|---|---|---|---|---|
| **P0-1** | Give the cloud a working LLM rail: **prove the existing `google_vertexai` adapter at runtime** — it already implements `invoke_with_tools` (line 107) and `stream` (line 192), and its `NotImplementedError` fires only when the `vertexai` SDK is absent — then fix what the proof exposes (below) and set `LLM_PROVIDER=google_vertexai` on the deployed revision, keeping `google_genai`/proxy as failover | KI-001: chat answers "boto3 is not installed" because `proxy` is unreachable from Cloud Run. **Re-scoped 2026-09-26:** the adapter is not missing, so an engineer must not rewrite it — the two real defects are that `system_prompt` is appended to `contents` as a bare string instead of being passed as a system instruction, and tool-call ids are synthesised from the function name (`id=getattr(fc, "name", "")`), which collides when two calls share a name | On the deployed URL, a chat question returns an answer containing a real number from the DB, plus SQL when `show_sql=true`; no `boto3`/`NotImplementedError` text in any stream; tests assert the adapter maps roles, passes the system prompt as an instruction, gives distinct tool-call ids, and completes a two-turn tool loop | 1 session | Medium — unproven at runtime, not unimplemented. **Prerequisites found 2026-09-26:** the deployed identity must hold `roles/aiplatform.user`; the project default compute SA does not (KI-015), so the provider change and P0-8 have to land together — and the revision needs a route to Google APIs at all (KI-021) |
| **P0-2** | Redeploy from the branch, with the image tagged by commit SHA and verified after deploy | KI-002: deployed tag `11dc1f9` is not a commit here; deployed `chat.js` predates the renderer fix. **Also KI-021:** the service ran with `--vpc-egress=all-traffic` onto a subnet with no Private Google Access and no NAT, so no Google API call could leave the container — the deploy has to carry `private-ranges-only` | `gcloud run services describe … image` ends with `HEAD`'s short SHA; `/favicon.ico` → 307; deployed `chat.js` contains the fix marker; the check runs automatically post-deploy | 1 h | Low |
| **P0-3** | An access path for a human: IAP in front of the service (or a login page + session), plus decide the audience (owner only). **Decision rule:** use IAP while the audience is owner-only; build a session login only if open decision 1 (audience) / R-5 chooses multi-user | KI-003: anonymous → 403, identity token → 200; there is no browser path at all | The owner opens the URL, is challenged by Google IAP, and lands on a dashboard with data; anonymous access still fails closed; `/health` is reachable by the uptime check **created in P0-11** — until that exists, verify `/health` by hand and record it as pending rather than claiming the criterion | 1 session | Medium — IAP needs a load balancer or the Cloud Run IAP integration |
| **P0-4** | Move ingest/enrichment/taste scheduling out of the process: Cloud Run Jobs + Cloud Scheduler | KI-004: with `minScale=0` the in-process scheduler only ticks while an instance happens to be alive | Each job has a schedule, a run history visible in the console, and an idempotency test; no scheduler runs inside the web process in production | 1 session | Medium. **Done 2026-09-26 (verified):** four jobs running `spotify-ai job <name>` + four Cloud Scheduler triggers (`Europe/Stockholm`); a forced schedule produced a real execution that succeeded; idempotency measured (three runs, no duplicate snapshot rows, one `learning_runs` row each); both in-process schedulers explicitly `false` on the service. Reproducible via `deploy/gcp/jobs.sh` |
| **P0-5** | Durable exports: `CLOUD_STORAGE_PROVIDER=google` + bucket + signed download URLs | KI-005: exports land in container `/tmp` — **correction 2026-09-26:** they did not; `CLOUD_STORAGE_PROVIDER=local` raised `ValueError: Unsupported cloud storage provider: 'local'` and the UI export streams in memory | An export created on one instance downloads successfully from another; the file is gone from the bucket after its TTL | 2 h | Low. **Done 2026-09-26 (verified):** bucket with uniform access + public-access prevention + a 30-day lifecycle on the export prefix, `storage.objectAdmin` for the runtime SA on that bucket only, service on `google` storage (revision `spotify-ai-00007-ldr`), new signed-download-URL support. A real 35,362,026-byte export was written and then fetched by an unauthenticated `curl` (HTTP 200, byte-identical). The lifecycle rule is configured; its effect is unobserved (30 days out) |
| **P0-6** | Set `DATA_ANCHOR_DATE` (or derive "recent" from `max(listening_history.ts)`) | KI-006: unset in the cloud, so "this month" defaults can return empty | A test pins the behaviour; the deployed app's "recent" views are non-empty | 1 h | Low |
| **P0-7** | Fix the rate limiter: key by `(category, client)`, resolve the client through the platform's forwarded headers, bound the bucket map | KI-007/KI-008: one bucket per IP for three different limits; behind a proxy that is one global bucket | Two categories from one client get independent budgets; two clients get independent budgets; the map is bounded; tests cover both | 2 h | Low |
| **P0-8** | Least-privilege identity: a dedicated service account (Cloud SQL client, scoped storage, `aiplatform.user`) replacing the default compute SA; all secrets from Secret Manager | KI-015 | `describe` shows the dedicated SA; the default compute SA is not attached; the app still works end to end | 1 h | Low |
| **P0-9** | Make CI run for every branch and every PR, and add coverage reporting | KI-013: the workflow only fires on `master`/`main`, so today's 1,219-test suite has never been checked by CI | A push to a feature branch shows a green run; coverage is published; the branch is protected by the check | 1 h | Low. **Partially done 2026-09-26:** the trigger, coverage reporting and a real `tests/e2e` job landed, and `scripts/ci.sh` mirrors them locally. A push *does* now produce a run on the branch (fired in 4 s) — but every job is refused before its first step, because the account's Actions billing has a failed payment / spending limit; that, and branch protection on a private repo, are account-owner actions. Until billing is cleared, "green run" is unprovable |
| **P0-10** | One-command deploy + post-deploy smoke test | The stale revision and dead chat both survived because nothing checked | `scripts/deploy.sh` builds, deploys, waits for readiness and runs `smoke/test_deployed.py` (health, a page with real numbers, a chat round-trip, the image tag assertion); the smoke test fails loudly on a stale tag or a broken rail | 1 session | Low |
| **P0-11** | Alerting that a human will notice: log-based alert on `learning_runs.status='error'` and on HTTP 5xx, plus an uptime check on `/health` | KI-014: four job errors sit in a table nobody reads | Killing a job on purpose produces a notification within minutes; the uptime check flips red when the service is stopped | 2 h | Low |

**Phase 0 definition of done:** all eleven items verified on the deployed URL, with the smoke test
as the evidence. Estimated: **18–22 h — 6–9 focused sessions** (the item column sums to four
session-sized items plus 10 h; see the effort vocabulary in §0).

**Status, 2026-09-26 (first Phase 0 pass).** `done (verified on the deployed URL)`: **P0-1**,
**P0-2**, **P0-6**, **P0-8**, **P0-10** — the evidence is `smoke/test_deployed.py` passing 6/6 against
revision `spotify-ai-00004-shc` (image tag `9f2a04e`, this branch) and the deployed chat answering
*"you have a grand total of 271,613 plays"*. `done 2026-09-26 (second pass, verified locally)`: **P0-7**
(bucket per `(category, client)`, forwarded client address behind a declared proxy, bounded map — 27
tests, 4 of which fail against the old dispatch), **P0-5** (exports durable in GCS with signed,
credential-free downloads; verified by writing and anonymously re-downloading a 35 MB export) and
**P0-9**'s configuration half. `done 2026-09-26 (third pass, verified in the cloud)`:
**P0-4** — background work is now four Cloud Run Jobs on Cloud Scheduler, proven by a schedule that
fired and produced a successful execution. **P0-9's "green
run" criterion is blocked on the account's GitHub Actions billing** (KI-013): the run is created,
every job is refused before it starts. `open`: P0-3, P0-4, P0-5, P0-11 — **M1 is not met**, because
P0-3 is what lets a person with a browser (rather than an identity token) in.

---

## Phase 1 — Memory that earns the name

Backed by `docs/memory-strategy.md` (decisions M-1…M-5). The schema exists; the content, retrieval
and lifecycle do not.

| # | Item | Acceptance criteria | Effort |
|---|---|---|---|
| **P1-1** | Hybrid retrieval: Postgres `tsvector` + pgvector + reciprocal-rank fusion, then rerank | A fixture set of (question → memory that must be recalled) scores ≥ 90 % hit@3; the score is printed by the test | 1 session |
| **P1-2** | Memory write-back from real activity: chat turns, ingest results, enrichment outcomes — each with an explicit "worth remembering" rule (**KI-016**: 18 rows today, 12 of them one kind) | After a week of daily use a query shows ≥ 100 rows, every one carrying `source`, `observed_at`, `confidence`; a row without provenance fails the test | 1 session |
| **P1-3** | Lifecycle: importance, decay, consolidation of near-duplicates, supersede rules | A duplicate-injection test merges instead of duplicating; a decay test retires stale low-value rows | 1 session |
| **P1-4** | Vibe coverage: batch-embed the played catalog (54,064 distinct played tracks) in a background job (**KI-009**) | `semantic_vibe_vectors` covers ≥ 95 % of played tracks; the same five fixture vibe queries then return only tracks that have vectors, and the job's cost is logged | 1 session |
| **P1-5** | LLM fact extraction as a Cloud Run Job (Vertex), writing `conversation_memory` — the Hindsight *idea* without the second store | A chat turn produces 0–3 extracted facts with provenance; extraction failures never break the chat | 1 session |
| **P1-6** | Memory browser v2: filter by type/date/confidence, show provenance, edit and retire from the UI | Every field is editable; a retired memory stops being recalled (verified by the retrieval fixture) | 1 session |
| **P1-7** | Cultural memory that actually fills: fix or retire the scraper, record jobs in a real table | `cultural_references` > 100 rows with provenance, or the page and table are removed (KI-010) | 1 session |
| **P1-8** | Second genre source (MusicBrainz/Last.fm/Discogs) behind a cache, with a provenance column | The 1,620 played-but-genreless artists (KI-011) drop below 300; every genre row says where it came from | 1 session |

---

## Phase 2 — Data completeness and enrichment

| # | Item | Acceptance criteria | Effort |
|---|---|---|---|
| **P2-1** | Close the audio-feature gap for played tracks (358 today — **KI-018**) | Zero played tracks without features; the filler reports how many it fixed | 1 h |
| **P2-2** | Import integrity: a checksum/reconciliation report per import (source rows vs. DB rows vs. duplicates) | Every import writes a report; the total plays figure is reproducible from the archive | 1 session |
| **P2-3** | Catalog hygiene: deduplicate tracks/artists/albums (same recording via different IDs), and record merges | A merge report shows counts before/after; no page shows the same artist twice | 1 session |
| **P2-4** | Playlists: 796 playlists / 273,940 playlist_tracks are imported but barely used — surface them (see F-6) | At least one product feature reads playlist structure | 2 h |
| **P2-5** | Backfill liked songs and followed artists to full coverage | `saved_tracks`, `followed_artists` match the account export | 1 h |
| **P2-6** | Enrichment observability: every pass records rows in/out, cost, and duration | A dashboard fragment shows the last 10 passes with deltas | 2 h |
| **P2-7** | Retire or repurpose the empty `enrichment_jobs` table (KI-010) | Either it is the job ledger or it is dropped in a migration | 1 h |
| **P2-8** | Endpoint disposition sweep (KI-017): every key-only endpoint gets a written decision — *documented admin API*, *wired into the UI*, or *deleted* | No endpoint is left undecided: all 15 key-only paths (17 method-paths — 15 GET, one POST, one DELETE) each carry a verdict recorded next to KI-017; the page-call guard test still passes after any deletions | 2 h |

---

## Phase 3 — Features worth using

Ordered by value per hour. Each is one vertical slice: data → API → UI → test.

| # | Feature | Why it is worth building | Acceptance criteria | Effort |
|---|---|---|---|---|
| **F-1** | **Weekly digest** (email or in-app): top artists, hours listened, one new discovery, one memory callback | The proactive layer the app is missing; makes the data feel alive | A scheduled job produces a digest with real numbers; the owner can read it in the app and by email | 1 session |
| **F-2** | **Streak calendar** (the one Phase 9 item never shipped): daily listening streaks with a year heatmap | Cheap, delightful, uses data already there | A year heatmap renders from `daily_listening`; streak maths has unit tests | 1 session |
| **F-3** | **Taste story**: a narrative of how taste changed, refreshed on a schedule | Turns the drift analysis into something readable and shareable | A generated narrative cites real periods and artists; it refreshes on a schedule; the text is stored with its evidence | 1 session |
| **F-4** | **Search** across tracks/artists/albums/playlists (there is a dead `/api/search` already, KI-017) | A music app without search feels broken | Typing returns ranked results in < 200 ms; keyboard navigable; the endpoint stops being dead code | 1 session |
| **F-5** | **Playlist generator**: build a track list from a taste profile or a vibe query; export as an actual Spotify playlist only if the owner's Spotify token has the `playlist-modify-public/private` scope — otherwise export as CSV/M3U and record which path shipped | The natural end of the vibe/taste work; makes the app *do* something | A generated playlist is reproducible from its inputs (same inputs → same track list, asserted by test); it lands in the owner's Spotify account *or* downloads as a file, and the shipped path is stated in the UI | 1–2 sessions |
| **F-6** | **Playlist analytics**: what is in them, what is neglected, what to retire | Uses 273,940 already-imported rows | A page shows per-playlist health (last played, overlap, neglect) | 1 session |
| **F-7** | **Time machine**: "this week in 2013", anniversaries, rediscovery queue | Uses the 17-year history that makes this dataset unusual | A dated view shows what was played on/around that date, with a rediscovery list | 1 session |
| **F-8** | **Year in review** (a "wrapped") for any year, generated on demand | High delight, reuses existing analytics | Any year 2009–2026 renders with real top items; exportable as an image/PDF | 1 session |
| **F-9** | **Mood DJ / vibe radio**: pick a mood, get a seeded, explainable stream | Where recommendations, vibe vectors and taste meet | Each pick shows why; skipping feeds back into the loop | 1 session |
| **F-10** | **Recommendations v2**: diversity/novelty controls, "don't show me again", explanation quality | The current loop is closed but single-track; novelty preference exists in the profile and is unused | A test asserts the recommended set changes when the novelty/diversity control moves; "don't show me again" removes the track from that session and later ones; explanations name the evidence | 1 session |
| **F-11** | **Blend / compatibility v2**: make `/compatibility` worth visiting (it currently asks two users to compare with almost no data behind it). **Decision rule:** if R-5 keeps the app single-user, ship owner-vs-past-self and retire the two-user form | It is the only social surface; today it is hollow | With the data behind it (whichever variant R-5 selects), two listeners or two snapshots produce a blend page whose every number is traceable to a named query; the empty-data state explains itself | 1 session |
| **F-12** | **Insight notifications**: "your listening changed this week" | Closes the loop between analysis and the owner's attention | Notifications fire on real drift with a threshold, and can be muted | 1 session |

---

## Phase 4 — UI/UX

| # | Item | Acceptance criteria | Effort |
|---|---|---|---|
| **U-1** | Design tokens + one visual system (colour, type, spacing, components) replacing ad-hoc per-page CSS | A check fails when page CSS defines a colour or spacing value outside the token file; a side-by-side pass shows the same components across all 13 pages | 1 session |
| **U-2** | Mobile-first layout pass | Every page is usable at 380 px width; no horizontal scroll; tap targets ≥ 44 px | 1 session |
| **U-3** | Accessibility pass: focus states, contrast, landmarks, keyboard-only flows, `prefers-reduced-motion` | axe-core reports zero critical or serious violations on all 13 pages (run in CI); chat and memory browser are fully keyboard operable, demonstrated by a recorded keyboard-only walkthrough of each | 1 session |
| **U-4** | Loading / empty / error states everywhere (the app currently has partial coverage) | No page can render an unexplained blank; each state has a test | 1 session |
| **U-5** | Charts: real genre/mood/drift charts from the data, with tooltips and no fabricated series | Charts are generated from live queries; a test asserts the series matches the query | 1 session |
| **U-6** | Chat polish: streaming cursor, retry, stop, copy, per-message SQL toggle, session list | All controls work with keyboard and mouse; a browser test drives each | 1 session |
| **U-7** | Dashboard live refresh done properly (server-sent updates or a shorter poll with cache invalidation instead of the 300 s analytics cache) | A number that changes in the DB updates on the dashboard within one refresh cycle, with a test that proves it | 1 session |
| **U-8** | Navigation/IA: group 13 pages into 4–5 destinations; make the current location obvious | A first-time user — the acceptance test is a 5-minute observed task list, not a feeling — finds chat, data, memory and settings without a map; the 4–5 destination names are written down before any template changes | 2 h |
| **U-9** | Dark mode (the app is dark; make it intentional and consistent, with a light option) | A toggle persists; both themes pass contrast checks | 2 h |
| **U-10** | Onboarding: first-run explanation of what the app knows about you and how to change it | A first-run state exists and is dismissible; it links to the memory browser | 2 h |

---

## Phase 5 — Engineering quality (backend and frontend)

| # | Item | Acceptance criteria | Effort |
|---|---|---|---|
| **E-1** | Typed API contracts: generate a client (or types) from OpenAPI and use it in the frontend | No hand-written `fetch` shape drifts from the schema; a contract test fails on mismatch | 1 session |
| **E-2** | Caching strategy: name every cache, its TTL and its invalidation path; invalidate on write | A stale number after an import is impossible by construction; the analytics cache is invalidation-aware | 1 session |
| **E-3** | Performance budget: p95 latency per endpoint, N+1 audit on the heavy pages, indexes for the top 10 queries | Budgets are asserted in a test or a benchmark run; the heaviest page's query count is recorded | 1 session |
| **E-4** | Database discipline: migration runner that is idempotent and ordered, a schema-drift test, and documented rollback per migration | `migrations/` applies cleanly to an empty DB and to the live one; drift is caught in CI | 1 session |
| **E-5** | Connection pooling vs. Cloud Run concurrency: document and test the pool size against `maxScale` and DB limits | A load test shows no pool exhaustion at `maxScale=3`; settings are derived, not guessed | 2 h |
| **E-6** | SSE lifecycle: heartbeats, client-abort handling, connection accounting, and the 3600 s timeout | An aborted client frees resources; telemetry counts are accurate | 2 h |
| **E-7** | Config validation at startup: refuse to boot in production with a missing rail, an unreachable endpoint, or an unset anchor | A deliberately broken env fails fast with a readable error (this would have caught KI-001) | 2 h |
| **E-8** | Error taxonomy: one place that turns exceptions into user-facing messages; never surface a raw SDK error as an answer | The chat cannot display "boto3 is not installed" as an answer; errors are typed and logged with a correlation id | 2 h |
| **E-9** | Test depth: coverage target, property tests for the query builders, browser tests for every interactive page. **Scope note:** the Playwright suites stay opt-in (`e2e` marker, per the README) — the CI gate is the offline suite plus contract tests | Coverage published; each of the 13 pages has at least one browser test; the offline suite stays under 5 minutes in CI | 1–2 sessions |
| **E-10** | Observability: structured logs with correlation ids, a `/metrics` endpoint, trace the chat path end to end | A single question can be followed through the logs from request to SQL to answer | 1 session |

---

## Phase 6 — Scale, cost and reliability

| # | Item | Acceptance criteria | Effort |
|---|---|---|---|
| **S-1** | Cold-start measurement and a decision on min-instances (**KI-020**) | A real cold-start number is recorded; the decision is written down with its monthly cost | 2 h |
| **S-2** | Backups and a restore drill: Cloud SQL PITR exercised, plus the off-instance dump in the bucket | A restore into a scratch database is performed and timed, not assumed | 1 session |
| **S-3** | Cost guardrails: budget alerts, and a monthly cost line in the digest | An alert fires at 80 % of the budget | 1 h |
| **S-4** | Failure drills: stop the DB, break the rail, kill a job — confirm the app degrades honestly | Each drill produces a readable message, not a stack trace, and an alert | 1 session |
| **S-5** | Image hygiene: pin base images, scan for vulnerabilities, keep the image under its size budget | A scan runs in CI; the size is asserted | 2 h |
| **S-6** | Data retention/GDPR: documented retention for memory, logs and exports; a delete path that works end to end | An erasure request removes the data and the audit row proves it | 1 session |

---

## Phase 7 — Release discipline

| # | Item | Acceptance criteria | Effort |
|---|---|---|---|
| **R-1** | Merge the feature branch to `master` (14 commits) behind a green CI run | `master` is the deployed truth; the branch is deleted | 2 h |
| **R-2** | Changelog + versioning that matches the image tags | `CHANGELOG.md` lists what shipped per tag; the deployed tag maps to a changelog entry | 2 h |
| **R-3** | Documentation freshness: every number in the docs is checked by a test (KI-012/KI-019), **every "Roadmap Pxx" cross-reference in `docs/` resolves to an item id that exists, and every KI-nn in the register is referenced by at least one roadmap item** | A doc-check test fails when a documented count drifts from the DB, when a cross-reference names an item that does not exist (a first review found ten stale pointers, one naming a nonexistent P1-9), or when a defect in `docs/known-issues.md` has no fixing item; counters that grow with use are asserted against a tolerance or stamped with an as-of time instead of failing | 1 session |
| **R-4** | README that a stranger can follow (this repository is private today; decide if it stays that way) | A reader can run the app locally in 10 minutes from the README alone | 2 h |
| **R-5** | Decide multi-user: personal single-user tool, or accounts for others? | A written decision with its data-model and cost consequences | 1 h |
| **R-6** | A short "how this was built" write-up with the evidence trail | The write-up links the audits, the incidents and the fixes | 2 h |

---

## Sequencing

| Milestone | Contains | Exit criteria |
|---|---|---|
| **M1 — It works in the cloud** | Phase 0 (P0-1…P0-11) | A human opens the deployed app, chats, and gets real numbers; the smoke test proves it on every deploy |
| **M2 — It remembers and it is complete** | Phase 1 + Phase 2 | Memory ≥ 90 % hit@3 on the fixture set; vibe coverage ≥ 95 % of played tracks; feature and genre gaps closed or explained |
| **M3 — It is worth using weekly** | Phase 3 (F-1…F-6) + Phase 4 (U-1…U-7) | Digest, streak calendar, taste story, search and playlist export all work on the deployed app, on mobile, with no console errors |
| **M4 — It is trustworthy** | Phase 5 + Phase 6 + Phase 7 | Budgets asserted, restore drill done, drills pass, `master` deployed, docs verified by tests |

### What blocks what

Blocked-by is transitive through the blockers; the list names the edges that actually change
scheduling decisions.

| Item | Blocked by | Notes |
|---|---|---|
| **P0-3** | **P0-11** (for one criterion only) | The `/health`-by-uptime-check criterion needs the check P0-11 creates; everything else in P0-3 can land first |
| **P0-11** | **P0-4** (ordering, not code) | Alerting job errors is only meaningful once jobs run outside a web instance |
| **R-1** | **P0-9** | The merge needs a CI run that exists and is green |
| **P0-10** | — | Runs `scripts/deploy.sh` from P0-2's deploy; smoke test content reused by R-2's tag check |
| **P0-1** | — | Blocks every AI feature: chat, F-1's digest narrative, F-3, F-5, F-9, F-10, F-12, P1-5 |
| **P1-4** | — | Blocks F-9 (vibe radio is only as good as its vector coverage) |
| **U-1** | — | Blocks U-2…U-10 — do not restyle five pages twice |
| **E-1** | — | Blocks E-3 and E-9 (contracts first, then budgets and browser tests) |
| **P1-1** | **P1-2** (for a meaningful fixture) | Hybrid retrieval can be built in parallel, but its ≥ 90 % hit@3 score needs write-back to have memories worth recalling |
| **F-11** | **R-5** | The single-user/multi-user decision decides which variant ships |

Two cycles to be aware of, and how to cut them: P0-3↔P0-11 (P0-3 lands with `/health` verified by
hand, criterion marked pending, per its own text) and P1-1↔P1-2 (P1-1 is built against a small
hand-written fixture first; the ≥ 90 % score is re-run after P1-2 fills the store). Nothing else in
the table is circular. Edges already stated inline in items are not repeated here.

## Progress reporting

The owner asked for progress reports as part of the working agreement, not as a favour. The rule
already practised in `docs/PROGRESS.md` becomes a commitment:

- **Every session** that changes the tree appends an entry to `docs/PROGRESS.md`, newest first,
  with three mandatory lists: what changed, what was **measured** afterwards, and what is still
  **unverified**. The unverified list is the honesty mechanism — an entry without it is incomplete.
- **Every roadmap item** moves through one status vocabulary: `open` → `in progress` →
  `landed (undeployed)` → `done (verified on the deployed URL)`. Only verification on the deployed
  URL promotes an item past `landed`; the smoke test from P0-10 is the evidence.
- **Every milestone** (M1–M4) gets a dated review entry in `docs/PROGRESS.md` when its exit criteria
  are claimed, listing which item's criteria were checked and how.

## Does this roadmap cover the brief?

The owner's asks, each mapped to the items that deliver it — re-run this check whenever the roadmap
changes:

| Brief | Items |
|---|---|
| Deeper analysis of what is broken | `docs/known-issues.md` (20 measured issues); Phase 0 covers KI-001…KI-008 and KI-013…KI-015, Phase 1 covers KI-016, and KI-009/KI-010/KI-011/KI-012/KI-017/KI-018/KI-019/KI-020 fall to P1-4, P1-7, P1-8, R-3, P2-8, P2-1, R-3 and S-1 — every issue names a fixing item |
| New features | Phase 3 (F-1…F-12), plus P2-4 (playlists surfaced) |
| Better memory | Phase 1 (P1-1…P1-8), per `docs/memory-strategy.md` |
| UI improvements | Phase 4 (U-1…U-10) |
| Backend improvements | Phase 5 (E-1…E-10), plus P0-7/P0-8 and Phase 6 |
| Frontend improvements | U-1…U-10, E-1 (typed contracts), E-9 (browser tests) |
| Deployed on Google Cloud — and working | Phase 0 end to end, P0-10's smoke test, Phase 6 (S-1…S-6), the ≤ $45/month ceiling in §0, with `docs/deployment-status.md` as the measured baseline |
| Progress reports | The section directly above |
| An updated README | R-4; the current rewrite shipped 2026-09-26 |

## Explicitly not doing (anti-scope)

- **BigQuery** — recorded decision: Postgres + pgvector + matviews are sufficient at 260 MB
  (revisit at hundreds of millions of rows, or when cross-source joins outgrow Postgres).
- **Kubernetes, microservices, a message queue** — one service, one database, Cloud Run Jobs.
- **A VM** — no candidate use survives `docs/memory-strategy.md` §"The small VM question".
- **Hindsight in the request path** — decision M-3.
- **A native mobile app** — the responsive web app is the product; revisit only after M3.
- **Rewriting the UI framework** — htmx + server-rendered fragments is working; improve it in place.

## Open decisions for the owner

1. **Audience:** private single-user tool (simplest, IAP + owner only) or multi-user with accounts
   (data model, auth, cost, and a real privacy story)? Everything in Phase 0 is the same either way;
   Phase 3+ differs.
2. **Budget ceiling:** is ≤ $45/month acceptable, or should Cloud SQL drop to a smaller tier /
   schedule (stop the instance overnight) to reach ~$25?
3. **The proxy rail:** keep the LiteLLM/9Router rail as a *fallback* for the cloud (requires a
   reachable endpoint), or go Vertex-only in production?
4. **Notifications channel:** email, Telegram, or in-app only?
5. **Public sharing:** any part of this (a wrapped, a playlist, a taste page) meant to be shareable
   outside the app? That changes U-3/U-9 and R-5.
