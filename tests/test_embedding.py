"""Tests for EmbeddingService — text-to-vector conversion via a real embedder."""

import asyncio
import base64

import pytest

from spotify_ai.ai.embedding import (
    EmbeddingService,
    normalize_vector,
    pack_vector,
    unpack_vector,
)


class _FakeModel:
    """Minimal stand-in for fastembed.TextEmbedding.embed()."""

    def __init__(self, dim: int = 768, vectors: list[list[float]] | None = None):
        self.dim = dim
        self.calls: list[str] = []
        self._vectors = vectors or [[0.1 * (i + 1) / dim for i in range(dim)]]

    def embed(self, text: str):
        self.calls.append(text)
        yield self._vectors[0]


class TestEmbeddingService:
    def test_embed_text_returns_list_of_dim_floats(self):
        svc = EmbeddingService(model=_FakeModel(dim=768))

        async def run():
            result = await svc.embed_text("I love jazz music")
            assert isinstance(result, list)
            assert len(result) == 768
            assert all(isinstance(v, float) for v in result)

        asyncio.run(run())

    def test_embed_text_normalizes_to_unit_length(self):
        svc = EmbeddingService(model=_FakeModel(dim=768))

        async def run():
            result = await svc.embed_text("test text")
            norm = sum(v * v for v in result) ** 0.5
            assert norm == pytest.approx(1.0, abs=1e-6)

        asyncio.run(run())

    def test_embed_text_caches_by_text(self):
        model = _FakeModel(dim=768)
        svc = EmbeddingService(model=model)

        async def run():
            await svc.embed_text("same text")
            await svc.embed_text("same text")
            await svc.embed_text("other text")
            assert model.calls == ["same text", "other text"]

        asyncio.run(run())

    def test_embed_text_raises_on_dim_mismatch(self):
        # Model emits 256-dim but service expects 768
        svc = EmbeddingService(model=_FakeModel(dim=256), dim=768)

        async def run():
            with pytest.raises(ValueError, match="768"):
                await svc.embed_text("mismatch")

        asyncio.run(run())

    def test_embed_text_raises_when_model_produces_nothing(self):
        class _EmptyModel:
            def embed(self, text):
                return iter(())

        svc = EmbeddingService(model=_EmptyModel())

        async def run():
            with pytest.raises(ValueError, match="no vector"):
                await svc.embed_text("empty")

        asyncio.run(run())


class TestNormalizeVector:
    def test_normalize_zero_vector_is_identity(self):
        assert normalize_vector([0.0, 0.0, 0.0]) == [0.0, 0.0, 0.0]

    def test_normalize_unit_length(self):
        vec = normalize_vector([3.0, 4.0])
        assert sum(v * v for v in vec) == pytest.approx(1.0)


class TestPackedVectors:
    """The base64 float32 transport the F-5 fixture commits its vectors in."""

    def test_round_trips_within_float32_precision(self):
        vector = [0.0, 1.0, -1.0, 0.125, 1e-6]
        assert unpack_vector(pack_vector(vector)) == pytest.approx(vector, abs=1e-6)

    def test_is_four_bytes_per_dimension(self):
        packed = pack_vector([0.0] * 768)
        assert len(base64.b64decode(packed)) == 768 * 4

    def test_a_payload_that_is_not_float32_aligned_is_rejected(self):
        with pytest.raises(ValueError, match="float32-aligned"):
            unpack_vector(base64.b64encode(b"abc").decode("ascii"))

    def test_model_name_is_reported(self):
        svc = EmbeddingService(model=_FakeModel(dim=8), model_name="stub-model", dim=8)
        assert svc.model_name == "stub-model"
        assert svc.dim == 8
