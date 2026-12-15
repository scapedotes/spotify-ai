# LLM provider rail review — 2026-12-15

Scope: chat runtime selection (`src/spotify_ai/ai/runtime_llm.py`) and the
`/api/system/llm*` routes (`src/spotify_ai/api/llm_routes.py`).  The owner's
target: **OpenCode Go / DeepSeek V4.1 Flash as the always-primary rail**, with
fast failure when a rail is dead.

## Rail inventory

| Rail (`PROVIDERS` key) | Kind | Default model | Key env | Notes |
| --- | --- | --- | --- | --- |
| `opencode_go` | `openai_compatible` | `deepseek-v4.1-flash` | `OPENCODE_GO_API_KEY` (alias `OPENCODE_API_KEY`) | **Recommended default.** Sends `x-opencode-session: spotify-ai-chat` (console rejects calls without it: `MissingSessionID`). |
| `litellm` | `openai_compatible` | `gemini-fast` | `LLM_API_KEY` (aliases `LITELLM_API_KEY`, `LITELLM_MASTER_KEY`) | Deployment gateway; base URL from `LITELLM_BASE_URL` / `LLM_ENDPOINT` / `:4000`. |
| `9router` | `openai_compatible` | `litellm/gemini-cascade` | `NINEROUTER_API_KEY` (aliases) | Local passthrough `:20128`. |
| `agy` | `agy` | Gemini 4 Hydrogen (High) | — | Local Antigravity CLI (`agy --version` probe). |
| `hermes` | `openai_compatible` | `hermes-agent` | `HERMES_API_SERVER_KEY` | Local gateway `:8642`. |
| `google` | `google_genai` | `gemini-2.5-flash` | — | Vertex AI via service account; SDK-backed. |
| `deepseek` | `openai_compatible` | `deepseek-chat` | `DEEPSEEK_API_KEY` | DeepSeek platform API. |

Also registered in the picker (not in `RAIL_PROVIDERS`): `vertex_ai`, `openai`,
`anthropic`, `xai`, `openrouter`, `custom`.  `MODEL_CATALOG` / `_is_blocked_model`
filter retired routes (`gpt-4.1*`, `azure/*`, `az6/*`).

## 1. Default-selection policy (`get_selection`)

Precedence, implemented in `runtime_llm.get_selection`:

1. **Env alias** — `SPOTIFY_LLM_PROVIDER` / `SPOTIFY_LLM_MODEL` (aliases
   `RUNTIME_LLM_PROVIDER` / `RUNTIME_LLM_MODEL`).  Explicit deployment pin;
   unknown provider names are ignored (falls through).  Model defaults to the
   registry's `default_model` when unset.
2. **Persisted selection** — the `selection` object in
   `~/.config/spotify-ai/llm.json` (mode `0600`, what Settings → Model writes).
3. **Smart default** (`default_selection`) — `opencode_go` /
   `deepseek-v4.1-flash` with the registry base URL and
   `x-opencode-session` header, when the OpenCode Go rail has a credential:
   `OPENCODE_GO_API_KEY`, an alias (`OPENCODE_API_KEY`), or a stored key.
4. **Deployment env rail** — returns `None`, so `LLMClient` uses
   `LLM_PROVIDER` / `LLM_ENDPOINT` / `LLM_MODEL` exactly as before.

`clear_selection` (`DELETE /api/system/llm`) therefore drops back to the smart
default (OpenCode Go when keyed), not to the env rail.  Keys never leave the
server: `as_public()` reports `has_key` only.

## 2. Health telemetry (`GET /api/system/llm/health`)

- Probe results stay cached for `HEALTH_TTL_SECONDS = 15`.
- Each probe's `latency_ms` is appended to an in-memory ring per rail
  (`_rail_latency_history`, `deque(maxlen=LATENCY_HISTORY_LIMIT=20)`),
  exposed per rail as:

  ```json
  "latency": {"samples": 4, "last_ms": 12.5, "p50_ms": 12.5, "p95_ms": 12.5}
  ```

  Percentiles are linear-interpolated.  On a cache hit the probe results are
  reused but `latency` is recomputed from the ring, so the tooltip stays fresh.
  The ring is process-local (reset on restart, not shared across workers).
- `recommended: true` is set on the `opencode_go` rail (and `false` on the
  others); the payload also carries top-level
  `"recommended": {"provider": "opencode_go", "model": "deepseek-v4.1-flash"}`.

## 3. Fail-fast test probe (`POST /api/system/llm/test`)

- The one-token probe is wrapped in `asyncio.wait_for(..., timeout=
  TEST_TIMEOUT_SECONDS)` with a hard ceiling of **8 s** (`< 10 s`).  On expiry
  the task is cancelled, the route returns HTTP 200 with
  `{"ok": false, "error_kind": "timeout", "timeout_seconds": 8.0, ...}` and the
  `error`/`hint`/`detail` contract other failures use — a hung provider can no
  longer stall the Settings panel or an SSE stream.
- Both success and failure elapsed times are recorded in the same latency ring
  (so `/test` also warms `/health`).
- Redaction covers `selection.api_key`, the stored/env provider key and
  `settings.llm_api_key`; provider errors that quote the submitted key come
  back as `[redacted]`.

## 4. Configuration notes (`.env.example`)

- `LLM_PROVIDER` / `LLM_MODEL` name the **deployment env rail** (fallback
  when no runtime selection exists).
- `OPENCODE_GO_API_KEY` (alias `OPENCODE_API_KEY`) is the recommended primary
  key: with it present and no `llm.json` selection, chat uses OpenCode Go
  `deepseek-v4.1-flash`.
- `x-opencode-session` is mandatory on OpenCode Go calls; the runtime registry
  supplies `spotify-ai-chat`.  For the env rail use `LLM_HEADERS` /
  `LLM_FALLBACK_HEADERS` JSON.

## Verification

```
cd /home/hoffe/repos/my-repo
env -u PYTHONPATH PYTHONPATH=/home/hoffe/repos/my-repo/src .venv/bin/python -m pytest -q \
  tests/test_llm_rails_deepseek.py tests/test_runtime_llm.py tests/test_llm_rails.py
# 71 passed, 1 warning
```

Note: `tests/test_runtime_llm.py`'s `settings` fixture now also clears
`OPENCODE_API_KEY` (it already cleared `OPENCODE_GO_API_KEY`) — the host shell
exports the alias, which would otherwise activate the new smart default during
tests that assert "no selection".

## Remaining risks

- Latency ring is per-process and in-memory: a multi-worker deployment reports
  one worker's history and loses it on restart.
- The smart-default key check happens per call (reads `llm.json` + env); fine
  for chat cadence, but not cached.
- Probe `/models` timeout remains 2.5 s × 7 rails gathered concurrently, so a
  fully hung network can still take ~2.5 s on a cache miss (bounded by the 15 s
  cache, not by the 8 s test timeout).
