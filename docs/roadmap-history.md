# Complete Technical & Architectural Roadmap: Spotify AI Analytics

## 1. Executive Summary

The Spotify AI Analytics platform transforms personal Spotify listening history into an interactive, semantically driven conversational analytics and recommendation engine. Starting from a personal extended-streaming-history export, the project has evolved through 7 implementation phases spanning core infrastructure, external data orchestration, cloud-agnostic abstraction, web UI polish, and feature expansion. The deployed instance currently holds 220,204 plays spanning 2010-05-03 to 2024-05-05 — see `README.md` § Data status and `docs/data-import-status.md` for the measured state and the open coverage gaps.

**Current state (September 2026):** Version 0.7.0. 76 test files. 12 user-facing
pages. 25 base tables plus 4 materialized views. Dual LLM rails (Vertex-native
chat + LiteLLM background pool). The personalization and learning loop is
implemented and running on its own timers — see § 5b and
`docs/personalization-learning-loop.md`. The earlier capability counts (27
tasks, 590 tests, 6 LLM providers, 6 scrapers) describe the July 2026 state and
are kept for history.

## 2. Architecture & Stack Decisions

### 2.1 Technology Stack

| Layer | Technology | Rationale |
|-------|-----------|-----------|
| Runtime | Python 3.14 + uv | Native lazy annotations, modern package management |
| Web framework | FastAPI | Async-native, SSE support, automatic OpenAPI docs |
| Frontend | Server-rendered Jinja2 + HTMX 2.0 | Zero build step, progressive enhancement, no SPA complexity |
| Charts | Inline SVG (Jinja2 template math) | No JS charting library dependency, server-rendered |
| Database | PostgreSQL 17.10 + pgvector 0.8.2 | Production-grade vector search, JSONB, materialized views |
| ORM | SQLAlchemy 2.0 | Async support, raw SQL when needed, cloud-agnostic sessions |
| LLM proxy | LiteLLM | OpenAI-compatible endpoint, multi-provider routing via env var |
| LLM providers | 6 (proxy, Bedrock, OCI GenAI, Azure OpenAI, Vertex AI, Tongyi) | Cloud-agnostic, provider-agnostic via abstract layer |
| Cloud storage | 5 (S3, OSS, Azure Blob, GCS, OSS) | Abstract interface, provider-swappable via env var |
| Testing | pytest + Hypothesis + Playwright | Property-based invariants, async fixtures, E2E browser tests |
| CI | Ruff format + lint, pytest | Formatter-first, comprehensive test gate |

### 2.2 Key Architectural Decisions

1. **Chat-first AI interface**: The primary user interaction model is a natural-language chat interface backed by SSE streaming. Every backend capability is accessible via intent handler dispatch. Sidebar pages serve as curated entry points.

2. **Hybrid pgvector + LLM recommendations**: Candidate tracks are selected via vector similarity (pgvector cosine search), then re-ranked by LLM with explainability. The two-stage proposer-critic debate loop eliminates hallucinated tracks.

3. **No build step**: All frontend dependencies are loaded from CDN (HTMX, highlight.js, flatpickr). Charts are inline SVG rendered server-side. No Webpack, Vite, npm, or JS framework.

4. **Cloud-agnostic by design**: Three abstract layers (Database, LLM, Cloud Storage) each support 5 providers. Provider selection is purely env-var driven. This prevents vendor lock-in and enables OCI free-tier deployment.

5. **Enrichment-as-async-job**: All external data augmentation (lyrics, sentiment, cultural references, audio features, vibe vectors) runs as a background pipeline with DB-backed job persistence. No synchronous external API calls in the request path.

6. **RAG memory subsystem**: Conversation memories are extracted post-turn, embedded via LLM, stored in pgvector (256D), and injected pre-turn via cosine similarity search (threshold > 0.70). The embedding model is the LLM itself — no third-party embedding API.

