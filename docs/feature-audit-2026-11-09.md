# Feature & Route Audit — 2026-11-09

Branch `fix/gemini-workflow-yaml` @ `/home/hoffe/repos/my-repo`; app `http://127.0.0.1:8765` (uvicorn, `spotify_ai.api.main:create_app`).
Read-only audit; 53 routes from `/openapi.json` (see `scratch/audit_routes.txt`).

**Caveat (brief):** local DB credentials are wrong. DB-backed *pages* therefore render 200 with a degraded banner and empty sections — recorded as `empty`, not `broken`. APIs that surface the same DB failure are recorded as `broken` because they return 5xx.

Counts: broken=10, empty=15, unverified (needs input)=5, works=19 (total 49)

## Dashboard

| Feature | Entry point | Status | Evidence | Fix needed |
| --- | --- | --- | --- | --- |
| Dashboard page | GET / and GET /dashboard | **empty** | 200, 12962 B, <title>Dashboard — Spotify AI Analytics</title>, <h1>Dashboard; body contains 'Database unavailable' + 'No enrichment runs yet' | None in code: DB creds wrong locally. Reproduce with valid DATABASE_URL. |
| Stats bar fragment | GET /dashboard/stats-bar | **empty** | 200, 2531 B (renders zeros; degrade banner) | Verify with live DB. |
| Streak fragment | GET /dashboard/streak | **empty** | 200, 496 B | Verify with live DB. |
| Top artists fragment | GET /dashboard/top-artists | **empty** | 200, 187 B placeholder | Verify with live DB. |
| Top tracks fragment | GET /dashboard/top-tracks | **empty** | 200, 185 B placeholder | Verify with live DB. |
| Genres fragment | GET /dashboard/genres | **empty** | 200, 165 B placeholder | Verify with live DB. |
| Daily trend fragment | GET /dashboard/daily-trend | **empty** | 200, 170 B placeholder | Verify with live DB. |

## Explore

| Feature | Entry point | Status | Evidence | Fix needed |
| --- | --- | --- | --- | --- |
| Explore page | GET /explore | **empty** | 200, 11244 B, <title>Explore — Spotify AI Analytics</title>, <h1>Explore; charts have no series (DB down) | Verify chart data with live DB. |
| Explore chart fragment | GET /explore/chart?chart_type=heatmap | **empty** | 200, 613 B; without param 422 {'loc':['query','chart_type']} — validation works | None; data empty without DB. |
| Full-text search | GET /api/search?q=midnight | **broken** | 503 {'detail':'Service for analytics is currently degraded. Please try again later.'} | Root cause = DB connectivity (degrade_policy.py:28). No code fix proven. |

## Chat

| Feature | Entry point | Status | Evidence | Fix needed |
| --- | --- | --- | --- | --- |
| Chat page | GET /chat | **works** | 200, 9570 B, <title>Chat — Spotify AI Analytics</title>; no <h1> but renders #chat-form/#chat-messages | Add an <h1>/page-title for consistency with other pages (cosmetic). |
| SSE query endpoint | POST /api/chat/query | **broken** | text/event-stream opened but only ': ping' comment frames for 40 s (two runs, 22 s and 40 s); zero event: intent/text/done frames vs contract at ai/routes.py:192-270 | Stream never emits intent/text/done; likely blocks on router.route()/DB. Add per-step timeout in ai/routes.py:_event_stream and emit 'error' instead of silent pings. |
| Chat history | GET /api/chat/history | **works** | 200, body '[]' | Empty until a turn is recorded (blocked by SSE bug). |
| chat.js DOM contract | src/spotify_ai/web/static/chat.js:13-20 vs chat.html | **works** | 8 bound ids (chat-form/input/send-btn/messages/error/error-text/error-retry/error-dismiss) all present in chat.html; #chat-loading is created by JS (chat.js:194) — 0 dead bindings | None. |
| LLM provider wiring | src/spotify_ai/ai/client.py:1,45,48,162 | **works** | proxy provider primary + Bedrock fallback documented in module docstring and _provider_info; abstract/factory.py registers aws, oracle, alibaba, azure, google rails | factory.py:31 maps 'proxy' -> 'aws'; any code path resolving 'proxy' through AbstractLLMFactory silently uses Bedrock config. Align or drop the alias. |

