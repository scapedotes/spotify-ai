# Chat & Memory Smoke Test (TASK-010)

Real-browser smoke harness: `scripts/chat_memory_smoke.py` (Playwright Chromium).

## What it verifies

1. **Visible response** — the chat UI renders a non-empty assistant bubble with
   no error/forbidden stack text.
2. **Persisted turn** — the request's `session_id` is captured from the browser
   POST and `GET /api/chat/history?session_id=...` returns the question/answer.
3. **Memory provenance** — the SSE stream includes `memory_status` with an
   allowed source (`hindsight`, `hindsight_cache`, `postgres_fallback`,
   `postgres_local`, `postgres`) and no error event.
4. **Desktop rendering** — 1440×900: `scrollWidth <= innerWidth` and the
   composer is visible.
5. **Mobile rendering** — 390×844: `scrollWidth <= innerWidth` and the composer
   remains visible/usable.

The harness sends a read-only question by default and makes no Spotify playlist
mutations. It writes only its JSON report and optional screenshots.

## Run against a configured test deployment

```bash
export CHAT_SMOKE_BASE_URL=https://your-test-deployment.example
uv run python scripts/chat_memory_smoke.py \
  --output audit/task-010/smoke-live.json \
  --screenshots-dir audit/task-010/screenshots

# or via pytest (skips unless CHAT_SMOKE_BASE_URL is set)
uv run pytest -q smoke/test_chat_memory_smoke.py
```

## Hermetic local fixture

Starts a temporary in-process server with the real chat page/SSE route and
stubbed services (deterministic answer, memory provenance `postgres_local`,
in-memory persisted turn):

```bash
uv run python scripts/chat_memory_smoke.py --local-fixture \
  --output audit/task-010/smoke-local.json \
  --screenshots-dir audit/task-010/screenshots
```

Baseline evidence: `audit/task-010/smoke-local.json` plus
`audit/task-010/screenshots/chat-desktop-1440.png` and
`chat-mobile-390.png` (generated from the clean code revision).

## Focused unit tests

`uv run pytest -q tests/test_chat_memory_smoke.py` — parser, provenance,
history and layout assertion checks without requiring a browser.
