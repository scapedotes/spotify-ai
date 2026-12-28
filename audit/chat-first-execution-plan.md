# SpotRecap — Chat-first product overhaul

## Objective

Make chat the primary interface for discovering music, understanding listening
history, managing playlists and developing an increasingly personal music companion.

## Assumptions and constraints

- Mobile-first, with full desktop functionality.
- Extend existing chat, Hindsight, taste and recommendation infrastructure.
- No unnecessary dependencies or competing memory systems.
- GitHub issues and verified PRs remain authoritative.
- Existing Spotify write confirmations and memory privacy controls remain intact.
- Production deployment requires successful verification.

## Baseline — 2026-12-27

- spotrecap.com returned HTTP 200.
- Desktop baseline screenshot captured; visual review remains pending.
- Complete suggestion facts can remain cached for 300 seconds.
- Listening aggregates have a separate 45-second cache.
- Hindsight recall has an independent cache requiring invalidation review.
- Existing campaign driver targets a different feature branch.
- GitHub tracker #58 could not be resolved.
- Existing remote agent workflows report authentication and credit failures.

## P0 — Restore execution infrastructure

- Reconcile missing GitHub tracker and current work ownership.
- Compare existing roadmap commitments against current implementation.
- Audit existing local Hermes and DeepSeek routes.
- Establish bounded, independently verifiable work packets.
- Capture desktop/mobile screenshots and inspect them using vision.
- Record browser errors, overflow, accessibility and performance baselines.

Acceptance: authoritative queue established, execution route verified,
baseline evidence recorded and overlapping work identified.

## P1 — Dynamic conversational suggestions

- Eliminate stale conversation and memory inputs from suggestion generation.
- Retain the short-lived listening aggregate cache.
- Refresh interaction-dependent facts after completed turns.
- Include recent listening events, current playback, relevant memories,
  taste history, saved tracks and conversation context.
- Distinguish recent interests from established long-term preferences.
- Rank candidates by contextual relevance before applying diversity.
- Avoid repeated and semantically equivalent suggestions.
- Generate grounded deterministic suggestions before optional LLM enhancement.
- Display concise reasons explaining why each suggestion is relevant.
- Preserve useful suggestions during provider or database degradation.

Acceptance:
- Consecutive turns generate materially different, relevant suggestions.
- Newly learned preferences influence the next eligible refresh.
- Excluded suggestions do not immediately reappear.
- No fabricated listening history or preferences.
- Memory-disabled mode does not expose remembered preferences.
- Regression tests cover refresh, rotation, grounding and degradation.

Primary paths: ai/routes.py, web/static/chat.js,
web/static/js/chat-page.js and existing suggestion tests under src/spotify_ai
and tests.

## P2 — Hindsight memory and continuous learning

- Inspect retention, recall, mirroring and cache invalidation.
- Ensure successful writes invalidate affected cached recall.
- Verify local PostgreSQL fallback and Hindsight semantic retrieval.
- Improve retrieval relevance using the current conversational topic.
- Distinguish explicit preferences, inferred tastes and temporary moods.
- Preserve provenance, confidence and observation timestamps.
- Handle contradictory preferences without silently discarding history.
- Prevent duplicates and low-value conversational boilerplate.
- Verify edit, pin, merge, delete and retirement consistency.
- Connect learning outcomes to existing TasteEngine and LearningScheduler.
- Use reactions and explicit corrections to improve recommendations.
- Preserve learning opt-out and memory controls.

Acceptance:
- A preference learned in one conversation is retrievable in another.
- Corrections supersede outdated preferences appropriately.
- Deleted memories cannot reappear through stale recall or mirroring.
- Hindsight outages do not break chat or lose local memory writes.
- Background extraction does not block completion of the visible answer.

## P3 — Chat experience overhaul

