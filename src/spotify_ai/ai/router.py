"""Router that orchestrates intent classification → handler dispatch → response generation."""

import json
import logging
from typing import Any

from spotify_ai.ai.agent import ToolCallingAgent
from spotify_ai.ai.client import LLMClient
from spotify_ai.ai.gate_validator import WaveGateValidator  # Import the validator
from spotify_ai.ai.handlers import HandlerBase, HandlerResult, Intent, IntentResult
from spotify_ai.ai.handlers.agentic_recommender import AgenticRecommender
from spotify_ai.ai.handlers.contextual_discovery_handler import (
    ContextualDiscoveryHandler,
)
from spotify_ai.ai.handlers.fallback_handler import FallbackHandler
from spotify_ai.ai.handlers.gap_handler import GapAnalysisHandler
from spotify_ai.ai.handlers.lyrics_search_handler import LyricsSearchHandler
from spotify_ai.ai.handlers.memory_handler import MemoryHandler
from spotify_ai.ai.handlers.nostalgia_handler import NostalgiaHandler
from spotify_ai.ai.handlers.playback_handler import PlaybackHandler
from spotify_ai.ai.handlers.playlist_handler import PlaylistHandler
from spotify_ai.ai.handlers.queue_curation_handler import QueueCurationHandler
from spotify_ai.ai.handlers.recommend_handler import RecommendHandler
from spotify_ai.ai.handlers.search_handler import ArtistSearchHandler
from spotify_ai.ai.handlers.sql_handler import SQLQueryHandler
from spotify_ai.ai.handlers.taste_handler import TasteHandler
from spotify_ai.ai.handlers.web_search_handler import WebSearchHandler
from spotify_ai.ai.intent_classifier import IntentClassifier

logger = logging.getLogger(__name__)

_INTENT_TO_HANDLER: dict[Intent, type[HandlerBase]] = {
    Intent.QUERY_DB: SQLQueryHandler,
    Intent.RECOMMEND: RecommendHandler,
    Intent.SEARCH_ARTIST: ArtistSearchHandler,
    Intent.SEARCH_WEB: WebSearchHandler,
    Intent.SEARCH_LYRICS: LyricsSearchHandler,
    Intent.NOSTALGIA: NostalgiaHandler,
    Intent.GAP_ANALYSIS: GapAnalysisHandler,
    Intent.STORE_MEMORY: MemoryHandler,
    Intent.RECALL_MEMORY: MemoryHandler,
    Intent.AGENTIC_RECOMMEND: AgenticRecommender,
    Intent.DISCOVER: ContextualDiscoveryHandler,
    Intent.QUEUE_CURATE: QueueCurationHandler,
    Intent.TASTE: TasteHandler,
    # S3 · the two Spotify *write/act* tools.  They sit at the end of the table
    # only because the table is a lookup; their phrases are matched first in
    # ``intent_classifier._KEYWORD_RULES``, which is where ordering matters.
    Intent.PLAYBACK_CONTROL: PlaybackHandler,
    Intent.CREATE_PLAYLIST: PlaylistHandler,
    Intent.UNKNOWN: FallbackHandler,
}


