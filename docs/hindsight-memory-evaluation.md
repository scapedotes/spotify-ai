# Hindsight as the app's main memory — feasibility review

Scope: read-only review of `src/spotify_ai/ai/memory/` (mtime 2026-11-09) against the live Hindsight
instance on this host. Nothing under `src/`, `deploy/` or `migrations/` was modified. Every claim below
cites a file:line, a command output, or the live OpenAPI document (`http://localhost:8888/openapi.json`,
Hindsight HTTP API 0.10.0, 71 paths).

---

## 1. Current design

| Aspect | Implementation | Evidence |
|---|---|---|
| Store | one Postgres table `conversation_memory` (id, session_id, memory_type, memory_text, memory_vector, created_at, last_recalled_at, sentiment_score, mood_tag) | `migrations/001_schema_expansion.sql:52-60`, `006_memory_sentiment.sql:7-9` |
| Vector | `VECTOR(768)`, HNSW `vector_cosine_ops`, fastembed `BAAI/bge-base-en-v1.5` | `migrations/008_memory_vector_768.sql:10-16`, `src/spotify_ai/config/settings.py:111` |
| Memory kinds | `preference`, `observation`, `behavioral_pattern`, `sentimental` | `ai/memory/extractor.py:16-18` |
| Write path | after each turn the router awaits `post_process` → LLM extraction (max_tokens=2048, temp 0.1) → sentiment scoring → INSERT with embedding | `ai/router.py:179-181`, `routes.py:101`, `extractor.py:74-79`, `store.py:104-128` |
| Read path | pre-turn recall: embed question → `1 - (memory_vector <=> :q) >= 0.7`, top-5 → one synthetic `memory_context` message prepended | `injector.py:71-77`, `injector.py:100`, `store.py:368-377` |
| Fallbacks | freshness recall (`top_k=3`) when vector recall is empty or the question is a greeting | `injector.py:78-91`, `injector.py:102-119` |
| Namespacing | `session_id` string, defaulting to `"default"` — client-supplied, not bound to a Spotify user | `ai/router.py:74`, `store.py:169` |
| Conversation history | in-process dict, lost on restart; the module docstring says a DB-backed store should replace it | `ai/context.py:1-6`, `context.py:29` |
| TTL / retention | none in code or schema; listed as an open gap ("Add TTL on conversation_memory rows") | `ROADMAP.md:195` |
| Deletion | `DELETE /api/memory/{memory_id}` (single row) | `api/ui_routes.py:211-212`, `ROADMAP.md:190` |
| Data volume | docs record `conversation_memory — 0 rows` | `docs/database-architecture.md:321` |
| Cost per turn | 1 extra LLM call (≤2048 output tokens) + 2 local bge embeddings (free, CPU) + ~5 short lines injected | `extractor.py:74-79`, `embedding.py:52`, `injector.py:121-131` |

Structural gaps visible from the code: no per-user isolation (a single `"default"` namespace), no TTL, no
keyword arm, no rerank, no entity/timeline modelling, and `ai/cold_path_promotion.py` is an unused script
(`normalize_hot_cache_entries` → JSONL) that no module imports (grep for its symbols outside `ai/memory/`
returns only its own file).

## 2. Hindsight capabilities (evidence)

**How it is exposed.** A docker container, not a systemd unit (`systemctl list-units | grep -i hindsight`
→ empty; `docker ps` → "failed to connect to the docker API ... /var/run/docker.sock"; the daemon runs on
the Windows side and the port is forwarded into WSL).

- `docker-compose.hindsight.yml:3` `image: ghcr.io/vectorize-io/hindsight:latest`
- `:5-7` ports `8888:8888`, `9999:9999`; `:12` embedded Postgres on the `hindsight-data` volume
- `:55-56` `HINDSIGHT_API_LLM_PROVIDER=litellm`, `HINDSIGHT_API_LLM_MODEL=openai/opencode-go/deepseek-v4.1-flash`
  (extraction + reflect both run on that model; `:58` base URL `host.docker.internal:20128/v1`)
- MCP is a first-class feature of the build, not a compose flag here: `GET /version` →
  `{"api_version":"0.10.0","features":{"observations":true,"mcp":true,"worker":true,...}}`
