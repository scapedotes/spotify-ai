# Next Tasks to Begin

This document records the repository audit's recommended execution order and its live status.
As of 2026-12-16 on `feat/next-tasks-execution`, **all TASK-001–TASK-011 are implemented and
verified locally** (11/11). Counters in `PROGRESS.json` are authoritative.

## Progress

- [x] TASK-001 — Reconcile deployment and completion evidence
- [x] TASK-002 — Align chat streaming control with the API
- [x] TASK-003 — Make SQL visibility match actual query execution
- [x] TASK-004 — Verify Hindsight persistence and fallback end to end
- [x] TASK-005 — Report provider usage honestly
- [x] TASK-006 — Improve mobile chat and dashboard hierarchy
- [x] TASK-007 — Use artwork with reliable cover fallbacks
- [x] TASK-008 — Split one oversized web module along real boundaries
- [x] TASK-009 — Add revision-pinned latency and memory benchmarks
- [x] TASK-010 — Add a real chat and memory smoke test
- [x] TASK-011 — Make taste learning explainable and actionable

## Ranked Top 5 Priorities

1. **Reconcile deployment and completion evidence**
   - **Impact vs. effort:** High trust impact, low-to-medium effort.
   - **Why:** Progress reports disagree on “100% complete,” deployed domains, remaining work, and the latest shipped revision.
   - **What it unlocks:** One reliable account of what users currently receive and what remains unfinished.

2. **Make chat controls match actual behavior**
   - **Impact vs. effort:** High product impact, low effort.
   - **Why:** The chat UI exposes a streaming checkbox, but `ChatQueryRequest.streaming` is not used to gate SSE behavior.
   - **What it unlocks:** Predictable chat behavior and a UI contract the backend can preserve.

3. **Prove Hindsight persistence and fallback end to end**
   - **Impact vs. effort:** High personalization impact, medium effort.
   - **Why:** PostgreSQL is the local source of truth, Hindsight mirroring is asynchronous and best-effort, and recall has multiple fallback races.
   - **What it unlocks:** Reliable memory, explainable recall provenance, and a defensible fallback guarantee.

4. **Replace estimated chat telemetry with honest measurements**
   - **Impact vs. effort:** High trust impact, medium effort.
   - **Why:** Current token and cost fields are character-count estimates with fixed rates, not provider usage or provider-specific pricing.
   - **What it unlocks:** Useful latency, cost, and model comparisons without presenting guesses as measured data.

5. **Improve mobile density and music-first imagery**
   - **Impact vs. effort:** High UX impact, medium effort.
   - **Why:** The 380–390px shell avoids horizontal overflow, but chat suggestions and controls are dense and playlist surfaces rely on generated monograms instead of available artwork.
   - **What it unlocks:** Clearer hierarchy, better touch ergonomics, and a more effortless, recognizably music-first experience.

## TASK-001: Reconcile Deployment and Completion Evidence

- **Priority / Type:** `P0` — `Fix`
- **Dependencies:** `None`
- **Evidence:** `PROGRESS.json`; `PROGRESS_REPORT.md`; `CHANGELOG.md`; `docs/deployment-status.md`; remote commits through `86c21b2`.
- **Objective:** Establish one dated, revision-pinned account of what is deployed on each domain and what remains open; correct contradictory “100%” and “nothing landed” wording.
- **Scope (Files/Modules):** Progress, deployment, and changelog documents plus `tests/test_changelog.py`.
- **Non-Goals:** No deployment, feature implementation, or claim that a domain is live without current evidence.
- **Acceptance Criteria:**
  - Pending work and completion percentages agree.
  - Each deployment claim names a revision, target, and verification date.
  - Shallow-clone behavior is handled explicitly by changelog validation.
  - `uv run pytest -q tests/test_changelog.py` passes.

**Completed starting task:** `TASK-001` (implemented on `feat/next-tasks-execution`).

## Sequential Execution Roadmap

### `TASK-002`: Align Chat Streaming Control With the API

