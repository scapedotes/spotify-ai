# Spotify AI Analytics — Architecture Guide

> Maintainer-oriented map of every subsystem, protocol boundary, and extension point.

## 1. System Overview

```
┌─────────────────────────────────────────────────────────────┐
│                       CLI (spotify-ai)                      │
│  query / recommend / import / enrich / cloud-export / chat  │
└──────────────────────┬──────────────────────────────────────┘
                       │
┌──────────────────────▼──────────────────────────────────────┐
│                   FastAPI Application                       │
│  ┌─────────────┐ ┌──────────┐ ┌──────────┐ ┌────────────┐ │
│  │ Analytics   │ │ Chat SSE │ │ Enrich   │ │ Web pages  │ │
│  │ REST routes │ │  stream  │ │ REST     │ │ (Jinja2)   │ │
│  └─────────────┘ └────┬─────┘ └──────────┘ └────────────┘ │
├────────────────────────┼────────────────────────────────────┤
│  ┌─────────────────────▼──────────────────────────────┐     │
│  │            AI Subsystem (intent router)             │     │
│  │  13 handlers → LLMClient → proxy → Bedrock chain   │     │
│  │  Memory: pgvector RAG (store ↔ extract ↔ inject)   │     │
│  └─────────────────────┬──────────────────────────────┘     │
├────────────────────────┼────────────────────────────────────┤
│  ┌─────────────────────▼──────────────────────────────┐     │
│  │              Enrichment Pipeline                     │     │
│  │  stats → lyrics → cultural → scrapers → vibe vectors│     │
│  └─────────────────────┬──────────────────────────────┘     │
├────────────────────────┼────────────────────────────────────┤
│  ┌─────────────────────▼──────────────────────────────┐     │
│  │      PostgreSQL 17 + pgvector 0.8.2 + S3 export    │     │
│  │  14 tables, 4 materialized views, 3 vector indexes │     │
│  └────────────────────────────────────────────────────┘     │
└─────────────────────────────────────────────────────────────┘
```

**Transport layer**: All LLM calls route through the primary proxy or fallback chain. The system now supports **6 LLM providers** via a universal abstract layer (see §8): proxy, AWS Bedrock, Oracle OCI GenAI, Azure OpenAI, Google Vertex AI, and Alibaba Tongyi Qwen. Provider selection is controlled by the `LLM_PROVIDER` env var.

## 2. Directory Layout

