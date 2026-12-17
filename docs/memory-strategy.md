# Memory strategy — what "better memory" should mean here

Decision document. Written 2026-09-26 against measured state. The question it answers:
*should the product use Hindsight as its semantic memory, and does that need a small VM on
Google Cloud?*

## Short answer

**No to both, as the product's memory layer.** Keep the product's memory inside the product
(Postgres + pgvector, embeddings computed in-process). Hindsight is an *agent* memory service and
belongs where it already is — behind the agent, not behind the UI. A small VM is not needed for
anything in this roadmap; the only case that would justify one (hosting the LiteLLM/9Router proxy
that Cloud Run cannot reach) is better solved by using Vertex natively, which is already
provisioned.

## What memory exists today (measured)

| Store | Rows | What it holds | How it is produced |
|---|---|---|---|
| `conversation_memory` | **106** (45 `observation`, 4 `behavioral_pattern`, 57 `preference`) | chat-visible facts about the listener | written by the memory layer; 768-d vector column added in `migrations/008_memory_vector_768.sql`, sentiment in `006`, freshness index in `002` |
| `taste_profiles` | **21** versions, v21 confidence 0.9961 over 42,626 plays | the learned taste model (genre/artist affinity, mood mix, novelty, diversity, narrative) | recomputed by the learning loop from listening history + enrichment |
| `semantic_vibe_vectors` | **497** | dense vector per track for vibe similarity | enrichment pass (coverage is the problem — KI-009) |
| `cultural_references` | **383** | external cultural context per artist/track | scrapers (KI-010) |
| `track_features` | 79,560 / 84,968 tracks | Spotify audio features | imports + backfills |

Embeddings are computed **in-process** by `fastembed` (ONNX, `BAAI/bge-base-en-v1.5`, 768-d), baked
into the container image at build time so a cold start does not download ~130 MB. That detail
matters for the decision: **embedding costs nothing per call and adds no network dependency.**

So the product already has a memory *schema*. What it lacks is memory *volume, retrieval quality and
lifecycle* — not a different database.

## Option A — improve the in-product memory (recommended)

Keep Postgres as the single memory store and fix the four things that are actually weak:

1. **Coverage.** Nothing writes memories automatically today. Add write-back from the chat turn, the
   ingest jobs and the enrichment passes, with an explicit rule per source (what is worth remembering
   and why). Target: hundreds of rows, not 18.
2. **Retrieval quality.** Today it is vector similarity plus a freshness index. Move to hybrid:
   Postgres full-text (`tsvector`) + pgvector + reciprocal-rank fusion, then rerank. This is the
   single biggest quality win for "does it recall the right thing".
3. **Lifecycle.** Importance, decay, consolidation (merge near-duplicates), provenance (`source`,
   `observed_at`, `confidence`), and a rule for what gets superseded. Without this a memory store
   becomes noise as it grows.
4. **Evaluation.** A small fixture set of (question → memory that must be recalled) so a change to
   retrieval can be scored instead of eyeballed. `tests/` already has the shape for this.

Cost: **$0** additional infrastructure. Effort: 1–2 focused sessions. Risk: low.

## Option B — Hindsight as the product's semantic memory

Hindsight is a real service, already running on the WSL host (compose `hoffe`, image
`ghcr.io/vectorize-io/hindsight:latest`, healthy, **≈0.7–1.1 GiB RSS** (point-in-time and
load-dependent: ~1.08 GiB measured under load, ~700 MiB idle), API `:8888`, UI `:9999`). Its
REST surface is 71 OpenAPI paths, **62 of them bank-scoped** under `/v1/default/banks/{bank_id}/…`: `memories/list`,
`memories/recall`, `graph`, `memories/dry-run-extract`, `prompts/preview`, `memories/{id}/history`,
`metrics`, `health/ready`. It does genuinely more than the app's memory layer: fact extraction,
entity resolution, a knowledge graph, mental models, reflection.

Why it is still the wrong layer for the product:

- **It is agent-shaped.** Bank-scoped, prompt-driven extraction, no notion of the product's users,
  permissions, or UI. The app would have to wrap all of that anyway.
- **It needs its own stateful runtime.** The service plus its Postgres. Its volume must mount at
  `/home/hindsight/.pg0` or the bank is silently lost on recreate — an operational trap that has
  already bitten once.
- **It depends on a throttled LLM.** Extraction runs on `vertexai/gemini-3.7-flash`, which is
  capacity-throttled: a 429 makes a retain fail with `500 Fact extraction failed`. A product feature
  that fails when Google is busy is not a feature.
- **Two memory stores.** The product would then have memories in Postgres (taste, vibe, cultural)
  *and* in Hindsight, with no cheap way to keep them consistent.
- **Cost of hosting it properly** (if it must be reachable from Cloud Run): VM ≈ **$13–27/month**
  (see below) or Cloud Run + a second Cloud SQL instance ≈ **$35+/month**.

## Option C — hybrid, and what I would actually do

- **Product memory stays in Postgres** (Option A). It is already deployed, already free at the
  margin, and it is the only store the UI can query without a new hop.
- **Hindsight stays the agent's memory** — where it already lives and where its strengths (graph,
  reflection, mental models) pay off, e.g. for the agents maintaining this repo.
- **If LLM-extracted facts are wanted inside the product**, do not adopt the service: port the idea
  into a **Cloud Run Job** that calls Vertex with the same "extract durable facts from this turn"
  prompt and writes `conversation_memory` rows. That keeps one store, one schema, one backup story,
  and runs on infrastructure that is already paid for.

Revisit Option B only if **all** of these become true: the product needs entity-level reasoning over
memory (not just recall), multi-user or multi-tenant memory becomes real, and the extra
$13–35/month plus a stateful service is an acceptable price for it.

## The "small VM on Google" question

Nothing in the roadmap needs a VM. The candidates that usually motivate one:

| Candidate use | Verdict |
|---|---|
| Hosting Hindsight for the product | No — Option C. If forced: `e2-small` (2 GB) is *tight* against a ≈0.7–1.1 GiB baseline plus Postgres; `e2-medium` (4 GB) is the honest size. europe-north2 has **no** free-tier VM (free `e2-micro` exists only in `us-west1`/`us-central1`/`us-east1`), so expect ≈ **$13/mo** (e2-small) to ≈ **$27/mo** (e2-medium) plus ~$2 disk, and you own OS patching. |
| Hosting the LiteLLM/9Router proxy so the cloud app can keep using it | No — this is what KI-001 is about. A VM with the proxy would add a public endpoint, key rotation to maintain, and monthly cost, to replace something Vertex already does inside the project with the existing service account. |
| Running the ingest/enrichment schedule | No — Cloud Run Jobs + Cloud Scheduler cost ≈ $0 at this volume and need no patching. |
| A tunnel/relay to the WSL host | No — do not make the deployment depend on a machine in the flat. |

**If a VM is ever wanted anyway** (e.g. to keep the proxy rail for cost reasons): `e2-small`,
`europe-north2-b`, 20 GB `pd-balanced`, no public IP (IAP tunnel or Tailscale for access),
`--no-address` + OS Login, and the proxy bound to localhost with Cloud Run reaching it over the VPC.
Estimated ≈ **$15/month** all-in.

## The write-back, as built (roadmap F-9, 2026-09-28)

Option A's first point — *coverage* — is now implemented. There is one writer,
`spotify_ai.ai.memory.write_back.MemoryWriteBack`, and four explicit rules, one
per source. A rule is a named predicate with a threshold and a confidence, not a
prompt:

