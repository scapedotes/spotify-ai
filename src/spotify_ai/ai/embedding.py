"""EmbeddingService — text-to-vector conversion via a real embedding model.

Uses an ONNX-backed embedder (fastembed, no torch) to produce fixed-dimension
embedding vectors. Results are cached by SHA-256 hash of the input text to
avoid redundant computation. Replaces the previous approach of prompting a
chat LLM to emit a numeric array, which produced uncalibrated, non-reproducible
vectors (see vault: wiki/concepts/llm-generated-embeddings).
"""

import asyncio
import hashlib
import logging
from typing import Any

from spotify_ai.config.settings import Settings

logger = logging.getLogger(__name__)


class EmbeddingService:
    """Converts text to fixed-dimension embedding vectors via fastembed.

    Usage::

        svc = EmbeddingService()
        vector = await svc.embed_text("I love jazz music")
        # → [0.023, -0.145, …, 0.089]  (settings.embedding_dim floats)
    """

    def __init__(
        self,
        model_name: str | None = None,
        *,
        model: Any = None,
        dim: int | None = None,
    ) -> None:
        self._settings = Settings()
        self._model_name = model_name or self._settings.embedding_model
        self._dim = dim or self._settings.embedding_dim
        self._model = model  # injectable for tests; lazily loaded otherwise
        self._cache: dict[str, list[float]] = {}

    @property
    def dim(self) -> int:
        """The embedding dimension produced by the configured model."""
        return self._dim

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def embed_text(self, text: str) -> list[float]:
        """Return a fixed-dimension embedding vector for *text*.

        Raises:
            ValueError if the model produces a vector with a different
            dimension than :attr:`dim`.
        """
        cache_key = self._hash(text)
        cached = self._cache.get(cache_key)
        if cached is not None:
            return cached

        vector = await asyncio.to_thread(self._embed_sync, text)
        self._cache[cache_key] = vector
        return vector

    def clear_cache(self) -> None:
        """Drop all cached embeddings."""
        self._cache.clear()

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _embed_sync(self, text: str) -> list[float]:
        """Run the ONNX embedder synchronously (called via to_thread)."""
        self._ensure_model()
        try:
            vec = next(iter(self._model.embed(text)), None)
        except Exception:
            logger.exception("Embedding model call failed")
            raise
        if vec is None:
            raise ValueError("Embedding model produced no vector")

        floats = [float(v) for v in vec]
        if len(floats) != self._dim:
            raise ValueError(f"Expected {self._dim}-dim vector, got {len(floats)} dims")
        return normalize_vector(floats)

    def _ensure_model(self) -> None:
        if self._model is None:
            from fastembed import TextEmbedding

            logger.info("Loading embedding model %s", self._model_name)
            self._model = TextEmbedding(self._model_name)

    @staticmethod
    def _hash(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalize_vector(vector: list[float]) -> list[float]:
    """Return a unit-length (L2-normalized) copy of *vector*."""
    norm = sum(v * v for v in vector) ** 0.5
    if norm == 0.0:
        return list(vector)
    return [v / norm for v in vector]
