# Spotify AI Analytics — Platform Enrichment Design

**Date:** 2026-07-16
**Status:** Draft
**Author:** Claude Code

---

## Overview

This document describes the architecture for extending the Spotify AI Analytics platform with external cultural context, lyrical sentiment analysis, agentic tool-use routing, continuous learning memory, and multi-agent recommendations. The project decomposes into 7 sub-projects built in dependency order.

---

## Sub-Project 1: Schema Expansion

### Purpose

Add the database columns and tables needed by all downstream features (cultural enrichment, lyrical analysis, memory, recommendations).

### Current Schema Gap

The existing `tracks` table lacks:
- Lyrical sentiment (separate from audio `valence`)
- Cultural relevance tags (external source references)
- Completion/skip analytics columns
- Sync tracking for external enrichment

No `conversation_memory` or `cultural_references` tables exist.

### Changes

#### New Columns on `tracks`

| Column | Type | Description |
|---|---|---|
| `lyrical_sentiment_score` | `FLOAT` | NLP-derived emotional tone (-1.0 to 1.0). Separate from Spotify's audio valence. |
| `cultural_relevance_tags` | `JSONB` | Dynamic array: `["pitchfork_bnm", "trap_radio_top40", "podcast_guest_q3"]` |
| `album_completion_rate` | `FLOAT` | Computed: tracks played with >30s / total album tracks |
| `historical_skip_ratio` | `FLOAT` | Computed: `COUNT(reason_end='fwdbtn') / COUNT(total_plays)` |
| `last_external_sync` | `TIMESTAMPTZ` | Last check against external APIs/scrapers |

#### New Table: `semantic_vibe_vectors`

| Column | Type | Description |
|---|---|---|
| `track_id` | `INT PK → tracks.id` | FK to tracks |
| `semantic_vibe_vector` | `VECTOR(128)` | LLM-generated embedding of lyric + title + cultural context |
| `vibe_generated_at` | `TIMESTAMPTZ DEFAULT NOW()` | When embedding was created |

#### New Table: `conversation_memory`

| Column | Type | Description |
|---|---|---|
| `id` | `BIGSERIAL PK` | Auto-increment |
| `session_id` | `VARCHAR(128)` | Session identifier |
| `memory_type` | `VARCHAR(32)` | `preference`, `observation`, `behavioral_pattern` |
| `memory_text` | `TEXT` | The content of the memory |
| `memory_vector` | `VECTOR(256)` | Embedding for semantic recall |
| `created_at` | `TIMESTAMPTZ DEFAULT NOW()` | Creation timestamp |
| `last_recalled_at` | `TIMESTAMPTZ` | Last time this memory was injected into context |

Index: HNSW index on `memory_vector`.
Index: B-tree on `(session_id, created_at)`.

#### New Table: `cultural_references`

| Column | Type | Description |
|---|---|---|
| `id` | `BIGSERIAL PK` | Auto-increment |
| `artist_name` | `VARCHAR(512)` | The artist referenced |
| `source_type` | `VARCHAR(32)` | `pitchfork`, `podcast`, `trap_radio`, `news_article` |
| `source_url` | `TEXT` | Link to the source |
| `reference_text` | `TEXT` | Excerpt or summary |
| `extracted_at` | `TIMESTAMPTZ DEFAULT NOW()` | When the reference was extracted |
| `active` | `BOOLEAN DEFAULT TRUE` | Soft-delete for stale references |

Index: B-tree on `(artist_name, source_type)`.

#### Existing Fix: `track_features.feature_vector`

The `feature_vector VECTOR(12)` column is commented out in the ORM model (`# feature_vector = mapped_column(Vector(12), nullable=True)`) but exists in the schema context. This migration will:

1. Uncomment and activate the column in the ORM model
2. Add an HNSW index (`CREATE INDEX idx_feature_vector ON track_features USING hnsw (feature_vector vector_cosine_ops)`)
3. Update the existing vector data from the 12 individual float columns

---

## Sub-Project 2: Agentic Tool Framework (Routed)

### Purpose

Replace the current monolithic `NaturalLanguageQueryEngine` with a classified-routing architecture where an intent classifier selects the right handler, then the LLM generates the response using that handler's output.

### Architecture

```
User Input
    │
    ▼
IntentClassifier
    │  (classify: query_db | recommend | search_artist | search_web | search_lyrics | 
    │             nostalgia | gap_analysis | store_memory | recall_memory | unknown)
    ▼
Router
    │  dispatch to handler
    ▼
Handler ──► Tool Execution ──► LLM Generate ──► Response
                                      │
                                      ▼
                              ConversationMemory.store()
```

### Intent Classifier

A lightweight LLM call (or classification model) that categorizes the user's message into one of the known intents. Returns a structured JSON:
```json
{"intent": "query_db", "confidence": 0.95, "params": {"question": "..."}}
```

### Handlers