| Source | Rule | What it remembers | Confidence |
|---|---|---|---|
| chat turn | `chat.turn_extraction` | a statement about the listener that the post-turn extractor read out of one exchange, when it is a sentence (≥ 12 characters) and not an acknowledgement | 0.70 |
| ingest | `ingest.new_likes` / `ingest.new_follows` / `ingest.new_memberships` | one memory per sync that *added* something: new Liked Songs, new followed artists, new playlist memberships | 0.90 |
| ingest | `ingest.play_volume` | the play history grew by ≥ 25 newly-seen plays — a bulk sync is otherwise not a fact about the listener | 0.90 |
| enrichment | `enrichment.sound_filled` | the most-played track whose sound data the pass just filled in, if the owner has played it ≥ 25 times | 0.60 |
| feedback | `feedback.explicit_signal` | a deliberate like / dislike / save / unsave, stated as a sentence. Implicit signals (play, skip, repeat) stay taste evidence and are never memories | `min(1, \|weight\| / 1.5)` |

**Provenance is required, and it is stored with the memory.** Every write goes
through `MemoryStore.store_memory(..., provenance=MemoryProvenance(...))`, which
has no default: an incomplete provenance raises, and the memory row and its
provenance row commit in one transaction. The provenance row lives in
`app_feedback` (`signal = 'remember'`), whose columns are already the triple the
roadmap names — `source`, `created_at` (`observed_at`), `weight`
(`confidence`) — plus `context` for the rule, the memory id and the two fields
restated by name.

**Why there is no migration for this.** A `conversation_memory` column would
have been the obvious home, and it is not available: an agent may not reconfigure
the live database, and a migration that live has not applied makes KI-023's
rebuild-versus-live parity guard fail — the guard compares `public`, so any new
column there is drift until the owner runs `scripts/apply_migrations.py`. The
campaign's own precedent for this is F-11's retirement flag in `sync_state`.
When the owner does apply a migration (F-10 needs one for lifecycle), moving
these three fields onto `conversation_memory` is a mechanical change behind
`MemoryProvenance`'s two functions.

Recall now reaches these memories: a write from ingest, enrichment or feedback is
filed under the session `global`, and the four recall queries answer for
`session_id IN (<this session>, 'global')` — a fact learned from the owner's own
listening is not the property of the turn that happened to ask.

## Retrieval, as built (roadmap F-5, 2026-09-28)

M-2 is implemented: recall is hybrid, and the number the roadmap asked for is measured rather than
claimed. `spotify_ai.ai.memory.retrieval` runs two **Postgres-native lanes** and fuses them:

| Stage | What it does | Where the reasoning lives |
|---|---|---|
| vector lane | `memory_vector <=> :query_vec`, best cosine first (the HNSW index from migration 008) | `_vector_lane` |
| lexical lane | `to_tsvector('english', memory_text) @@ websearch_to_tsquery(...)`, ranked by `ts_rank_cd` | `_lexical_lane` |
| fusion | weighted reciprocal-rank fusion, `Σ weight / (k + rank)` | `RRF_K`, `LANE_WEIGHTS` |
| rerank | a *bounded* adjustment: `fusion × (1 + 0.2·coverage + 0.1·recency)` | `RERANK_W_COVERAGE`, `RERANK_W_RECENCY` |

One detail of the lexical lane was measured too: its tsquery is the question's **content words joined
with `or`**. Handing `websearch_to_tsquery` the whole question instead *ands* them — that form matched
only 7 of the 33 cases and scored 21.2 % hit@3, against this lane's 87.9 %.

Three values were set by measurement, not by taste, and each constant carries its evidence: **k = 10**
(the paper's 60 flattens rank 1 and rank 20 into the same number on a store of tens of rows — with
k = 60 a lexical ghost at rank 9 outranked the vector lane's rank 1), **lane weights 1.0 / 0.5** (the
lexical lane is an `or` of the question's words, so word overlap can manufacture agreement; at equal
weights "How long is my journey to work?" returned a memory about a car journey above the commute
memory the vector lane ranked first), and a **multiplicative rerank** (an additive one let a
0.1-weighted recency term, whose range is the same size as the whole fusion range here, demote a
memory both lanes ranked first down to fourth).

