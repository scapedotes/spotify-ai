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
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from typing import Any

import anyio
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.exc import DBAPIError, OperationalError
from sse_starlette.sse import EventSourceResponse

from spotify_ai.ai.client import LLMClient, build_background_client
from spotify_ai.ai.context import ConversationManager
from spotify_ai.ai.embedding import EmbeddingService
from spotify_ai.ai.memory import MemoryExtractor, MemoryInjector, MemoryStore
from spotify_ai.ai.memory import lifecycle as memory_lifecycle
from spotify_ai.ai.memory.hindsight import HindsightMemoryStore
from spotify_ai.ai.recommender import HybridRecommender
from spotify_ai.ai.router import Router
from spotify_ai.ai.sql_engine import (
    DatabaseTimeoutError,
    DatabaseUnavailableError,
    NaturalLanguageQueryEngine,
)
from spotify_ai.ai.surface_context import SurfaceContext, resolve_question
from spotify_ai.analytics.telemetry import global_telemetry
from spotify_ai.ai import runtime_llm
from spotify_ai.config.settings import Settings
from spotify_ai.api.streaming import (
    CLOUD_RUN_MAX_REQUEST_SECONDS,
    REASON_CLIENT_ABORT,
    REASON_COMPLETE,
    REASON_DEADLINE,
    REASON_ERROR,
    StreamLifecycle,
)
from spotify_ai.observability.correlation import ensure_correlation_id
from spotify_ai.observability.instruments import chat_turn_span
from spotify_ai.observability.tracing import (
    STATUS_CANCELLED,
    STATUS_DEADLINE,
    STATUS_ERROR,
    SpanHandle,
)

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
    memory_store: MemoryStore | HindsightMemoryStore
    memory_extractor: MemoryExtractor
    memory_injector: MemoryInjector


async def _read_retired_memories() -> dict[int, str]:
    """Read the owner's retirement flags on a short-lived session of its own.

    The injector runs inside a chat turn and the store it borrows owns its own
    sessions; reading the flag on the same short-lived pattern keeps the two from
    sharing a connection, and a chat turn never holds the flag query open.
    """
    from spotify_ai.db.session import async_session_factory

    async with async_session_factory() as session:
        return await memory_lifecycle.read_retired(session)


