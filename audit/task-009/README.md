# TASK-009 — Revision-Pinned Latency & Memory Benchmarks (2026-12-16)

Harness: `scripts/benchmark_chat.py` · Library: `src/spotify_ai/services/chat_benchmark.py`

## What is measured

- `cold_start_ms` — time to the first successful `GET /health` response
- `time_to_first_token_ms` — request start to the first `text` SSE event
- `total_turn_ms` — request start to the terminal `done` SSE event
- `tool_time_ms` — request start to the first `intent` event (router/tool phase)
- `memory_sources` — source reported by the `memory_status` SSE event
- `provider_fallbacks` — turns whose reported provider differed from
  `--expected-provider` when one is supplied
- All latencies are summarized as `min / p50 / p95 / p99 / max / mean` against the
  pinned git revision (`commit`, `short`, `branch`, `dirty`).

## Commands

Local hermetic repeatable run (no network, database, or LLM credentials):

```bash
uv run python scripts/benchmark_chat.py \
  --runs 5 --warmup 1 --simulated-tool-ms 20 \
  --output audit/task-009/benchmark-local.json
```

Opt-in live/deployed run:

```bash
uv run python scripts/benchmark_chat.py \
  --base-url https://spotrecap.cloud \
  --runs 10 --warmup 2 \
  --expected-provider opencode_go \
  --output audit/task-009/benchmark-live.json
```

## Baseline (hermetic)

`audit/task-009/benchmark-local.json` was generated on revision
`b5bd788fcbb52a84bc80fb04036fe8253dbd0ac8` (clean tree) with a 20 ms simulated
tool delay:

| Metric | p50 | p95 | p99 |
|---|---:|---:|---:|
| time_to_first_token_ms | 22.19 | 22.19 | 22.19 |
| total_turn_ms | 22.20 | 22.21 | 22.21 |
| tool_time_ms | 22.18 | 22.18 | 22.18 |

`cold_start_ms` = 1.0 ms, memory source = `postgres_local` (5/5 turns), provider
fallbacks = 0/5. The hermetic baseline validates the harness and measures route
overhead; real deployed numbers require the `--base-url` command above.

## Focused tests

`uv run pytest -q tests/test_benchmark_harness.py` (6 passed).
