# SpotRecap Chat Orchestrator, Multi-LLM Gateway & Hindsight Graph Plan

## Architecture & Implementation Plan

### 1. Multi-Provider LLM Gateway & Reasoning Controls
- **Files:** `src/spotify_ai/ai/runtime_llm.py`
- **Changes:**
  - Expand `PROVIDERS` registry to include `anthropic` (Claude API), `xai` (Grok via `https://api.x.ai/v1`), and `openrouter` (`https://openrouter.ai/api/v1`) alongside existing `opencode_go`, `litellm`, `9router`, `agy`, `hermes`, `google`, `vertex_ai`, `openai`, `deepseek`, and `custom`.
  - Preserve full ordered fallback, prompt caching headers, and `Fast` / `Balanced` / `Deep` reasoning effort mapping (`generation_from_request`).

### 2. Long-Conversation Resilience & Context-Window Telemetry
- **Files:** `src/spotify_ai/ai/context.py`, `src/spotify_ai/ai/routes.py`, `src/spotify_ai/web/static/chat.js`, `src/spotify_ai/web/templates/chat.html`
- **Changes:**
  - Add `ConversationManager.get_compacted_context()` and `ConversationManager.context_usage()` to automatically roll older turns beyond the sliding window into a structured summary block (preserving artists, tracks, playlists, and intents across 20+ turns) without hitting token-limit crashes.
  - Emit `context_usage` (`turns`, `estimated_tokens`, `max_tokens`, `pct`, `compacted`), `memories_used` (live Hindsight retrieval log with relevance scores & timestamps), `tool_results`, and dynamic `followups` on every chat response / SSE `done` event.
  - Add a subtle live telemetry & context-window usage pill in the chat composer/header and ensure auto-scroll never fights manual scroll-up.

### 3. Full-App Orchestrator Tools, Inline Action Cards & Dynamic Suggestions
- **Files:** `src/spotify_ai/ai/agent.py`, `src/spotify_ai/ai/routes.py`, `src/spotify_ai/web/static/chat.js`, `src/spotify_ai/web/static/css/chat.css`
- **Changes:**
  - Add `orchestrate_app` tool to `TOOL_SCHEMAS` and `SpotifyAgent` enabling cross-app navigation (`/recommend`, `/memory`, `/insights`, `/library`, `/explore`, `/visualizer`, `/quiz`, `/compatibility`, `/settings`), `/recommend` Novelty/Diversity slider adjustments, Seed Track lookups, and theme/settings updates with structured validation and graceful fallbacks.
  - Render rich inline **Tool Execution Cards** (status badge, action summary, Open/Navigate/Undo buttons) and **Hindsight Citation Pills** directly inside assistant messages.
  - Generate context-aware dynamic suggestion chips after every turn based on tools executed, tracks/playlists mentioned, and Hindsight context.
  - Expand `/chat` desktop main canvas (`max-width: 1080px`) for generous orchestrator presence while maintaining zero horizontal overflow on `380×844` mobile.

### 4. Hindsight Memory: Live Retrieval Log, Full CRUD (Add/Edit/Pin/Merge/Delete) & 60fps Fluid Visual Graph
- **Files:** `src/spotify_ai/api/ui_routes.py`, `src/spotify_ai/web/static/js/hindsight-graph.js`, `src/spotify_ai/web/templates/chat.html`, `src/spotify_ai/web/static/js/chat-page.js`, `src/spotify_ai/web/templates/memory.html`, `src/spotify_ai/web/static/css/chat.css`
- **Changes:**
  - Add `POST /api/memory/merge` endpoint in `ui_routes.py` to merge 2+ memories into a single persisted memory item.
  - Upgrade `#chat-memory-panel` inside `/chat` into a 3-mode Hindsight Inspector (`Live Log` | `Memory Vault (CRUD)` | `Visual Graph`) supporting manual **Add**, **Edit**, **Pin/Unpin**, **Merge**, and **Delete** with immediate DB persistence.
  - Build a reusable 60fps HTML5 Canvas force-directed graph (`hindsight-graph.js`) with smooth spring physics, pan & zoom (mouse + touch + `+`/`-`/`Reset` buttons), cluster filter pills (`All`, `Preference`, `Observation`, `Behavioral`, `Insight`), hover/tap node inspector, and one-click **"Ask chat about this node"**. Mount in both `/chat` (Memory tab) and `/memory` (Hindsight Insights).

### 5. Exhaustive E2E Verification & Read-Only Critic Gate
- Run pytest API/unit tests (multi-provider registry, 25-turn context compaction stress test, `orchestrate_app` tool, `/api/memory/merge`).
- Run Playwright E2E suite on `380×844` (Mobile) and `1440×900` (Desktop) testing provider/model/reasoning switching, 20+ turn stress test, tool execution & inline cards, dynamic chips, Hindsight CRUD + live log + fluid graph pan/zoom/filter/ask-node, and 0 errors / 0 overflow.
- Spawn a read-only Sub-Agent Critic to grade all 6 weighted elements (0.0–10.0) and loop until **Total `>= 9.0 / 10`**, **no element `< 8.5 / 10`**, and **0 P0/P1 defects**.