Wiring: `MemoryStore.recall_hybrid` embeds the query, runs both lanes, fuses, reranks and stamps
`last_recalled_at`. `MemoryInjector` uses it by default for a real question; `retrieval="vector"`
keeps the pre-F-5 path — cosine with its 0.7 floor — and a store that does not implement
`recall_hybrid` falls back to it automatically. That fallback is the "always-available Postgres path"
F-6's service is written against, and it is a test, not a comment.

**The score** (`tests/fixtures/memory_recall_fixture.json`: 28 memories, 33 questions, real
`bge-base-en-v1.5` vectors for both sides, seeded into the real table inside a rolled-back transaction
and read back through the real lanes — `uv run pytest -s tests/test_memory_recall_fixture.py` prints
this table):

| Retrieval | hit@1 | hit@3 |
|---|---|---|
| **hybrid (shipped)** | 30/33 = 90.9 % | **32/33 = 97.0 %** |
| vector lane alone | 31/33 = 93.9 % | 32/33 = 97.0 % |
| lexical lane alone | 27/33 = 81.8 % | 29/33 = 87.9 % |

The bar is 90 % hit@3 and the suite fails below it (`HIT_AT_3_BAR`, one constant for the test, a
future CI job and a human). What is **not** claimed: the hybrid beats the vector lane at hit@1 — it is
one case behind — and the rerank does not move the score at all (0.0 weights and the shipped 0.2/0.1
both measure 30/33 and 32/33; the fusion constants are what moved it). The three hit@1 misses are the
embedder's near-ties and one RRF trade-off, itemised in the fixture's printout; a cross-encoder or
Vertex rerank would address them and belongs to F-6, not here.

**Why no `tsvector` column and no GIN index.** The same argument as F-9's provenance: a migration the
live database has not applied is drift against KI-023's rebuild-versus-live guard, and applying one is
the owner's action. The lexical lane computes `to_tsvector` at query time, which is the right cost for
a table holding 53 rows; a stored `tsvector` plus a GIN index is the change to make when the store is
in the thousands, and it is a migration, not a rewrite of this module.

Reused by: **F-6** (the service implements the same interface and falls back to the vector path),
**F-7** (a recorded retrieval fixture — the corpus and the scorer are in `src/`, not in `tests/`, for
exactly that reason) and **F-10** (a retired memory must stop being recalled, asserted through this
fixture).

## The rebuild, as built (roadmap F-7, 2026-09-29)

The index is now reconstructible. `spotify_ai.ai.memory.rebuild` reads **three
tables and nothing else** — `listening_history`, `chat_messages`,
`app_feedback` — and re-derives the memories the write-back would have written,
with one rule per source:

| Source | Rule | What it re-derives | Rows read |
|---|---|---|---|
| `listening_history` | `rebuild.listening_month` | one memory per calendar month with ≥ 10 plays: the count, the distinct tracks and the most-played artist | one aggregate row per month |
| `chat_messages` | `chat.turn_extraction` | F-9's own rule, re-run: each stored (question, answer) pair goes back through `extract_facts` and the same worth-remembering gate | the message rows, paired into turns |
| `app_feedback` | `feedback.explicit_signal` | F-9's own rule, unchanged, over the raw signals; `signal = 'remember'` rows are the index's *provenance*, not activity, and are not an input | the explicit signal rows |

Two of the three rules are imported from `write_back`, not re-implemented: a
rebuild with its own rulebook would restore *a* store, not *the* store. Only the
listening rule is new, because F-9's `ingest.play_volume` consumed a sync summary
that does not exist after the fact.

**Idempotency is a derived key, not a cursor.** Each candidate carries a dedupe
key computed from its source row(s) alone — `rebuild.listening_month:2026-06`,
`feedback.explicit_signal:9000001`,
`chat.turn_extraction:<session>:<message id>:<n>` — recorded in its provenance
row. A run reads the keys that are already there and skips them, so a second run
writes nothing, and a run *after the index is deleted* re-creates exactly the
same rows, because the keys come from the tables rather than from the index. A
half-built store converges instead of duplicating.

**The deletion half** is `clear_index(session, session_ids=None)`: it deletes the
memories and the `signal = 'remember'` provenance rows, and nothing else. The raw
signals a rebuild reads are never touched, and the function is scoped — the
acceptance test proves "delete the whole index" inside the fixture's own schema,
never against the owner's own memories.

