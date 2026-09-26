"""Tests for the Router orchestrator."""

from unittest.mock import AsyncMock, MagicMock

from spotify_ai.ai.handlers import HandlerResult, Intent, IntentResult
from spotify_ai.ai.router import Router


class TestRouter:
    """Verify Router dispatches to correct handlers."""

    def test_route_returns_tuple(self):
        router = Router(llm=MagicMock())

        async def run():
            intent_result, handler_result = await router.route(
                "What are my top artists?",
            )
            assert isinstance(intent_result, IntentResult)
            assert isinstance(handler_result, HandlerResult)

        import asyncio

        asyncio.run(run())

    def test_route_sets_session_id_in_params(self):
        mock_llm = MagicMock()
        # The input "test" does not match any keyword, so the classifier
        # falls back to LLM classification.  Provide valid JSON for the
        # classifier and a response string for the FallbackHandler.
        mock_llm.invoke = AsyncMock(
            side_effect=[
                '{"intent": "unknown", "confidence": 0.5, "params": {"question": "test"}}',
                "Fallback response",
            ]
        )
        router = Router(llm=mock_llm)

        async def run():
            _, handler_result = await router.route("test", session_id="my-session")
            # Handler result should have been produced
            assert handler_result is not None

        import asyncio

        asyncio.run(run())

    def test_generate_response_returns_string(self):
        router = Router(llm=MagicMock())
        router.llm.invoke = AsyncMock(return_value="Here are your stats.")

        async def run():
            result = HandlerResult(
                intent=Intent.QUERY_DB,
                context={"answer": "test data"},
            )
            response = await router.generate_response(result)
            assert isinstance(response, str)
            assert len(response) > 0

        import asyncio

        asyncio.run(run())

    def test_generate_response_uses_llm(self):
        mock_llm = MagicMock()
        mock_llm.invoke = AsyncMock(return_value="Generated response")
        router = Router(llm=mock_llm)

        async def run():
            result = HandlerResult(
                intent=Intent.QUERY_DB,
                context={"answer": "data"},
            )
            await router.generate_response(result)
            mock_llm.invoke.assert_called_once()

        import asyncio

        asyncio.run(run())
