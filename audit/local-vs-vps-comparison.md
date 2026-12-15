# Local SpotRecap vs. AWS VPS (`13.61.87.11`) — Comparison, Review & Upgrade Plan

**Date:** 2026-12-15  
**Local App (Updated):** `https://spotrecap.com` (WSL2 `127.0.0.1:8765`, branch `feat/chatbox-hindsight-spotify-control`)  
**AWS VPS (Outdated):** `ec2-user@13.61.87.11` (`/opt/spotify-ai`, `https://13-61-87-11.sslip.io` / `spotrecap.cloud`, deployed snapshot from `2026-12-15 02:20–04:05 UTC`)

---

## 1. Side-by-Side Feature & Architecture Comparison

| Capability | Local (`spotrecap.com`, `:8765`) | AWS VPS (`13.61.87.11`, `/opt/spotify-ai`) | Delta |
| :--- | :---: | :---: | :--- |
| **Database Migrations** | Through `024_hindsight_memory_sync.sql` (+ rollback) | Stops at `023_spotify_account.sql` | VPS missing `lifecycle.hindsight_sync_state` + legacy memory backfill |
| **Hindsight 768-dim Vector & Sentiment Coverage** | **274 / 274** (100% embedded & scored, 0 nulls) | Legacy rows unbackfilled (no `024` migration) | Semantic recall misses ~46% of older memories on VPS |
| **Chatbox Model & Reasoning Controls** | Inline **Provider + Primary Model + 2nd Fallback Model + Reasoning** on Desktop & Mobile + searchable modal | Single static bar, no 2nd fallback model, no modal reasoning | Local adds dual-model auto-retry & full mobile/desktop parity |
| **Full Spotify Control in Chat** | 13 playback actions (`seek`, `shuffle`, `repeat`, `devices`, etc.) + playlist `remove_tracks`/`reorder_tracks` + inline `.chat-spotify-card` + recovery buttons | Basic `play`/`pause`/`next`/`previous`/`queue`/`transfer`/`volume` only; no inline confirmation/recovery cards | Local closes all Spotify playback/playlist & error-recovery gaps |
| **Cross-App Chat Orchestration** | `orchestrate_app` tool + `.chat-app-action-card` | Absent (`0` occurrences) | Local can navigate routes, tune `/recommend`, switch themes from chat |
| **Hindsight Memory Inspector** | 3-mode (`Vault CRUD + Merge`, `Live Log`, 60fps `Visual Graph`) | Flat list only; no merge endpoint, no live log, no visual graph | Major UX & observability upgrade on Local |
| **Dynamic Context Suggestions** | Pinned live `now_playing` (`active_track` / `active_device`) on welcome + follow-ups | Static/history-only; ignores active Spotify track/device | Local refreshes contextually around live playback |
| **Long-Conversation Resilience** | 25-turn rolling compaction (`get_compacted_context`) + context % telemetry | Unbounded sliding window | Prevents token-limit crashes on long sessions |
| **Multi-LLM Providers** | Includes `anthropic`, `xai`, `openrouter` + local rails (`litellm`, `opencode_go`, `9router`, `agy`, `hermes`, `google`, `deepseek`) | Missing `anthropic`, `xai`, `openrouter` | Expanded multi-provider gateway on Local |
| **Insights & Discovery** | `Taste Drift Explorer`, 42-cell Heatmap, 5-axis Radar, Drill-Down Sheet, Smart Vibe Presets, `/recommend` history fallback | Missing all interactive chart suites & Vibe Presets | Local transforms Insights & Discover into interactive analytics |
| **Backend Latency & Chrome Hygiene** | Per-app TTL cache on `/player/state` (5s) & `/saved` (30s), Appwrite 402 180s cooldown, Developer Mode (`Ctrl+Shift+D`) gating | No Appwrite 402 cooldown, no `/saved` cache, dev banners exposed | Eliminates 402 stalls & 6× duplicate `/saved` storms |

---

## 2. Quantitative Scorecard (0.0 – 10.0)

| Dimension | Weight | Local (`spotrecap.com`) | AWS VPS (`13.61.87.11`) |
| :--- | :---: | :---: | :---: |
| **Visual Polish & Mobile (`380×844`) PWA UX** | 25% | **9.3 / 10** | **6.8 / 10** |
| **Chatbox, Multi-LLM & Dual-Model Resilience** | 25% | **9.4 / 10** | **6.2 / 10** |
| **Full Spotify Control & Inline Cards** | 20% | **9.2 / 10** | **6.0 / 10** |
| **Hindsight Migrations, Recall & Visual Graph** | 15% | **9.3 / 10** | **6.5 / 10** |
| **Insights, Discovery & Backend Performance** | 15% | **9.1 / 10** | **6.4 / 10** |
| **Weighted Total** | **100%** | **9.28 / 10** | **6.40 / 10** |

**Delta:** **+2.88 points** in favor of the updated Local SpotRecap build.

---

## 3. Prioritized Next Upgrades (What to Do Next)

1. **P0 — Deploy Local Overhaul to AWS VPS (`13.61.87.11`):**
   - Sync `feat/chatbox-hindsight-spotify-control` (or merged `main`/`master`) to `/opt/spotify-ai` on `13.61.87.11`, convert `/opt/spotify-ai` to a tracked git checkout so future deploys are a single `git pull`, run `python scripts/apply_migrations.py` (applying `024_hindsight_memory_sync.sql`), run the 768-dim vector + sentiment backfill against RDS, and `sudo systemctl restart spotify-ai`.
2. **P1 — Fix Appwrite Broker Billing / Move Token Refresh Fully Local:**
   - The Appwrite broker (`fra.cloud.appwrite.io`) currently returns `HTTP 402 Payment Required`; while the 180s cooldown mitigates latency, retiring the Appwrite dependency in favor of direct PKCE refresh in PostgreSQL (`spotify_tokens`) will remove the warning permanently.
3. **P1 — Wire Dual-Model Side-by-Side Compare Mode (Optional Toggle):**
   - Today the 2nd Model acts as an automatic failover retry; adding an optional `"Compare side-by-side"` toggle lets users run Primary + 2nd Model in parallel and compare answers on complex music-discovery prompts.
4. **P2 — CI/CD Auto-Deploy & Golden Schema Hash Refresh:**
   - Update `migrations/expected_schema.json` / `expected_schema_hash.txt` via `scripts/apply_migrations.py --record-hash` once `023` + `024` are reconciled across both local and AWS RDS, and add a GitHub Actions workflow to run `pytest` + Playwright smoke checks on every push.