| Intent | Handler | Description |
|---|---|---|
| `query_db` | `sql_handler` | NL→SQL (existing engine, adapted) |
| `recommend` | `recommend_handler` | pgvector + LLM re-rank |
| `search_artist` | `search_handler` | Search tracks/artists in DB |
| `search_web` | `web_search_handler` | Web fetch/search via LLM tool-use |
| `search_lyrics` | `lyrics_search_handler` | Query lyrics from enrichment tables or Genius API |
| `nostalgia` | `nostalgia_handler` | Time-series retrieval (played X years ago) |
| `gap_analysis` | `gap_handler` | Albums unfinished, artists one-hit |
| `store_memory` | `memory_handler` | Store preference/observation |
| `recall_memory` | `memory_handler` | Recall relevant context |
| `unknown` | `fallback_handler` | General chat / clarification |

### SSE Stream

The existing SSE streaming in `ai/routes.py` is extended to emit structured events:
- `{"type": "intent", "content": "query_db"}` — classified intent
- `{"type": "tool_call", "content": "..."}` — what tool was invoked
- `{"type": "sql", "content": "..."}` — SQL when applicable (existing)
- `{"type": "text", "content": "..."}` — answer chunks (existing)
- `{"type": "memory", "content": "..."}` — memory stored/recalled (new)
- `{"type": "done"}` — stream complete (existing)

---

## Sub-Project 3: Continuous Learning Memory

### Purpose

Persist user interactions as structured memories (preferences, observations, behavioral patterns) and recall them in future conversations.

### Flow

1. After each chat turn, a post-processing step extracts learnings from the exchange
2. Learnings are classified and stored in `conversation_memory` table with embedding
3. On new session init, the top-K relevant memories are injected into the system prompt
4. A memory freshness mechanism re-ranks based on `last_recalled_at` and `created_at`

### Memory Types

| Type | Example |
|---|---|
| `preference` | "User prefers high-energy tracks on weekend mornings" |
| `observation` | "User aggressively skips mumble rap on weekday mornings" |
| `behavioral_pattern` | "User's listening peaks at 10pm on weeknights" |

### Recall Strategy

Cosine similarity search on `memory_vector` against the current session context. Top 5 memories with similarity > 0.7 are injected into the system prompt.

---

## Sub-Project 4: API Enrichment Pipeline

### Purpose

Fetch external cultural context (lyrics, reviews, podcast mentions) and enrich the database.

### Components

**Lyrics Enrichment:**
- Query Genius/OldLyc API for lyrics by track+artist
- Run through a sentiment NLP model (VADER or Bedrock Claude)
- Store `lyrical_sentiment_score` on the track

**Cultural Enrichment:**
- Query NewsAPI/Discogs for artist coverage
- Check podcast RSS feeds for guest appearances
- Update `cultural_relevance_tags` JSONB on tracks

### Cron Schedule

A scheduled background task runs daily. It picks tracks with `last_external_sync IS NULL OR last_external_sync < NOW() - INTERVAL '7 days'` and enriches them in batches.

---

## Sub-Project 5: Multi-Agent Recommendations

### Purpose

Two internal AI agents debate a queue. Agent 1 suggests tracks; Agent 2 critiques based on historical `reason_end = 'fwdbtn'` (skip) rates. Produces a highly vetted, skip-resistant playlist.

### Flow

```
User: "Build a 2-hour dinner party queue"
    │
    ▼
DinnerPartyHandler
    │
    ├─► Agent 1: Suggest tracks (pgvector + mood matching)
    │   returns [track_uri, track_uri, ...]
    │
    ├─► Agent 2: Critique each track
    │   checks: skip_ratio > 0.3 → demote
    │           energy mismatch with dinner mood → demote
    │           already in last 50 played → demote
    │
    ▼
Merge Queue ──► Return curated playlist
```

---

## Sub-Project 6: Insights Dashboard

### Purpose

Replace the placeholder `GET /insights` page with real data from newly enriched columns. Add sentiment trends, skip-behavior analysis, genre discovery heatmaps, and memory inspection.

---

## Sub-Project 7: Scraper Deep Enrichment (Optional)

### Purpose

Add Python scraper modules for Pitchfork, Trap radio playlists, and podcast RSS feeds when the API layer isn't sufficient.

---

## Technology Decisions

| Concern | Decision | Rationale |
|---|---|---|
| Vector dimensions | 12 (audio), 128 (semantic), 256 (memory) | Audio matches existing; semantic needs more capacity than audio; memory needs most richness for conversation recall |
| Vector index | HNSW on all vector columns | Best accuracy/speed tradeoff for production |
| Embedding model | Claude Sonnet via FCC proxy for semantic + vibe; later Bedrock Titan embeddings | Reuses existing LLM pipeline; Bedrock as fallback |
| Migration tool | Raw SQL scripts + Alembic later | Schema is manually managed on RDS; Alembic config exists for future |
| Intent model | LLM-based classification via tuned prompt | No need for separate classification model; LLM handles this cheaply |
| Decomposition | 7 sub-projects, built in order | Each project independently testable; earlier sub-projects unblock later ones |

---

## Verification Strategy

Each sub-project will be verified by:
1. **Schema:** Migration SQL executed against RDS, ORM models import without error
2. **Tools:** Each handler called directly via `uv run python -c ...` 
3. **Integration:** Full SSE chat flow with the new tool routing
4. **Memory:** Injected memories show up in subsequent chat context
5. **Pipeline:** Enriched columns have non-null values after pipeline run
