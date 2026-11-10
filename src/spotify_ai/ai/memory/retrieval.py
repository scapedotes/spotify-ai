"""Hybrid memory retrieval — Postgres full-text search + pgvector, fused and reranked.

Roadmap item **F-5** (v2's ``P1-1``).  ``MemoryStore.recall_memories`` ranked
memories by cosine similarity alone and discarded everything under a 0.7 floor,
which is two defects in one line: a paraphrase that shares no vocabulary with the
memory is ranked by a model whose relevant pairs typically sit around 0.6-0.7 —
so the floor can empty the result set — while an exact term (an artist, a city, a
playlist name) counts for nothing once it has been folded into 768 dimensions.

Recall therefore runs **two Postgres-native lanes** and fuses them:

* **vector** — ``memory_vector <=> :query_vec`` (pgvector; the HNSW index from
  migration ``008``).  Answers "this means the same thing".
* **lexical** — ``to_tsvector(memory_text) @@ websearch_to_tsquery(query)``,
  ordered by ``ts_rank_cd`` (Postgres full-text search).  Answers "this says the
  same word" — the proper nouns, the names, the rare tokens the vector lane
  blurs.

then

* **fuses** them with weighted reciprocal-rank fusion (Cormack et al.): each lane
  contributes ``weight / (k + rank)`` per candidate.  Rank-based, so the two
  lanes' incomparable scores never need calibrating against each other, and a
  memory both lanes like outranks a memory only one lane loves.  ``k`` and the
  weights are set by measurement, not by the paper's defaults or by taste — the
  reasoning and the numbers are on :data:`RRF_K` and :data:`LANE_WEIGHTS`.
* **reranks** the fused candidates deterministically — no model call, because an
  LLM per candidate would cost a round trip per memory per turn and F-6's
  service (Vertex) is where that belongs.  The stage is a *bounded adjustment*
  of the fused score (exact-word coverage and freshness), so it can reorder
  candidates the fusion called comparable and cannot overrule it: see
  :data:`RERANK_W_COVERAGE`.

**No new column and no new index.**  The lexical lane is an expression
(``to_tsvector('english', memory_text)``) rather than a stored ``tsvector``
column, deliberately: adding one would change the schema that
``migrations/expected_schema_hash.txt`` freezes, and the drift guard
(``tests/test_migrations.py``) is there precisely so a schema change is a
migration plus a regenerated golden hash plus applying it to the shared live
database — none of which an item may do on its own.  The table is tiny (53 rows
live when this shipped); a stored column and a GIN index are the right change to
make *with* that migration when the store grows, and the fuse/rerank machinery
below does not care which side of the ``@@`` is a column.

Retrieval here is **read-only**: it never writes ``last_recalled_at``.  The
fetched rows are stamped by :meth:`spotify_ai.ai.memory.store.MemoryStore.
recall_hybrid`, so an evaluation of retrieval cannot disturb the freshness
ordering that ``recall_all`` depends on.
"""

import logging
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text

from spotify_ai.ai.memory.provenance import GLOBAL_SESSION_ID

logger = logging.getLogger(__name__)

#: The rank constant of reciprocal-rank fusion (Cormack, Clarke & Buettcher,
#: 2009).  60 is the value from the paper; it is not the value here.  The
#: constant sets how fast a lane's contribution decays with rank, and *that*
#: depends on how deep the lane runs against how deep the corpus is: with the
#: paper's thousands of candidates, rank 1 and rank 20 are equally good guesses.
#: Against `conversation_memory` — tens of rows, a 20-deep lane — k=60 puts rank
#: 1 at 1/61 and rank 20 at 1/80, a 24 % spread that the rerank and any noise in
#: a single lane can erase; measured on the F-5 fixture it let a rank-9 lexical
#: ghost outrank the vector lane's rank 1.  k=10 spreads the same ranks 2.7x,
#: which is what a corpus this size can support.  Measured (hybrid, 33 cases,
#: lexical weight 0.5): k=10 → 32/33 hit@3, k=20 → 31/33, k=30 → 31/33.
RRF_K = 10