```
spotify-ai/
├── pyproject.toml                  # Project metadata + deps + scripts
├── .env.example                    # All 45+ env vars documented
├── main.py                         # Placeholder (CLI entry via cli/main.py)
├── docker-compose.yml              # redis + app containers
│
├── src/spotify_ai/
│   ├── __init__.py
│   │
│   ├── config/
│   │   ├── settings.py             # Pydantic BaseSettings (RDS, LLM, scrapers, APIs)
│   │
│   ├── db/
│   │   ├── models/__init__.py      # 14 SQLAlchemy ORM models (all in one file)
│   │   ├── queries.py              # 17 query functions → TextClause objects
│   │   ├── session.py              # Sync + async session factories
│   │   ├── schema_context.py       # LLM-facing schema description for SQL gen
│   │   └── importer.py             # Spotify extended history JSON → DB import
│   │
│   ├── analytics/
│   │   ├── service.py              # AnalyticsService (wraps queries.py for API)
│   │   └── schemas.py              # Pydantic response models
│   │
│   ├── ai/
│   │   ├── client.py               # LLMClient: proxy → Bedrock fallback chain
│   │   ├── intent_classifier.py    # Maps user queries to 13 intent types
│   │   ├── router.py               # IntentRouter: dispatcher + SSE streaming
│   │   ├── sql_engine.py           # NL → SQL generation + execution
│   │   ├── recommender.py          # LLM-based track recommendation
│   │   ├── context.py              # Request context assembly
│   │   ├── tolerance.py            # Dynamic tolerance ceilings
│   │   ├── embedding.py            # Sentence-transformer + async LLM embeddings
│   │   ├── routes.py               # SSE chat endpoint (FastAPI stream)
│   │   │
│   │   ├── handlers/               # 13 intent handlers (one per intent)
│   │   │   ├── __init__.py
│   │   │   ├── sql_handler.py
│   │   │   ├── search_handler.py
│   │   │   ├── recommend_handler.py
│   │   │   ├── agentic_recommender.py
│   │   │   ├── contextual_discovery_handler.py
│   │   │   ├── queue_curation_handler.py
│   │   │   ├── memory_handler.py
│   │   │   ├── nostalgia_handler.py
│   │   │   ├── lyrics_search_handler.py
│   │   │   ├── web_search_handler.py
│   │   │   ├── gap_handler.py
│   │   │   └── fallback_handler.py
│   │   │
│   │   └── memory/
│   │       ├── __init__.py
│   │       ├── store.py            # Memory insertion (semantic + sentimental)
│   │       ├── extractor.py        # Similarity search over memories
│   │       ├── injector.py         # Context window injection
│   │       └── scorer.py           # Sentiment scoring (VADER → TextBlob)
│   │
│   ├── enrichment/
│   │   ├── __init__.py
│   │   ├── pipeline.py             # 5-stage enrichment orchestrator
│   │   ├── lyrics_service.py       # Genius API → lyrics fetch
│   │   ├── cultural_service.py     # NewsAPI + Discogs cultural context
│   │   ├── vibe_vector_service.py  # LLM-generated semantic vectors
│   │   ├── track_stats_service.py  # SQL-based album completion + skip ratios
│   │   ├── sentiment_fallback.py   # VADER → TextBlob → 0.0 fallback
│   │   ├── cli.py                  # CLI enrichment commands
│   │   │
│   │   └── scrapers/
│   │       ├── __init__.py
│   │       ├── base.py             # BaseScraper ABC + ScraperResult
│   │       ├── scraper_service.py  # ScraperService orchestrator
│   │       ├── pitchfork.py        # Best New Music RSS → articles
│   │       ├── podcast_rss.py      # Multi-feed podcast scraper
│   │       └── trap_radio.py       # Trap radio station HTML scraper
│   │
│   ├── cloud/
│   │   ├── s3.py                   # S3Client for CSV/JSON export
│   │
│   ├── api/
│   │   ├── main.py                 # create_app() FastAPI factory
│   │   ├── analytics_routes.py     # /api/analytics/* endpoints
│   │   ├── enrich_routes.py        # /api/enrich/* endpoints (workshop UI)
│   │   └── ...                     # Web routes mounted separately
│   │
│   ├── web/
│   │   ├── routes.py               # Jinja2 page routes  (/ , /dashboard, /chat)
│   │   ├── templates/              # Jinja2 HTML templates
│   │   └── static/
│   │       ├── style.css           # 1490-line single-file CSS
│   │       └── chat.js             # 486-line SSE chat client
│   │
│   └── cli/
│       ├── main.py                 # spotify-ai CLI entry (typer)
│
├── tests/                          # 59 test files, 590+ tests (see §7)
│
├── smoke/
│   └── test_enrichment_live.py     # 8 live smoke tests, @pytest.mark.live
│
└── migrations/                     # 8 SQL migration files
    ├── 001_schema_expansion.sql
    ├── 001_rollback.sql
    ├── 001b_backfill_feature_vector.sql
    ├── 002_memory_freshness_index.sql
    ├── 003_enrichment_ensure_columns.sql
    ├── 004_materialized_views.sql
    ├── 005_enrichment_jobs.sql
    └── 006_memory_sentiment.sql
```

## 3. Request Flows

### 3.1 Web Page (SSR)

```
Browser                          FastAPI                      PostgreSQL
   │                                │                             │
   │  GET /dashboard                │                             │
   │──────────────────────────────▶│                             │
   │                                │                             │
   │                                │  async query (trend, top   │
   │                                │  artists, skip rate, etc.) │
   │                                │ ─────────────────────────▶│
   │                                │ ◀─────────────────────────│
   │                                │                             │
   │  HTML (Jinja2 rendered)        │                             │
   │◀──────────────────────────────│                             │
```

### 3.2 Analytics API

```
Client                           FastAPI              AnalyticsService    PostgreSQL
   │                                │                      │                  │
   │  GET /api/analytics/           │                      │                  │
   │  top-artists?days=30&limit=10  │                      │                  │
   │──────────────────────────────▶│                      │                  │
   │                                │  get_top_artists()   │                  │
   │                                │ ──────────────────▶│                  │
   │                                │                      │ async execute    │
   │                                │                      │ ─────────────▶│
   │                                │                      │ ◀─────────────│
   │                                │ ◀──────────────────│                  │
   │  JSON Response                 │                      │                  │
   │◀──────────────────────────────│                      │                  │
```

### 3.3 Chat SSE Stream