- **Priority / Type:** `P0` — `Fix`
- **Dependencies:** `TASK-001`
- **Evidence:** `src/spotify_ai/ai/routes.py` (`ChatQueryRequest.streaming`); `src/spotify_ai/web/templates/chat.html`; `src/spotify_ai/web/static/chat.js`.
- **Objective:** Make the UI control truthful. The simplest likely contract is to remove the toggle if the endpoint always uses SSE.
- **Scope:** Chat template, client preference/request handling, route schema, and SSE tests.
- **Non-Goals:** No chat redesign or new provider transport implementation.
- **Acceptance:** The UI and API agree on streaming behavior, with a regression test covering the contract. Run `uv run pytest -q tests/test_sse_streaming.py`.

### `TASK-003`: Make SQL Visibility Match Actual Query Execution

- **Priority / Type:** `P0` — `Fix`
- **Dependencies:** `TASK-002`
- **Evidence:** `src/spotify_ai/ai/routes.py` (`if body.show_sql and handler_result.sql`); agent result construction; `tests/test_sse_streaming.py`.
- **Objective:** Ensure `show_sql=true` emits the SQL actually executed or clearly states that the selected tool did not produce SQL.
- **Scope:** Chat route, agent/query result construction, chat rendering, and SSE tests.
- **Non-Goals:** No SQL generation for tools that do not execute SQL and no database query redesign.
- **Acceptance:** Tests cover SQL present, absent, and hidden states; no empty “SQL shown” success path. Run `uv run pytest -q tests/test_sse_streaming.py`.

### `TASK-004`: Verify Hindsight Persistence and Fallback End to End

- **Priority / Type:** `P0` — `Fix`
- **Dependencies:** `TASK-001`
- **Evidence:** `src/spotify_ai/ai/memory/hindsight.py` (`store_memory`, `recall_hybrid`); `injector.py`; `tests/test_memory_hindsight.py`.
- **Objective:** Verify local writes, Hindsight mirrors, recall source reporting, and PostgreSQL fallback under Hindsight failure.
- **Scope:** Hindsight wrapper, memory tests, and deployment verification notes.
- **Non-Goals:** No memory backend replacement or schema expansion.
- **Acceptance:** Unit tests cover success and fallback; an opt-in integration check records the tested revision and recall source. Run `uv run pytest -q tests/test_memory_hindsight.py`.

### `TASK-005`: Report Provider Usage Honestly

- **Priority / Type:** `P0` — `Fix`
- **Dependencies:** `TASK-001`
- **Evidence:** `src/spotify_ai/ai/routes.py` character-count telemetry; `src/spotify_ai/ai/client.py` usage handling.
- **Objective:** Preserve provider-reported usage and configured pricing where available; label or omit estimates where unavailable.
- **Scope:** Chat metadata, LLM usage normalization, and telemetry tests.
- **Non-Goals:** No provider switch or pricing optimization.
- **Acceptance:** Tests prove real usage is preserved and unavailable usage is never presented as exact cost. Run `uv run pytest -q tests/test_chat_telemetry.py` after adding that focused test module.

### `TASK-006`: Improve Mobile Chat and Dashboard Hierarchy

- **Priority / Type:** `P1` — `Refactor`
- **Dependencies:** `TASK-002`
- **Evidence:** Committed 380–390px audit screenshots and mobile browser crawl.
- **Objective:** Reduce crowded controls and text-heavy layouts while preserving no-horizontal-overflow behavior.
- **Scope:** Chat/dashboard templates and focused CSS/JS.
- **Non-Goals:** No new tabs or navigation redesign.
- **Acceptance:** Screenshots at 380px and 390px show readable hierarchy and usable touch targets with no horizontal overflow. Run `uv run pytest -v --tb=short`.

### `TASK-007`: Use Artwork With Reliable Cover Fallbacks