#: How deep each lane is read before fusion.  Wider than ``top_k`` on purpose:
#: a candidate a single lane ranks 15th can still win the fusion.
LANE_CANDIDATES = 20

#: Per-lane weight inside the fusion.  Weighted RRF is standard practice and the
#: two lanes here are not equally informative: the vector lane scores the memory
#: text as a whole, while the lexical lane is an ``or`` of the question's words,
#: where a common word ("long", "work") manufactures agreement that is not
#: evidence.  At equal weight, measured on the F-5 fixture, "How long is my
#: journey to work?" put a memory about a car journey in the car above the
#: commute memory the vector lane ranked first — a both-lane rank-2 beat a
#: vector rank-1.  The halved lexical weight keeps the lexical lane's real
#: contributions (names, places, playlist titles) without letting word overlap
#: outvote the semantic lane.  Measured (k=10, 33 cases): lexical weight 1.0 →
#: 31/33 hit@3, 0.75 → 31/33, 0.5 → 32/33, 0.4 → 32/33 — a plateau either side of
#: the shipped value, which is why it is a half and not a fitted number.
LANE_WEIGHTS: dict[str, float] = {"vector": 1.0, "lexical": 0.5}

#: The lanes the shipped retriever runs, in fusion order: the semantic lane
#: first, then the lexical one.  A caller may run a subset (the fixture scores
#: each lane alone as the baseline the hybrid has to beat).
HYBRID_LANES: tuple[str, ...] = ("vector", "lexical")

#: The default number of memories recalled into a turn.
DEFAULT_TOP_K = 5

#: Rerank weights, in one place because they are the tuning surface.  The rerank
#: is an *adjustment* on the fused score (``score = fusion × (1 + Σ w·signal)``),
#: not a sum of terms, so the most it can move a candidate is the sum of the
#: weights — 30 %.  That is enough to reorder *adjacent* ranks (with k=10, rank 1
#: and rank 2 differ by 8 %) and not enough to lift rank 9 over rank 1 (a 73 %
#: gap), which is the line this stage must not cross: a weighted sum can and did
#: cross it.
#: A weighted sum cannot make that promise: the fused scores on a store this
#: size span 0.09–0.18, so a 0.1-weighted recency term (0.00–0.10) is the same
#: size as the whole fusion range.  Measured on the F-5 fixture, the sum form
#: demoted a memory that both lanes ranked first to fourth.
#:
#: Honest measurement of what *this* stage does to the F-5 score: nothing.  With
#: the weights at 0.0/0.0, at the shipped 0.2/0.1 and at 0.1/0.05 the fixture
#: scores 30/33 hit@1 and 32/33 hit@3 alike; 0.3 coverage costs one hit@3.  The
#: rerank earns its place by making the ordering total and reproducible and by
#: reordering within the fused band (see the rerank tests), not by moving that
#: number — the fusion constants above are what moved it.
RERANK_W_COVERAGE = 0.2
RERANK_W_RECENCY = 0.1

#: Half-life of the recency term, in days.  F-10 owns decay of the *stored*
#: memory; this only breaks ties between candidates of comparable relevance.
RECENCY_HALF_LIFE_DAYS = 30.0

#: Content words dropped before the coverage term is computed.  Kept short and
#: explicit rather than pulling a stopword corpus in: the list only has to stop
#: "what do i like" from scoring as if it shared three terms with every memory.
_STOPWORDS = frozenset(
    {
        "a",
        "about",
        "am",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "been",
        "can",
        "did",
        "do",
        "does",
        "for",
        "from",
        "get",
        "have",
        "how",
        "i",
        "in",
        "is",
        "it",
        "me",
        "much",
        "my",
        "of",
        "on",
        "or",
        "s",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "to",
        "was",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "who",
        "why",
        "with",
        "you",
        "your",
    }
)

