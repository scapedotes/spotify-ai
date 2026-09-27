"""Vibe-vector backfill — a scheduled, idempotent batch job (roadmap B-10).

Why this exists
---------------
``semantic_vibe_vectors`` is a 128-dim pgvector table that the playlist studio
(``D-3``) and the discovery engine (``E-2``) read. ``KI-009`` records that it
covers a small slice of the library, which means those features answer from a
sample instead of from the catalogue. This job batch-embeds the **played**
catalogue — every track that has at least one row in ``listening_history`` — in
bounded batches and records what it cost.

Design contract
---------------
* **Idempotent.** The work list only contains played tracks with no
  ``semantic_vibe_vectors`` row, and the write is
  ``INSERT … ON CONFLICT (track_id) DO NOTHING``. A re-run therefore adds
  nothing for tracks that already have a vector — guaranteed twice over.
* **Resumable, batch-at-a-time durable.** Vectors are committed once per batch,
  so a crash (or a killed Cloud Run execution) loses at most the batch that was
  in flight; the next run's work list simply omits what already landed.
* **Measured, never assumed.** Coverage is counted from the database before and
  after every run and returned in the result, so the number is stated by the job
  rather than by a README.
* **Costed.** Input/output token counts and the derived USD cost are recorded in
  ``learning_runs.details`` for every run, so the "≈ $1–3 once" estimate in the
  roadmap can be replaced by the job's own log.

The default embedder is the same 128-dim LLM rail the rest of the vibe path
uses (:class:`spotify_ai.enrichment.vibe_vector_service.VibeVectorService`).
It is built **lazily** on the first batch and is injectable, so no test — and no
import of this module — loads the ONNX weights or opens a connection.
"""

import asyncio
import json
import logging
import os
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.config.settings import Settings
from spotify_ai.db.queries import get_tracks_needing_vibe_vectors

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

#: The dimension of ``semantic_vibe_vectors.semantic_vibe_vector`` (VECTOR(128)).
#: The column is fixed by migration 001, so a producer that emits any other
#: width is a bug, not a configuration choice.
VIBE_DIM = 128

#: Tracks embedded between two commits. Bounds what a crash can lose.
DEFAULT_BATCH_SIZE = 500

#: Most tracks one scheduled run will embed. A bounded slice keeps a run inside
#: a Cloud Run task timeout; the next tick picks the queue up where it stopped.
DEFAULT_RUN_LIMIT = 2000

#: In-flight LLM calls per batch. The rail is a rotating proxy pool, so a little
#: concurrency is what turns "one call per track" into a run that finishes.
DEFAULT_CONCURRENCY = 8

#: Acceptance target from roadmap B-10.
DEFAULT_TARGET_COVERAGE = 95.0

#: Model price assumptions (USD per 1M tokens), overridable per instance. The
#: background rail defaults to the Gemini flash proxy; these are its published
#: input/output rates and are recorded in every ``learning_runs`` row so a later
#: price change is visible in the ledger rather than silently baked in.
DEFAULT_INPUT_USD_PER_M = 0.075
DEFAULT_OUTPUT_USD_PER_M = 0.30

#: The five mood descriptions roadmap B-10 names as the fixture check: whatever
#: the coverage number says, a vibe search must only ever return tracks whose
#: vectors exist.
FIXTURE_VIBE_QUERIES: tuple[str, ...] = (
    "late-night neon city drive",
    "warm acoustic sunday morning",
    "euphoric festival anthem",
    "melancholy piano in the rain",
    "hazy summer garage rock",
)

_ENV_LIMIT = "VIBE_BACKFILL_LIMIT"
_ENV_BATCH_SIZE = "VIBE_BACKFILL_BATCH_SIZE"

#: Played tracks that have no vector yet, and the coverage both sides of the run.
#: Counted in SQL so the number is the database's, not an estimate.
_COVERAGE_SQL = text("""
    WITH played AS (
        SELECT track_id, COUNT(*) AS play_count
        FROM listening_history
        GROUP BY track_id
    )
    SELECT
        (SELECT COUNT(*) FROM played) AS played_total,
        (SELECT COUNT(*) FROM played p
           JOIN semantic_vibe_vectors svv ON svv.track_id = p.track_id)
                                      AS played_covered,
        (SELECT COUNT(*) FROM played p
          WHERE NOT EXISTS (
                SELECT 1 FROM semantic_vibe_vectors svv
                 WHERE svv.track_id = p.track_id))
                                      AS pending
""")

