# UI/UX + Layout Re-architecture — Ledger

Repo: `/home/hoffe/repos/my-repo` (FastAPI · Jinja2 · vanilla JS · token CSS).
Live dev server: `http://localhost:8765` (restart with `bash scripts/serve_local.sh`).
Test runner: `bash scripts/qa.sh` (pins `.env` before pytest — an unpinned shell env is
what makes the DB-backing suites fail with `InvalidPasswordError`).

Grading gate: an independent critic sub-agent scores the rendered app against
`docs/UI_RUBRIC.md`. Build does not stop until every category is **>= 8.0/10**.

## Phase 0 — Baseline & instrumentation

- [x] [Orch] Locate the live app, confirm stack, routes and running server (:8765).
- [x] [Orch] Screenshot audit at 390x844 — the four defect clusters reproduced.
- [x] [Orch] `scripts/qa.sh`: env-pinned pytest + ruff so the baseline is honest.
- [x] [Orch] Rewrite the heartbeat to the required 600 s report format.
- [x] [Orch] Ledger + `PROGRESS.json` as the heartbeat's single source of truth.

## Phase 1 — Design system, shell, navigation (orchestrator lane)

- [x] [S1] Token layer: glass surfaces, gradients, elevation, nav/header metrics,
      hero gradient, focus ring, motion — dark + light both.
- [x] [S1] `css/studio.css`: the design-system layer (cards, pills, badges, rows,
      typography, page transitions, skeletons, empty states).
- [x] [S1] Header bar: brand mark, ingest-health status pill, Settings gear.
- [x] [S1] Bottom navigation: floating glass bar, active pill, safe-area padding.
- [x] [S1] Global safe-area: Now Playing/last row never under the nav; FAB no longer
      collides (hidden on Chat, hides on scroll).

- [x] [S1] Ingest banner collapsed to headline + count + disclosure; header pill
      states rail health (`/ingest-health/pill`).
- [x] [S1] Surface states (loading/empty/error) styled once, for every data panel.
- [x] [S1] Mobile tap-target floor: 26/26 layout tests green (was 12 failing).

## Phase 2 — Page refactors (parallel sub-agents, strict file ownership)

- [x] [S2] Dashboard: Bento KPI grid (hero + 2-column), pill period selector, repaired
      Now Playing, deduplicated + full-width-bar Top Artists/Tracks rows.
      (Artist dedupe merged same-name rows in AnalyticsService; verified 0 duplicate
      `.ranked-name` values and 0 rows past the right edge.)
- [x] [S3] Memory/You: read-only glass cards, category + mood badges, relative
      timestamps, confidence meter, collapsed editor behind a `...` menu.
- [x] [S3] Memory: fix the `sentiment: 0.502026-11-09` concatenation defect.
      (One formatter owns both; the card prints ", " between them — verified by
      grep on the page script and by the rendered card in /tmp/audit/memory-390-v7.png.)
- [x] [S3/Orch] Memory feed starts on the first screen: one swipeable filter row
      (type / when / trust), theme pill off mobile, page subtitle+facts folded —
      first card at y=653 on a 844px viewport, was 850.
- [x] [S4] Chat: sticky bottom composer, streaming bubbles, starter chips,
      provider selector (LiteLLM | OpenCode Go | 9Router) in the sticky header.
      (Verified: rail chips switch and persist, live turn answered, composer at
      688–762px above the 774px tab bar, zero console errors. Fixed the LiteLLM
      rail's stale :4000/`spotify-chat` defaults to :8000/`gemini-3.8-flash`.)
- [x] [S5] Settings page: `/settings` route + view (LLM rails with live test buttons,
      ingest/sync manager with Sync Now, Spotify connection, memory rules, theme).

## Phase 3 — Verification

- [x] [S6] Playwright audit: every tab at 390x844 and 1440x900, DOM boxes, screenshots.
      Explorer: 0 console errors, 0 HTTP>=400, no horizontal overflow on any route;
      found that the Daily Listening Trend card ignored the period selector — fixed
      (series now measured over the resolved window; 7d shows 4 plays/7 days).
- [x] [Orch] `ruff check` + env-pinned pytest on the UI/route/security suites.
      ruff clean, every JS file parses. Full suite vs a pristine HEAD worktree:
      174 failed / 5943 passed vs 180 / 5873 — 0 new regressions, 6 fixed.
- [x] [Orch] Live curl: `/`, `/chat`, `/memory`, `/settings`, `/library`, `/discover`,
      `/insights`, `/compatibility`, `/system-status`, `/digest`, `/jobs` — all 200.
      `/api/system/llm/health` is session-gated (401 without the UI cookie, by design).
- [x] [C] Critic score >= 8.0/10 in every rubric category, with evidence. — 8.56 SHIP (hierarchy 8.5, layout 8.5, components 9.0, chat 8.5, settings 8.5, nav 9.0, states 8.5, a11y 8.0)
      Round 1: visual hierarchy 7.0 (no display tier; 8.75px row metrics), nav 8.5.
      Fixes since: hero 35px vs title 24px vs tile 20px, 11px type floor, /insights
      duplicate rows merged in the service, Settings debug badge + FAB removed,
      trend honours the period, plays/hours pluralised and one-decimal.
      Round 2: hierarchy 8.5, states 8.0 (rest truncated by the transport).
      Round 3: hierarchy 8.3, layout 8.8, craft 7.4, chat 8.7, settings 8.6,
      nav 8.6, states 8.4, a11y 8.3 — overall 8.3, NOT YET (craft < 8.0).
      Craft cap was real: the KPI bento ignored the period selector. Fixed —
      AnalyticsService.period_totals + /dashboard/stats-bar?period=<slug> + the
      hero naming its window; 7d/30d/90d/all now read 4/12/16/16 and each
      matches its own trend card. Also: /chat header landmark, 12px counters,
      tab-strip overflow fade. Round 4 measuring.