_WORD_RE = re.compile(r"[a-z0-9]+")
#: The Postgres text-search configuration the lexical lane uses.  Validated
#: before it reaches the SQL string — it is interpolated as a literal, because
#: ``to_tsvector``/``websearch_to_tsquery`` take a ``regconfig``, and a bound
#: parameter arrives typed as text and does not resolve to that overload.
_LANGUAGE_RE = re.compile(r"^[a-z_]+$")
DEFAULT_LEXICAL_LANGUAGE = "english"


def tokens(text_value: str) -> list[str]:
    """Lower-case content words of *text_value*, in order.

    Stopwords are dropped so the coverage term measures information, not
    grammar; single characters are dropped because they match everything.
    """
    return [
        word
        for word in _WORD_RE.findall(text_value.lower())
        if len(word) > 1 and word not in _STOPWORDS
    ]


def reciprocal_rank_fusion(
    rankings: Sequence[Sequence[int]],
    k: int = RRF_K,
    weights: Sequence[float] | None = None,
) -> dict[int, float]:
    """Fuse ranked id lists into one id → score map.

    Each lane contributes ``weight / (k + rank)`` for every id it returns,
    ``rank`` starting at 1.  Ranks, not scores: the vector lane's cosine and the
    lexical lane's ``ts_rank_cd`` live on incomparable scales, and normalising
    two arbitrary distributions per query is a bigger assumption than trusting
    the order each lane already committed to.  The weights are not scores
    either — they say how much a *rank* in one lane is worth (see
    :data:`LANE_WEIGHTS`).

    Args:
        rankings: One ranked list of ids per lane, best first.
        k: The rank constant (default :data:`RRF_K`).
        weights: Optional per-lane weight, aligned with *rankings*; ``None``
            weights every lane equally.

    Returns:
        ``{id: fused_score}``, including every id any lane returned.

    Raises:
        ValueError: If *weights* does not have one entry per ranking.
    """
    lane_weights = [1.0] * len(rankings) if weights is None else list(weights)
    if len(lane_weights) != len(rankings):
        raise ValueError(
            f"{len(lane_weights)} lane weights for {len(rankings)} rankings"
        )
    fused: dict[int, float] = {}
    for weight, ranking in zip(lane_weights, rankings, strict=True):
        for rank, memory_id in enumerate(ranking, start=1):
            fused[memory_id] = fused.get(memory_id, 0.0) + weight / (k + rank)
    return fused