```
Client                  SSE /api/chat/stream          IntentRouter         Handler         LLMClient     LLM proxy
   │                          │                          │                   │                │              │
   │ POST ?message=...        │                          │                   │                │              │
   │ ───────────────────────▶│                          │                   │                │              │
   │                          │  classify_intent()       │                   │                │              │
   │                          │ ──────────────────────▶│                   │                │              │
   │                          │ ◀──────────────────────│                   │                │              │
   │                          │                          │                   │                │              │
   │                          │  memory.inject(recent)   │                   │                │              │
   │                          │ ──────────────────────▶│                   │                │              │
   │                          │ ◀──────────────────────│                   │                │              │
   │                          │                          │                   │                │              │
   │                          │  dispatch(intent, ctx)   │                   │                │              │
   │                          │ ──────────────────────────────────────────▶│                │              │
   │                          │                          │                   │                │              │
   │                          │                          │                   │  ask_llm()      │              │
   │                          │                          │                   │ ──────────────▶│────────────▶│
   │                          │                          │                   │ ◀──────────────│◀────────────│
   │                          │                          │                   │                │              │
   │                          │   SSE: data chunks       │                   │                │              │
   │ ◀───────────────────────│ ◀────────────────────────│ ◀───────────────│                │              │
   │                          │                          │                   │                │              │
   │  (stream ends)           │                          │                   │                │              │
   │                          │  memory.store(turn)      │                   │                │              │
   │                          │ ──────────────────────▶│                   │                │              │
   │                          │ ◀──────────────────────│                   │                │              │
   │                          │                          │                   │                │              │
   │                          │  memory.extract()        │                   │                │              │
   │                          │ ──────────────────────▶│                   │                │              │
```

**Full lifecycle**: classify → inject memories → dispatch handler → stream SSE → store turn → extract memories.

### 3.4 Enrichment Pipeline (Background Job)

```
CLI or API           EnrichmentPipeline      Stage1      Stage2      Stage3      Stage4      Stage5        DB
   │                        │               (stats)    (lyrics)   (cultural) (scrapers)  (vibe)         │
   │ POST /api/enrich/...   │                  │          │           │          │          │             │
   │ ─────────────────────▶│                  │          │           │          │          │             │
   │                        │ create job RECORD │          │           │          │          │             │
   │                        │ ────────────────────────────────────────────────────────────────────▶│
   │                        │ ◀────────────────────────────────────────────────────────────────────│
   │ job_id                 │                  │          │           │          │          │             │
   │◀──────────────────────│                  │          │           │          │          │             │
   │                        │                  │          │           │          │          │             │
   │                        │ run_in_bg()      │          │           │          │          │             │
   │                        │  │               │          │           │          │          │             │
   │                        │  ├─▶ track_stats  │          │           │          │          │             │
   │                        │  ├─▶ lyrics───────┤─────────▶│           │          │          │             │
   │                        │  ├─▶ cultural─────┤──────────┤──────────▶│          │          │             │
   │                        │  ├─▶ scrapers─────┤──────────┤───────────┤─────────▶│          │             │
   │                        │  └─▶ vibe_vectors─┤──────────┤───────────┤──────────┤─────────▶│             │
   │                        │                  │          │           │          │          │             │
   │                        │ update job COMPLETED        │           │          │          │             │
   │                        │ ────────────────────────────────────────────────────────────────────▶│
```

## 4. Database Schema

### 4.1 Tables

| Table | Purpose | Key Columns | PK / Index |
|-------|---------|-------------|------------|
| `listening_history` | Raw plays from Spotify export | `ts`, `ms_played`, `master_metadata_track_name`, `master_metadata_album_artist_name`, `master_metadata_album_album_name`, `spotify_track_uri` | PK: `(id)`; Index: `spotify_track_uri`, `ts` |
| `tracks` | Normalized track catalog | `spotify_id (uri)`, `name`, `artists`, `album`, `duration_ms`, `popularity`, `album_release_date` | PK: `spotify_id` |
| `enriched_tracks` | Enrichment results | `spotify_id`, `genre`, `lyrics`, `lyrical_sentiment_score`, `cultural_relevance_tags`, `topic_clusters`, `mood_tags`, `last_updated` | PK: `spotify_id` |
| `semantic_vibe_vectors` | LLM-generated embeddings | `track_uri`, `vibe_vector` (vector(128)), `summary`, `model_version`, `created_at` | Vector index: `vibe_vector` (hnsw, cosine) |
| `album_completion_rate` | Per-album skip/play stats | `album_uri`, `album_name`, `artist_name`, `listened_tracks`, `total_tracks`, `completion_rate` | PK: `album_uri` |
| `historical_skip_ratio` | Per-track skip behavior | `track_uri`, `track_name`, `artist_name`, `skip_ratio`, `total_plays`, `fully_played_count`, `skipped_count` | PK: `track_uri` |
| `feature_vectors` | Combined feature vectors (12d) | `track_uri`, `feature_vector` (vector(12)), `updated_at` | Vector index: `feature_vector` (hnsw, cosine) |
| `memory_entries` | Conversation memory (256d) | `id`, `key`, `content`, `sentiment_score`, `semantic_embedding` (vector(256)), `importance`, `created_at`, `last_accessed_at` | Vector index: `semantic_embedding` (hnsw, cosine); Index: `last_accessed_at` |
| `dynamic_tolerance` | Per-category listening tolerance | `category`, `baseline_count`, `current_count`, `ceiling`, `updated_at` | PK: `category` |
| `curation_queue` | Queued track recommendations | `id`, `track_uri`, `track_name`, `artist_name`, `reason`, `score`, `status`, `created_at` | Index: `status`, `score` |
| `enrichment_jobs` | Pipeline job tracking | `id (UUID)`, `mode`, `limit`, `status`, `total_tracks`, `processed_count`, `errors`, `result_summary`, `created_at`, `completed_at` | Index: `status`, `created_at` |
| `scraper_cache` | Dedup cache for scraped items | `source`, `item_id`, `title`, `url`, `summary`, `cached_at` | PK: `(source, item_id)` |
| `analytics_cache` | Materialized query cache | `cache_key`, `result_json`, `created_at` | PK: `cache_key` |
| `cloud_export_log` | S3 export tracking | `id`, `export_type`, `file_key`, `row_count`, `created_at` | — |

