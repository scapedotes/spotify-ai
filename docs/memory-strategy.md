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
| `conversation_memory` | **19** (12 `observation`, 3 `behavioral_pattern`, 3 `preference`) | chat-visible facts about the listener | written by the memory layer; 768-d vector column added in `migrations/008_memory_vector_768.sql`, sentiment in `006`, freshness index in `002` |
| `taste_profiles` | **14** versions, v14 confidence 0.9965 over 42,925 plays | the learned taste model (genre/artist affinity, mood mix, novelty, diversity, narrative) | recomputed by the learning loop from listening history + enrichment |
| `semantic_vibe_vectors` | **408** | dense vector per track for vibe similarity | enrichment pass (coverage is the problem — KI-009) |
| `cultural_references` | **1** | external cultural context per artist/track | scrapers (KI-010) |
| `track_features` | 79,560 / 84,185 tracks | Spotify audio features | imports + backfills |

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

## Decision record

| # | Decision | Rationale | Revisit when |
|---|---|---|---|
| M-1 | Product memory stays in Postgres + pgvector; embeddings stay in-process (`fastembed`, baked into the image) | one store, zero marginal cost, no extra service, already deployed | embedding quality becomes the bottleneck |
| M-2 | Retrieval moves to hybrid (FTS + vector + RRF) before any new store is added | biggest quality win per hour of work | measured recall is still poor after hybrid |
| M-3 | Hindsight is not in the product's request path | agent-shaped, stateful, LLM-dependent, duplicate store | entity-level memory becomes a product requirement |
| M-4 | LLM fact extraction, if wanted, runs as a Cloud Run Job writing `conversation_memory` | reuses Vertex + existing schema + existing backups | extraction volume makes the job the bottleneck |
| M-5 | No VM in this roadmap | every candidate use is cheaper and safer on managed services | the proxy rail must be kept *and* must be reachable from the cloud |