7. **Single stylesheet**: 3251-line unified CSS file powers the entire UI with a consistent dark theme, CSS variables, and card-based component architecture. No CSS framework dependency.

### 2.3 Data Flow

```
Client Request  →  FastAPI  →  IntentClassifier  →  IntentRouter
                              →  13 Handlers  →  DB / LLM / External APIs
                              →  SSE Stream (chat) or JSON (api) or HTML (pages)
                              →  MemoryExtractor (post-turn)
                              →  pgvector MemoryStore

Enrichment Pipeline (background, async):
  Stats backfill → Lyrics + Sentiment → Cultural + Scrapers → Audio Features → Vibe Vectors
```

## 3. Completed Implementation Phases

### Phase 1: Core Chat & Analytics Foundation
**Status: Complete**

Built the foundational NL-SQL engine with intent classification, handler dispatch, and a hybrid pgvector + LLM recommender. Implemented the pgvector RAG memory subsystem with store, extractor, injector, and scorer modules. Created the initial three web pages (Dashboard, Chat, Insights) with SSE streaming, inline SVG charts, and HTMX-powered partials.

**Key deliverables**: IntentClassifier, IntentRouter, 13 handlers, HybridRecommender with two-agent debate, MemoryStore/Extractor/Injector/Scorer, SSE chat, three server-rendered pages, HTMX partials.

### Phase 2: External Cultural Orchestration
**Status: Complete**

Built three RSS/HTML scrapers (Pitchfork reviews, Podcast RSS, Trap Radio) extending the `BaseScraper` contract. Implemented `ScraperService` orchestrator with error isolation. All scrapers store `CulturalReference` rows in the database with date-based lookback filtering.

**Key deliverables**: PitchforkScraper, PodcastRssScraper, TrapRadioScraper, ScraperService, CulturalReference model, pipeline integration, CLI `enrich --mode scraper`.

### Phase 3: Advanced Feature Expansion
**Status: Complete**

Delivered six feature areas: VADER/TextBlob sentiment fallback chain for when LLM is unavailable, semantic vs sentimental memory differentiation (scorer module), contextual discovery handler for cross-referencing cultural references, dynamic tolerance ceilings based on skip behavior, autonomous queue curation handler, VibeVectorService (128D LLM embeddings), TrackStatsService (album completion + skip ratio backfill), and DB-backed EnrichmentJob persistence.

**Key deliverables**: sentiment fallback chain, memory scorer, contextual discovery handler, dynamic tolerance engine, queue curation handler, VibeVectorService, TrackStatsService, enrichment_jobs table.

### Phase 4: Test Expansion
**Status: Complete**

Added Hypothesis property-based tests for all 9 SQL query functions (64 tests validating TextClause type and SQL structure invariants). Added live smoke tests for RDS connectivity and enrichment services (8 tests). Fixed the VADER import-error test. Total tests grew from 171 to 262.

**Key deliverables**: test_queries_property.py (64 Hypothesis tests), smoke/test_enrichment_live.py (8 live integration tests), test_sentiment_fallback.py fixes.

### Phase 5: Web UI & Interactive Polish
**Status: Complete**

Delivered 8 new interactive web pages (Explore, Recommendations, Memory Browser, Visualizer, Cultural Discovery, System Status, Compatibility, Quiz) plus dashboard enhancements. Added highlight.js SQL syntax highlighting, count-up animations, drag-and-drop queue, WebAudio Canvas visualizer with 3 rendering modes, system telemetry dashboard, pairwize taste compatibility, and music personality quiz.

**Key deliverables**: 11 total pages, 8 HTMX partials, WebAudio visualizer, 3251-line style.css, chat.js SSE consumer, query cache, system telemetry.

### Phase 6: Cloud-Agnostic Abstraction & OCI Deployment
**Status: Complete**