### 4.2 Materialized Views (4)

| View | Refresh | Purpose |
|------|---------|---------|
| `daily_listening` | Manual | Daily play count + unique artists/tracks aggregated from `listening_history` |
| `daily_skip_rate` | Manual | Daily skip ratio = `skipped / total` with FILTER clause |
| `genre_distribution` | Manual | Placeholder (WHERE FALSE) — genre data not yet populated |
| `track_stats_summary` | Manual | Per-track play count, skip ratio, first/last played from `listening_history` |

### 4.3 Vector Indexes (3)

| Index | Table | Column | Dimensions | Distance | Algorithm |
|-------|-------|--------|------------|----------|-----------|
| `vibe_vector_idx` | `semantic_vibe_vectors` | `vibe_vector` | 128 | cosine | hnsw |
| `feature_vector_idx` | `feature_vectors` | `feature_vector` | 12 | cosine | hnsw |
| `memory_embedding_idx` | `memory_entries` | `semantic_embedding` | 256 | cosine | hnsw |

### 4.4 Migrations (8 files)

| File | What it changed |
|------|----------------|
| `001_schema_expansion.sql` | Core 14-table schema, extended history import tables, vector columns |
| `001_rollback.sql` | Full rollback of 001 |
| `001b_backfill_feature_vector.sql` | Backfill `feature_vectors` from existing data |
| `002_memory_freshness_index.sql` | Add `last_accessed_at` index on `memory_entries` |
| `003_enrichment_ensure_columns.sql` | Ensure enrichment columns exist on `enriched_tracks` |
| `004_materialized_views.sql` | Create 4 materialized views for daily aggregation |
| `005_enrichment_jobs.sql` | Create `enrichment_jobs` table for job persistence |
| `006_memory_sentiment.sql` | Add `sentiment_score`, `semantic_embedding` to `memory_entries` |

### 4.5 Schema Context (LLM SQL Generation)

The `schema_context.py` module generates a human-readable description of the database schema for the LLM to use when generating SQL queries. It describes:

- All tables with their columns and types
- Foreign key relationships
- The `listening_history` table's schema (the primary query target)
- Example queries and common patterns
- Time-based query guidelines (data ends March 2026)

This context is injected into the system prompt for the `sql_handler` intent, the LLM generates SQL, and `sql_engine.py` validates and executes it against the database.

## 5. LLM Integration Pattern

### 5.1 Multi-Provider Fallback Chain

```
LLMClient.ask_llm(messages)
  │
  ├─► Proxy (local free-claude-code) — primary
  │   POST /v1/chat/completions
  │   Model: sonnet (encoded as proxy model ID)
  │   Auth: PROXY_API_KEY
  │   │
  │   ├── success → return response
  │   └── failure (timeout/HTTP error) → fallback chain
  │
  ├─► AWS Bedrock (Claude Sonnet 5) — first fallback
  │   anthropic.claude-sonnet-5-20250610
  │   Runtime: bedrock-runtime.REGION.amazonaws.com
  │   Auth: AWS credentials (boto3)
  │   │
  │   ├── success → return response
  │   └── failure → fallback
  │
  ├─► AWS Bedrock (Nova Lite) — second fallback
  │   amazon.nova-lite-v1:0
  │   Retry config: max_retries=2, backoff=exponential
  │
  └─► UniversalLLMService — third fallback (when LLM_PROVIDER is non-AWS)
      Supports 6 abstract providers via factory pattern:
      ├─► Oracle OCI GenAI (cohere.command-r-plus)
      ├─► Azure OpenAI (gpt-4o)
      ├─► Google Vertex AI (gemini-2.5-flash)
      ├─► Alibaba Tongyi Qwen (qwen-max)
      └─► AWS Bedrock (native path through abstract layer)
      Provider selection via Settings.llm_provider env var.
      Init: lazy singleton via _ensure_universal_service().
```

