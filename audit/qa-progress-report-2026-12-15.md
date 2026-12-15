# QA Progress Report — Harness-Driven Audit & Upgrade (2026-12-15)

Status: **complete for this pass**; critic gate pending/final verification in progress.
Scope: every user-facing route, interactive control sweep, live chat SSE, memory/Hindsight,
suggestions, Library, mobile 390×844 + desktop 1440×900, plus both remote origins.

## Harness built

- `scripts/qa_harness.py` — Playwright crawl of 26 routes per viewport: console/page/HTTP errors,
  failed requests, horizontal overflow, small inputs/touch targets, control inventory, JSON report.
- `scripts/qa_flows.py` — live mobile+desktop flows: welcome chips, refresh rotation, 16 s
  auto-rotate, live chat turn + follow-ups, follow-up refresh, memory add/category, chat Hindsight
  graph, `/memory?view=insights` graph, Discover liked rail, global chat sheet, Library pagination.
- `scripts/qa_interactions.py` — clicks every safe tab/disclosure/period control across 20 routes,
  quiz advance, Library search→playlist detail, lyrics mode toggle, recommend sliders, memory tabs.
- `scripts/qa_live.py` — LLM rail health, suggestions JSON, streaming chat SSE (with timings/beats),
  generic GET probe. `scripts/qa_cleanup.py` removes synthetic/stale/duplicate QA memories via API.

## Baseline findings → fixes shipped

| Area | Before | After |
|---|---|---|
| Chat time-to-answer | 12.6–13.5 s silence; 14.8 s total; no streaming | progress beats at ~2.5 s, first token ~7.3–8.1 s, incremental token events, total ~11.8 s |
| Chat memory write-back | awaited LLM extraction (~5 s) before `done` | 1.5 s grace then background extraction |
| LLM rails | 1/7 unreachable (google "no endpoint configured"); 401 rails retried on every call | 7/7 ok; 60 s auth / 20 s transient cooldown; 35 s per-attempt timeout; streaming cooldown honoured |
| Suggestions | fixed top stats, no auto-refresh, vanished after first turn on sheet; stale memory chip | always-on rail + sheet restored, refresh changes set, 16 s auto-rotate, 6 feature chips + memory/context/player signals, stale/duplicate filtering |
| Memory add/delete/edit | wrong field (`memory_type`), silently ignored category; sheet Edit no-op | category honoured; Delete confirms; sheet Edit edits inline via PATCH |
| `/memory` graph | not verified | 270 nodes · 90 insights · 170 links rendered |
| `/library` | 2,005,652 B, 1,113 cards, 4,521 controls | 189,276 B, 60 cards/page, pager (19 pages), all filters preserved |
| Touch targets (mobile) | insights 40, year 40, discover 1, jobs 1, track 2 | insights 5 (SVG radar dots only), year 0 (min-width), discover 0, jobs 0, track 0 |
| Rate limiting | 429 during normal multi-page exploration | analytics 300/min, enrichment 30, chat 60; 20-route interaction sweep 0 errors |
| QA memory pollution | 338 memories incl. synthetic/stale/duplicate | 132 removed; suggestion rail clean |

## Verification results

- `scripts/qa_flows.py` mobile + desktop: **all checks PASS** (no console/page/failed requests).
- `scripts/qa_interactions.py`: **20/20 routes PASS**; quiz advances; playlist detail `/playlist/472`
  loads; lyrics mode toggles; Library search returns 17 rock playlists; recommend has 6 sliders.
- Targeted pytest (15 modules incl. chat suggestions/UI/streaming/token-streaming/runtime LLM/agent
  router/context/long context/library grid/SSE): **248+ passed, skips only for missing live-data
  fixtures; ruff clean; `node --check chat.js` clean**.
- `scripts/qa_api_probe.py`: all claimed JSON surfaces 200 (after rate-limit headroom), median ms.

## Public instances

- `spotrecap.com` → EC2 relay → local `:8765`; `spotrecap.cloud` → onecom VPS `:8770`
  (`systemd --user spotify-ai.service`). Both were serving pre-pass code before deployment; this
  pass syncs both and re-verifies Library pagination, chat suggestions/streaming, Discover liked
  rail, and 7/7 LLM rail health on each origin.
- Side-by-side live comparison (data/theme/topology): `audit/origin-comparison-2026-12-15.md`
  (reproducible with `scripts/qa_compare_origins.py`). Same code on both; `.cloud` is the faster
  direct VPS deployment, `.com` retains richer Hindsight/memory data and its own stored theme.
- Final state: committed to `master` and pushed to `origin/master`; onecom VPS fast-forwarded to
  the same commit and service restarted, with both domains re-verified (Library 60 cards/page,
  chat streaming + auto-suggestions, Discover Liked rail, 7/7 rail health).