Built three abstract provider layers supporting 5 cloud providers each: Database (AWS RDS, Oracle ADB, Azure PostgreSQL, Google Cloud SQL, Alibaba Cloud RDS), LLM (Bedrock, OCI GenAI, Azure OpenAI, Vertex AI, Tongyi Qwen), Cloud Storage (S3, OSS, Azure Blob, GCS, Alibaba OSS). Rewrote settings with 30+ env fields. Added Dockerfile, OCI deployment guide and script. Added 87 abstraction layer tests.

**Key deliverables**: 3 abstract layers x 5 providers, Universal services for all three, OCI deployment artifacts, 87 abstraction tests. Total: 590 tests.

### Phase 7: Spotify Integration & Feature Expansion
**Status: Complete**

Full Spotify OAuth 2.0 PKCE flow (login, callback, token exchange with S256 challenge, auto-refresh). SpotifyService for track search, playlist creation, bulk track addition (chunked 100), and playlist export. Auto-sync engine for scheduled playlist sync. Audio feature enrichment with 3-tier extraction (Spotify API, LLM estimation, SHA256 deterministic heuristic). Lyric sentiment pipeline with 6-emotion keyword analysis and 128D vibe vector generation. Multi-user profiles with pairwise taste compatibility (Jaccard + cosine + vibe vector scoring). Interactive music vibe quiz with 6 Listening Personality Archetypes. API validation script and Playwright E2E tests.

**Key deliverables**: Spotify OAuth (PKCE), SpotifyService, SpotifySyncService, AudioFeatureService, LyricSentimentService, UserProfile model, CompatibilityService, VibeQuizService, 6 new scrapers (Billboard, Pitchfork BNM, Spotify Viral), cultural routes, system observability routes, visualizer routes, system telemetry, query cache, Playwright E2E tests.

## 4. Proposed Future Phases

### Phase 8: Production Hardening
**Priority: High**
**Estimate: 4-6 weeks**

The project has accumulated infrastructure scaffolding (telemetry tracker, query cache) that exists but is not wired into consumer code. Several features use hardcoded sample data instead of real DB queries. Auth and rate limiting are absent. This phase hardens the system for production deployment.

**Key initiatives**:
1. Wire telemetry `record_llm_call`, `record_db_query`, `track_sse_*` methods into actual consumer code (LLMClient, DB session, SSE streaming)
2. Wire `global_query_cache` into AnalyticsService methods (get/set around expensive queries)
3. Add auth/rate limiting middleware (API key or token-based, per-endpoint rate limits)
4. Replace hardcoded sample data in quiz (recommendations), compatibility (blend/compare), and visualizer (fallback features) with real DB queries
5. Add SSE streaming endpoint tests (currently zero coverage for the critical real-time feature)
6. Fix PKCE state store: replace module-level dict with DB-backed or signed-JWT state management
7. Fix missing `db.commit()` calls in Spotify OAuth callback and refresh endpoints
8. Add migration files for orphaned models (user_profiles, spotify_tokens, user_playlists, playlist_tracks, cultural_references)
9. Add rate limiting to Spotify API batch calls (100-track batches with configurable delay)
10. Fix all 5 E2E test failures in test_recommendations.py (template assertion drift)

**Dependency**: None (can proceed immediately).

### Phase 9: Social & Community Features
**Priority: Medium**
**Estimate: 3-4 weeks**

Build the viral loop features that drive user acquisition and engagement. These features leverage existing infrastructure (pgvector similarity, compatibility scoring, enrichment pipeline) with minimal new backend code.

**Key initiatives**:
1. **On-Demand Mini Wrapped**: Generate shareable Spotify Wrapped-style listening report for any date range. Top artists, tracks, total minutes, genre donut chart, listening personality badge, and a gradient cover card. Export as PNG via html2canvas or server-side headless rendering. This is the primary viral loop.
2. **Genre Flux Sankey Diagram**: Visualize how listening flows between genres across months using D3.js Sankey components. Backend queries genre transitions by comparing consecutive listening sessions. Replaces the bar/line/heatmap toggle on the Explore page with a fourth Sankey mode.
3. **Cross-User Taste Bridge**: Enhanced compatibility page with a Bridge Playlist feature. Given two profiles, find tracks User A would enjoy from User B's library using pgvector centroid matching. Visual bridge diagram connects user avatar circles.
4. **Shared Blend Playlists**: Multi-user collaborative playlist creation via chat interface. Invite users, blend top tracks by feature similarity, export to Spotify.