def create_chat_services() -> ChatServices:
    """Construct all AI services, respecting the dependency chain.

    Dependency order (no-deps first):

    1. ``LLMClient()``, ``ConversationManager()``
    2. ``EmbeddingService()``
    3. ``MemoryStore(embed_service)``
    4. ``MemoryExtractor(llm, memory_store)``, ``MemoryInjector(memory_store,
       retirement)`` — the injector is handed a reader for the owner's retirement
       flags so a retired memory never reaches the model (F-11)
    5. ``NaturalLanguageQueryEngine(llm)``, ``HybridRecommender(llm)``,
       ``Router(llm)`` — ``router.post_process`` is wired to
       ``memory_extractor.extract`` on construction.
    """
    llm = LLMClient()
    conversation = ConversationManager()

    embed_service = EmbeddingService()
    local_store = MemoryStore(embed_service=embed_service)
    # Hindsight answers recall and mirrors writes when it is configured; with
    # ``HINDSIGHT_URL`` unset this is the plain Postgres store.
    settings = Settings()
    memory_store: MemoryStore | HindsightMemoryStore = local_store
    if settings.hindsight_url.strip():
        memory_store = HindsightMemoryStore(
            local_store,
            url=settings.hindsight_url,
            bank=settings.hindsight_bank,
        )
        logger.info(
            "hindsight memory enabled (url=%s bank=%s)",
            settings.hindsight_url,
            settings.hindsight_bank,
        )
    # Memory extraction is bulk, post-turn work — it belongs on the background
    # rail so it never competes with the interactive chat model.
    memory_extractor = MemoryExtractor(
        llm=build_background_client(), memory_store=memory_store
    )
    memory_injector = MemoryInjector(
        memory_store=memory_store,
        retirement=_read_retired_memories,
    )

    engine = NaturalLanguageQueryEngine(llm=llm)
    recommender = HybridRecommender(llm=llm)
    router_inst = Router(llm=llm, memory_store=memory_store)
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
    context: SurfaceContext | None = Field(
        default=None,
        description=(
            "F-2 · the surface the owner is looking at.  Its entity pins the "
            "question's deictic references before the intent is classified; "
            "absent (a cleared chip, or a page that names no entity) the "
            "question reaches the router exactly as it was typed."
        ),
    )
    provider: str = Field(
        "",
        max_length=64,
        description=(
            "Runtime provider override for this turn (see /api/system/llm). "
            "Empty uses the persisted selection, or the deployment's rail."
        ),
    )
    model: str = Field(
        "",
        max_length=255,
        description="Runtime model override for this turn; empty as above.",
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


class StoredTurn(BaseModel):
    """One persisted chat turn, as stored in ``chat_messages``.

    The durable store returns richer rows than the legacy in-memory shape, so
    this model accepts both: ``role``/``content`` for stored turns and the
    legacy ``question``/``answer``/``turn`` trio.
    """

    id: int | None = None
    role: str | None = None
    content: str | None = None
    intent: str | None = None
    provider: str | None = None
    model: str | None = None
    latency_ms: int | None = None
    tool_calls: list[Any] = Field(default_factory=list)
    sources: list[Any] = Field(default_factory=list)
    created_at: str | None = None
    question: str | None = None
    answer: str | None = None
    turn: int | None = None


class ThreadResponse(BaseModel):
    """The owner's current chat thread, as the shell's chat sheet needs it.

    ``thread_id`` is where the next turn is filed; ``owner_thread_id`` is the
    owner's stable id (F-1, ``services/chat_thread.py``) and is what a "new
    chat" is minted from.  ``available`` is ``False`` when the store could not
    be read at all, so the sheet can say *why* it is empty instead of drawing an
    empty thread as a fact.
    """

    thread_id: str
    owner_thread_id: str
    messages: list[StoredTurn] = Field(default_factory=list)
    turn_count: int = 0
    available: bool = True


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

    Streaming lifecycle (roadmap **I-12**, see ``spotify_ai.api.streaming``):

    - **Heartbeat** — while the stream is idle an SSE comment frame
      (``: hb <ts>``) is written every ``STREAM_HEARTBEAT_SECONDS`` (default
      15 s).  Comment frames are ignored by ``EventSource`` clients; they exist
      so proxies keep the connection open and a stalled stream is
      distinguishable from a dead one.
    - **Client abort** — when the client goes away mid-stream the ASGI
      ``http.disconnect`` is detected, the response generator is cancelled so
      upstream work stops, and the connection's accounting record is closed with
      ``reason=client_abort`` (see ``GET /api/system/status`` →
      ``streams``).
    - **3600 s Cloud Run ceiling** — Cloud Run kills a request at 3600 s with no
      terminal bytes, so this stream never gets there: it self-terminates at
      ``STREAM_MAX_SECONDS`` (default 3300 s) and its last frame is
      ``{"type": "done", "content": "stream deadline reached at <N>s ..."}``,
      followed by a normal end-of-response.  The client sees an ordinary,
      well-formed ``done`` event and should POST again to continue; it never
      sees a truncated frame or a reset.
    """
    svc = _services(request)
    router_inst = svc.router
    conversation = svc.conversation

    # I-13: the id this request arrived with — taken here, in the request's own
    # context, and handed to the turn span below, because the stream generator
    # runs in a copied context and the id it *was called with* is the one the
    # response header names.  That is what makes `http.request` and everything
    # the turn does the same trace.
    correlation_id = ensure_correlation_id()

    # Per-response streaming policy: heartbeat interval, the deadline that keeps
    # us inside the Cloud Run request ceiling, and the accounting record.
    lifecycle = StreamLifecycle(session_id=body.session_id)

    async def _event_stream() -> Any:
        """The whole chat turn as one traced span (roadmap I-13)."""
        with chat_turn_span(
            correlation_id=correlation_id,
            session_id=body.session_id,
            question=body.question,
        ) as turn:
            async for event in _event_stream_inner(turn):
                yield event

    async def _event_stream_inner(turn: SpanHandle) -> AsyncGenerator[Any]:
        # Runtime model selection is per-request state, never shared state: the
        # ContextVar override is set here (the request's own context) and reset
        # in the finally below.  Only the chat rail reads it, so the
        # background/enrichment rails stay pinned to the deployment model.
        override_token = runtime_llm.set_override(
            runtime_llm.selection_from_request(
                svc.llm.settings,
                provider=body.provider or None,
                model=body.model or None,
            )
        )
        lifecycle.open_connection()
        global_telemetry.track_sse_connect()
        close_reason = REASON_COMPLETE

        try:
            # A client that vanished before the body started never gets upstream
            # work: nothing is generated for a connection that is already gone.
            if await lifecycle.client_disconnected(request):
                logger.warning(
                    "stream.abort.detected session=%s (disconnected before body start)",
                    body.session_id,
                )
                close_reason = REASON_CLIENT_ABORT
                turn.set_status(STATUS_CANCELLED)
                return

            with anyio.fail_after(lifecycle.seconds_remaining()):
                context = await conversation.get_context_async(
                    body.session_id, n_last=5
                )

                # F-2 · what the owner is looking at pins the question's deictic
                # references ("this playlist") to the entity the sheet's chip
                # names.  With no context -- a cleared chip, or a page that names
                # no entity -- this is the question exactly as it was typed.  The
                # turn is still *stored* as the owner wrote it, so the transcript
                # and the replay of it read the way the owner remembers them.
                asking = resolve_question(body.question, body.context)

                # Inject relevant memories into context before routing
                injector = svc.memory_injector
                context = await injector.inject(body.session_id, asking, context)

                # Step 1: Classify and dispatch
                intent_result, handler_result = await router_inst.route(
                    asking,
                    context=context,
                    session_id=body.session_id,
                )
                # I-13: what the trace says this turn turned out to be — the
                # first thing a person diagnosing a chat complaint wants.
                turn.set_attribute("intent", intent_result.intent.value)
                turn.set_attribute("tool_calls", len(handler_result.tool_calls or []))

                # Emit intent event (always, regardless of show_sql)
                lifecycle.record_message()
                global_telemetry.track_sse_message()
                yield _sse_event("intent", intent_result.intent.value)

                # Emit tool_call if present
                if handler_result.tool_calls:
                    lifecycle.record_message()
                    global_telemetry.track_sse_message()
                    yield _sse_event("tool_call", json.dumps(handler_result.tool_calls))

                # Emit SQL if present and requested
                if body.show_sql and handler_result.sql:
                    lifecycle.record_message()
                    global_telemetry.track_sse_message()
                    yield _sse_event("sql", handler_result.sql)

                # Emit memory events
                if handler_result.memory_entries:
                    for entry in handler_result.memory_entries:
                        lifecycle.record_message()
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
                lifecycle.record_message()
                global_telemetry.track_sse_message()
                yield _sse_event("text", answer)

                # Record the turn in memory (prompt context) and durably (history UI)
                active_provider = getattr(svc.llm, "_active_provider", None)
                active_model = getattr(svc.llm, "_active_model", None)
                await conversation.add_turn_async(
                    body.session_id,
                    body.question,
                    answer,
                    intent=intent_result.intent.value,
                    provider=active_provider,
                    model=active_model,
                    tool_calls=handler_result.tool_calls or [],
                    sources=handler_result.memory_entries or [],
                )

                # Extract and persist memories from this turn.  F-9: the write
                # now carries provenance (source=chat, the turn's observed_at,
                # the extractor's confidence), and a failure to remember must
                # never break the reply the owner is reading — so it is caught
                # here rather than surfacing as a stream error.  The extractor
                # and the write-back both swallow their own failures too; this
                # is the third and outermost guard, and the one a test pins.
                try:
                    extractor = svc.memory_extractor
                    await extractor.extract(body.session_id, body.question, answer)
                except Exception:  # noqa: BLE001 — remembering is decoration
                    logger.warning(
                        "Memory write-back failed for %s; the reply stands",
                        body.session_id,
                    )

            # Normal completion: terminal event, then a clean end-of-response.
            lifecycle.record_message()
            global_telemetry.track_sse_message()
            yield _sse_event("done")

        except (
            DatabaseTimeoutError,
            DatabaseUnavailableError,
            OperationalError,
            DBAPIError,
        ) as exc:
            close_reason = REASON_ERROR
            turn.set_status(STATUS_ERROR)
            turn.set_attribute("error", type(exc).__name__)
            logger.warning(
                "Database stall or unavailable during chat stream session=%s: %s",
                body.session_id,
                exc,
            )
            lifecycle.record_message()
            global_telemetry.track_sse_message()
            yield {
                "event": "error",
                "data": json.dumps({"error": "Database timeout / service degraded"}),
            }
            return

        except TimeoutError:
            # The deadline, not the platform, ends the stream — and the client is
            # told so in a well-formed terminal event (see the docstring above).
            close_reason = REASON_DEADLINE
            # I-13: a turn that ran out of budget is not a clean run.
            turn.set_status(STATUS_DEADLINE)
            logger.warning(
                "stream.deadline.reached session=%s max_seconds=%g ceiling_seconds=%g",
                body.session_id,
                lifecycle.max_seconds,
                CLOUD_RUN_MAX_REQUEST_SECONDS,
            )
            lifecycle.record_message()
            global_telemetry.track_sse_message()
            yield _sse_event("done", lifecycle.deadline_content())

        except Exception as exc:
            close_reason = REASON_ERROR
            # I-13: the handler catches the failure, so only the turn can say it
            # failed — the trace carries the error's type, never its message
            # (I-5 owns what a caller is told; a span is not a place to leak a
            # DSN out of an exception string).
            turn.set_status(STATUS_ERROR)
            turn.set_attribute("error", type(exc).__name__)
            logger.exception("Unhandled error in chat query stream")
            lifecycle.record_message()
            global_telemetry.track_sse_message()
            yield _sse_event("error", f"Internal error: {exc}")
            lifecycle.record_message()
            global_telemetry.track_sse_message()
            yield _sse_event("done")

        finally:
            # Runs on the normal path, on error, on the deadline, and on a client
            # abort (the generator is cancelled) — always exactly once, so the
            # active-connection count cannot leak.  Nothing is yielded here: a
            # cancelled generator cannot write to a client that is gone.
            runtime_llm.reset_override(override_token)
            lifecycle.close(close_reason)
            global_telemetry.track_sse_disconnect()

    return EventSourceResponse(
        _event_stream(),
        ping=lifecycle.heartbeat_seconds,
        ping_message_factory=lifecycle.ping,
        client_close_handler_callable=lifecycle.on_client_close,
    )


@router.get("/stream")
async def chat_stream_get(
    request: Request,
    question: str = Query(..., min_length=1, description="Natural language question"),
    session_id: str = Query("default", description="Session identifier"),
    show_sql: bool = Query(False, description="Include generated SQL"),
) -> EventSourceResponse:
    """SSE chat stream (GET) compatible with browser EventSource."""
    body = ChatQueryRequest(question=question, session_id=session_id, show_sql=show_sql)
    return await chat_query(request, body)


@router.post("/stream")
async def chat_stream_post(
    request: Request,
    body: ChatQueryRequest,
) -> EventSourceResponse:
    """SSE chat stream (POST) alias for /api/chat/query."""
    return await chat_query(request, body)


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


@router.get("/history", response_model=list[StoredTurn])
async def chat_history(
    request: Request,
    session_id: str = Query("default", description="Session identifier"),
    limit: int = Query(20, ge=1, le=100, description="Maximum number of turns"),
) -> list[dict[str, Any]]:
    """Return conversation history for a session.

    Reads the durable store first so history survives restarts; falls back to
    the in-memory conversation when the session has never been persisted.
    """
    from spotify_ai.services.chat_store import ChatStore

    try:
        stored = await ChatStore.history(session_id, limit=limit)
    except Exception:  # noqa: BLE001 — history endpoint must degrade, not fail
        logger.warning("Chat history read failed for %s", session_id)
        stored = []
    if stored:
        return stored
    svc = _services(request)
    return svc.conversation.get_history(session_id, limit=limit)


# ---------------------------------------------------------------------------
# Chat threads (F-1) — the owner's thread, not the process's
# ---------------------------------------------------------------------------


@router.get(
    "/thread",
    response_model=ThreadResponse,
    summary="The owner's current chat thread and its messages",
)
async def chat_thread(
    request: Request,
    limit: int = Query(50, ge=1, le=200, description="Maximum turns to return"),
) -> dict[str, Any]:
    """Return the thread the owner's chat sheet opens on, read from the store.

    F-1's acceptance is that *a thread started before a deploy is still present,
    with its messages, after the deploy*.  The id is derived from the owner's
    identity (``SESSION_SECRET``) rather than from the running process, and the
    thread it names is picked out of ``chat_sessions`` by
    ``services/chat_thread.py``, so a new revision — a new process, a new
    container — resolves the same thread and replays the same turns.  Nothing
    about the answer depends on anything the browser remembered.
    """
    from spotify_ai.api.session import get_session_settings
    from spotify_ai.services.chat_thread import resolve_thread

    return await resolve_thread(get_session_settings(request), history_limit=limit)


@router.post(
    "/thread/new",
    response_model=ThreadResponse,
    summary="Mint a new thread in the owner's keyspace",
)
async def new_chat_thread(request: Request) -> dict[str, Any]:
    """Start a new chat: the owner's id plus a UTC stamp.

    Minted server-side on purpose — a client-chosen id could walk out of the
    owner's keyspace, and the sheet's own session list is scoped to it.
    """
    from spotify_ai.api.session import get_session_settings
    from spotify_ai.services.chat_thread import new_thread_id, owner_thread_id

    owner_id = owner_thread_id(get_session_settings(request))
    return {
        "thread_id": new_thread_id(owner_id),
        "owner_thread_id": owner_id,
        "messages": [],
        "turn_count": 0,
        "available": True,
    }


@router.get("/threads", summary="List the owner's chat threads, newest first")
async def chat_threads(
    request: Request,
    limit: int = Query(50, ge=1, le=200),
    include_archived: bool = Query(False),
) -> list[dict[str, Any]]:
    """The owner's sessions only (F-1).

    ``GET /sessions`` reports every row in ``chat_sessions``; this reports the
    owner's keyspace, so an integration fixture or a previous campaign's probe
    session cannot show up in the owner's session list.
    """
    from spotify_ai.api.session import get_session_settings
    from spotify_ai.services.chat_thread import owner_sessions

    return await owner_sessions(
        get_session_settings(request), limit=limit, include_archived=include_archived
    )


# ---------------------------------------------------------------------------
# Chat sessions
# ---------------------------------------------------------------------------


@router.get("/sessions", summary="List durable chat sessions")
async def chat_sessions(
    limit: int = Query(50, ge=1, le=200),
    include_archived: bool = Query(False),
) -> list[dict[str, Any]]:
    """List chat sessions newest first with turn counts and last intent."""
    from spotify_ai.services.chat_store import ChatStore

    return await ChatStore.list_sessions(limit=limit, include_archived=include_archived)


@router.get("/sessions/stats", summary="Chat store statistics")
async def chat_session_stats() -> dict[str, Any]:
    """Return session/message counts and the most frequent intents."""
    from spotify_ai.services.chat_store import ChatStore

    return await ChatStore.stats()


@router.delete("/sessions/{session_id}", summary="Delete a chat session")
async def delete_chat_session(session_id: str) -> dict[str, Any]:
    """Delete a session and all of its turns."""
    from spotify_ai.services.chat_store import ChatStore

    deleted = await ChatStore.delete(session_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Session not found")
    return {"deleted": True, "session_id": session_id}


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
