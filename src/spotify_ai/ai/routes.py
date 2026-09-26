"""FastAPI router for the AI chat and recommendation endpoints.

Endpoints:

- ``POST /api/chat/query`` — SSE stream that runs the NL→SQL pipeline and
  streams the answer token by token.
- ``POST /api/chat/recommend`` — JSON endpoint for hybrid music
  recommendations.
- ``GET /api/chat/history`` — Returns conversation history for a session.

Integration into the main app::

    from spotify_ai.ai.routes import router as chat_router
    app.include_router(chat_router)

Services are created once in the FastAPI lifespan (see ``create_chat_services``)
and stored at ``app.state.chat_services``.  Endpoints retrieve them via the
``_services()`` helper.
"""

import json
import logging
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from spotify_ai.ai.client import LLMClient
from spotify_ai.ai.context import ConversationManager
from spotify_ai.ai.embedding import EmbeddingService
from spotify_ai.ai.memory import MemoryExtractor, MemoryInjector, MemoryStore
from spotify_ai.ai.recommender import HybridRecommender
from spotify_ai.ai.router import Router
from spotify_ai.ai.sql_engine import NaturalLanguageQueryEngine
from spotify_ai.analytics.telemetry import global_telemetry

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Router
# ---------------------------------------------------------------------------

router = APIRouter(prefix="/api/chat", tags=["chat"])

# ---------------------------------------------------------------------------
# ChatServices  (created once in the application lifespan)
# ---------------------------------------------------------------------------


@dataclass
class ChatServices:
    """Container for all AI chat dependencies, wired once at startup.

    Attributes:
        llm: The low-level LLM client.
        engine: Natural-language to SQL query engine.
        recommender: Hybrid (pgvector + LLM) music recommender.
        conversation: In-memory conversation history manager.
        router: Intent classifier, handler dispatch, and response generator.
        memory_store: Persistent memory storage backed by vector embeddings.
        memory_extractor: Extracts memories from conversation turns.
        memory_injector: Injects relevant memories into conversation context.
    """

    llm: LLMClient
    engine: NaturalLanguageQueryEngine
    recommender: HybridRecommender
    conversation: ConversationManager
    router: Router
    memory_store: MemoryStore
    memory_extractor: MemoryExtractor
    memory_injector: MemoryInjector


def create_chat_services() -> ChatServices:
    """Construct all AI services, respecting the dependency chain.

    Dependency order (no-deps first):

    1. ``LLMClient()``, ``ConversationManager()``
    2. ``EmbeddingService()``
    3. ``MemoryStore(embed_service)``
    4. ``MemoryExtractor(llm, memory_store)``, ``MemoryInjector(memory_store)``
    5. ``NaturalLanguageQueryEngine(llm)``, ``HybridRecommender(llm)``,
       ``Router(llm)`` — ``router.post_process`` is wired to
       ``memory_extractor.extract`` on construction.
    """
    llm = LLMClient()
    conversation = ConversationManager()

    embed_service = EmbeddingService()
    memory_store = MemoryStore(embed_service=embed_service)
    memory_extractor = MemoryExtractor(llm=llm, memory_store=memory_store)
    memory_injector = MemoryInjector(memory_store=memory_store)

    engine = NaturalLanguageQueryEngine(llm=llm)
    recommender = HybridRecommender(llm=llm)
    router_inst = Router(llm=llm)
    router_inst.post_process = memory_extractor.extract

    return ChatServices(
        llm=llm,
        engine=engine,
        recommender=recommender,
        conversation=conversation,
        router=router_inst,
        memory_store=memory_store,
        memory_extractor=memory_extractor,
        memory_injector=memory_injector,
    )


def _services(request: Request) -> ChatServices:
    """Retrieve the shared :class:`ChatServices` from the FastAPI app state.

    The services object must be attached at ``app.state.chat_services`` during
    the application lifespan.
    """
    cs = request.app.state.chat_services
    if cs is None:
        raise HTTPException(
            status_code=503,
            detail="AI services are unavailable (failed to initialise during startup). "
            "Check configuration and server logs.",
        )
    return cs


# ---------------------------------------------------------------------------
# Request / response models
# ---------------------------------------------------------------------------


class ChatQueryRequest(BaseModel):
    """Request body for ``POST /api/chat/query``."""

    question: str = Field(
        ...,
        min_length=1,
        description="Natural language question about listening history",
    )
    show_sql: bool = Field(
        False,
        description="Include the generated SQL in the SSE stream as a 'sql' event",
    )
    session_id: str = Field(
        "default", description="Session identifier for conversation continuity"
    )


class ChatQueryResponse(BaseModel):
    """SSE event emitted during a chat query stream.

    The actual HTTP response is an SSE stream; this model documents the
    structure of each SSE ``data`` JSON payload.
    """

    type: str = Field(..., description="Event type: 'text', 'sql', 'error', or 'done'")
    content: str = Field(default="", description="Content of the event")