class Router:
    """Orchestrates intent classification, handler dispatch, and response generation.

    Usage::

        router = Router(llm=LLMClient())
        intent_result, handler_result = await router.route(user_message)
        response = await router.generate_response(handler_result)
    """

    def __init__(
        self,
        llm: LLMClient,
        memory_store: Any = None,
        *,
        mcp_registry: Any = None,
    ) -> None:
        """Initialise the router.

        Args:
            llm: The LLM client used by the classifier, all handlers,
                and the response generator.
            memory_store: The shared memory store (Postgres, or the Hindsight
                wrapper when configured).  Passed to ``MemoryHandler`` so the
                explicit remember/recall intents go through the same backend as
                automatic extraction.
        """
        self.llm = llm
        self.memory_store = memory_store
        self.classifier = IntentClassifier(llm=llm)
        self.gate_validator = WaveGateValidator()  # Instantiate the validator
        self._agent = ToolCallingAgent(
            llm=llm, memory_store=memory_store, mcp_registry=mcp_registry
        )
        self._handlers: dict[Intent, HandlerBase] = {}
        self.post_process = (
            None  # Optional async callable(session_id, question, answer)
        )

    async def route(
        self,
        question: str,
        context: list[dict[str, Any]] | None = None,
        session_id: str = "default",
        *,
        on_text: Any = None,
        on_status: Any = None,
        on_curation: Any = None,
        secondary_provider: str | None = None,
        secondary_model: str | None = None,
    ) -> tuple[IntentResult, HandlerResult]:
        """Execute via unified tool-calling agent when supported, else classify & dispatch."""
        use_agent = (
            isinstance(self.llm, LLMClient)
            or getattr(self.llm, "supports_tool_calling", False) is True
        )
        if use_agent:
            try:
                if secondary_provider or secondary_model:
                    intent, handler_result = await self._agent.run(
                        question,
                        context=context,
                        session_id=session_id,
                        on_text=on_text,
                        on_status=on_status,
                        on_curation=on_curation,
                        secondary_provider=secondary_provider,
                        secondary_model=secondary_model,
                    )
                else:
                    intent, handler_result = await self._agent.run(
                        question,
                        context=context,
                        session_id=session_id,
                        on_text=on_text,
                        on_status=on_status,
                        on_curation=on_curation,
                    )
                return IntentResult(
                    intent=intent, confidence=1.0, params={}
                ), handler_result
            except NotImplementedError:
                logger.info(
                    "LLM does not support tool calling; falling back to classifier"
                )
            except Exception as exc:  # noqa: BLE001 — degrade gracefully on transient agent failure
                logger.warning(
                    "ToolCallingAgent failed (%s: %s); falling back to classifier",
                    type(exc).__name__,
                    exc,
                )

        # Fallback path for bare mocks, non-tool models, or classifier-patched tests.
        # Step 1: Classify
        intent_result = await self.classifier.classify(question)
        logger.info(
            "Classified intent=%s confidence=%.2f",
            intent_result.intent.value,
            intent_result.confidence,
        )

        # Step 2: Build params
        params = dict(intent_result.params)
        if context is not None:
            params["context"] = context
        params["session_id"] = session_id

        # Pass the intent name so multi-intent handlers know which action
        if intent_result.intent in (Intent.STORE_MEMORY, Intent.RECALL_MEMORY):
            params["_intent"] = intent_result.intent.value

        # Step 3: Validate gate criteria
        if not await self.gate_validator.validate(intent_result, params, session_id):
            logger.warning(
                "Gate validation failed for intent=%s, session_id=%s",
                intent_result.intent.value,
                session_id,
            )
            # Return a HandlerResult indicating failure
            return intent_result, HandlerResult(
                intent=intent_result.intent,
                context={},
                answer="I'm sorry, I cannot fulfill this request at the moment due to security policies.",
                is_error=True,
            )

        # Step 4: Dispatch to handler
        handler = self._get_handler(intent_result.intent)
        handler_result = await handler.execute(params)

        return intent_result, handler_result

    async def generate_response(self, result: HandlerResult) -> str:
        """Generate a natural language response from a handler result.

        When the handler already set ``result.answer`` (e.g.
        ``SQLQueryHandler``), return it directly — avoids a redundant LLM
        call.

        Args:
            result: The HandlerResult from a dispatched handler.

        Returns:
            A natural language summary string.
        """
        if result.answer is not None:
            return result.answer

        context_json = json.dumps(result.context, default=str, indent=2)

        prompt = (
            f"Handler '{result.intent.value}' produced this output:\n\n"
            f"{context_json}\n\n"
        )

        if result.sql:
            prompt += f"\nThe SQL query used was:\n```sql\n{result.sql}\n```\n\n"

        prompt += (
            "Summarise the output for the user in a natural, conversational way. "
            "Be concise (2-4 sentences). Include specific numbers and insights "
            "where available."
        )

        return await self.llm.invoke(
            "You are a helpful Spotify analytics assistant. "
            "Respond conversationally and concisely.",
            [{"role": "user", "content": prompt}],
            max_tokens=2048,
        )

    async def run_post_process(
        self,
        session_id: str,
        question: str,
        answer: str,
    ) -> None:
        """Run the optional post-processing hook (e.g., memory extraction).

        Args:
            session_id: Session identifier for memory operations.
            question: The user's original question.
            answer: The generated response.
        """
        if self.post_process is not None:
            try:
                await self.post_process(session_id, question, answer)
            except Exception:
                logger.exception("Post-processing hook failed")

    def _get_handler(self, intent: Intent) -> HandlerBase:
        """Lazy-load and cache a handler for the given intent.

        Args:
            intent: The classified intent.

        Returns:
            An instantiated HandlerBase subclass.
        """
        if intent not in self._handlers:
            handler_cls = _INTENT_TO_HANDLER.get(intent, FallbackHandler)
            if handler_cls is MemoryHandler:
                self._handlers[intent] = handler_cls(
                    llm=self.llm, memory_store=self.memory_store
                )
            else:
                self._handlers[intent] = handler_cls(llm=self.llm)
        return self._handlers[intent]