### 5.2 Intent Routing (13 intents)

Every user message is classified into one of these intents:

| Intent | Handler | Description |
|--------|---------|-------------|
| `sql_query` | `SQLHandler` | NL → SQL generation + execution against listening_history |
| `search` | `SearchHandler` | Track/artist search via ILIKE queries |
| `recommend` | `RecommendHandler` | Hybrid pgvector + LLM recommendations with tolerance |
| `agentic_recommend` | `AgenticRecommender` | Multi-step reasoning recommendation chain |
| `contextual_discovery` | `ContextualDiscoveryHandler` | Context-aware music discovery |
| `queue_curation` | `QueueCurationHandler` | Autonomous playlist curation with scoring |
| `memory_recall` | `MemoryHandler` | Semantic memory search + recall |
| `nostalgia` | `NostalgiaHandler` | Time-based nostalgia recommendations |
| `lyrics_search` | `LyricsSearchHandler` | Lyric text search (ILIKE on enriched_tracks) |
| `web_search` | `WebSearchHandler` | External web search via LLM |
| `gap_analysis` | `GapHandler` | Identify listening gaps/missed artists |
| `agentic_fallback` | `FallbackHandler` | General-purpose LLM fallback |
| *(implicit)* | — | Default: `agentic_fallback` |

### 5.3 Memory Lifecycle

```
User Message
     │
     ▼
MemoryInjector ─── inject recent memories into chat context
     │                  (query memory_entries by embedding similarity)
     │
     ▼
IntentRouter ───── classify → dispatch handler
     │
     ▼
Handler ────────── execute → stream response
     │
     ▼
MemoryStore ────── store turn as memory entry
     │               (embed content, compute sentiment, store in
     │                memory_entries with 256d semantic_embedding)
     │
     ▼
MemoryExtractor ─── extract salient memories for next turn
```

- **Semantic dimension**: content is embedded via sentence-transformers (256d) and stored in `memory_entries.semantic_embedding`
- **Sentiment dimension**: each memory is scored (VADER → TextBlob → 0.0) and stored in `memory_entries.sentiment_score`
- **Memory injection**: at request time, the injector performs a cosine similarity search over `memory_entries` to find relevant past memories and injects them into the LLM context window
- **Forgetting**: `last_accessed_at` tracks recency; the index enables time-based pruning

### 5.4 Embedding Service

The `embedding.py` module provides two embedding pathways:

- **Synchronous** (for bulk): `sentence-transformers/all-MiniLM-L6-v2` via `SentenceTransformer` — used for bulk vibe vector generation
- **Asynchronous** (for memory): LLM-based embeddings via `LLMClient.ask_llm()` — used for individual memory entries at runtime

## 6. Enrichment Architecture

### 6.1 Pipeline Stages

The enrichment pipeline processes tracks in 5 ordered stages, each with independent failure modes:

| Stage | Service | Source | Failure Mode | Output Fields |
|-------|---------|--------|-------------|---------------|
| 1. Stats | `TrackStatsService` | PostgreSQL (`album_completion_rate`, `historical_skip_ratio`) | SQL error → log + skip | `completion_rate`, `skip_ratio` |
| 2. Lyrics | `LyricsService` | Genius API (`GENIUS_ACCESS_TOKEN`) | API error → log + continue | `lyrics`, `lyrical_sentiment_score` |
| 3. Cultural | `CulturalService` | NewsAPI (`NEWSAPI_API_KEY`) + Discogs | API error → log + continue | `cultural_relevance_tags`, `topic_clusters`, `mood_tags` |
| 4. Scrapers | `ScraperService` | Pitchfork RSS, Podcast RSS, Trap Radio | Feed error → log + continue | Cultural context + scraper_cache entries |
| 5. Vibe Vectors | `VibeVectorService` | LLM (via `LLMClient`) + optional sentence-transformers | LLM error → log + continue | `vibe_vector` (128d), `summary`, `model_version` |

Result caching: Stage 2-5 results are stored/updated on `enriched_tracks`. Stage 1 populates dedicated tables (`album_completion_rate`, `historical_skip_ratio`). Stage 4 writes to `scraper_cache`.

### 6.2 Scraper Framework

```
BaseScraper (ABC)
  ├── name: str
  ├── fetch() → list[ScraperResult]
  ├── parse(raw: str) → list[ScraperResult]
  └── ScraperResult (dataclass): source, item_id, title, url, summary

ScraperService
  ├── run_all() → dict[str, list[ScraperResult]]
  └── get(name: str) → BaseScraper | None

Concrete scrapers:
  ├── PitchforkScraper     → RSS feed → Best New Music articles
  ├── PodcastScraper       → Multiple RSS feeds → episode metadata
  └── TrapRadioScraper     → HTML scraping → station playlist
```