class RecommendRequest(BaseModel):
    """Request body for ``POST /api/chat/recommend``."""

    track_uri: str = Field(..., min_length=1, description="Spotify track URI")
    top_n: int = Field(10, ge=1, le=50, description="Number of recommendations")


class RecommendResponse(BaseModel):
    """Single recommendation item."""

    track_name: str
    artist_name: str
    reason: str = ""


class HistoryResponse(BaseModel):
    """A single turn in conversation history."""

    question: str
    answer: str
    turn: int


# ---------------------------------------------------------------------------
# POST /api/chat/query  (SSE stream)
# ---------------------------------------------------------------------------


@router.post("/query")
async def chat_query(request: Request, body: ChatQueryRequest) -> EventSourceResponse:
    """Ask a natural language question about your Spotify listening history.

    Returns an **SSE stream** (``text/event-stream``) with the following
    event types in ``data``:

    - ``{"type": "intent", "content": "query_db"}`` — classified intent
    - ``{"type": "tool_call", "content": "[...]"}`` — tool invocations
    - ``{"type": "sql", "content": "..."}`` — the generated SQL
    - ``{"type": "text", "content": "..."}`` — a chunk of the answer
    - ``{"type": "memory", "content": "..."}`` — memory stored/recalled
    - ``{"type": "done"}`` — stream complete
    """
    svc = _services(request)
    router_inst = svc.router
    conversation = svc.conversation

    async def _event_stream() -> Any:
        context = conversation.get_context(body.session_id, n_last=5)

        # Inject relevant memories into context before routing
        injector = svc.memory_injector
        context = await injector.inject(body.session_id, body.question, context)

        global_telemetry.track_sse_connect()
        try:
            # Step 1: Classify and dispatch
            intent_result, handler_result = await router_inst.route(
                body.question,
                context=context,
                session_id=body.session_id,
            )

            # Emit intent event (always, regardless of show_sql)
            global_telemetry.track_sse_message()
            yield _sse_event("intent", intent_result.intent.value)

            # Emit tool_call if present
            if handler_result.tool_calls:
                global_telemetry.track_sse_message()
                yield _sse_event("tool_call", json.dumps(handler_result.tool_calls))

            # Emit SQL if present and requested
            if body.show_sql and handler_result.sql:
                global_telemetry.track_sse_message()
                yield _sse_event("sql", handler_result.sql)

            # Emit memory events
            if handler_result.memory_entries:
                for entry in handler_result.memory_entries:
                    global_telemetry.track_sse_message()
                    yield _sse_event("memory", json.dumps(entry))

            # Step 2: Generate natural language response.
            # Some handlers (e.g. SQLQueryHandler) already produce a final
            # NL answer during router.route() — use it directly to avoid a
            # redundant LLM call.
            if handler_result.answer is not None:
                answer = handler_result.answer
            else:
                answer = await router_inst.generate_response(handler_result)
            global_telemetry.track_sse_message()
            yield _sse_event("text", answer)

            # Record the turn
            conversation.add_turn(body.session_id, body.question, answer)

            # Extract and persist memories from this turn
            extractor = svc.memory_extractor
            await extractor.extract(body.session_id, body.question, answer)

        except Exception as exc:
            logger.exception("Unhandled error in chat query stream")
            yield _sse_event("error", f"Internal error: {exc}")

        finally:
            global_telemetry.track_sse_disconnect()
            yield _sse_event("done")

    return EventSourceResponse(_event_stream())


# ---------------------------------------------------------------------------
# POST /api/chat/recommend
# ---------------------------------------------------------------------------


@router.post("/recommend", response_model=list[RecommendResponse])
async def chat_recommend(
    request: Request, body: RecommendRequest
) -> list[dict[str, Any]]:
    """Get hybrid music recommendations based on a reference track URI.

    Uses pgvector cosine similarity and LLM re-ranking to produce
    contextualised suggestions.
    """
    svc = _services(request)
    try:
        recommendations = await svc.recommender.recommend(
            body.track_uri, top_n=body.top_n
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Recommendation failed")
        raise HTTPException(
            status_code=500, detail=f"Recommendation failed: {exc}"
        ) from exc

    return recommendations


# ---------------------------------------------------------------------------
# GET /api/chat/history
# ---------------------------------------------------------------------------


@router.get("/history", response_model=list[HistoryResponse])
async def chat_history(
    request: Request,
    session_id: str = Query("default", description="Session identifier"),
    limit: int = Query(20, ge=1, le=100, description="Maximum number of turns"),
) -> list[dict[str, Any]]:
    """Return conversation history for a session."""
    svc = _services(request)
    return svc.conversation.get_history(session_id, limit=limit)


# ---------------------------------------------------------------------------
# SSE helper
# ---------------------------------------------------------------------------


def _sse_event(event_type: str, content: str = "") -> dict[str, str]:
    """Build an SSE data dict that ``sse-starlette`` can serialise.

    Each event is emitted as a ``data: {...}`` line with a JSON payload.
    """
    payload: dict[str, str] = {"type": event_type}
    if content:
        payload["content"] = content
    return {"data": json.dumps(payload)}