- Hermes MCP client entry: `~/.hermes/config.yaml:879-881` `url: http://localhost:8888/mcp/hermes/`
- three stdio shims run per agent session: `ps aux | grep hindsight` → 3× `node .../.hindsight/coding-agents/dist/mcp-server.js`

**There is a full non-MCP HTTP API.** `GET /openapi.json` → `{"openapi":"3.1.0","info":{"title":"Hindsight
HTTP API"... "version":"0.10.0"}}`, 71 paths under `/v1/default/banks/{bank_id}/...`; `GET /health` →
`{"status":"healthy","database":"connected","db_pool_max":100}`. So a server-side FastAPI app does not need
MCP at all — it can call REST directly.

**Auth model: none.** The document declares `security: None` and `components.securitySchemes: {}`; the
port binds `*:8888` (`ss -ltnp | grep 8888`). Anything that reaches port 8888 can read or delete any bank.

**Live state (bank `hermes`, `GET /v1/default/banks/hermes/stats`):** `total_nodes: 11728`,
`total_links: 407483` broken down as `semantic: 289180, temporal: 109497, entity: 7831`,
`total_observations: 4228`, `total_documents: 848`, `failed_operations: 435` of 7,883 total (5.5%),
`failed_consolidation: 42`. Fact types are `world`/`experience`/`observation` — a typed memory
model the app does not have.

**Retrieval is hybrid + reranked.** A `POST .../memories/recall {"budget":"low"}` result carries
`"scores": {"final":0.847,"reranker":0.788,"semantic":0.766,"keyword":0.400}` — four scoring stages.
The same response returns an `entities` map (95 entities for one query) with per-entity observations, and
each hit carries `occurred_start`/`occurred_end`/`mentioned_at`. `RecallRequest` exposes `budget`
(low/mid/high, default mid), `types`, `min_scores` per stage, `tags`/`tag_groups`, `temporal_window`,
`trace`, `max_tokens` (default 4096); `RetainRequest` accepts `items[]` with `timestamp`, `entities`,
`tags`, `document_id`, `update_mode` (replace/append), `async`.

**Bank-scoped API surface (relevant subset):** `PUT|DELETE /v1/default/banks/{bank_id}`,
`GET /banks/{id}/config`, `POST /memories` (retain), `POST /memories/recall`, `POST /reflect`,
`PATCH /memories/{memory_id}` (curate), `DELETE /memories` (clear bank), `DELETE /documents/{document_id}`,
`POST /consolidate`, `GET /entities`, `GET /graph`, `GET /mental-models`.

**Measured latency** (same host, WSL→forwarded port; `curl -w time_starttransfer`):

| call | budget | result |
|---|---|---|
| recall, cold | low | 5.02 s |
| recall, warm | low | 2.55 s / 3.02 s |
| recall, warm | mid | 8.06 s |

At 11.7k facts. A default `recall` returned **50 results / 67 KB** — the prompt budget must be capped
explicitly (`max_tokens`), otherwise it dwarfs the app's current ~5 lines.

## 3. Comparison

| Dimension | Current (Postgres + pgvector) | Hindsight 0.10.0 | Winner |
|---|---|---|---|
| Write path | synchronous LLM extract per turn (`router.py:181`), single INSERT | async retain + LLM fact extraction + background consolidation into observations (`RetainRequest.async`, `/consolidate`) | Hindsight (decouples turn latency, but adds another LLM+queue) |
| Retrieval | cosine top-5, threshold 0.7, no keyword, no rerank (`store.py:368-377`) | semantic + BM25 keyword + reranker, `min_scores`, budget tiers (live `scores` object) | Hindsight |
| Entities / timeline | none; only free-text + mood tag | 7.8k entity links, 109k temporal links, `occurred_start`, entity pages | Hindsight |
| Multi-tenant | one `session_id` namespace, default `"default"` (`router.py:74`) | banks are namespaces (`PUT /banks/{id}`); tags for sub-scoping | Hindsight (but per-user banks = 1 bank/user to operate) |
| Latency budget | single indexed ANN query, tens of ms (not measured live — §7) | 2.5–3.0 s warm low, 8.1 s mid, measured | Current, by ~2 orders of magnitude |
| Self-host | already self-hosted, same DB as analytics | self-hosted container, own embedded Postgres outside Cloud SQL | Current |
| Data residency | GCP Cloud SQL (`_env`: `GCP_HOST/PORT/DB`) | docker volume on this host, plus external LLM (LiteLLM→DeepSeek) for extraction | Current |
| GDPR deletion | row-level `DELETE /api/memory/{id}` | **no** `DELETE /memories/{memory_id}`; only clear-bank or delete-document | Current |
| Ops | zero extra services | 1 container + volume + LLM dependency; 435 failed ops already | Current |
| Migration effort | — | ~700 LOC of memory code to re-point (`store.py` 420, `extractor.py` 126, `injector.py` 132), table effectively empty | Hindsight (cheap, because there is nothing to migrate) |
| Cost per turn | 1 LLM call ≤2k tokens | retain extraction + consolidation + rerank inference; recall itself is cheap | Current |