**Dependency**: Phase 8 (hardcoded data replacement is a prerequisite for dynamic social features).

### Phase 10: Advanced Analytics & ML
**Priority: Medium**
**Estimate: 5-7 weeks**

Deliver the differentiated AI features that showcase the pgvector + LLM investment. These features create the "wow" factor and justify the architectural complexity of the stack.

**Key initiatives**:
1. **Listening Streak Calendar**: GitHub-style contribution heatmap on the dashboard showing daily listening activity. Backend aggregates listening_history by day. Highlights current streak, longest streak, and streak-at-risk. Uses inline SVG grid (existing pattern) or Chart.js heatmap.
2. **Mood Journey Timeline**: Interactive timeline combining valence/energy audio features with lyric sentiment over days/weeks. Dual-line SVG chart with day-level granularity. Overlays memory entries as annotations on significant dates.
3. **Taste Drift Analyzer**: Side-by-side comparison of two arbitrary time periods. Radar chart (spider/radar via Chart.js) comparing top-5 artist overlap, audio features, genre diversity (Shannon entropy), avg valence delta, and new-artist discovery rate.
4. **Context-Aware Recommendation Mix**: Interactive dual sliders replacing the current recommend page: Familiar<->Novel, Energetic<->Calm, Popular<->Underground. HTMX sends slider values to `/api/recommend/mix` with weighted params. Streaming SSE playlist with per-track rationale chips.
5. **Artist Neighborhood Graph**: Force-directed D3.js graph centered on user's top artist with surrounding similar artists from pgvector 12D feature similarity. Edge thickness = similarity score. Click to re-center.
6. **Semantic Playlist Creator**: Natural language playlist creation via chat. "Make me a 90-minute playlist for a rainy Sunday morning with indie folk." HTMX-swappable playlist card with cover art, track list, duration, and Save to Spotify button.
7. **Listening Session Analytics**: Group listening_history into sessions (gap > 30 min). Session count, avg duration, most common start hour, session mood arc.
8. **Predictive Explore Search**: Semantic search bar on Explore page. Query tracks/artists by description using pgvector on semantic_vibe_vectors. Embed query text, perform nearest-neighbor search.

**Dependency**: Phase 9 (social features provide user engagement hooks that make advanced analytics more impactful).

### Phase 11: Mobile & Web Experience
**Priority: Low**
**Estimate: 3-4 weeks**

Polish the user experience for production-quality deployment across devices. Address the accumulated accessibility, performance, and design debt.

**Key initiatives**:
1. **PWA Support**: Service worker for offline fallback, web app manifest for installability, cache-first strategy for static assets.
2. **Light Mode Theme**: CSS variables-driven theme toggle. Complete light color palette with adequate contrast ratios. Persistent via localStorage.
3. **Accessibility Remediation**: Skip-to-content link, aria-live regions for HTMX swaps and chat SSE, keyboard navigation for drag-and-drop, focus management for modals, aria-expanded on all toggle buttons, landmark elements (`<header>`, `<footer>`, `<section>`) with labels.
4. **CSS Deduplication**: Consolidate redundant definitions (`.btn`, `.stat-value`, `.dashboard-grid-3`, HTMX transition classes). Migrate hardcoded hex colors to CSS variables.
5. **Skeleton Loading Screens**: CSS-only skeleton placeholders for all HTMX partials (currently show blank cards during load). Match card dimensions to prevent layout shift.
6. **Mobile Responsive Refinements**: Touch-friendly interactive areas (minimum 44px), sidebar sheet drawer on mobile (instead of icon-only collapse), chart scaling for small viewports, touch drag-and-drop for queue.
7. **Performance Optimization**: Preconnect CDN origins in base.html, `hx-boost` on sidebar links for instant navigation, debounce resize handlers, passive scroll listeners.
8. **CI Reliability**: Fix the `%-d` strftime format issue for Windows compatibility. Enable light-mode CI runs alongside dark-mode.