- **Priority / Type:** `P1` — `Feature`
- **Dependencies:** `TASK-006`
- **Evidence:** `src/spotify_ai/web/covers.py`; playlist/library mobile screenshots.
- **Objective:** Prefer available Spotify artwork, with stable aspect ratios and the monogram cover as a deliberate fallback.
- **Scope:** Cover helper, playlist/library templates, and image-focused tests.
- **Non-Goals:** No new image service or third-party scraping.
- **Acceptance:** Artwork, missing-image, and load-failure states are tested and remain stable across mobile and desktop. Run `uv run pytest -v --tb=short`.

### `TASK-008`: Split One Oversized Web Module Along Real Boundaries

- **Priority / Type:** `P1` — `Debloat`
- **Dependencies:** `TASK-006`
- **Evidence:** `src/spotify_ai/web/pages.py` is approximately 5,573 lines.
- **Objective:** Extract one cohesive page group without changing URLs or response behavior.
- **Scope:** `web/pages.py` and focused tests for the selected route group.
- **Non-Goals:** No repository-wide module split or new framework layer.
- **Acceptance:** Existing route tests pass unchanged and extracted code has focused tests. Run `uv run pytest -v --tb=short`.

### `TASK-009`: Add Revision-Pinned Latency and Memory Benchmarks

- **Priority / Type:** `P2` — `Test`
- **Dependencies:** `TASK-004`, `TASK-005`
- **Evidence:** Historical cold-start samples in `docs/deployment-status.md`; inconsistent live chat QA reports.
- **Objective:** Measure current cold start, time to first token, total turn latency, tool time, memory source, and provider fallback against a named revision.
- **Scope:** QA harness, benchmark output, and deployment notes.
- **Non-Goals:** No speculative caching or model changes before measurements.
- **Acceptance:** Repeatable local or opt-in deployed benchmarks report percentiles and the tested revision. Run `uv run pytest -v --tb=short`.

### `TASK-010`: Add a Real Chat and Memory Smoke Test

- **Priority / Type:** `P2` — `Test`
- **Dependencies:** `TASK-002`, `TASK-003`, `TASK-004`
- **Evidence:** Existing mocked chat/memory suites and committed browser audit artifacts.
- **Objective:** Exercise a real browser turn, persisted history, memory recall, and mobile rendering against a configured test deployment.
- **Scope:** Browser smoke harness and setup documentation.
- **Non-Goals:** No live Spotify playlist mutations or production data writes.
- **Acceptance:**
  - Document the opt-in test-deployment configuration and run the live smoke as `CHAT_SMOKE_BASE_URL=<configured-test-deployment-url> uv run python scripts/chat_memory_smoke.py --output <run-artifact-path> --screenshots-dir <screenshots-path>`.
  - Retain the JSON report and screenshots as acceptance evidence. The report records the target URL, tested revision, and pass/fail results for the visible response, error-free SSE, persisted turn, memory provenance, and desktop and 390px mobile rendering.
  - Run `uv run pytest -v --tb=short` for the offline regression suite.

### `TASK-011`: Make Taste Learning Explainable and Actionable

- **Priority / Type:** `P3` — `Feature`
- **Dependencies:** `TASK-004`, `TASK-009`, `TASK-010`
- **Evidence:** Taste/affinity models, analytics queries, and existing chat, memory, feedback, and playlist surfaces.
- **Objective:** Use listening and explicit feedback to refine recommendations and let users see why an item was chosen or correct the system.
- **Scope:** Existing taste/feedback path, recommendation output, and chat/recap cards.
- **Non-Goals:** No new vector dimensions, provider, or autonomous Spotify writes.
- **Acceptance:** Tests show that feedback changes ranking and that explanations cite a supporting signal. Run `uv run pytest -v --tb=short`.

## Implementation Boundary

`TASK-001` was approved and executed first; `TASK-002`–`TASK-006` followed in the dependency order
above. Continue with `TASK-007`–`TASK-011` in order; do not mark a task complete until its
acceptance criteria and focused tests pass locally and the evidence is recorded in the same branch.
