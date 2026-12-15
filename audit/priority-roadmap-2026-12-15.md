# Prioritized Roadmap — Harness-Driven QA & Chatbox Upgrade (2026-12-15)

Live targets: local `http://127.0.0.1:8770` (systemd `spotrecap-local`, reverse tunnels),
`https://spotrecap.com` (local `:8765` via EC2 relay), `https://spotrecap.cloud` (onecom VPS
`/home/ubuntu/repos/my-repo`, systemd user `spotify-ai.service`). Harness scripts:
`scripts/qa_harness.py` (26-route crawl), `scripts/qa_flows.py` (live chat/suggestions/memory/sheet/library),
`scripts/qa_interactions.py` (tabs/controls sweep), `scripts/qa_live.py` (LLM health/chat SSE),
`scripts/qa_cleanup.py` (QA memory cleanup), plus `scripts/qa_api_probe.py` / `scripts/qa_deep_crawl.py`.

## P0 — Correctness / stability (done)

| # | Issue found live | Fix | Evidence |
|---|---|---|---|
| P0-1 | Chat stalled 12–14 s before the first answer with no visible progress; memory extraction added ~5 s *after* the answer before `done` | Progress `status` beats every 2.5 s (opt-in `progress: true` so the default SSE contract stays intent/sql/text/done), 1.5 s grace then background extraction, per-attempt 35 s timeout + 20 s transient / 60 s auth rail cooldown | `qa_live.py chat`: beats at 0.4/2.0/4.4/6.9 s, first text 8.1 s, streamed tokens, done at 11.8 s |
| P0-2 | Google rail permanently reported `unreachable — no endpoint configured` even when SDK credentials exist | Health marks SDK-backed Vertex AI as ok when credentials/project configured; tests keep all-rails-unreachable behavior for failing probes | `/api/system/llm/health` now shows 7/7 rails ok |
| P0-3 | Chat Memory tab add form sent `memory_type`/`confidence`; API expects `category` → every manual memory became `observation` | `chat-page.js` sends `category` + `session_id`; delete now confirms; sheet "Edit" pill works inline instead of doing nothing | `qa_flows.py`: memory add appears and category Preference honoured |
| P0-4 | Rapid navigation hit HTTP 429 mid-session (20 pages ≈ 60 analytics calls/min; `/memory` tabs alone fire 14 clicks) | Defaults raised: analytics 60→300/min, enrichment 10→30, chat 30→60 (settings only; tests pin their own limits) | `qa_interactions.py`: 20 routes, 0 HTTP/console errors |
| P0-5 | Stale/duplicate Hindsight memories surfaced as suggestion chips ("0 plays in last 30 days" while 23 tracks played Saturday; repeated EARTHGANG) | Suggestion loader filters contradictory activity claims + exact duplicates; QA-created pollution removed | `/api/chat/suggestions` no longer emits the contradiction; cleanup removed 132 QA/stale/duplicate rows |

## P1 — Chatbox as the powerhouse (done)

| # | Improvement | Evidence |
|---|---|---|
| P1-1 | Always-on suggestions: welcome + follow-up rail return after every turn, `New chat` restores the welcome starters, sheet no longer hides follow-ups and gets its own refresh button | `qa_flows.py` mobile/desktop: `chat_followups_visible_after_turn`, `chat_followups_refresh_changes`, `chat_sheet_followups_after_turn` PASS |
| P1-2 | Dynamic auto-rotation every 16 s while idle/visible (pauses while typing, hovering, hidden tab, or streaming) | `chat_suggestions_auto_rotate` PASS both viewports |
| P1-3 | Suggestions showcase features: 6 feature chips (Playlist Studio, recommendations, Hindsight recall, save preference, Liked Songs, insights) alongside history/memory/context/live-player chips; 3 of 4 starter slots rotate per call | Server rotation verified by tests + live chip kinds |
| P1-4 | Hindsight visual graph verified on `/memory?view=insights` (270 nodes / 90 insights / 170 links) and in chat Memory tab; Live Log captures recalled memory pills | `memory_hindsight_graph` PASS |
| P1-5 | Memory-saving flows: auto-save pill when fast, background extraction otherwise, "Pin to Memory" per answer, explicit `save_hindsight_memory` chat tool verified live ("Saved to durable memory") | Live chat turn + memory API check |

## P2 — UI bloat & touch targets (done)

| # | Improvement | Evidence |
|---|---|---|
| P2-1 | `/library` was a 2.0 MB document with 1,113 playlist cards / 4,521 controls → server-side pagination at 60/page with Previous/Next pager preserving all filters | 189 KB, 60 cards, pager "Page 1 of 19", page 2 works; controls 4521→310 |
| P2-2 | Mobile touch targets: heatmap cells 44 px, year picker/year artist links ≥44 px, Discover "Open library", Jobs "Status", lyrics mode tabs, chat telemetry/memory buttons | Mobile crawl small targets: insights 40→5 (only SVG chart dots, 12×12 decorative/role points), year 40→14→0 after min-width, discover 1→0, jobs 1→0, track 2→0 |
| P2-3 | Chat display: Focus fullscreen mode + Verbose event log + stall watchdog/jump-to-latest/streaming render (shared with parallel chatbox pass) | Mobile/desktop focus/verbose toggles PASS |

## P3 — Remaining / follow-up

- Verify both public origins (`spotrecap.com`, `spotrecap.cloud`) serve this commit after deploy and run
  smoke checks against each; keep the legacy `.com` EC2 relay and onecom VPS in sync.
- Continue reducing sequential model calls (T3/T4) and fine-grained latency p50/p95 reporting.
- Keep `qa_cleanup.py` as a post-QA hygiene step so synthetic test memories never reach Hindsight.
- Live tests `TestLiveCounts::test_each_card_has_an_ownership_and_a_real_cover` and
  `TestLiveSorts::test_recency_puts_the_dated_playlists_first` skip when the DB has no followed/dated
  playlists (data-dependent, not code failures).