#: ``DO NOTHING`` is what makes a re-run a no-op even if the work list were ever
#: wrong: an existing vector is never overwritten, so the job only ever adds.
_UPSERT_SQL = text("""
    INSERT INTO semantic_vibe_vectors (track_id, semantic_vibe_vector)
    VALUES (:track_id, CAST(:vector AS vector(128)))
    ON CONFLICT (track_id) DO NOTHING
""")

#: The canonical "similar by vibe" read. An **inner** join on
#: ``semantic_vibe_vectors`` is the whole point: a track with no vector cannot
#: appear, so the five fixture queries can never return an un-embedded track.
_VIBE_SEARCH_SQL = text("""
    SELECT t.id AS track_id,
           t.name AS track_name,
           COALESCE(a.name, '(unknown)') AS artist_name,
           1 - (svv.semantic_vibe_vector <=> CAST(:vector AS vector(128))) AS similarity
    FROM semantic_vibe_vectors svv
    JOIN tracks t ON t.id = svv.track_id
    LEFT JOIN artists a ON a.id = t.artist_id
    ORDER BY svv.semantic_vibe_vector <=> CAST(:vector AS vector(128))
    LIMIT :limit
""")


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------


@dataclass
class BatchEmbedding:
    """One batch of vectors plus the tokens the batch is accounted for.

    ``vectors`` is aligned to the input texts; a ``None`` entry is a text the
    embedder could not turn into a vector, and the caller skips it rather than
    writing a placeholder into the table.
    """

    vectors: list[list[float] | None] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    usage_source: str = "estimated"


class BatchEmbedder(Protocol):
    """A producer of 128-dim vibe vectors for a batch of track texts."""

    dim: int

    async def embed_batch(self, texts: list[str]) -> BatchEmbedding:
        """Return one :class:`BatchEmbedding` for *texts* (order preserved)."""
        ...


@dataclass
class CoverageStats:
    """How much of the played catalogue actually has a vibe vector."""

    played_total: int = 0
    played_covered: int = 0
    pending: int = 0
    target_pct: float = DEFAULT_TARGET_COVERAGE

    @property
    def coverage_pct(self) -> float:
        """Percentage of distinct played tracks that have a vector."""
        if self.played_total <= 0:
            return 0.0
        return 100.0 * self.played_covered / self.played_total

    @property
    def meets_target(self) -> bool:
        """Whether coverage satisfies the B-10 acceptance bar."""
        return self.coverage_pct >= self.target_pct

    def as_dict(self) -> dict[str, Any]:
        """Serialise for the job result and ``learning_runs.details``."""
        return {
            "played_total": self.played_total,
            "played_covered": self.played_covered,
            "pending": self.pending,
            "coverage_pct": round(self.coverage_pct, 4),
            "target_pct": self.target_pct,
            "meets_target": self.meets_target,
        }


