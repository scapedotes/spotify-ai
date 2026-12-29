# SpotRecap — Spotify AI Analytics

[🌐 Live site](https://spotrecap.com) · [📦 GitHub](https://github.com/spotrecaps/spotify-ai) · [🗺️ Roadmap](ROADMAP.md) · [📈 Progress report](PROGRESS_REPORT_V5.md) · [🏗️ Architecture](docs/architecture.md) · [🔌 API](docs/api.md) · [☁️ Cloud Run deploy](deploy/gcp/README.md) · [🤖 Dev automation](docs/dev-automation.md) · [📜 Changelog](CHANGELOG.md)

**SpotRecap** is a personal, mobile-first Spotify analytics and music-assistant app. It stores your full listening history in PostgreSQL + `pgvector`, learns your taste over time, and lets you talk to it: ask questions about your history, get dynamic recommendations, build playlists and control playback — with a memory layer (Hindsight + local pgvector) that makes every answer more personal.

**Stack:** Python 3.14 · FastAPI · PostgreSQL 17 + `pgvector` · SQLAlchemy 2.0 · Jinja2 + HTMX + vanilla JS · `uv` · multi-provider LLM rails (LiteLLM, OpenCode, Vertex AI, …) · Hindsight memory · Hypothesis + Playwright tests.

> ⚠️ This is a **personal tool**. Non-Spotify endpoints are open (`CORS: *`, no app-level auth) — do not expose an instance publicly without a gateway in front of it.

---

## Contents

1. [Feature tour](#1-feature-tour)
2. [How it works](#2-how-it-works)
3. [The learning loop](#3-the-learning-loop)
4. [API highlights](#4-api-highlights)
5. [Data model & migrations](#5-data-model--migrations)
6. [Spotify integration & quotas](#6-spotify-integration--quotas)
7. [Configuration](#7-configuration)
8. [Local development](#8-local-development)
9. [Testing & CI](#9-testing--ci)
10. [Deployment](#10-deployment)
11. [Project status & roadmap](#11-project-status--roadmap)
12. [Contributing rules](#12-contributing-rules)
13. [Troubleshooting](#13-troubleshooting)
14. [Further docs](#14-further-docs)

---

## 1. Feature tour

### 💬 Chat (`/`)
The home screen is a full-screen, mobile-first chat with a tool-calling agent (`ToolCallingAgent`, [`ai/agent.py`](src/spotify_ai/ai/agent.py)).
- **Natural-language analytics & control** — "what did I play most in 2024?", "play something mellow", "make a playlist of my late-night songs".
- **Deterministic fast path** ([`ai/fast_path.py`](src/spotify_ai/ai/fast_path.py)) — bare playback commands and top-N stats answer in under a second with zero LLM tokens.
- **Instant Mood / Radio DJ** — `play_mood_mix` tool + `POST /api/spotify/player/dj`, streamed as a `dj_mix` SSE card, with automatic device wake-up.
- **Track cards** hydrated from Spotify URIs with 👍/👎 feedback, and a live-diff **Swap** action for playlist tracks.
- **Living suggestions** — chips that change with the conversation, recent listening, trends and Hindsight recall; inline **"Next ✦"** follow-ups with ↻ appear under the latest assistant reply and get more personal as the thread grows.
- **Thread switcher** drawer, **Taste Pulse** card, inline **✦ Learned** pill (Pin / Undo), slim mobile mini-player and Now Playing pill.
- **Ask Chat everywhere** — most pages have an "Ask Chat" action; on desktop it opens a docked drawer, and `/chat?q=` hands context over losslessly.
- **Multi-rail LLMs** with circuit breakers and fallbacks ([`ai/runtime_llm.py`](src/spotify_ai/ai/runtime_llm.py)), switchable at runtime from Settings.

### 🧠 Memory (Chat → Memory tab)
- **Memory Vault**, **Hindsight Graph** (memories, hubs and links), **Live Log**, **AI Lab** and **Settings** sub-tabs; tabs can be hidden/shown on small screens.
- Unified totals and honest provenance labels (`Hindsight` vs `Local Memory (pgvector)`).
- Offline retry queue for Hindsight writes so nothing learned is lost during outages.

### 🎯 Recommendations (`/recommend`)
- `RecommendService.for_you` ([`services/recommend_service.py`](src/spotify_ai/services/recommend_service.py)) blends pgvector similarity with dynamic re-ranking.
- Controls: **time horizon** (recent / today / week / month / year / all), **mood presets** (late-night, high-energy, focus, chill, melancholy, upbeat, deep-cuts), **Hindsight toggle**, **Novelty / Diversity** sliders, Fresh Picks, Play Mix, ＋Playlist and per-track Chat handoff.
- **AI Curate** — LLM-driven picks using multi-horizon history + Hindsight, resolved to real Spotify tracks.
- Dismiss / feedback signals feed back into ranking.

### 🔭 Discover (`/discover`)
Similar songs (with reasoning), artist discography, explore genres, discover unknown artists and new releases, plus the shared **Recent Pulse** strip.

### 📊 Insights (`/insights`)
Period selector, KPIs, daily/monthly trend, day-of-week, skip rate, mood map, sound radar, taste drift & era explorer, interactive heatmap, **Recent Pulse** (Today/Week/Month × Songs/Artists with Play / Save / Similar / Turn into Playlist) and **What SpotRecap Learned** (deduped, ranked narrative with filters and per-item Explore/Playlist actions).

### 📚 Library, playlists & studio
- `/library`, `/library/liked` (Sync Liked, bulk toolbar), paginated `/playlists` with hide-empty and a 24-hour undo snapshot.
- **Playlist Studio** with write-back and read-back verification against Spotify.
- `/history`, `/time-machine`, `/year-in-review`, `/explore` — each with Chat / Playlist actions.

### ⚙️ Settings & observability
- `/settings`: LLM rails, MCP servers (CRUD), Hindsight and active-learning controls, Spotify OAuth/quota, learning signal toggles (plays / skips / repeats / likes / prompt feedback) and taste directives.
- `/system-status`: Runtime Observability — playback poller (incl. `QUOTA_EXCEEDED`), Hindsight engine, MCP plugins, LLM rail circuits.
- Command palette, PWA shell, and SpotRecap's own `/mcp` server for external agents.

---

## 2. How it works

```mermaid
flowchart LR
  UI["Browser / PWA<br/>Jinja2 + HTMX + JS"] --> API["FastAPI<br/>REST + SSE"]
  API --> AN["AnalyticsService"]
  API --> AI["AI router + ToolCallingAgent"]
  API --> REC["RecommendService"]
  AI --> LLM["LLMClient → LLM rails<br/>LiteLLM / OpenCode / Vertex / …"]
  AI --> MEM["Memory: Hindsight + pgvector"]
  AN --> DB[("PostgreSQL + pgvector")]
  REC --> DB
  MEM --> DB
  API --> SP["Spotify Web API<br/>(+ OAuth broker)"]
  POLL["AdaptivePlaybackPoller"] --> SP
  POLL --> DB
  JOBS["Jobs: discover_daily, enrichment"] --> DB
```

**Chat flow:** `POST /api/chat/query` → intent classifier / fast path → router → handler or tool-calling agent → SSE stream → memory extractor.

```text
src/spotify_ai/
├── ai/          LLM client, agent, intent classifier, router, handlers, memory (store/extractor/injector/scorer), SSE
├── analytics/   AnalyticsService + Pydantic schemas
├── api/         App factory, REST/SSE routes, Spotify OAuth, MCP routes, system status
├── cli/         CLI subcommands (analytics, query, import, enrich, cloud)
├── cloud/ · db/ · config/   Provider-agnostic storage, DB session/queries/ORM, Pydantic settings
├── enrichment/  Lyrics (LRCLIB), cultural, vibe, stats, sentiment pipeline + scrapers
├── services/    Recommend, taste engine, instant DJ, feedback, Spotify rate limiting, playlists
└── web/         Templates, static JS/CSS (chat, recent-pulse, discover hub, command palette)
migrations/      Numbered SQL migrations (latest: 027)
deploy/          gcp/ (Cloud Run + Cloud SQL), aws/ (systemd + Docker), local/
```

---

## 3. The learning loop

1. **Signals** — plays, skips, repeats, likes, 👍/👎, dismissals, and chat prompts (each toggleable in Settings).
2. **Taste engine** ([`services/taste_engine.py`](src/spotify_ai/services/taste_engine.py)) — versioned `taste_profiles` with snapshots and drift.
3. **Memory** — facts extracted from chat are stored in Hindsight (primary) with a local pgvector fallback and an offline retry queue.
4. **Directives** — user-pinned preferences (`/api/learning/directives`).
5. **Application** — memory and taste are injected into chat, living suggestions, recommendation re-ranking and AI Curate; the UI shows what influenced a result.

See [docs/personalization-learning-loop.md](docs/personalization-learning-loop.md) and [docs/memory-strategy.md](docs/memory-strategy.md).

---

## 4. API highlights

Full list in [docs/api.md](docs/api.md); interactive docs at `/docs` when running.

| Area | Endpoints |
|---|---|
| Chat | `POST /api/chat/query` (SSE), `GET /api/chat/suggestions` (`last_user`, `last_assistant`, `turn_count`, `nonce`, `refresh`), `POST /api/chat/suggestions/feedback` |
| Recommendations | `GET /api/recommend/for-you`, `POST /api/recommend/ai-curate`, `POST /api/recommend/similar-reasoning`, `/api/recommend/listening-seeds`, `/api/recommend/discover-stats` |
| Learning | `/api/learning/narrative`, `/api/learning/summary`, `/api/learning/directives`, `/api/learning/signals` |
| Spotify | `/api/spotify/connect`, `/api/spotify/player/dj`, `/api/spotify/playlists/swap-track` |
| Dashboard | `/dashboard/daily-trend` and other analytics routes |
| Platform | `/api/mcp/servers`, `/system-status`, `/mcp` |

---

## 5. Data model & migrations

- ORM models and ~24 direct-SQL query helpers live in [`src/spotify_ai/db/`](src/spotify_ai/db); all DB access goes through `session.py`.
- Vector dimensions are fixed: `feature_vector` = 12d, `semantic_vibe_vector` = 128d, `memory_vector` = 256d. Changing them requires model, query and service updates.
- Apply migrations with `uv run python scripts/apply_migrations.py`. Multi-statement functions must use `$$` quoting.
- Latest: [`027_roadmap_v7_perf_and_memory.sql`](migrations/027_roadmap_v7_perf_and_memory.sql) (six B-tree indexes) — **apply on deploy**.
- Dataset counts and coverage: [docs/dataset-and-operations.md](docs/dataset-and-operations.md). Listening data in the reference dataset ends March 2026 — prefer `--period 365` or explicit date ranges.

---

## 6. Spotify integration & quotas

- OAuth either through the in-app PKCE flow (`SPOTIFY_CLIENT_ID/SECRET/REDIRECT_URI`) or via the **OAuth broker** (`SPOTIFY_BROKER_URL` + `APPWRITE_*`; leave empty for PKCE).
- `AdaptivePlaybackPoller` tracks playback; `services/spotify_rate_limit.py` honours `Retry-After` and surfaces `QUOTA_EXCEEDED` in `/system-status` rather than hammering the API.
- Playlist write-back is verified by reading the playlist back.
- Lyrics come from LRCLIB (key-less; requires a descriptive `User-Agent`, set via `LYRICS_USER_AGENT`).

---

## 7. Configuration

Copy `.env.example` to `.env` and fill in your provider values. Never commit real secrets.

| Variable | Purpose |
|---|---|
| `CLOUD_PROVIDER` | `aws` / `oracle` / `alibaba` / `azure` / `google` (DB + storage backend) |
| `RDS_*`, `ORACLE_*`, … | Database credentials for the chosen provider |
| `LLM_PROVIDER`, `PROXY_ENDPOINT`, `PROXY_TOKEN`, `PROXY_MODEL` | LLM rail / LiteLLM proxy |
| `HINDSIGHT_URL`, `HINDSIGHT_BANK`, `HINDSIGHT_API_URL`, `HINDSIGHT_MCP_URL` | Hindsight memory |
| `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET`, `SPOTIFY_REDIRECT_URI` | Spotify OAuth |
| `SPOTIFY_BROKER_URL`, `APPWRITE_*` | Optional OAuth broker |
| `NEWSAPI_API_KEY` | Optional cultural enrichment |
| `LYRICS_USER_AGENT` | LRCLIB identity |
| `S3_BUCKET`, `ORACLE_NAMESPACE`, `ORACLE_BUCKET`, `CLOUD_STORAGE_PROVIDER` | Optional exports |

Settings are defined in [`config/settings.py`](src/spotify_ai/config/settings.py).

---

## 8. Local development

```bash
uv sync                                  # install deps
bash scripts/dev_up.sh                   # throwaway pgvector DB (:5433) → migrations → fixture → serves :8765
# or against a real DB:
cp .env.example .env
uv run uvicorn spotify_ai.api.main:create_app --factory --host 0.0.0.0 --port 8765
```

Always use `uv run …` (never bare `python`/`pytest`). More: [docs/running-locally.md](docs/running-locally.md).

---

## 9. Testing & CI

```bash
uv run ruff format --check && uv run ruff check
uv run pytest -v --tb=short --ignore=tests/e2e --ignore=smoke
uv run pytest -v --tb=short tests/test_queries_property.py   # Hypothesis
uv run pytest -v --tb=short smoke/ -m live                    # live smoke (real DB)
```

- Async tests use `asyncio.run()` inside sync tests; no `conftest.py` (fixtures per file); HTTP mocked with `httpx.MockTransport`.
- DB-backed tests skip when no Postgres is reachable.
- GitHub Actions ([`.github/workflows/`](.github/workflows)): `tests.yml`, `playwright-qa.yml` (mobile + desktop e2e), `n8n-event-bridge.yml`, `fleet-deploy-mesh.yml`. See [docs/ci.md](docs/ci.md).

---

## 10. Deployment

| Target | How |
|---|---|
| **Google Cloud Run + Cloud SQL (live migration target; DNS cutover pending)** | `scripts/deploy.sh` — Cloud Build → Cloud Run service `spotify-ai`, then `deploy/gcp/verify_deploy.sh` and `smoke/test_deployed.py`. Guide: [deploy/gcp/README.md](deploy/gcp/README.md), plan: [docs/gcp-deployment-plan.md](docs/gcp-deployment-plan.md) |
| **Heroku sidecars (EU)** | LiteLLM proxy (`spotrecap-litellm`), n8n automation hub (`spotrecap-n8n`), Heroku Postgres `essential-0`, Heroku Key-Value Store `mini` |
| **VPS (still serving `spotrecap.com` until DNS cutover)** | systemd + Docker under [`deploy/aws/`](deploy/aws); Hindsight runs as a container. See [docs/aws-deploy.md](docs/aws-deploy.md) |
| **Local** | [`deploy/local/`](deploy/local) and `scripts/dev_up.sh` |

Deploy checklist: run migrations (`scripts/apply_migrations.py`, incl. 027) → deploy → verify script → smoke test. Cost notes: [docs/cost-ladder.md](docs/cost-ladder.md), [docs/cloudsql-cost-and-restore.md](docs/cloudsql-cost-and-restore.md).

### GCP + Heroku deployment (migrated 2026-12-29)

**Live endpoints**

| Service | URL |
|---|---|
| SpotRecap (Cloud Run, IAM-private) | `https://spotify-ai-uousjhgyea-ma.a.run.app` |
| Hindsight (Cloud Run) | `https://hindsight-uousjhgyea-ma.a.run.app` |
| LiteLLM proxy (Heroku EU) | `https://spotrecap-litellm-67da2061f8ac.herokuapp.com` |
| n8n automation hub (Heroku EU) | `https://spotrecap-n8n-0f25b3ff98bc.herokuapp.com/` |
| Cloud SQL connection | `project-fd9154a1-b4b1-47b5-8d2:europe-north2:spotify-ai-db` (private IP `10.75.0.3`) |
| Database backups | `gs://project-fd9154a1-b4b1-47b5-8d2-exports/backups/` |

**Changes in this migration**

- Created Cloud SQL Postgres 17 (Enterprise, `db-g1-small`, backups + PITR) with `spotify` and `hindsight` databases; restored both VPS database dumps and applied migrations through `027_roadmap_v7_perf_and_memory.sql`.
- Copied the required app, LLM, broker, and OAuth secrets into Google Secret Manager and Heroku Config Vars; no secret values are committed.
- Updated `scripts/deploy.sh`, `deploy/gcp/cloudbuild.yaml`, `deploy/gcp/jobs.sh`, `deploy/gcp/verify_deploy.sh`, `smoke/test_deployed.py`, monitoring/backup scripts, and local docs for the new project, URLs, private IP, and Heroku LiteLLM/background LLM rails.
- Deployed SpotRecap and Hindsight to Cloud Run plus 10 Cloud Run Jobs and 10 Cloud Scheduler triggers in `europe-north2`.
- Deployed Heroku EU sidecars: LiteLLM proxy, n8n, Heroku Postgres `essential-0`, and Heroku Key-Value Store `mini`.
- Updated this README and `deploy/gcp/README.md` with endpoints, resources, verification, DNS cutover records, and costs.

- **Project / region:** `project-fd9154a1-b4b1-47b5-8d2` — `europe-north2` (Stockholm).
- **SpotRecap Cloud Run:** `https://spotify-ai-uousjhgyea-ma.a.run.app` — 2 vCPU / 2 GiB, min 0, max 3, request timeout 3600 s; runtime SA `spotify-ai-run@project-fd9154a1-b4b1-47b5-8d2.iam.gserviceaccount.com`. The service stays **IAM-private** (anonymous → 403) until an access decision is made for the public cutover.
- **Cloud SQL:** `spotify-ai-db` — PostgreSQL 17 Enterprise, `db-g1-small`, ZONAL, 20 GiB, backups + PITR on, private IP `10.75.0.3`. Databases: `spotify` with `vector`; `hindsight` with `vector`, `btree_gin`, `pg_trgm`.
- **Hindsight Cloud Run:** `https://hindsight-uousjhgyea-ma.a.run.app` — 2 vCPU / 4 GiB, min 0, max 1, reads the `hindsight` database on the same Cloud SQL instance. It runs with `all` ingress and no auth so Cloud Run-to-Cloud Run calls succeed; first request after idle can take ~50 s (app recall falls back to pgvector while cold). Keep-alive costs extra if `min-instances` is raised.
- **Background work:** `deploy/gcp/jobs.sh` provisions **10 Cloud Run Jobs** and **10 Cloud Scheduler triggers** (`europe-west1`, `Europe/Stockholm`, `*/30`, hourly, daily, weekly). Smoke-execute one with `gcloud run jobs execute spotify-ai-snapshots --region=europe-north2 --project=project-fd9154a1-b4b1-47b5-8d2 --wait`.
- **Secret Manager secrets (names only — never commit values):** `spotify-db-password`, `hindsight-db-password`, `hindsight-database-url`, `spotify-client-id`, `spotify-client-secret`, `appwrite-api-key`, `spotify-app-api-key`, `proxy-token`, `opencode-go-api-key`, `redis-url`. Cloud Run binds them with `--set-secrets`; the runtime service account has `secretmanager.secretAccessor`.
- **Data migration and backups:** the VPS `spotify` and Hindsight PostgreSQL dumps were taken before migration and saved locally under `~/migration-backups/` and off-host at `gs://project-fd9154a1-b4b1-47b5-8d2-exports/backups/` (`spotify-app-20261229.sql.gz`, `hindsight-20261229.sql.gz`). The restored `spotify` database has 27 applied migrations including `027_roadmap_v7_perf_and_memory.sql` and all six performance indexes.
- **Heroku (EU region):**
  - LiteLLM proxy: `https://spotrecap-litellm-67da2061f8ac.herokuapp.com` — Standard-2X dyno; `PROXY_ENDPOINT=https://spotrecap-litellm-67da2061f8ac.herokuapp.com/v1/chat/completions`, `PROXY_MODEL=spotify-chat`, `PROXY_TOKEN` bound from Secret Manager `proxy-token`. Its model list is `spotify-chat`, `spotify-chat-cheap`, `spotify-chat-pro` on OpenCode Go.
  - n8n automation hub: `https://spotrecap-n8n-0f25b3ff98bc.herokuapp.com/` — Standard-2X dyno, Heroku Postgres `essential-0`, Heroku Key-Value Store `mini`; set `REPLICA_N8N_BASE_URL` / `CLOUDY_N8N_BASE_URL` to that URL. The Key-Value Store URL is stored in Secret Manager as `redis-url`; the app does not consume it yet.
- **Verify:**
  ```bash
  bash deploy/gcp/verify_deploy.sh --tag "$(git rev-parse --short HEAD)" \
    --url https://spotify-ai-uousjhgyea-ma.a.run.app
  uv run python smoke/test_deployed.py --tag "$(git rev-parse --short HEAD)" \
    --url https://spotify-ai-uousjhgyea-ma.a.run.app
  ```
  Also check `/health` (`db_available` + `ai_available`), `/api/system/status` (`db_connected`, `llm_provider=proxy`, `llm_model=spotify-chat`), and Hindsight `/health`.
- **DNS cutover for `spotrecap.com` (not applied yet — current A records point at the onecom VPS `164.37.124.101`):**
  1. Verify ownership of `spotrecap.com` in the new Google account and create Cloud Run domain mappings for `spotrecap.com` and `www.spotrecap.com` → service `spotify-ai` in `europe-north2`.
  2. Replace the apex DNS records with Cloud Run's records:
     - `spotrecap.com` **A:** `216.239.32.21`, `216.239.34.21`, `216.239.36.21`, `216.239.38.21`
     - `spotrecap.com` **AAAA:** `2001:4860:4802:32::15`, `2001:4860:4802:34::15`, `2001:4860:4802:36::15`, `2001:4860:4802:38::15`
     - `www.spotrecap.com` **CNAME:** `ghs.googlehosted.com`
  3. Leave `spotrecap.cloud` on the VPS until the new domain answers and is verified.
  4. Resolve access: the Cloud Run service currently rejects anonymous traffic; choose IAM/public access or an authenticated front door, and set `SESSION_SECRET` / `SESSION_PASSWORD` if enabling the app’s owner login gate.
  - Spotify OAuth redirect URI is configured as `https://spotrecap.com/api/spotify/callback`; `/api/spotify/login` emits that `redirect_uri` (built-in PKCE flow; broker disabled). The Spotify dashboard must list the same callback.
- **Estimated monthly cost:** GCP ≈ **$33–40/month** (Cloud SQL dominates: `db-g1-small` ~$25.55 + storage ~$3.40 + backups; Cloud Run scale-to-zero; 10 scheduler jobs); Heroku ≈ **$108/month** (LiteLLM Standard-2X $50 + n8n Standard-2X $50 + Postgres Essential 0 ~$5 + Key-Value Store Mini $3), so the `$300` Heroku credit lasts ~2.8 months. LLM provider usage is billed separately through LiteLLM.

---

## 11. Project status & roadmap

- **Delivered:** Roadmap v6 and v7 (performance indexes, instant DJ, fast path, thread switcher, memory/Hindsight hardening, system status) and follow-ups #38–#41: Memory tab layout fix, dynamic Recommendations/Discover, Insights dedupe + Recent Pulse, living mid-chat suggestions.
- **Known issues:** see [docs/known-issues.md](docs/known-issues.md) (e.g. Spotify daily quota exhaustion, Hindsight shown as degraded on `/system-status` when unreachable, some LLM rails with open circuits when keys are missing).
- **Next:** migration to Google Cloud + Heroku sidecars is deployed and verified (§10); remaining work is domain verification, DNS cutover for `spotrecap.com`, and the public-access/IAM decision. See [ROADMAP.md](ROADMAP.md), [docs/roadmap-history.md](docs/roadmap-history.md) and tracker [#58](https://github.com/spotrecaps/spotify-ai/issues/58).

---

## 12. Contributing rules

Full rulebook: [AGENTS.md](AGENTS.md) (mirrored in `CLAUDE.md` / `GEMINI.md`).

- Branch from `master`; no direct pushes; one logical change per commit.
- `uv run` for everything; type hints everywhere; no `from __future__ import annotations`, no `# type: ignore`, no local imports or `TYPE_CHECKING`.
- Write tests alongside code; run ruff + pytest before committing.
- AI-assisted commits end with `Co-Authored-By: Claude <noreply@anthropic.com>`.
- Never commit secrets.

---

## 13. Troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| Empty analytics for short periods | Data ends March 2026 — use `--period 365` or explicit dates |
| Chat answers fail / slow | Check `/system-status` for open LLM circuits; verify `PROXY_ENDPOINT` / keys |
| Memory shows "Local Memory (pgvector)" | Hindsight unreachable; writes are queued and retried |
| Spotify actions fail with quota error | `QUOTA_EXCEEDED` — wait for the `Retry-After` window |
| DB tests skipped | No Postgres reachable; run `scripts/dev_up.sh` |

---

## 14. Further docs

[docs/dataset-and-operations.md](docs/dataset-and-operations.md) · [docs/architecture.md](docs/architecture.md) · [docs/database-architecture.md](docs/database-architecture.md) · [docs/deployment-status.md](docs/deployment-status.md) · [docs/github-and-n8n-architecture.md](docs/github-and-n8n-architecture.md) · [docs/dev-automation.md](docs/dev-automation.md) (Copilot / DeepSeek / Replica VPS fleet notes, previously in this README)