**The measurement.** `tests/fixtures/memory_rebuild_fixture.json` is a recorded
retrieval run — 10 memories derived from 3 months of plays, 3 stored chat turns
and 5 signals, 10 questions with the real `bge-base-en-v1.5` vectors for both
sides and the memory each question is about. It is recorded by
`scripts/build_memory_rebuild_fixture.py`, which seeds the sources into a
transaction it rolls back, builds the index with the real job, asks every
question through the real hybrid retriever and writes down what came back
(10/10 at k = 1 and k = 3). `tests/test_memory_rebuild.py` then, inside one
rolled-back transaction against a scratch schema of its own: builds the index
(rows in 14 — 3 months / 33 plays, 7 chat rows → 3 turns, 4 signals — rows out
10), **deletes all 20 index rows**, verifies the sources survived, rebuilds
(rows out 10, 0 already present), scores the recording (**10/10 recorded hits
restored = 100 %**, bar 95 %), and runs a third time (rows out 0, 10 already
present). The bar is `RESTORE_BAR`, one constant for the test, the builder and a
human.

The fixture's corpus and scorer live in `src/spotify_ai/ai/memory/rebuild_eval.py`,
for F-5's reason: the fixture is evidence about the product. Deleting the index
means deleting *all* of it, so the harness gives the fixture its own schema
(`create_scratch_index`, `LIKE public.<table> INCLUDING ALL`, search path pointed
at it, its own sequences) and every statement runs in a transaction that is
rolled back.

**What is not claimed.** The chat half re-runs an LLM extraction, so a rebuild of
chat memories needs the extractor's model reachable — that is `LLMClient` by
default, and the fixture injects a *recorded* extraction (the same prompt and the
same parse, pinned as an input the way F-5 pins its vectors). A turn that was
never extracted cannot be invented, and an extractor outage is reported per turn
rather than failing the run. F-6's service has its own database; nothing here has
been exercised against it, because that is deployed infrastructure.

## The F-6 auth model, as built

The service stays private: Cloud Run IAM keeps the `run.app` URL and no
`allUsers` binding is added, so every request needs a Google ID token whose
audience is the service base URL. That token is what travels in `Authorization`;
the service's own shared secret therefore cannot also live there, and it does
not — it travels in `X-Memory-Token` and is compared with
`secrets.compare_digest` (absent, empty or wrong ⇒ 401). `/health` carries no
auth dependency, because Cloud Run's own probe must reach it.

The app's client (`RemoteMemoryStore`) mints the ID token from its ambient
service account, caches it until shortly before expiry, and sends both headers.
`SEMANTIC_MEMORY_ID_TOKEN=0` is the only way to send the shared secret alone,
for a local service that is not behind IAM. Every failure — no credentials,
401/403/503, an unreachable service — is caught and answered by the F-5
Postgres path; the deployed-app acceptance clause of F-6 is only reachable once
the service is deployed with that identity.

## Decision record

| # | Decision | Rationale | Revisit when |
|---|---|---|---|
| M-1 | Product memory stays in Postgres + pgvector; embeddings stay in-process (`fastembed`, baked into the image) | one store, zero marginal cost, no extra service, already deployed | embedding quality becomes the bottleneck |
| M-2 | Retrieval moves to hybrid (FTS + vector + RRF) before any new store is added | biggest quality win per hour of work | measured recall is still poor after hybrid |
| M-3 | Hindsight is not in the product's request path | agent-shaped, stateful, LLM-dependent, duplicate store | entity-level memory becomes a product requirement |
| M-4 | LLM fact extraction, if wanted, runs as a Cloud Run Job writing `conversation_memory` | reuses Vertex + existing schema + existing backups | extraction volume makes the job the bottleneck |
| M-5 | No VM in this roadmap | every candidate use is cheaper and safer on managed services | the proxy rail must be kept *and* must be reachable from the cloud |
