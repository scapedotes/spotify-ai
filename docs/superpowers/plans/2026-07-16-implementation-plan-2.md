# Spotify AI Analytics — Implementation Plan #2

## Context

Following the completion of all 6 backlog items and Sub-Projects 1-5 (Schema Expansion,
Agentic Tool Framework, Continuous Learning Memory, API Enrichment Pipeline, Multi-Agent
Recommendations), a comprehensive audit of the running system identified the remaining
gaps against the architectural vision.

All 125 tests pass. All subsystems import cleanly. The insights page is fully implemented
(web route calls `service.insights_summary()` → renders the existing Jinja2 template).

## Verified Gaps

| # | Gap | Severity | Details |
|---|---|---|---|
| A | `_router_instance` dead code in routes.py | Trivial | Old lazy singleton left after lifecycle migration, never called |
| B | `semantic_vibe_vectors` table never populated | Medium | 128-dim LLM embedding table exists in DB + ORM + schema context, no code writes to it |
| C | `cultural_references` table never populated | Medium | Table exists for Pitchfork/podcast/news context, never written to |
| D | `album_completion_rate` + `historical_skip_ratio` unpopulated | Medium | Columns exist on `tracks`, documented for LLM, no pipeline populates them |
| E | No scraper deep enrichment | Medium | No `scrapers/` module — Pitchfork, Trap radio, podcast RSS all missing |
| F | Enrichment jobs stored in-memory | Low | Module-level `_jobs` dict loses history on restart |
| G | No semantic vs sentimental memory | Low | Single `memory_type` column handles 3 types, no semantic/sentimental axis |
| H | Sentiment analysis is Claude-only | Low | No NLP-independent fallback (VADER/TextBlob) |
| I | `feature_vector` backfill migration not applied | Medium | `001b_backfill_feature_vector.sql` exists but needs manual psql — recommender affected |
| J | No unit tests for enrichment/scraper code | Medium | 17 test files exist for AI routes/handlers, none for new enrichment pipeline code |

## Priority Order

### Phase 0: Quick Fixes (no dependencies)
| Task | Effort | Files |
|---|---|---|
| 0.1 Remove dead `_router_instance` code | 5 min | `routes.py` |

### Phase 1: Data Pipeline Completeness (foundational — populates existing schema)
| Task | Effort | Key Files |
|---|---|---|
| 1.1 Populate `semantic_vibe_vectors` table | ~2h | New `enrichment/vibe_vector_service.py`, extend pipeline |
| 1.2 Populate `album_completion_rate` + `historical_skip_ratio` | ~1h | New backfill query + enrichment step |
| 1.3 Automate `feature_vector` backfill | ~30min | New enrichment backfill step |
| 1.4 Persist enrichment jobs to database | ~1.5h | New model + migration + enrich_routes refactor |

### Phase 2: External Cultural Orchestration (builds on Phase 1)
| Task | Effort | Key Files |
|---|---|---|
| 2.1 Scraper framework | ~1h | New `scrapers/` module with base class |
| 2.2 Pitchfork BNM scraper | ~2h | New `scrapers/pitchfork.py` |
| 2.3 Podcast RSS feed scraper | ~1.5h | New `scrapers/podcast_rss.py` |
| 2.4 Wire scrapers → pipeline + `cultural_references` | ~1h | Pipeline extension |
| 2.5 Schema context + LLM prompt updates | ~30min | `schema_context.py` |

### Phase 3: Advanced Features (independent of Phase 2)
| Task | Effort | Key Files |
|---|---|---|
| 3.1 NLP-independent sentiment analysis | ~1h | `lyrics_service.py` or new module |
| 3.2 Semantic vs sentimental memory | ~1h | `memory/` subsystem changes |
| 3.3 Contextual Discovery handler | ~2h | New `handlers/contextual_discovery.py` |
| 3.4 Dynamic Tolerance Ceilings | ~1.5h | New handler or recommender extension |
| 3.5 Autonomous Queue Curation handler | ~2h | New handler |

### Phase 4: Testing & Polish (cross-cutting)
| Task | Effort | Key Files |
|---|---|---|
| 4.1 Tests for Phase 0-1 code | ~2h | New test files |
| 4.2 Integration tests for enrichment pipeline | ~1h | New test files |

## Execution Strategy

- **Phases 0-1 are blocking** — complete and test before starting Phase 2
- **Phases 2-3 are independent** — can run in parallel workstreams
- **Phase 4 is continuous** — tests written alongside each phase
- Each phase updates `PROGRESS.md`

## Commits

Commit each phase as a single atomic commit with:
```
[Files Changed], [Logic Altered], [Verification Method], [Residual Risks]
```