def _as_datetime(value: Any) -> datetime | None:
    """Coerce a memory row's ``created_at`` to an aware datetime."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def rerank(
    candidates: list[dict[str, Any]],
    query: str,
    *,
    now: datetime | None = None,
    half_life_days: float = RECENCY_HALF_LIFE_DAYS,
    weights: tuple[float, float] = (
        RERANK_W_COVERAGE,
        RERANK_W_RECENCY,
    ),
) -> list[dict[str, Any]]:
    """Rerank fused candidates in place and return them best-first.

    ``score = fusion × (1 + w_coverage·coverage + w_recency·recency)`` where

    * *fusion* is the candidate's RRF score over the best RRF score in the set
      (so the scale does not depend on how many lanes returned anything);
    * *coverage* is the share of the question's content words that appear
      verbatim in the memory text — the second chance for a memory that missed
      the lexical lane by one token and the reason a question naming three
      specific things prefers the memory naming them too;
    * *recency* is ``0.5 ** (age / half_life_days)``; an unknown ``created_at``
      scores the neutral 0.5 rather than 0 or 1.

    The two signals *adjust* the fused score rather than being added to it, which
    bounds what this stage can do: relevance decides the ordering and freshness
    or exact-word overlap can only reorder candidates the fusion already called
    comparable (see :data:`RERANK_W_COVERAGE`).

    Ties are broken by ``id`` so the ordering is total and reproducible.

    Args:
        candidates: Fused candidate dicts, each carrying ``rrf_score``,
            ``memory_text``, ``created_at`` and ``id``.
        query: The user's question.
        now: Clock override (tests).
        half_life_days: Recency half-life.
        weights: ``(coverage, recency)`` weights.

    Returns:
        The same dicts, each gaining ``score``, ``fusion``, ``coverage`` and
        ``recency``, sorted by ``score`` descending.
    """
    if not candidates:
        return []

    now = now or datetime.now(UTC)
    query_tokens = set(tokens(query))
    best_fusion = max((c.get("rrf_score", 0.0) for c in candidates), default=0.0)
    w_coverage, w_recency = weights

    for candidate in candidates:
        fusion = candidate.get("rrf_score", 0.0)
        candidate["fusion"] = fusion / best_fusion if best_fusion > 0 else 0.0

        if query_tokens:
            memory_tokens = set(tokens(candidate.get("memory_text", "")))
            candidate["coverage"] = len(query_tokens & memory_tokens) / len(
                query_tokens
            )
        else:
            candidate["coverage"] = 0.0

        created_at = _as_datetime(candidate.get("created_at"))
        if created_at is None:
            candidate["recency"] = 0.5
        else:
            age_days = max((now - created_at).total_seconds() / 86400.0, 0.0)
            candidate["recency"] = 0.5 ** (age_days / half_life_days)

        candidate["score"] = candidate["fusion"] * (
            1.0 + w_coverage * candidate["coverage"] + w_recency * candidate["recency"]
        )

    return sorted(candidates, key=lambda c: (-c["score"], c["id"]))


def hit_at_k(
    rankings: Sequence[Sequence[str]],
    expected: Sequence[str],
    k: int = 3,
) -> tuple[int, int]:
    """Count cases whose expected key appears in the top *k* of its ranking.

    Returns:
        ``(hits, total)`` — the caller formats the rate, so a fixture can print
        ``24/26`` instead of a float that hides how small the sample is.
    """
    hits = sum(
        1 for ranked, wanted in zip(rankings, expected) if wanted in list(ranked)[:k]
    )
    return hits, len(expected)


class HybridRetriever:
    """Recall memories through Postgres FTS + pgvector, fused and reranked.

    The retriever is stateless and does no I/O of its own beyond the two lane
    queries: it takes the connection to run them on, so a test can hand it a
    transaction it will roll back, and :class:`MemoryStore` can hand it a
    session.  Query embedding is the caller's — the store owns the embedder.
    """

    def __init__(
        self,
        *,
        lexical_language: str = DEFAULT_LEXICAL_LANGUAGE,
        rrf_k: int = RRF_K,
        lane_candidates: int = LANE_CANDIDATES,
        lane_weights: dict[str, float] | None = None,
        rerank_weights: tuple[float, float] = (
            RERANK_W_COVERAGE,
            RERANK_W_RECENCY,
        ),
    ) -> None:
        """Configure the lanes.

        Args:
            lexical_language: The Postgres text-search configuration for the
                lexical lane (default ``english``).
            rrf_k: Rank constant passed to :func:`reciprocal_rank_fusion`.
            lane_candidates: How many rows each lane returns before fusion.
            lane_weights: Per-lane weight inside the fusion (default
                :data:`LANE_WEIGHTS`).
            rerank_weights: ``(coverage, recency)`` weights for :func:`rerank`.

        Raises:
            ValueError: If *lexical_language* is not a bare configuration name,
                or *lane_weights* names a lane that does not exist.
        """
        if not _LANGUAGE_RE.match(lexical_language):
            raise ValueError(
                f"lexical_language must be a bare regconfig name, got "
                f"{lexical_language!r}"
            )
        weights = dict(LANE_WEIGHTS if lane_weights is None else lane_weights)
        unknown = set(weights) - set(LANE_WEIGHTS)
        if unknown:
            raise ValueError(f"unknown lanes in lane_weights: {sorted(unknown)}")
        self.lexical_language = lexical_language
        self.rrf_k = rrf_k
        self.lane_candidates = lane_candidates
        self.lane_weights = weights
        self.rerank_weights = rerank_weights

    async def recall(
        self,
        session: Any,
        *,
        session_id: str,
        query_text: str,
        query_vector: Sequence[float] | None = None,
        top_k: int = DEFAULT_TOP_K,
        candidate_k: int | None = None,
        include_global: bool = True,
        session_ids: Sequence[str] | None = None,
        lanes: Sequence[str] = HYBRID_LANES,
        threshold: float | None = None,
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Return the memories this question should recall, best first.

        Args:
            session: An ``AsyncSession`` or ``AsyncConnection``.
            session_id: The conversation's session.
            query_text: The user's question.
            query_vector: Its embedding, or ``None`` to run the lexical lane
                alone (an embedder outage degrades recall, it does not fail it).
            top_k: How many memories to return.
            candidate_k: How deep each lane reads (default
                :data:`LANE_CANDIDATES`).
            include_global: Also recall the memories filed under
                ``GLOBAL_SESSION_ID`` — activity observed outside a chat.
            session_ids: Exact session scope, overriding *session_id* and
                *include_global*.  Used by the recall fixture, which must not
                see the owner's real memories.
            lanes: Which lanes to run (``vector`` and/or ``lexical``).
            threshold: Optional cosine floor on the vector lane.  ``None``
                (default) applies none: a floor belongs to a single lane, and
                the point of fusing two is that the other one can rescue what
                this one cut.
            now: Clock override for the rerank's recency term (tests).

        Returns:
            Memory dicts in the shape ``MemoryStore`` returns, each carrying the
            retrieval's own fields: ``similarity``, ``vector_rank``,
            ``lexical_rank``, ``lanes``, ``rrf_score``, ``fusion``,
            ``coverage``, ``recency`` and ``score``.
        """
        depth = candidate_k or self.lane_candidates
        scope = list(session_ids) if session_ids else [session_id]
        if session_ids is None and include_global:
            scope.append(GLOBAL_SESSION_ID)

        rankings: dict[str, list[int]] = {}
        candidates: dict[int, dict[str, Any]] = {}

        if "vector" in lanes and query_vector is not None:
            vector_rows = await self._vector_lane(
                session, scope, query_vector, depth, threshold
            )
            self._absorb(candidates, vector_rows, "vector", rankings)

        if "lexical" in lanes:
            lexical_rows = await self._lexical_lane(session, scope, query_text, depth)
            self._absorb(candidates, lexical_rows, "lexical", rankings)

        if not candidates:
            return []

        fused = reciprocal_rank_fusion(
            list(rankings.values()),
            k=self.rrf_k,
            weights=[self.lane_weights.get(name, 1.0) for name in rankings],
        )
        for memory_id, candidate in candidates.items():
            candidate["rrf_score"] = fused.get(memory_id, 0.0)

        return rerank(
            list(candidates.values()),
            query_text,
            now=now,
            weights=self.rerank_weights,
        )[:top_k]

    # ── lanes ───────────────────────────────────────────────────────────────

    async def _vector_lane(
        self,
        session: Any,
        scope: Sequence[str],
        query_vector: Sequence[float],
        depth: int,
        threshold: float | None,
    ) -> list[dict[str, Any]]:
        """The pgvector cosine lane, best similarity first."""
        floor = (
            ""
            if threshold is None
            else "AND 1 - (memory_vector <=> :qvec) >= :threshold"
        )
        params: dict[str, Any] = {
            "qvec": str(list(query_vector)),
            "sids": list(scope),
            "limit": depth,
        }
        if threshold is not None:
            params["threshold"] = threshold
        result = await session.execute(
            text(
                f"""
                SELECT
                    id,
                    memory_type,
                    memory_text,
                    1 - (memory_vector <=> :qvec) AS similarity,
                    created_at,
                    last_recalled_at,
                    sentiment_score,
                    mood_tag
                FROM conversation_memory
                WHERE session_id = ANY(:sids)
                  AND memory_vector IS NOT NULL
                  {floor}
                ORDER BY memory_vector <=> :qvec
                LIMIT :limit
                """
            ),
            params,
        )
        rows: list[dict[str, Any]] = []
        for row in result.fetchall():
            mapping = row._mapping
            entry = _base_row(mapping)
            entry["similarity"] = float(mapping["similarity"])
            rows.append(entry)
        return rows

    async def _lexical_lane(
        self,
        session: Any,
        scope: Sequence[str],
        query_text: str,
        depth: int,
    ) -> list[dict[str, Any]]:
        """The Postgres full-text lane, best ``ts_rank_cd`` first.

        The tsquery is built from the question's content words joined with
        ``or``, not from the question as one string: ``websearch_to_tsquery``
        *ands* what it is given, which makes the lane a phrase matcher that only
        fires when one memory contains every word of the question — measured on
        the F-5 fixture, that form matched **7 of the 33 cases** and scored 21.2 %
        hit@3 against this lane's 87.9 %.  Or-ing them instead asks "which
        memories use these words", which is the question a *lane* can answer;
        deciding which of the answers is best is the fusion's and the rerank's
        job.  ``websearch_to_tsquery`` is kept because it never raises on user
        input (``to_tsquery`` does, on a stray ``&`` or a lone stopword).

        A question with no content words after stopword removal leaves the lane
        empty, which is the honest answer — the vector lane still answers it.
        """
        tsquery = " or ".join(tokens(query_text))
        if not tsquery:
            return []

        language = self.lexical_language
        result = await session.execute(
            text(
                f"""
                WITH query AS (SELECT websearch_to_tsquery('{language}', :q) AS tsq)
                SELECT
                    m.id,
                    m.memory_type,
                    m.memory_text,
                    ts_rank_cd(
                        to_tsvector('{language}', m.memory_text), query.tsq
                    ) AS rank,
                    m.created_at,
                    m.last_recalled_at,
                    m.sentiment_score,
                    m.mood_tag
                FROM conversation_memory AS m, query
                WHERE m.session_id = ANY(:sids)
                  AND to_tsvector('{language}', m.memory_text) @@ query.tsq
                ORDER BY rank DESC, m.id ASC
                LIMIT :limit
                """
            ),
            {"q": tsquery, "sids": list(scope), "limit": depth},
        )
        rows: list[dict[str, Any]] = []
        for row in result.fetchall():
            mapping = row._mapping
            entry = _base_row(mapping)
            entry["similarity"] = None
            entry["ts_rank"] = float(mapping["rank"])
            rows.append(entry)
        return rows

    @staticmethod
    def _absorb(
        candidates: dict[int, dict[str, Any]],
        lane_rows: list[dict[str, Any]],
        lane: str,
        rankings: dict[str, list[int]],
    ) -> None:
        """Merge one lane's rows into the candidate pool, recording its ranks."""
        rankings[lane] = [row["id"] for row in lane_rows]
        for rank, row in enumerate(lane_rows, start=1):
            entry = candidates.get(row["id"])
            if entry is None:
                candidates[row["id"]] = row
                entry = row
                entry["lanes"] = []
            # A memory only in the other lane keeps ``similarity`` None: the
            # field means "cosine similarity", and inventing a value for a
            # lexical hit would be a lie the injector could not tell apart.
            entry["lanes"].append(lane)
            entry[f"{lane}_rank"] = rank


def _base_row(mapping: Any) -> dict[str, Any]:
    """The memory fields every lane returns, in ``MemoryStore``'s shape."""
    return {
        "id": mapping["id"],
        "memory_type": mapping["memory_type"],
        "memory_text": mapping["memory_text"],
        "similarity": None,
        "created_at": str(mapping["created_at"]),
        "last_recalled_at": (
            str(mapping["last_recalled_at"]) if mapping["last_recalled_at"] else None
        ),
        "sentiment_score": (
            float(mapping["sentiment_score"])
            if mapping["sentiment_score"] is not None
            else None
        ),
        "mood_tag": mapping["mood_tag"],
        "vector_rank": None,
        "lexical_rank": None,
        "lanes": [],
        # The display vocabulary the chat's Hindsight pill and ``/memory`` read
        # (A11): the same values under the names the client contract uses, so one
        # shape serves both surfaces instead of each translating for itself.
        "text": mapping["memory_text"],
        "category": mapping["memory_type"],
        # Retrieval knows relevance, not the write-back's trust.  Leaving this
        # None is the honest answer; ``score`` is a fused rank, not a confidence,
        # and dressing it as one would be a number nobody measured.
        "confidence": None,
    }