### 6.3 External API Dependencies

| Service | API Key Env Var | Local Fallback | Failure Behavior |
|---------|----------------|----------------|------------------|
| Genius (lyrics) | `GENIUS_ACCESS_TOKEN` | None (API-only) | Log warning, skip stage |
| NewsAPI | `NEWSAPI_API_KEY` | None (API-only) | Log warning, skip stage |
| LLM Proxy | `PROXY_API_KEY` + `PROXY_ENDPOINT` | Bedrock fallback | Full fallback chain |
| AWS Bedrock | `AWS_ACCESS_KEY_ID` + `AWS_SECRET_ACCESS_KEY` | None | Throws after retries |
| S3 Export | Same AWS creds | Local file fallback | Log error, continue |
| Sentence Transformers | — | Local model (all-MiniLM-L6-v2) | Not a failure point |

### 6.4 Job Persistence

The `enrichment_jobs` table records every pipeline run:

- `id` (UUID) — job identifier
- `mode` — `"all"`, `"lyrics"`, `"cultural"`, `"stats"`, `"vibe"`, `"scrapers"`
- `limit` — track count
- `status` — `"pending"`, `"running"`, `"completed"`, `"failed"`
- `total_tracks`, `processed_count`, `errors` — progress tracking
- `result_summary` — JSON summary of what was enriched
- `created_at`, `completed_at` — timestamps

## 7. Testing Strategy

### 7.1 Test Inventory (590+ unit tests across 59 files)

| Test File | Category | Tests | Coverage |
|-----------|----------|-------|----------|
| `test_handlers.py` | AI handlers (unified) | ~60 | All 13 intent handlers via BaseHandlerTestMixin |
| `test_handlers_base.py` | Handler test mixin | 1 | Shared mock infrastructure for handler tests |
| `test_intent_classifier.py` | Intent classification | ~20 | All 13 intents + edge cases |
| `test_router.py` | SSE streaming router | ~15 | Dispatch, error handling, streaming |
| `test_memory_store.py` | Memory persistence | ~8 | Insert, update, embed, importance |
| `test_memory_extractor.py` | Memory retrieval | ~8 | Similarity search, filtering |
| `test_memory_injector.py` | Context injection | ~6 | Prompt assembly, dedup |
| `test_memory_sentiment_scorer.py` | Sentiment scoring | ~6 | VADER, TextBlob, edge cases |
| `test_memory_int_flow.py` | Memory integration | ~4 | End-to-end memory lifecycle |
| `test_queries_property.py` | SQL generation (Hypothesis) | 64 | 9 query functions, 64 property-based tests |
| `test_sentiment_fallback.py` | Sentiment fallback | 13 | VADER → TextBlob → 0.0 chain |
| `test_embedding.py` | Embedding service | ~10 | sync/async embeddings, fallback |
| `test_tolerance.py` | Dynamic tolerance | ~8 | Ceilings, increments, reset |
| `test_agentic_recommender.py` | Agentic recommender | ~10 | Multi-step recommendation |
| `test_enrichment_pipeline.py` | Pipeline orchestration | ~8 | Stage ordering, failure isolation |
| `test_enrichment_lyrics.py` | Lyrics fetching | ~6 | Genius API retries |
| `test_enrichment_cultural.py` | Cultural context | ~6 | NewsAPI, Discogs, mood tags |
| `test_scrapers_pitchfork.py` | Pitchfork scraper | ~6 | RSS parsing, result structure |
| `test_scrapers_podcast.py` | Podcast scraper | ~4 | Multi-feed RSS |
| `test_scrapers_trap_radio.py` | Trap radio scraper | ~4 | HTML parsing |
| `test_scrapers_service.py` | Scraper orchestrator | ~6 | Service routing, errors |
| `test_models.py` | ORM models | ~4 | Column presence, types |
| `test_routes.py` | Route contract tests | ~10 | Response shapes, status codes |
| `test_enrichment_cli.py` | CLI enrichment | ~4 | Command parsing, output |
| `test_settings_cloud.py` | Cloud-agnostic settings | 20 | Provider config, env vars, normalization |
| `test_db_abstract.py` | DB abstraction layer | 22 | Interfaces, factory, configs, service, wiring |
| `test_cloud_abstract.py` | Cloud storage abstraction | 18 | Interfaces, factory, configs, service |
| `test_ai_abstract.py` | AI/LLM abstraction | 27 | Interfaces, factory, all 5 provider impls, service |

### 7.2 Property-Based Testing (Hypothesis)

The `test_queries_property.py` file validates SQL generation invariants:

