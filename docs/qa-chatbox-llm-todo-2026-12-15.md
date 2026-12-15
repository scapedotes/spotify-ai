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
- [x] **T3 Token streaming** — verified live post-fix: simple Q streams **20 `text` frames** (12.3 s), complex Q **207 frames** (66.2 s, 7 tool calls), progress-on first event **122 ms** with 5 distinct status beats; SSE through the public Cloudflare Tunnel streams identically (20 frames, first event 320 ms)
- [~] **T4 Latency** — first status 12–285 ms (met); simple p50 ~12.3 s / complex 66 s / long-thread turn-6 outlier 103 s (genre Q); 3–4 sequential tool calls at ~3–5 s each remain the floor; next lever is a fast path or parallel tool calls
- [x] **T5 Long context** — `get_context_async` loads/merges up to 60 turns; entity-preserving compaction; accurate usage (+11 tests; live 30-turn DB check)
- [x] **T6 No-response resilience** — typed `error` frame + `done` on mid-stream failure (tested), client stall watchdog turns long silence into a visible "stalled" state with retry, no blank bubble
- [x] **T7 Chatbox UI** — throttled incremental render, scroll pinning, stall watchdog, jump-to-latest, retry; **Focus** fullscreen verified on desktop (1440×900) and mobile (390×844) after the round-2 fixes in `docs/qa-audit-2026-12-15.md`
- [x] **T8 Live complex-task suite** — post-fix full pass: simple+complex (20/207 streamed frames, DSML clean, playlist partial-failure admitted), long-context 12/12 coherent (1082 frames, 21 tool calls, 0 errors), memory Q ok (opencode_go/deepseek-v4.1-flash, 26.4 s model); R1 raw-markup = none in 13 checked turns, status-beat cadence bounded (progress on = 5 distinct beats)
- [x] **T9 Regression** — targeted pytest **496 passed / 8 skipped** (chat streaming/tools/SSE/lifecycle/layer/orchestrator/context long/persistence/rails/runtime/providers/QA features/UI/suggestions/player/discovery/library) + `test_api_client` 17 passed after regenerating the typed client (ruff must be on PATH for the generator); `ruff check` clean, `node --check chat.js` clean
- [~] **T10 Deploy & verify** — `spotrecap.com` is now **local-only, zero AWS**: IONOS NS → Cloudflare (`clay`/`gloria`), zone rebuilt (MX/SPF/DKIM/DMARC/autodiscover recreated + tunnel CNAMEs for @ and www), `cloudflared` tunnel `spotrecap-local` (systemd --user `spotrecap-cloudflared.service`) → WSL `:8770` (`spotrecap-local.service`); verified `/health` `/` `/chat` 200 and a live SSE chat turn through the tunnel. Old EC2 relay tunnels (`spotrecap-tunnel.service` user + system, `spotrecap-cloud-tunnel.service`) disabled. Pending: `.cloud` deploy of this branch (needs commit+push), README/ROADMAP refresh, EC2 instance decommission decision, optional Cloudflare Access wall in front of the app.

## Baseline capture — `scripts/qa_chat_live.py` (2026-12-15, 07:16–07:46 UTC)

Full tables and evidence: `docs/qa-chat-live-2026-12-15.md`.

- Simple (`How many plays do I have in total?`, 3 runs): local p50 **14.77 s** / p95 **32.34 s**; spotrecap.com p50 **8.82 s** / p95 **15.01 s**; spotrecap.cloud p50 **17.99 s** / p95 **19.89 s**. One `text` frame per turn on local/com (no token streaming at baseline).
- Complex (`Compare my top 5 artists in 2022 vs 2025 and build a 10-track playlist…`): local **54.6 s**, 11 tool calls; spotrecap.com **46.2 s**, 7 tool calls (answer leaked raw `<｜DSML｜` create_playlist markup); spotrecap.cloud **88.7 s**, 11 tool calls.
- Long-context (12 turns, one session): local 12/12 coherent (362.4 s total, follow-ups `and what about 2019?` and `repeat the first thing you told me` both answered); spotrecap.com 12/12 coherent; spotrecap.cloud 11/12 (turn 1 dropped with `RemoteProtocolError: incomplete chunked read`, 0 events).
- Memory question: local **61.6 s** (7 tool calls), spotrecap.com **26.0 s**, spotrecap.cloud **44.5 s**.
- Error path: `provider=litellm, model=gemini-fast` works on all three bases (4.39 s local; `meta.model=gemini-fast`, `meta.provider=litellm`). `show_sql=true` on the simple analytics question returns **no `sql` frame** on any base (`sql_events=0`; intent routes to the analytics handler, not `QUERY_DB`).
- **R1 regression (raw tool-call markup in answers)**: FAIL on local (`long t6` leaked `<｜DSML｜ invoke name="query_database_sql">`) and spotrecap.com (complex + `long t5`); cloud clean in 19/19 checked turns.
- **R2 (playlist partial failure)**: local complex claims playlist and admits `429 QUOTA_EXCEEDED` / `added_count: 0`; cloud complex admits "blocked by Spotify rate limit". No turn claimed success without admitting the failure.
- **Status-beat cadence**: local worst 28 status frames with **24× identical** `Almost there — composing the answer…` (`long t5`; complex 17×); spotrecap.com worst 27 frames with **23× identical** (`long t4`; complex 13×); cloud emitted 0 status frames.
- Post-baseline: :8765 re-check at ~07:55 UTC streamed 31 `text` frames for the simple question — a newer build is now live locally, so the numbers above are the pre-change baseline.