@dataclass
class BackfillResult:
    """The outcome of one backfill run, as written to ``learning_runs``."""

    status: str = "success"
    embedding_dim: int = VIBE_DIM
    candidates: int = 0
    items_created: int = 0
    batches: int = 0
    errors: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    usage_source: str = "estimated"
    duration_seconds: float = 0.0
    coverage_before: dict[str, Any] = field(default_factory=dict)
    coverage_after: dict[str, Any] = field(default_factory=dict)
    error: str | None = None

    @property
    def total_tokens(self) -> int:
        """Prompt + completion tokens for the run."""
        return self.prompt_tokens + self.completion_tokens

    def as_dict(self) -> dict[str, Any]:
        """Serialise with the keys the scheduler/CLI already understand."""
        payload: dict[str, Any] = {
            "status": self.status,
            # ``run_job`` reads these two for the learning_runs counters.
            "items_processed": self.candidates,
            "items_created": self.items_created,
            "candidates": self.candidates,
            "embedding_dim": self.embedding_dim,
            "batches": self.batches,
            "errors": self.errors,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "cost_usd": round(self.cost_usd, 6),
            "usage_source": self.usage_source,
            "duration_seconds": round(self.duration_seconds, 3),
            "coverage_before": self.coverage_before,
            "coverage_after": self.coverage_after,
        }
        if self.error is not None:
            payload["error"] = self.error
        return payload


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _estimate_tokens(text_value: str) -> int:
    """Estimate tokens as ~4 characters each.

    The LLM rail returns text, not a usage object, so the job cannot read the
    provider's count. Marking the source ``"estimated"`` keeps the ledger honest
    and lets a future usage-reporting embedder flip it to ``"provider"``.
    """
    return max(1, (len(text_value) + 3) // 4)


def _vector_literal(vector: Iterable[float]) -> str:
    """Render a float vector as the pgvector text literal."""
    return "[" + ",".join(repr(float(value)) for value in vector) + "]"


def _chunks(items: list[dict[str, Any]], size: int) -> Iterator[list[dict[str, Any]]]:
    """Yield *items* in slices of at most *size*."""
    for start in range(0, len(items), size):
        yield items[start : start + size]


def _env_int(name: str, default: int) -> int:
    """Read an integer override from the environment, ignoring bad input."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except ValueError:
        logger.warning("Ignoring non-integer %s=%r", name, raw)
        return default


def _write_learning_run(result: dict[str, Any]) -> None:
    """Record one run in ``learning_runs`` with its tokens and cost.

    Best-effort on purpose — auditing must never turn a good run into a failure —
    but the details carry the whole result so the number is retrievable from the
    ledger.
    """
    try:
        from spotify_ai.db.models import LearningRun
        from spotify_ai.db.session import sync_session_factory

        now = datetime.now(UTC)
        with sync_session_factory() as db:
            db.add(
                LearningRun(
                    kind="vibe.backfill",
                    status=str(result.get("status", "success")),
                    started_at=now,
                    finished_at=now,
                    items_processed=int(result.get("items_processed", 0)),
                    items_created=int(result.get("items_created", 0)),
                    details=result,
                )
            )
            db.commit()
    except Exception:  # noqa: BLE001 — auditing must never break the job
        logger.warning("Could not record learning run for vibe.backfill")


# ---------------------------------------------------------------------------
# Default embedder
# ---------------------------------------------------------------------------


class LlmVibeBatchEmbedder:
    """The production embedder: the 128-dim LLM rail, a batch at a time.

    Delegates to :class:`VibeVectorService` so the backfill produces vectors in
    exactly the same space as the incremental enrichment path. The service (and
    its LLM client) is constructed on the first batch, never at import time.
    """

    dim = VIBE_DIM

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        concurrency: int = DEFAULT_CONCURRENCY,
    ) -> None:
        self._settings = settings
        self._concurrency = max(1, int(concurrency))
        self._service: Any = None
        self._system_tokens = 0

    def _ensure_service(self) -> Any:
        """Build the vibe service once, lazily."""
        if self._service is None:
            from spotify_ai.enrichment.vibe_vector_service import (
                _SYSTEM_PROMPT,
                VibeVectorService,
            )

            self._service = VibeVectorService(settings=self._settings)
            self._system_tokens = _estimate_tokens(_SYSTEM_PROMPT)
        return self._service

    async def embed_batch(self, texts: list[str]) -> BatchEmbedding:
        """Embed *texts* with bounded concurrency and account for the tokens."""
        if not texts:
            return BatchEmbedding()

        service = self._ensure_service()
        semaphore = asyncio.Semaphore(self._concurrency)

        async def _one(text_value: str) -> list[float] | None:
            async with semaphore:
                return await service._generate_vector(text_value)

        vectors = list(await asyncio.gather(*(_one(t) for t in texts)))
        prompt_tokens = sum(_estimate_tokens(t) for t in texts)
        prompt_tokens += self._system_tokens * len(texts)
        completion_tokens = sum(
            _estimate_tokens(json.dumps(v)) for v in vectors if v is not None
        )
        return BatchEmbedding(
            vectors=vectors,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            usage_source="estimated",
        )


# ---------------------------------------------------------------------------
# The job
# ---------------------------------------------------------------------------


class VibeBackfillJob:
    """Embed the played catalogue that lacks a vibe vector (roadmap B-10).

    Usage::

        async with async_session_factory() as session:
            result = await VibeBackfillJob().run(session)

    ``set VIBE_BACKFILL_LIMIT=0`` (or pass ``limit=0``) to measure coverage and
    embed nothing — the cheap way for an operator to read the current number.
    """

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        embedder: BatchEmbedder | None = None,
        batch_size: int | None = None,
        limit: int | None = None,
        min_plays: int | None = None,
        target_pct: float = DEFAULT_TARGET_COVERAGE,
        input_usd_per_m: float = DEFAULT_INPUT_USD_PER_M,
        output_usd_per_m: float = DEFAULT_OUTPUT_USD_PER_M,
        recorder: Any = None,
    ) -> None:
        self._settings = settings or Settings()
        self._embedder = embedder
        self._batch_size = max(
            1,
            batch_size
            if batch_size is not None
            else _env_int(_ENV_BATCH_SIZE, DEFAULT_BATCH_SIZE),
        )
        self._limit = max(
            0,
            limit if limit is not None else _env_int(_ENV_LIMIT, DEFAULT_RUN_LIMIT),
        )
        self._min_plays = (
            int(min_plays)
            if min_plays is not None
            else int(self._settings.enrichment_min_plays)
        )
        self._target_pct = float(target_pct)
        self._input_usd_per_m = float(input_usd_per_m)
        self._output_usd_per_m = float(output_usd_per_m)
        self._recorder = recorder or _write_learning_run

    # ── Public API ──────────────────────────────────────────────────────────

    async def measure_coverage(self, session: AsyncSession) -> CoverageStats:
        """Count how much of the played catalogue already has a vector."""
        result = await session.execute(_COVERAGE_SQL)
        row = result.mappings().one()
        return CoverageStats(
            played_total=int(row["played_total"] or 0),
            played_covered=int(row["played_covered"] or 0),
            pending=int(row["pending"] or 0),
            target_pct=self._target_pct,
        )

    async def run(self, session: AsyncSession) -> dict[str, Any]:
        """Embed one bounded slice of the un-embedded played catalogue.

        Returns the run result (also written to ``learning_runs``). A failure
        mid-loop is reported as ``status="error"`` with whatever was already
        committed left in place, so the next run resumes.
        """
        started = time.monotonic()
        before = await self.measure_coverage(session)

        candidates = (
            await self._fetch_pending(session, self._limit) if self._limit > 0 else []
        )

        created = 0
        batches = 0
        errors = 0
        prompt_tokens = 0
        completion_tokens = 0
        usage_sources: set[str] = set()
        failure: str | None = None

        if candidates:
            embedder = self._embedder or LlmVibeBatchEmbedder(settings=self._settings)
            try:
                for chunk in _chunks(candidates, self._batch_size):
                    batch = await self._embed_chunk(embedder, chunk)
                    if batch is None:
                        errors += len(chunk)
                        continue
                    batch_created = 0
                    for track, vector in zip(chunk, batch.vectors, strict=True):
                        if vector is None:
                            errors += 1
                            continue
                        batch_created += await self._upsert(
                            session, track["id"], vector
                        )
                    # One commit per batch: a crash loses at most this batch,
                    # and only what the commit accepted is counted as created.
                    await session.commit()
                    created += batch_created
                    batches += 1
                    prompt_tokens += batch.prompt_tokens
                    completion_tokens += batch.completion_tokens
                    usage_sources.add(batch.usage_source)
            except Exception as exc:  # noqa: BLE001 — reported, then resumed next run
                logger.exception("Vibe backfill run failed after %d batches", batches)
                failure = f"{type(exc).__name__}: {exc}"[:500]

        after = await self._measure_after_failure(session, before)
        status = "error" if failure else ("partial" if errors else "success")
        result = BackfillResult(
            status=status,
            embedding_dim=VIBE_DIM,
            candidates=len(candidates),
            items_created=created,
            batches=batches,
            errors=errors,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cost_usd=self._cost(prompt_tokens, completion_tokens),
            usage_source="+".join(sorted(usage_sources)) or "estimated",
            duration_seconds=time.monotonic() - started,
            coverage_before=before.as_dict(),
            coverage_after=after.as_dict(),
            error=failure,
        )
        payload = result.as_dict()
        self._recorder(payload)
        return payload

    # ── Internals ───────────────────────────────────────────────────────────

    async def _fetch_pending(
        self, session: AsyncSession, limit: int
    ) -> list[dict[str, Any]]:
        """Played tracks with no vector, most-played first, capped at *limit*."""
        result = await session.execute(
            get_tracks_needing_vibe_vectors(limit=limit, min_plays=self._min_plays)
        )
        return [row._asdict() for row in result.fetchall()]

    async def _embed_chunk(
        self, embedder: BatchEmbedder, chunk: list[dict[str, Any]]
    ) -> BatchEmbedding | None:
        """Embed one chunk, or return ``None`` if the batch could not be run."""
        texts = [f"Track: {t['track_name']} by {t['artist_name']}" for t in chunk]
        try:
            batch = await embedder.embed_batch(texts)
        except Exception:
            logger.exception("Vibe backfill batch failed (%d tracks)", len(chunk))
            return None
        if len(batch.vectors) != len(chunk):
            logger.error(
                "Embedder returned %d vectors for %d tracks — skipping the batch",
                len(batch.vectors),
                len(chunk),
            )
            return None
        return batch

    async def _upsert(
        self, session: AsyncSession, track_id: int, vector: list[float]
    ) -> int:
        """Insert the vector if absent; return 1 when a row was created."""
        result = await session.execute(
            _UPSERT_SQL,
            {"track_id": track_id, "vector": _vector_literal(vector)},
        )
        return int(getattr(result, "rowcount", 0) or 0)

    async def _measure_after_failure(
        self, session: AsyncSession, before: CoverageStats
    ) -> CoverageStats:
        """Re-measure coverage, falling back to ``before`` if the DB is upset."""
        try:
            return await self.measure_coverage(session)
        except Exception:  # noqa: BLE001 — never mask the real failure
            logger.warning("Could not re-measure coverage after the run")
            return before

    def _cost(self, prompt_tokens: int, completion_tokens: int) -> float:
        """USD for the run's tokens at the configured rates."""
        return (
            prompt_tokens / 1_000_000 * self._input_usd_per_m
            + completion_tokens / 1_000_000 * self._output_usd_per_m
        )


# ---------------------------------------------------------------------------
# Vibe search + the five fixture queries
# ---------------------------------------------------------------------------


async def vibe_search(
    session: AsyncSession, query_vector: list[float], limit: int = 10
) -> list[dict[str, Any]]:
    """Return the nearest tracks to *query_vector* that have a vector."""
    result = await session.execute(
        _VIBE_SEARCH_SQL,
        {"vector": _vector_literal(query_vector), "limit": limit},
    )
    return [dict(row._mapping) for row in result.fetchall()]


async def fixture_vibe_query_results(
    session: AsyncSession,
    embedder: BatchEmbedder,
    limit: int = 10,
) -> dict[str, list[int]]:
    """Run the five fixture vibe queries, returning the track ids per query.

    Roadmap B-10 asserts these return only tracks that have vectors; this is the
    function that makes the claim checkable rather than stated.
    """
    texts = [f"Vibe description: {query}" for query in FIXTURE_VIBE_QUERIES]
    embedding = await embedder.embed_batch(texts)

    results: dict[str, list[int]] = {}
    for query, vector in zip(FIXTURE_VIBE_QUERIES, embedding.vectors, strict=True):
        if vector is None:
            results[query] = []
            continue
        rows = await vibe_search(session, vector, limit=limit)
        results[query] = [int(row["track_id"]) for row in rows]
    return results