## 4. Verdict

**(b) Hybrid — Hindsight for conversational/episodic memory, Postgres for deterministic analytics facts.**
Not (a), and not a straight (c).

Reasons, in order of weight:

1. **Retrieval quality is a real, measured gap, not a vendor claim.** The live service returns
   reranker/keyword/semantic scores, entity observations and temporal windows; the app returns cosine
   top-5 with a hard 0.7 threshold and a freshness fallback (`store.py:368-377`, `injector.py:78-91`).
   For "what did I say about jazz in spring?" the current design structurally cannot answer.
2. **The migration is nearly free, so the option is worth keeping open.** The table is documented at 0
   rows (`docs/database-architecture.md:321`), the memory layer is ~700 LOC behind three clean classes
   (`MemoryStore`/`MemoryExtractor`/`MemoryInjector`), and Hindsight has a plain REST API — no MCP, no
   SDK lock-in.
3. **But the latency and deletion profiles disqualify a straight replace today.** 2.5–3.0 s added to
   every chat turn in front of an SSE stream, on an unauthenticated `*:8888` endpoint, with bank-level
   deletion granularity, is a worse product than what exists. Analytics facts (top artists, skip rates,
   audio features) must stay in SQL regardless — they are deterministic, exact-match, and cheap.

So: Hindsight owns the *narrative* memory (what the user said, felt, and when), Postgres owns the
*facts* (what the data says). The gate is P0's latency number.

## 5. Phased plan

**Table mapping**

| Existing | Hindsight concept |
|---|---|
| `conversation_memory.memory_text` | `MemoryItem.content` |
| `memory_type` (preference/observation/behavioral_pattern) | fact `type` (`world`/`experience`) or `metadata.memory_type` |
| `sentiment_score`, `mood_tag` | `metadata.sentiment`, `metadata.mood` + `tags: ["mood:happy"]` |
| `session_id` | `document_id` (one document per session/turn) **or** a per-user bank |
| `created_at` | `MemoryItem.timestamp` |
| `last_recalled_at` | not modelled — track in Postgres if needed for freshness ranking |
| `track_features`, materialized views, `play_history` | **stay in Postgres** — never retained into Hindsight |

**P0 — spike (½ day, no app changes).** New bank `spike::spotify`, prove latency at the app's real size:
```bash
B=http://localhost:8888/v1/default/banks/spike::spotify
curl -s -X PUT $B -H 'Content-Type: application/json' -d '{"name":"spike","mission":"Spotify listener mood and preferences"}'
curl -s -X POST $B/memories -H 'Content-Type: application/json' -d '{"items":[{"content":"User loves 90s hip-hop for its nostalgic feel","timestamp":"2026-11-01T20:00:00Z","document_id":"sess-1","tags":["mood:happy"],"metadata":{"memory_type":"preference","sentiment":"0.82"}}],"async":false}'
curl -s -X POST $B/memories/recall -H 'Content-Type: application/json' -d '{"query":"what music makes me nostalgic","budget":"low","max_tokens":600}'
```
Exit criteria: retain→recall visible in <10 s; **recall p95 < 800 ms** at 5k facts with `budget:"low"`,
`max_tokens:600`; ≤12 results returned. If p95 > 800 ms, stop at (c) and instead fix the pgvector layer
(add a `session_id`→user migration, a keyword arm via `tsvector`, and TTL).

**P1 — shadow read (read-only, 1 sprint).** `MemoryInjector` calls both stores, injects only the current
one, and logs both result sets + latency to `enrichment_jobs.result`. Score offline: does Hindsight
surface a memory the pgvector path missed, and vice versa. No user-visible change.

