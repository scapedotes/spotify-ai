# UI/UX + Backend Overhaul — Task Ledger

Repo: `/home/hoffe/repos/my-repo` (live app, uvicorn :8765).
Stack: Python 3.14 · FastAPI · Jinja2 · vanilla JS · token CSS (no npm/TS).
Live state at audit: `/health` 200, `/chat` 200, `/memory` 200, all three rails reachable
(LiteLLM `:8000` 401-without-key, 9Router `:20128` 200, OpenCode Go hosted).

## Phase 1 — Discovery (complete)

- [x] [Agent-A] Env/infra audit: LLM rail endpoints, key env names, port map.
- [x] [Agent-B] Frontend contract audit: tokens, chat surface roles, load-bearing selectors.
- [x] [Agent-C] Backend audit: `runtime_llm.PROVIDERS`, per-request override, security allowlists.
- [x] [Agent-D] Live surface audit: existing model panel, `/api/memory` shape, `/memory` page.
- [x] [Agent-E] Test-impact audit: `test_chat_layer.py`, `test_api_security.py`, `test_design_tokens.py`, e2e.
- [x] [Agent-F] Synthesis: gaps are the header rail selector with health tooltip and an in-chat Memory tab.

## Phase 2 — Implementation

### Agent-A — Provider rail backend
- [x] `GET /api/system/llm/health`: probe the three rails (`/v1/models`), short TTL cache.
- [x] Structured per-rail status: `ok | auth | unreachable | error`, latency, resolved base URL.
- [x] Resolve base URLs from the active selection → env aliases → settings rail → registry default.
- [x] `runtime_llm.provider_key()` public accessor so the probe can authenticate without leaking keys.

### Agent-C — Top-tip / header selector UI
- [x] Header rail bar in `chat.html`: Chat | Memory tabs + LiteLLM | OpenCode Go | 9Router chips.
- [x] Rich tooltip: provider status, endpoint, active sub-model, key state, latency.
- [x] Chip click persists via `POST /api/system/llm` and updates client state (pre-existing payload path).
- [x] Health refresh on activation/hover, degrade silently to `unknown` when the probe fails.

### Agent-D — Memory / Hindsight tab UI
- [x] Memory panel in `chat.html` (page surface only), lazily fetched from `/api/memory`.
- [x] Search + category filter wired to the API query params.
- [x] Delete per entry (`DELETE /api/memory/{id}`) with optimistic refresh.
- [x] Loading, empty, and error states.

### Agent-E — Global UI/UX standardization
- [x] Component CSS for rail bar, chips, tooltip, tabs, memory rows — tokens only.
- [x] Chat layout holds both views without scroll jumps; memory list scrolls independently.
- [x] Active/disabled/focus states match the existing `ui-btn` language.

### Agent-B — Security + test surface
- [x] Allowlist `/api/system/llm/health` in `UI_READONLY_API_PATHS`.
- [x] Route test in `tests/test_runtime_llm.py` (mocked probe, no network).
- [x] Extend `tests/test_api_security.py` same-origin parametrize.

## Phase 3 — Verification

- [x] [Agent-1] `uv run ruff format --check` + `uv run ruff check` clean.
- [x] [Agent-2] `uv run pytest` on runtime-LLM, chat-layer, memory, security, design-token suites.
- [x] [Agent-3] Live `curl`: `/api/system/llm/health` 200, `/api/memory` 200, `POST /api/system/llm` 200 with provider payload.
- [x] [Agent-3] Playwright E2E: toggle all three chips, open Memory tab, search, zero console errors.
- [x] [Agent-F] Final architecture + verification report.

## Follow-ups (pre-existing failures, not tasks of this change)

Both were failing before this work started and are untouched by it:

- `tests/test_memory_page.py::TestJournalView::test_the_day_filter_marks_the_selected_night`
  — the live DB's newest day is `2026-03-31`, outside the page's 7-day window.
- `tests/e2e/test_pages_playwright.py` roster assertion expects 13 pages; `web.pages.router`
  now exposes 20, so the count and the tab-label walk both need updating.
