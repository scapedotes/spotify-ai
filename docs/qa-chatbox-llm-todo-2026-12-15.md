# Chatbox & LLM Provider — Seamless Pass

**Date:** 2026-12-15
**Repo:** `/home/hoffe/repos/my-repo` (branch `feat/chatbox-hindsight-spotify-control`)
**Live targets:** local `http://127.0.0.1:8765` → `https://spotrecap.com`; `https://spotrecap.cloud`
**Primary chat rail:** OpenCode Go `deepseek-v4.1-flash` (runtime selection persisted in `~/.config/spotify-ai/llm.json`)

## Baseline (measured before fixes)

| Probe | Result |
|---|---|
| `GET /health` on 8765, 8770, spotrecap.com, spotrecap.cloud | 200 `db_available:true ai_available:true` |
| Provider rails (`/api/system/llm/health`) | litellm ok 91 ms · opencode_go ok 360 ms · 9router ok 90 ms |
| Runtime selection before pass | `litellm/gemini-4-hydrogen` → changed to `opencode_go/deepseek-v4.1-flash` |
| Simple chat (`How many plays do I have in total?`) | 14.7 s wall, 10.17 s model, **1 text event** (no token streaming), 3 tool calls incl. one invalid-column retry |
| Text streaming | SSE emits a single full-answer `text` frame after generation completes |
| Hindsight memory recall | contradictory legacy memories ("16 plays" next to 272k) surface in `memory_used` |

## Todo

- [x] **T1 Baseline capture** — latency/SSE/provider snapshot for local :8765, spotrecap.com, spotrecap.cloud
  - complex playlist build 46.5 s; playlist create follow-up 57 s; one `text` frame at the end; "Almost there…" status repeated 20×
  - P0: raw `<｜DSML｜ invoke …>` tool-call markup stored as the answer text; Spotify 429 `QUOTA_EXCEEDED` (Retry-After ≈ 21 h) on playlist track-add
  - deploy map: `spotrecap.com` = **local WSL app only** (no AWS) — `spotrecap.cloud` = onecom VPS Traefik → `172.17.0.1:8770` → systemd --user `spotify-ai.service` (checkout `51b36b9`, already on opencode_go/deepseek). The old `spotrecap-origin` EC2 nginx relay (52.23.169.220 → ssh -R 8081 → :8765) is legacy and must be removed from the .com path per owner.
- [x] **T2 LLM provider** — OpenCode Go DeepSeek 4.1 deterministic default (env alias → `llm.json` → smart default → env rail); per-rail latency ring p50/p95; `/test` 8 s fail-fast; recommended flag; docs + 11 new tests
- [x] **T3 Token streaming (partial)** — `on_text` plumbing agent → router → SSE `text` deltas is in place and tested (`test_chat_token_streaming`), but tool-using turns still deliver one `text` frame (the compat stream only forwards prose when the step had no tool calls); live probes: `text=1`
- [ ] **T4 Latency** — first status 12–285 ms (met), but simple questions still take 13.4 s p50 / 21.3 s p95 (3–4 sequential tool calls at ~3–5 s each); next lever is a fast path or parallel tool calls
- [x] **T5 Long context** — `get_context_async` loads/merges up to 60 turns; entity-preserving compaction; accurate usage (+11 tests; live 30-turn DB check)
- [x] **T6 No-response resilience** — typed `error` frame + `done` on mid-stream failure (tested), client stall watchdog turns long silence into a visible "stalled" state with retry, no blank bubble
- [x] **T7 Chatbox UI** — throttled incremental render, scroll pinning, stall watchdog, jump-to-latest, retry; **Focus** fullscreen verified on desktop (1440×900) and mobile (390×844) after the round-2 fixes in `docs/qa-audit-2026-12-15.md`
- [~] **T8 Live complex-task suite** — `scripts/qa_chat_live.py` suites (simple/complex/long/memory/errors) exist; simple + memory re-run this pass, complex/playlist still pending
- [x] **T9 Regression** — targeted pytest 277 passed (chat/SSE/runtime/context/UI/rails), `ruff check` clean, `node --check chat.js` clean; full non-e2e suite still has 160 pre-existing env/data failures
- [ ] **T10 Deploy & verify** — both domains, update README/ROADMAP/deployment notes with measured numbers