- **64 test cases** across 9 query functions
- Validates `TextClause` return type, SQL keywords (SELECT, FROM, WHERE, ORDER BY, LIMIT), and bind parameters
- Edge cases: empty queries, min/max params, placeholder WHERE FALSE, negative/zero inputs
- Settings: `max_examples=50` for general queries, `max_examples=5-10` for large-value queries

### 7.3 Live Smoke Tests (`smoke/test_enrichment_live.py`)

8 smoke tests marked `@pytest.mark.live` (excluded from regular CI):

- **Database connection**: SELECT 1, table existence checks
- **Query execution**: runs analytic queries against real RDS
- **Lyrics service**: Genius API (skips without GENIUS_ACCESS_TOKEN)
- **Cultural service**: NewsAPI (skips without NEWSAPI_API_KEY)
- **Vibe vector service**: LLM embeddings (skips without endpoint)

### 7.4 Testing Infrastructure

- **Framework**: pytest + pytest-asyncio (strict mode)
- **Mocking**: `AsyncMock`, `MagicMock`, `httpx.MockTransport` for external dependencies
- **Async fixtures**: Function-scoped engine to avoid event-loop affinity issues
- **CI exclusion**: Live tests skip with `@pytest.mark.live`; regular CI runs ~590 tests
- **CI commands**: `./scripts/ci.sh` (macOS/Linux) runs full suite: suppression grep → ruff format → ruff check → pytest

### 7.5 Known Gaps

- No integration tests for the full SSE chat flow (memory → intent → handler → stream → store)
- No load/stress tests
- Genre distribution is a placeholder (WHERE FALSE) — no tests can validate genre data
- Smoke tests require real RDS/external API credentials
- VADER deprecation warnings from vaderSentiment 3.3.2 on Python 3.14 (codecs.open())
- Cloud-agnostic abstract tests run without real provider connections — unit-tested via mocks only

## 8. Cloud Portability ✅

> **Status: COMPLETE** — All three infrastructure layers (Database, LLM, Cloud Storage) have been abstracted behind provider-agnostic interfaces. The project now supports 5 cloud providers for DB and storage, and 6 LLM providers.

### 8.1 Abstract Layer Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                    Universal Service Layer                   │
│  ┌────────────────┐ ┌────────────────┐ ┌──────────────────┐ │
│  │ UniversalDB     │ │ UniversalLLM   │ │ UniversalStorage  │ │
│  │ Service         │ │ Service        │ │ Service           │ │
│  └────────┬───────┘ └────────┬───────┘ └────────┬─────────┘ │
│           │                  │                   │            │
│  ┌────────▼───────┐ ┌───────▼───────┐ ┌────────▼─────────┐ │
│  │  Factory +     │ │  Factory +    │ │  Factory +       │ │
│  │  Abstract ABC  │ │  Abstract ABC │ │  Abstract ABC    │ │
│  └────────┬───────┘ └────────┬───────┘ └────────┬─────────┘ │
└───────────┼──────────────────┼──────────────────┼────────────┘
            │                  │                  │
   ┌────────▼──────┐  ┌───────▼───────┐  ┌───────▼──────────┐
   │ 5 DB Providers │  │ 6 LLM        │  │ 5 Storage        │
   │ per provider   │  │ Providers    │  │ Providers        │
   │ config + client│  │ per interface│  │ per interface    │
   └────────────────┘  └───────────────┘  └──────────────────┘
```

### 8.2 Provider Matrix

| Layer | AWS | Oracle OCI | Azure | GCP | Alibaba |
|-------|-----|-----------|-------|-----|---------|
| **Database** | RDS PostgreSQL | Autonomous DB (Oracle SQL) | Database for PostgreSQL | Cloud SQL | ApsaraDB RDS |
| **LLM** | Bedrock Claude/Nova | OCI GenAI (Cohere) | Azure OpenAI (GPT-4o) | Vertex AI (Gemini) | Tongyi Qwen |
| **Storage** | S3 | Object Storage | Blob Storage | Cloud Storage | OSS |

### 8.3 File Structure

```
src/spotify_ai/
├── ai/abstract/               # LLM provider abstraction
│   ├── interfaces.py          # LLMClient ABC + LLMConfig ABC
│   ├── factory.py             # LLMClientFactory (provider config + client creation)
│   ├── service.py             # UniversalLLMService (invoke, stream, invoke_with_tools)
│   ├── aws_bedrock.py         # AWS Bedrock implementation
│   ├── oracle_genai.py        # Oracle OCI GenAI implementation
│   ├── azure_openai.py        # Azure OpenAI implementation
│   ├── google_vertexai.py     # Google Vertex AI implementation
│   └── alibaba_tongyi.py      # Alibaba Tongyi Qwen implementation
├── db/abstract/               # Database provider abstraction
│   ├── interfaces.py          # DatabaseClient ABC + DatabaseConfig ABC
│   ├── factory.py             # DatabaseClientFactory
│   ├── service.py             # UniversalDatabaseService
│   ├── aws_rds.py             # AWS RDS PostgreSQL implementation
│   ├── oracle_cloud.py        # Oracle Autonomous DB implementation
│   ├── azure.py               # Azure PostgreSQL implementation
│   ├── google_cloud.py        # Google Cloud SQL implementation
│   └── alibaba_cloud.py       # Alibaba Cloud RDS implementation
└── cloud/abstract/            # Storage provider abstraction
    ├── interfaces.py          # StorageClient ABC + StorageConfig ABC
    ├── factory.py             # StorageClientFactory
    ├── service.py             # UniversalStorageService
    ├── aws_s3.py              # AWS S3 implementation
    ├── oracle_oss.py          # Oracle Object Storage implementation
    ├── azure_blob.py          # Azure Blob Storage implementation
    ├── google_gcs.py          # Google Cloud Storage implementation
    └── alibaba_oss.py         # Alibaba Cloud OSS implementation
