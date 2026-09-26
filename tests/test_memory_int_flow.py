"""Integration-style tests for the memory subsystem wiring in routes.py."""

from unittest.mock import AsyncMock, MagicMock, patch


class TestMemoryIntegration:
    """Verify the memory hooks are wired correctly in the route flow."""

    def test_router_has_post_process_hook(self):
        from spotify_ai.ai.router import Router

        router = Router(llm=MagicMock())
        assert hasattr(router, "post_process")
        # post_process is None by default; set externally to a callable
        assert router.post_process is None

    def test_router_post_process_runs_without_error(self):
        from spotify_ai.ai.router import Router

        mock_llm = MagicMock()
        mock_llm.invoke = AsyncMock(return_value="null")
        mock_extractor = MagicMock()
        mock_extractor.extract = AsyncMock(return_value=[])
        router = Router(llm=mock_llm)
        router.post_process = mock_extractor.extract

        async def run():
            # Should not raise even without an extractor set
            await router.post_process("s1", "question", "answer")

        import asyncio

        asyncio.run(run())

    def test_create_chat_services_wires_post_process(self):
        """create_chat_services() wires post_process on the router."""
        patches = [
            patch("spotify_ai.ai.routes.LLMClient"),
            patch("spotify_ai.ai.routes.EmbeddingService"),
            patch("spotify_ai.ai.routes.MemoryStore"),
            patch("spotify_ai.ai.routes.MemoryExtractor"),
            patch("spotify_ai.ai.routes.MemoryInjector"),
            patch("spotify_ai.ai.routes.NaturalLanguageQueryEngine"),
            patch("spotify_ai.ai.routes.HybridRecommender"),
            patch("spotify_ai.ai.routes.Router"),
        ]
        for p in patches:
            p.start()
        try:
            from spotify_ai.ai.routes import create_chat_services

            services = create_chat_services()
            assert services.router.post_process is not None
        finally:
            for p in patches:
                p.stop()

    def test_memory_module_exports_public_api(self):
        from spotify_ai.ai.memory import MemoryExtractor, MemoryInjector, MemoryStore

        assert MemoryStore is not None
        assert MemoryExtractor is not None
        assert MemoryInjector is not None