- Review welcome, active conversation and empty states with screenshots.
- Simplify composer, model controls and follow-up rail.
- Keep mobile keyboard, composer and scrolling behavior reliable.
- Improve streaming progress, cancellation, retry and error recovery.
- Preserve draft text and conversation when changing models.
- Improve markdown, tables and inline music cards.
- Make contextual suggestions accessible throughout the conversation.
- Add clear memory provenance and learning indicators using existing components.
- Show meaningful tool progress instead of indefinite loading indicators.
- Make play, queue, save and playlist actions discoverable.
- Preserve keyboard navigation and accessible focus management.

Acceptance:
- No horizontal overflow at 375x667, 390x844 or desktop.
- Primary touch targets at least 44x44 CSS pixels.
- Streaming does not override intentional manual scrolling.
- No lost draft or transcript during recoverable failures.
- No new browser console errors.

## P4 — Full application UI consistency

- Audit every existing route in both themes.
- Unify navigation, spacing, typography, cards and interaction patterns.
- Improve mobile parity for track, artist, library and history actions.
- Make insights and charts readable and interactive on small screens.
- Integrate page-aware chat across the application.
- Improve skeleton, empty, loading and degraded states.
- Verify the existing player and multi-track actions.
- Preserve established branding while removing unnecessary visual clutter.

Acceptance: existing 26-route screenshot gate passes on desktop and
mobile in both themes, with no critical visual or accessibility defects.

## P5 — Hindsight visual intelligence

- Reuse existing graph and memory inspector implementations.
- Verify graph, timeline and cluster navigation.
- Expose why memories were recalled and how they influenced an answer.
- Provide direct memory management and ask-chat actions.
- Maintain an accessible list alternative.
- Test rendering and interactions with at least 500 memories.

Acceptance: usable on mobile, accurate provenance, reliable memory
management and responsive rendering without blocking chat.

## P6 — Reliability and performance

- Measure first-token latency and complete-response latency separately.
- Identify slow SQL, retrieval, tools and model calls.
- Verify existing provider health and fallback routing.
- Avoid repeatedly waiting on unavailable providers.
- Preserve conversation compaction and long-thread continuity.
- Measure suggestion and memory latency independently.

Existing roadmap targets:
- Simple chat: p50 below 8 seconds, p95 below 20 seconds.
- Complex multi-tool chat: p95 below 30 seconds.
- Memory graph: 500 memories rendered within one second.

These are acceptance targets, not verified current measurements.

## P7 — Production verification and deployment

- Confirm current production revision and deployment topology.
- Reuse existing deployment procedure and smoke tests.
- Compare production screenshots against the verified candidate.
- Validate both configured domains, authentication, database and AI health.
- Exercise chat, memory retrieval, suggestions and approved music actions.
- Verify backup and rollback procedures before production changes.
- Deploy only a verified revision using the existing release process.
- Record deployed revision, test evidence and outstanding limitations.

## Autonomous execution contract

For each work packet:

1. Verify ownership, dependencies and reviewed revision.
2. Inspect relevant code, callers, tests and configuration.
3. Reproduce the defect or define a measurable acceptance test.
4. Implement the smallest complete change.
5. Run targeted tests and diagnostics.
6. Review correctness, readability, architecture, security and performance.
7. Run repository-wide quality gates.
8. Capture browser evidence for UI changes.
9. Record results in the authoritative work issue and open a reviewable PR.
10. Continue only when dependencies and verification gates permit.

Independent audits may run in parallel. Overlapping implementation paths
must have one writer. Stop on conflicting ownership, unexpected data writes,
unresolved test failures or uncertain deployment state.

Do not launch the legacy campaign driver unchanged: its branch precondition
does not match the inspected workspace.

## First implementation packet

P1.1: suggestion freshness after conversational interaction.

Reproduce with consecutive requests using changed conversation or memory
facts within the current 300-second cache window. Preserve listening
aggregate caching and existing API compatibility. Inspect all cache tests
and invalidation consumers before selecting the minimal root-cause fix.

Required verification:

    uv run ruff format --check
    uv run ruff check
    uv run pytest -v --tb=short
    graphify update .

No implementation, deployment or visual acceptance is claimed by this plan.