## Memory

| Feature | Entry point | Status | Evidence | Fix needed |
| --- | --- | --- | --- | --- |
| Memory page | GET /memory | **empty** | 200, 13782 B, <title>Memory Browser</title>, <h1>Memory Browser | Verify with live DB. |
| Memory list API | GET /api/memory | **broken** | 500 'Internal Server Error' (unhandled, not degraded 503) | Wrap memory service in the same degrade policy or return 503 with detail; log shows unhandled exception. |

## Insights

| Feature | Entry point | Status | Evidence | Fix needed |
| --- | --- | --- | --- | --- |
| Insights page | GET /insights | **empty** | 200, 7081 B, <title>Insights — Spotify AI Analytics</title>, <h1>Insights; monthly/day-of-week/platform sections empty | Verify with live DB. |

## Recommend

| Feature | Entry point | Status | Evidence | Fix needed |
| --- | --- | --- | --- | --- |
| Recommend page | GET /recommend | **empty** | 200, 38468 B, <title>Recommendations</title>, <h1>Recommendations | Verify with live DB. |
| Recommend tracks API | GET /api/ui/recommend/tracks | **broken** | 500 'Internal Server Error' | Same unhandled-exception class as /api/memory; route through degrade policy. |

## Visualizer

| Feature | Entry point | Status | Evidence | Fix needed |
| --- | --- | --- | --- | --- |
| Visualizer page | GET /visualizer | **empty** | 200, 23101 B, <title>Audio Visualizer</title>, <h1>Audio Visualizer & Playground | Sample data only; verify with live DB. |
| Sample tracks API | GET /api/visualizer/sample-tracks | **works** | 200, [{'track_id':1,'track_name':'Midnight City','artist_name':'M83',...}] | None (fixture data). |
| Track features API | GET /api/visualizer/track-features/1 | **works** | 200, {'track_id':1,'track_name':'Sample Track #1',...,'audio_features':{'danceability':0.7,...}} | None (fixture data). |

## Cultural

| Feature | Entry point | Status | Evidence | Fix needed |
| --- | --- | --- | --- | --- |
| Cultural page | GET /cultural | **empty** | 200, 14595 B, <title>Cultural Discovery & Charts</title>, <h1>Cultural Discovery & Music Trends | Verify with live DB. |
| Cultural references API | GET /api/cultural/references | **works** | 200, [{'id':1,'artist_name':'The Weeknd','source_type':'billboard_chart',...}] | None. |
| Cultural report API | GET /api/cultural/report | **works** | 200, {'report_title':'Cultural Music Trends & Taste Alignment Report','chart_references_count':15,'trending_artists':[...5]} | None. |
| Scrape trigger | POST /api/cultural/scrape-now | **unverified (needs input)** | write endpoint, skipped by rule 4 | Exercise against a staging DB. |

## Compatibility

| Feature | Entry point | Status | Evidence | Fix needed |
| --- | --- | --- | --- | --- |
| Compatibility page | GET /compatibility | **empty** | 200, 15832 B, <title>Taste Compatibility & AI Blend</title>, <h1>Multi-User Taste Compatibility & Joint AI Blend | Verify with live DB. |
| Profiles API | GET /api/compatibility/profiles | **works** | 200, 3+ users, e.g. {'id':1,'username':'alex_vibe','display_name':'Alex (Electronic & Synth)'} | None. |
| Compare API | GET /api/compatibility/compare/1/2 | **works** | 200, {'overall_score':1.0,'overall_percentage':100...} for two different profiles | Score saturating at 1.0 for Electronic vs Indie looks wrong; assert against a known pair. Suspect empty-feature fallback. |
| AI blend | POST /api/compatibility/blend | **unverified (needs input)** | write endpoint, skipped | Exercise with two seeded profiles. |

## Quiz

