# Origin comparison — spotrecap.com vs spotrecap.cloud (2026-12-15)

Tool: `scripts/qa_compare_origins.py` · raw output: `audit/harness/compare-origins.txt`

Both origins run the same code (`version 0.2.0`, same templates/JS/CSS, chat streaming,
auto-rotating suggestions, Library pagination, Discover Liked rail, 7/7 LLM rails ok,
`opencode_go/deepseek-v4.1-flash`). Differences are deployment topology, stored theme and
per-host data state:

| Aspect | spotrecap.com | spotrecap.cloud |
|---|---|---|
| Routing | WSL `:8765` → reverse SSH tunnel → EC2 relay `52.23.169.220` → nginx | onecom VPS Traefik → `:8770` → `systemd --user spotify-ai.service` |
| Typical route latency | `/` 2.2s, `/chat` 1.0s, `/memory` 1.8s | `/` 0.7s, `/chat` 0.5s, `/memory` 0.8s |
| LLM rail probe latency | ~450–2435 ms | ~190–385 ms |
| Rendered default theme | `light` (stored profile preference) | `auto` (follows viewer) |
| Memories | 294 | 230 |
| Hindsight corpus | 1,344 bank memories · 442 docs · 664 observations | 435 bank memories · 175 docs · 176 observations |
| 9Router catalog | 46 models | 103 models |
| Spotify / playback | same account (`willexmen`, premium), same devices | same |
| Data totals | 272,542 plays · 8,408.71h · 54,436 tracks | same (avg_daily_plays 73.9 vs 74.26) |

**Verdict:** `spotrecap.cloud` is the more advanced/production-grade and faster deployment
(direct VPS, no legacy WSL/EC2 relay); `spotrecap.com` holds the richer local Hindsight/memory
corpus. Feature/code complexity is identical after this pass. To make them look identical, sync
the stored theme preference and align/merge the Hindsight bank data.