**P2 — dual write.** `MemoryExtractor` retains into Hindsight (`async:true`, `document_id=<session>:<turn>`,
`update_mode:"append"`) while keeping the INSERT. Postgres stays authoritative for rollback. Backfill
existing rows through the same call with original `created_at` as `timestamp`.

**P3 — cutover + rollback.** Flip a `memory_backend` setting: `pgvector` | `hindsight` | `both`.
Rollback = one config value, because Postgres is never stopped and P2 keeps it warm. Delete the spike
bank at the end: `curl -X DELETE $B`.

What breaks on the Spotify per-user model: Hindsight has no user field — isolation is either one bank per
Spotify user (operationally heavy: bank config, LLM health, consolidation per user) or one bank with
`tags`/`tag_groups` scoping. Choose one bank + `tags: ["user:<id>"]` and enforce the tag filter
server-side, because the recall API will happily return another user's memories if the tag is omitted.

## 6. Risks

- **Latency**: 2.5–3.0 s measured at `budget:"low"` on 11.7k facts; the app is a streaming chat UI and
  this lands before the first token. Must be shadowed in P1, not assumed.
- **No auth**: `security: None`, `securitySchemes: {}`, bound to `*:8888`. One user's memories plus every
  agent's memory are readable by anything on the host. Do not expose beyond loopback; add a reverse proxy
  with a token if the app ever leaves this host.
- **Deletion granularity**: no `DELETE /memories/{memory_id}`. GDPR erasure must go through
  `DELETE /documents/{document_id}` (hence `document_id` per session/turn) or `DELETE /banks/{id}` (all of
  a user). Getting `document_id` wrong makes a user's data un-erasable without wiping the bank.
- **Reliability**: 435 failed operations and 42 failed consolidations already present; retention is
  LLM-dependent, and a dead upstream silently produces empty memories (`docker-compose.hindsight.yml:44-46`
  documents exactly that failure with the previous Gemini rails). The app currently degrades to "no
  memories"; Hindsight would degrade the same way but less visibly.
- **Two stores, two truths**: divergence between Postgres memories and Hindsight facts is invisible to the
  user. P1 needs an explicit disagreement metric before P2.
- **Second data plane**: Cloud SQL (`GCP_HOST/GCP_PORT/GCP_DB` in `.env`) is the compliance boundary;
  Hindsight keeps its own embedded Postgres in a docker volume. Backups, retention and residency must be
  added to the ops story. A stray `qdrant` container is also listening on 127.0.0.1:6333/6334
  (`docker-compose.hindsight.yml:80-85`, confirmed with `ss -ltn`) — its role is undocumented.
- **Prompt bloat**: default recall returned 50 results / 67 KB. Without `max_tokens` and a result cap, the
  injection would cost more tokens than the answer.

## 7. What I could not verify

- **pgvector recall latency in production**: `psql` against the cloud-sql-proxy endpoint failed with
  `FATAL: password authentication failed for user "spotify_ai"` (127.0.0.1:5432, `GCP_*` from `.env`), so
  the "tens of ms" figure is an inference from the HNSW index, not a measurement.
- **Actual row count of `conversation_memory`**: same auth failure; only the doc claim of 0 rows
  (`docs/database-architecture.md:321`) is citable, and that doc still says `vector(256)`, i.e. it predates
  migration 008.
- **Hindsight's embedding model and dimension**: not exposed by `/banks/{id}/config` (grep for
  `embedding|dim` returns nothing) and the container env in the compose file sets no embedder. Unknown
  whether recall embeddings would need re-computation on a model change.
- **Container introspection**: `docker ps`, `docker inspect`, `ss -ltnp` (even with sudo) cannot see the
  process — the daemon runs on the Windows host, so CPU/memory limits, image digest and log access are
  inferred from the compose file only.
- **Whether Hindsight's `budget:"high"`/`reflect` are usable in a chat turn**: not timed; `reflect` is an
  LLM loop (`HINDSIGHT_API_REFLECT_LLM_TIMEOUT=90`) and was deliberately not exercised to avoid writes.
- **Per-user bank cost**: no data on LLM spend per bank; `llm-requests/stats` exists but the bank was idle
  during this review.
