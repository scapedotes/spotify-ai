# AGENTS.md · CLAUDE.md · GEMINI.md

> Keep `AGENTS.md`, `CLAUDE.md` and `GEMINI.md` byte-identical — one rulebook, three
> filenames, so Claude Code and Gemini (Gemini CLI + Gemini Code Assist) read the same rules.


## ⚡ Quick Start (read this first, skip the rest if context is tight)

```bash
# Install / sync deps
uv sync

# Format + lint (ALWAYS before finishing any session)
uv run ruff format && uv run ruff check --fix

# Run tests
uv run pytest -v --tb=short

# Start dev server
uv run uvicorn spotify_ai.api.main:create_app --factory --host 0.0.0.0 --port 8765
```

**Work queue**: GitHub issues, PRs, and checks are the authority for active work — see [tracker #58](https://github.com/phoenixclever69550/spotify-ai/issues/58) and `ROADMAP.md`. Task Master is an optional local mirror only:

```bash
# Optional local mirror (not authoritative)
task-master list          # see all tasks
task-master next          # what to do next
task-master show <id>     # full task details
task-master set-status --id=<id> --status=done
```

At claim, scope change, blockage, review and merge, record owner, UTC timestamp, base/head SHA, owned paths, blocker, next action, checks and merge evidence in the work issue.

---

## Project Overview

**Spotify AI Analytics** — AI-powered personal Spotify analytics platform with natural-language querying of listening history, hybrid pgvector + LLM recommendations, RAG memory, autonomous playlist curation, and external cultural discovery.

**Stack**: Python 3.14 · FastAPI · PostgreSQL (pgvector) · SQLAlchemy 2.0 · HTMX · Cloud-agnostic (AWS/Oracle/Azure/GCP/Alibaba) · LiteLLM proxy + 5 cloud LLM backends · Hypothesis property-based testing.

---

## Architecture Map

```
src/spotify_ai/
├── ai/                 # LLM client, intent classifier, router, 13 handlers, SSE
│   ├── abstract/       # Cloud-agnostic LLM interfaces + 5 implementations (Bedrock, OCI GenAI, Azure OpenAI, Vertex AI, Tongyi)
│   ├── handlers/       # One class per intent (HandlerBase ABC → execute())
│   └── memory/         # pgvector RAG: store, extractor, injector, scorer
├── analytics/          # AnalyticsService + Pydantic schemas
├── api/                # FastAPI app factory, REST + SSE + enrichment + Spotify OAuth routes
├── cli/                # CLI subcommands: analytics, query, import, enrich, cloud
├── cloud/              # Cloud storage client + abstract layer
│   └── abstract/       # Cloud-agnostic storage interfaces + 5 implementations (S3, OSS, Blob, GCS, Object Storage)
├── config/             # Pydantic Settings (env-driven, cloud-provider-agnostic)
├── db/                 # 14 ORM models, session.py, 24 queries, importer
│   └── abstract/       # Cloud-agnostic DB interfaces + 5 implementations (RDS, Oracle, PolarDB, Azure PG, Cloud SQL)
├── enrichment/         # 5-stage pipeline: lyrics, cultural, vibe, stats, sentiment
│   └── scrapers/       # Pitchfork RSS, Podcast RSS, Trap Radio HTML
└── web/                # Jinja2 templates (dashboard, chat, insights) + CSS/JS
```

**Request flow**: Client → FastAPI → AnalyticsService / AI Router → DB / LLM → Pydantic / SSE  
**AI flow**: `POST /api/chat/query` → IntentClassifier → Router → Handler.execute() → SSE stream → MemoryExtractor

---

## ENFORCED RULES (PRISM monitors these)

### ❌ NEVER do this
- `python` or `pytest` — always use `uv run python` / `uv run pytest`
- `from __future__ import annotations` — native 3.14 lazy annotations are the standard
- `# type: ignore` — fix the underlying type issue instead
- Raw connection management — all DB access via `session.py`
- Committing without running `uv run ruff format && uv run ruff check --fix`
- Local imports or `TYPE_CHECKING` guards — move shared types to a neutral module if there's a cycle

### ✅ ALWAYS do this
- `uv run <command>` for all Python execution
- All type hints on every function/method
- Write tests alongside implementation (not after)
- Use `AsyncMock` for async, `MagicMock` for sync, `httpx.MockTransport` for HTTP
- Run full CI before ending a session: `uv run ruff format --check && uv run ruff check && uv run pytest -v --tb=short`
- Commit message footer for AI-assisted work: `Co-Authored-By: Claude <noreply@anthropic.com>`

---

## Coding Conventions

### Style
- Write the simplest code possible. Minimal, modular.
- Prefer composition over inheritance.
- List/dict accumulation over `+=` string concat in loops.
- Cache env vars at init, not per-call.
- Prefer direct SQL (TextClause) and server-rendered HTML over heavy ORM magic or SPAs.

### Imports
- Top-level only. No `TYPE_CHECKING`, no local imports.
- Cycle? Move shared types to a neutral module.

---

## LLM / Proxy Config

| Role | Provider | Endpoint |
|------|----------|---------|
| Primary | LiteLLM proxy (local) | `http://localhost:4000/v1` |
| Cloud LLM (any) | Bedrock / OCI GenAI / Azure OpenAI / Vertex AI / Tongyi | Per-provider via `get_llm_config()` |

LLM fallback chain: `proxy → Bedrock Claude → Bedrock Nova Lite`  
All LLM calls go through `LLMClient` in `src/spotify_ai/ai/client.py` — never call the LLM directly.  
Set `LLM_PROVIDER` in `.env` to switch between 6 providers without code changes.

---

## Key Files (quick reference)

| Area | File |
|------|------|
| App factory | `src/spotify_ai/api/main.py` |
| LLM client | `src/spotify_ai/ai/client.py` |
| LLM abstraction (factory, interfaces, 5 providers) | `src/spotify_ai/ai/abstract/` |
| Intent classifier | `src/spotify_ai/ai/intent_classifier.py` |
| Router | `src/spotify_ai/ai/router.py` |
| DB abstraction (factory, interfaces, 5 providers) | `src/spotify_ai/db/abstract/` |
| DB session | `src/spotify_ai/db/session.py` |
| 24 query functions | `src/spotify_ai/db/queries.py` |
| Cloud storage abstraction (factory, interfaces, 5 providers) | `src/spotify_ai/cloud/abstract/` |
| Cloud storage client | `src/spotify_ai/cloud/s3.py` |
| Enrichment pipeline | `src/spotify_ai/enrichment/pipeline.py` |
| Spotify OAuth (PKCE) | `src/spotify_ai/api/spotify_routes.py` |
| Spotify OAuth tests | `tests/test_spotify_oauth.py` |
| Settings (cloud-agnostic, 30+ env field) | `src/spotify_ai/config/settings.py` |

---

## Common Workflows

### Add a new query
1. `db/queries.py` → function returning `TextClause` with bind params
2. Migration in `migrations/` if new table/column
3. `analytics/service.py` → new method on `AnalyticsService`
4. `analytics/schemas.py` → Pydantic model if new shape
5. `api/analytics_routes.py` → REST endpoint
6. `cli/main.py` → CLI subcommand
7. `tests/test_queries_property.py` → Hypothesis property test
8. Integration test in relevant test file

### Add a new handler / intent
1. `ai/handlers/__init__.py` → add to `Intent` enum
2. `ai/handlers/your_handler.py` → extend `HandlerBase`, implement `execute(params) → HandlerResult`
3. `ai/intent_classifier.py` → add keyword pattern to `_KEYWORD_PATTERNS`
4. `ai/router.py` → register in `_INTENT_TO_HANDLER`
5. `tests/test_handlers.py` → 2 tests minimum (execute + routing)
6. `tests/test_intent_classifier.py` → classification tests

### Add a new scraper
1. `enrichment/scrapers/your_scraper.py` → extend `BaseScraper`, implement `run(session, limit) → ScraperResult`
2. Register in `ScraperService`
3. `tests/test_scrapers_your.py` → follow existing scraper test patterns

---

## Testing Guide

```bash
uv run pytest -v --tb=short                                    # all tests
uv run pytest -v --tb=short tests/test_handlers.py            # handlers only
uv run pytest -v --tb=short -k "test_memory"                  # filter by name
uv run pytest -v --tb=short tests/test_queries_property.py    # Hypothesis
uv run pytest -v --tb=short smoke/ -m live                    # live smoke (needs real DB)
```

### Patterns
- **Async tests**: `asyncio.run()` inside sync test methods (NOT `@pytest.mark.asyncio`).  
  Exception: scraper tests → `@pytest.mark.anyio`; smoke tests → `@pytest.mark.asyncio`
- **No `conftest.py`** — fixtures defined per-file or per-class
- **Hypothesis**: `@given` + custom strategies, `max_examples=50`, validate `TextClause` type + SQL keywords without DB execution
- **DB row mocks**: `_mock_row(data)` with `._asdict()` (pipeline tests), or `row._mapping = {...}` (memory/tolerance tests)

**Test coverage**: ~1,111 tests across 73 files. Run all before every commit.

---

## Important Constraints

- **Data ends March 2026** — use `--period 365` or explicit date ranges; relative short periods return empty
- **Web search is simulated** — `WebSearchHandler` uses LLM knowledge only, no real HTTP fetch
- **Lyrics come from LRCLIB (F-4)** — key-less, but its terms require a descriptive `User-Agent` on every request and honouring `Retry-After` on a 429; the Genius scraper and its `data-lyrics-container` regex were retired by F-4
- **Vector dims are hardcoded** — `feature_vector`=12d, `semantic_vibe_vector`=128d, `memory_vector`=256d; changing requires model + query + service updates
- **Migration semicolon split** — multi-statement functions must use `$$` dollar-quoting
- **Spotify OAuth (PKCE)** — `/api/spotify/*` routes implement PKCE OAuth flow; requires `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET`, `SPOTIFY_REDIRECT_URI` in env
- **Spotify OAuth broker** — `https://auth.lunaclone.me` (Appwrite Function `spotify-oauth`, project `69e55525003b3a548682`, DB `lunaclone`) owns the Spotify credentials and the registered redirect URI `https://auth.lunaclone.me/callback`. Set `SPOTIFY_BROKER_URL` + `APPWRITE_*` to read tokens from it via `GET /api/spotify/connect`; leaving `SPOTIFY_BROKER_URL` empty falls back to the in-app PKCE flow
- **API otherwise open** — Non-Spotify endpoints are `CORS: *` with no auth. Personal tool — don't expose publicly.
- **Enrichment keys optional** — `NEWSAPI_API_KEY` missing → graceful degradation (lyrics need no key at all)

---

## Environment Variables

| Variable | Purpose |
|----------|---------|
| `CLOUD_PROVIDER` | Active cloud: `aws` / `oracle` / `alibaba` / `azure` / `google` |
| `RDS_HOST`, `RDS_USER`, `RDS_PASSWORD`, `RDS_DB` | Database (when CLOUD_PROVIDER=aws) |
| `ORACLE_HOST`, `ORACLE_USER`, `ORACLE_SERVICE_NAME` | Oracle DB (when CLOUD_PROVIDER=oracle) |
| `PROXY_ENDPOINT`, `PROXY_TOKEN`, `PROXY_MODEL` | LLM proxy (required for AI features) |
| `LLM_PROVIDER` | LLM to use: `proxy` / `bedrock` / `oracle_genai` / `alibaba_tongyi` / `azure_openai` / `google_vertexai` |
| `OPENAI_API_KEY`, `OPENAI_BASE_URL` | LiteLLM proxy auth |
| `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET`, `SPOTIFY_REDIRECT_URI` | Spotify OAuth (required for /api/spotify endpoints) |
| `NEWSAPI_API_KEY` | Cultural enrichment (optional) |
| `LYRICS_USER_AGENT` | Client identity LRCLIB's terms require on every lyrics request (has a default) |
| `S3_BUCKET` | Cloud export via S3 (optional) |
| `ORACLE_NAMESPACE`, `ORACLE_BUCKET` | Cloud export via Oracle Object Storage (optional) |
| `CLOUD_STORAGE_PROVIDER` | Override storage provider (defaults to CLOUD_PROVIDER) |

```bash
# Setup
uv sync && cp .env.example .env  # then fill in your provider's values
```

---

## Git Workflow

- Branch from `master` for all changes
- `uv run ruff format && uv run ruff check --fix && uv run pytest -v --tb=short` before every commit
- Commit messages: concise + descriptive. AI-assisted: add `Co-Authored-By: Claude <noreply@anthropic.com>`
- No direct pushes to `master` — feature branches only
- One logical change per commit

---

## Strategic Direction

**Chatbot & UI working product is the current focus.** The cloud-provider-agnostic infrastructure (Database, LLM, Cloud Storage) with 5 provider implementations each is complete and stable. Effort is now directed at delivering a polished end-user experience through the chatbot interface, dashboard, memory browser, and recommendations pages.

**Current work units (in priority order):**
1. **LLM Client Verification & LiteLLM Proxy Connection** — Verify the LLM client connects to the LiteLLM proxy and Gemini 2.5 Flash responds correctly; fix any proxy or client issues.
2. **Chat UI & SSE Streaming Refinement** — Polish the chat interface: auto-scroll, streaming indicators, error states, markdown rendering, and session management.
3. **Dashboard Enhancement** — Add listening streak calendar, smooth animations on stat tiles, and auto-refresh for live data.
4. **Memory Browser Polish** — Polish the pgvector RAG memory browser page: search, filter, delete memories, and visual feedback.
5. **Recommendations Page Polish** — Polish the hybrid recommendation page: loading states, empty states, and better result cards.
6. **API Validation Script & Playwright E2E Tests** — Add a smoke-test script for all API endpoints and end-to-end browser tests with Playwright.
7. **Documentation Overhaul** — Update README, ROADMAP, ARCHITECTURE docs to reflect the current state and remove cloud-agnostic migration references.

---

## MCP Configuration

The project uses `.mcp.json` at the root for Claude Code and Codex. Start from the tracked sanitized template and fill real values only in the gitignored local copy:

```bash
cp .mcp.json.example .mcp.json
```

| Server | Purpose |
|--------|---------|
| `task-master-ai` | Task management (list, show, next, status) |
| `appwrite-api` | Appwrite Hermes project backend (database, storage) |
| `appwrite-docs` | Appwrite documentation lookup (Context7-backed) |
| `dynamic-workflow` | VPS dynamic-workflow MCP (`:4098/mcp`) |
| `hindsight` | VPS Hindsight memory MCP (`:8888/mcp/hermes/`) |
| `copilot-studio-mcp` | Microsoft Copilot Studio authoring bridge |
| `github` | GitHub Copilot MCP endpoint |

See `.mcp.json.example` for connection details. Never commit real tokens or API keys.

## Work Tracking

**GitHub issues, pull requests and checks are the authority** for what to work on; see [tracker #58](https://github.com/phoenixclever69550/spotify-ai/issues/58) and [`ROADMAP.md`](ROADMAP.md). Claim scope in the issue with owner, UTC timestamp, base/head SHA and owned paths; update at scope change, blockage, review and merge with checks and merge evidence. Task Master is an optional local mirror only.

**Import Task Master's workflow commands when the optional mirror is in use:**
@./.taskmaster/CLAUDE.md

## graphify

This project has a knowledge graph at graphify-out/ with god nodes, community structure, and cross-file relationships.

When the user types `/graphify`, use the installed graphify skill or instructions before doing anything else.

Rules:
- For codebase questions, first run `graphify query "<question>"` when graphify-out/graph.json exists. Use `graphify path "<A>" "<B>"` for relationships and `graphify explain "<concept>"` for focused concepts. These return a scoped subgraph, usually much smaller than GRAPH_REPORT.md or raw grep output.
- Dirty graphify-out/ files are expected after hooks or incremental updates; dirty graph files are not a reason to skip graphify. Only skip graphify if the task is about stale or incorrect graph output, or the user explicitly says not to use it.
- If graphify-out/wiki/index.md exists, use it for broad navigation instead of raw source browsing.
- Read graphify-out/GRAPH_REPORT.md only for broad architecture review or when query/path/explain do not surface enough context.
- After modifying code, run `graphify update .` to keep the graph current (AST-only, no API cost).
