# Spotify AI Analytics — Backlog Stabilization

## Context

Personal music analytics project. RDS PostgreSQL is canonical data home — used both locally and directly from AWS. Data ends March 2026 (current July 2026). All 125 tests pass. Core surfaces (web dashboard, CLI, chat SSE, analytics API) verified functional.

## Priorities (ordered)

### 1. Module-level singleton cleanup

**Problem:** `ai/routes.py` has 8 module-level `_xxx: X | None = None` globals (`_llm`, `_engine`, `_recommender`, `_conversation`, `_router`, `_memory_store`, `_memory_extractor`, `_memory_injector`), lazily initialized on first request. This leaks state across requests and prevents proper lifecycle management.

**Approach:** Move all AI service singletons into a `ChatState` dataclass on FastAPI `app.state`, initialized in the `_lifespan` handler. The router accesses them via `request.app.state.chat_state`. This is the standard FastAPI pattern.

**Files:** `src/spotify_ai/api/main.py` + `src/spotify_ai/ai/routes.py`

### 2. Fix show_sql double-render

**Problem (PROGRESS.md #3):** When `show_sql=True`, the chat handler calls `engine.ask()` twice — once in the SQL handler (`router.route`) which returns both SQL and answer, and a second time in `generate_response` which runs another full `ask()` pipeline. The second call replaces the first answer, wasting tokens.

**Approach:** The `HandlerResult` from `router.route()` already includes SQL and answer text. The `generate_response` method should use that stored answer instead of re-asking the LLM. Fix is in the route handler: return the stored answer when the intent already produced one.

**Files:** `src/spotify_ai/ai/routes.py` + maybe `src/spotify_ai/ai/router.py`

### 3. Enrichment pipeline API endpoint + web trigger

**Problem:** The enrichment pipeline (`EnrichmentPipeline` in `enrichment/pipeline.py`) exists with lyrics (Genius API + Claude sentiment) and cultural (NewsAPI) enrichment, plus a CLI command (`spotify-ai enrich`), but there's no web UI trigger or API endpoint.

**Approach:** Add `POST /api/enrich` endpoint that runs the enrichment pipeline asynchronously (returns job ID, runs in background thread). Add a button + status card to the web dashboard. Update `.env.example` with required keys.

**Files:** `src/spotify_ai/api/enrich_routes.py` (new), `src/spotify_ai/web/templates/dashboard.html` (modify), `src/spotify_ai/web/routes.py` (optional), `.env.example`

### 4. S3 backup / export integration

**Approach:** Add `spotify_ai/cloud/s3.py` with an `S3Client` class for data export + backup. CLI subcommand `spotify-ai cloud export` for manual export. `.env` config for S3 bucket/region. Exports analytics data as JSON/CSV.

**Files:** `src/spotify_ai/cloud/__init__.py` (new), `src/spotify_ai/cloud/s3.py` (new), `src/spotify_ai/cli/main.py` (modify), `.env.example`

### 5. Bedrock quotas + non-Claude fallback

**Problem:** `bedrock_model_id` is empty in `.env`. The `LLMClient` has a Bedrock transport via Converse API but no fallback chain and no non-Claude model fallback.

**Approach:** Configure Bedrock model ID. Add fallback chain: proxy → bedrock (claude) → bedrock (non-claude: amazon.nova-lite or amazon.titan). Non-claude fallback uses Amazon Nova models available in Bedrock. Add `bedrock_fallback_model_id` setting.

**Files:** `src/spotify_ai/config/settings.py`, `src/spotify_ai/ai/client.py`, `.env.example`

### 6. Data freshness / Spotify re-import script

**Problem:** No mechanism exists to import new Spotify extended streaming history data. The data ends March 2026.

**Approach:** This is primarily a CLI tool to import Spotify's "Extended Streaming History" JSON files (downloaded from Spotify account settings). Add `spotify-ai data import <file.json>` that reads the JSON and inserts into `listening_history`. Handles dedup by ts+track_id. This is a standalone utility that runs when the user gets new data from Spotify — not a scheduled task.

**Files:** `src/spotify_ai/db/importer.py` (new), `src/spotify_ai/cli/main.py` (modify), `tests/test_importer.py` (new)

## Execution order

1. Module-level singleton cleanup (pre-requisite)
2. show_sql double-render fix
3. Enrichment API + web trigger
4. S3 backup/export
5. Bedrock fallback configuration
6. Data import CLI

Tests are updated alongside each change. `PROGRESS.md` updated at the end.