**Dependency**: Phase 10 (advanced analytics should be included in the polished UI).

## 5. GDPR / Privacy Compliance

The project has built-in compliance mechanisms for EU GDPR and Swedish IMY enforcement:

| Requirement | Implementation |
|-------------|---------------|
| Right to explanation (Art. 22) | Critic agent generates plain-text rationale per recommended track |
| Data minimization | `last_external_sync` timestamp provides audit trail for third-party API data sharing |
| Retention transparency | `conversation_memory` table with `created_at` timestamps for memory lifecycle |
| Profiling transparency | All sentiment/behavioral scoring uses deterministic or LLM-with-explain methods |
| Data portability | CSV export of any analytics query via `/api/export` |
| Right to deletion | Memory browser delete endpoint (`DELETE /api/memory/{id}`) |
| Consent management | Spotify OAuth with explicit scope consent screen |

## 5b. Phase 9 — Personalization and learning loop (implemented)

The learning subsystem is live; the full architecture and measured numbers are
in `docs/personalization-learning-loop.md`.

- **Two LLM rails**: interactive chat runs Vertex-native `google-genai`
  (`gemini-3.7-flash`, thinking-token floor) with OpenCode Go failover;
  enrichment, vibe vectors, lyric sentiment, compatibility and memory
  extraction run on the LiteLLM `:8000` rotating-key background rail.
- **Continuous ingest** (`recently_played` 15 min, liked songs 30 min,
  playlists/follows/genres 6 h, top items daily) with `sync_state` cursors and
  `learning_runs` auditing, driven by `learning_scheduler`.
- **Taste engine**: recency-decayed, feedback-adjusted profile versions with
  snapshots and drift; candidate ranking on the normalised HNSW space.
- **Recommendations with a closed loop**: explanations composed from measured
  signals, two lanes (new ground / familiar), and explicit feedback that
  excludes and demotes on the *next* request.
- **Insights**: mood journey, session analytics, drift series, semantic vibe
  search.
- **Enrichment is play-weighted** and never fabricates rows on an outage.

**Recorded decision — no BigQuery.** Postgres 17 + pgvector + materialized views
answer every analytics question at ~220 MB / 271k plays. BigQuery would add a
sync pipeline, a duplicated dataset and per-query cost for no missing
capability. Revisit only if rows reach the hundreds of millions or if
cross-source joins appear that Postgres cannot serve.

**Gaps to resolve in Phase 8**:
- Add user-facing privacy policy endpoint
- Add data retention configuration (TTL on conversation_memory rows)
- Add ability to export/delete all user data
- Document data processing register in README

## 6. Infrastructure Economics

### Current Hosting
- **RDS PostgreSQL 17.10**: `db.t3.medium` (~$50/month)
- **FastAPI server**: Lightsail/t3a.small (~$10/month)
- **LiteLLM proxy**: $0 (local, uses free Gemini API tier)
- **Total**: ~$60/month

### Cost-Optimized Alternative
- **OCI Always Free**: 1/8 OCPU AMD VM + 20 GB storage + 10 TB egress: $0/month
- **OCI Autonomous DB**: 20 GB free tier with pgvector support: $0/month
- **Total**: $0/month (sufficient for personal use)

### Scaling Considerations
- pgvector HNSW indexing on all vector columns (not yet applied) would dramatically speed similarity searches
- LLM caching (current in-memory SHA256 cache for embeddings) reduces repeated API costs
- Query caching infrastructure exists but is not wired (Phase 8 initiative)