| Feature | Entry point | Status | Evidence | Fix needed |
| --- | --- | --- | --- | --- |
| Quiz page | GET /quiz | **works** | 200, 15543 B, <title>Vibe Quiz & Personality Profiler</title>, <h1>Interactive Music Vibe Quiz | None. |
| Questions API | GET /api/quiz/questions | **works** | 200, [{'id':1,'question':'What is your ideal late-night atmosphere?','choices':[...]}] | None. |
| Submit / export | POST /api/quiz/submit, POST /api/quiz/export | **unverified (needs input)** | write endpoints, skipped | Exercise via the UI. |

## System status

| Feature | Entry point | Status | Evidence | Fix needed |
| --- | --- | --- | --- | --- |
| System status page | GET /system-status | **works** | 200, 12933 B, <title>System Observability & Health</title>, <h1>System Observability & Query Cache Health | None. |
| Status API | GET /api/system/status | **works** | 200, {'status':'ok','telemetry':{'llm':...,'database':...,'sse':...},'cache':{...},'scheduler':{...}} | None. |
| Scheduler API | GET /api/system/scheduler | **works** | 200, {'enabled':false,'running':false,'interval_seconds':21600,'mode':'vibe','run_count':0} | Scheduler disabled — expected locally, confirm in prod. |
| Health probes | GET /health, GET /status | **works** | 200 {'status':'ok'} both | None. |

## Spotify OAuth

| Feature | Entry point | Status | Evidence | Fix needed |
| --- | --- | --- | --- | --- |
| Broker status | GET /api/spotify/broker-status | **works** | 200, {'broker_configured':true,'login_url':'https://auth.lunaclone.me/login','token_present':false} | None; no token stored locally is expected. |
| Current user | GET /api/spotify/me | **broken** | 500 Internal Server Error (no token -> unhandled) | Return 401/409 'not connected' instead of 500. |
| Legacy sync status | GET /api/spotify/sync-status | **broken** | 500 Internal Server Error | Same fix: typed 4xx when unauthenticated. |
| Playlist sync status | GET /api/spotify/playlists/sync-status | **broken** | 500 Internal Server Error | Same fix. |
| Login/connect/callback | GET /api/spotify/login\|connect\|callback, GET /login\|/callback | **unverified (needs input)** | external redirect to auth.lunaclone.me + OAuth code required | Manual OAuth round-trip against the broker. |

## Admin/API

| Feature | Entry point | Status | Evidence | Fix needed |
| --- | --- | --- | --- | --- |
| Analytics read APIs | GET /api/top-artists, /api/top-tracks, /api/stats, /api/genres, /api/patterns/hourly, /api/trends/daily, /api/platforms, /api/summary | **broken** | all 503 {'detail':'Service for analytics is currently degraded...'} (degrade_policy.py:28) | Cause is DB down, not route code; confirm 200 with valid DATABASE_URL. |
| Enrichment history | GET /api/enrich/history | **broken** | 503 {'detail':'Database is not available'} (distinct message from analytics degradation) | Unify degraded messaging; verify with live DB. |
| Enrichment job status | GET /api/enrich/status/{job_id} | **unverified (needs input)** | /api/enrich/status/j1 -> 503 'Database is not available' | Retest with a real job id on a live DB. |
| GDPR export | GET /api/gdpr/data | **broken** | 500 Internal Server Error | Route through degrade policy; add explicit 503. |
| API-key auth | any /api/* without or with wrong X-API-Key | **works** | 401 for missing key and for X-API-Key: nope; 200/5xx only with the .env key | None. |
| oEmbed proxy | GET /api/ui/oembed?url=... | **works** | 200, {'thumbnail_url':null,'title':null,'author_name':null,'html':null}; missing url -> 422 | Returns nulls for a real Spotify URL — check upstream fetch; degrade silently rather than claim success. |

## Notes

- Every `GET` page returned 200 with a page-specific `<title>`; no template raised. Data emptiness is the DB, not the templates.
- Chat SSE is the only hard functional break that is not explained by the DB: the stream stays open with `: ping` frames and never emits `intent`/`text`/`done` (contract `src/spotify_ai/ai/routes.py:192-270`).
- Provider rails present: proxy (primary) + Bedrock fallback in `ai/client.py`, plus `ai/abstract/` rails for aws, oracle, alibaba, azure, google; `abstract/factory.py:31` maps `proxy` -> `aws`, a config hazard.
- All `/api/*` calls require `X-API-Key` (401 otherwise).