```

### 8.4 Config & Wiring

Provider selection is driven by three env vars:

- `CLOUD_PROVIDER` — selects DB and storage provider (default: `"aws"`)
- `LLM_PROVIDER` — selects LLM provider (default: `"proxy"`)
- `CLOUD_STORAGE_PROVIDER` — selects storage provider (defaults to `CLOUD_PROVIDER`)

The `Settings` class in `config/settings.py` provides accessor methods (`get_db_config()`, `get_llm_config()`, `get_storage_config()`) that return the active config for the current provider. AWS defaults are the project baseline — other providers are configured via their own env var groups (commented out in `.env.example`).

### 8.5 Deployment

OCI Always Free deployment is the primary target per the roadmap. See `deploy/oci/README.md` for:

- Building and pushing to OCIR
- Setting up Oracle Autonomous Database
- Deploying via Container Instances (1 OCPU / 2 GB)
- Applying schema migrations
- Verification steps

### 8.3 Local Development

| Component | Local Alternative | Env Config |
|-----------|------------------|------------|
| PostgreSQL | Docker `postgres:17` + pgvector | `RDS_DSN=postgresql://...`; also supports Oracle, Azure, GCP, Alibaba via `CLOUD_PROVIDER` |
| LLM | Local proxy (free-claude-code) or any of 6 providers | `LLM_PROVIDER=proxy|bedrock|oracle_genai|azure_openai|google_vertexai|alibaba_tongyi` |
| Embeddings | sentence-transformers (local model) | Installed via `uv sync --extra ai` |
| Sentiment | VADER + TextBlob (local packages) | Part of `ai` extras |
| Scrapers | Live HTTP (no local mock needed) | Feed URLs from `settings.py` |
| Cloud Storage | Local file system or any of 5 providers | `CLOUD_STORAGE_PROVIDER=aws|oracle|azure|google|alibaba` |

### 8.4 LLM Provider Selection

Controlled by `LLM_PROVIDER` env var:

- `"proxy"` — use local FCC proxy only
- `"bedrock"` — use AWS Bedrock directly
- `"proxy+bedrock"` (default) — proxy with Bedrock fallback
- `"oracle_genai"` — use Oracle OCI Generative AI (Cohere models)
- `"azure_openai"` — use Azure OpenAI Service (GPT-4o)
- `"google_vertexai"` — use Google Vertex AI (Gemini models)
- `"alibaba_tongyi"` — use Alibaba Cloud Tongyi Qwen

All non-proxy/non-bedrock providers route through `UniversalLLMService`, which uses the abstract factory in `src/spotify_ai/ai/abstract/` to dispatch to the correct provider implementation.

## Appendix: Key Extension Points

| What you want to do | Files to touch | Pattern |
|-------------------|---------------|---------|
| Add a new intent handler | `ai/handlers/my_handler.py` + `ai/handlers/__init__.py` + `ai/router.py` dispatch map | Extend BaseHandler, implement `async def handle()` |
| Add a new API route | `api/` new file or existing routes + `api/main.py` `create_app()` | FastAPI router, mount in factory |
| Add a new scraper | `enrichment/scrapers/my_scraper.py` + `enrichment/scrapers/__init__.py` | Extend BaseScraper, implement `fetch()` + `parse()` |
| Add a new enrichment stage | `enrichment/my_service.py` + `enrichment/pipeline.py` stage list | Wrap in try/except, add to pipeline stage chain |
| Add a new LLM provider | `config/settings.py` env fields + `ai/client.py` fallback chain | Add env vars, inject into LLMClient.ask_llm() |
| Register a new DB migration | `migrations/NNN_name.sql` | Write SQL with CREATE/ALTER, apply via psql |
