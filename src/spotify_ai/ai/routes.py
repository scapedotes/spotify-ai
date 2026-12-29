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

import asyncio
import inspect
import json
import logging
import re
import time
import zlib
from collections.abc import AsyncGenerator, Sequence
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from datetime import UTC, datetime, timedelta
from typing import Any

import anyio
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import exists, func, select
from sqlalchemy.exc import DBAPIError, OperationalError
from sse_starlette.sse import EventSourceResponse

from spotify_ai.ai.chat_preferences import (
    DEFAULT_PREFERENCES,
    effective_preferences,
    load_preferences,
    normalize_preferences,
    reset_preferences,
    save_preferences,
)
from spotify_ai.ai.chat_usage import (
    build_chat_meta,
    get_last_usage,
    pricing_from_settings,
    reset_usage,
)
from spotify_ai.ai.client import LLMClient, build_background_client
from spotify_ai.ai.context import ConversationManager
from spotify_ai.ai.embedding import EmbeddingService
from spotify_ai.ai.memory import (
    MemoryExtractor,
    MemoryInjector,
    MemoryStore,
    build_memory_store,
)
from spotify_ai.ai.memory import lifecycle as memory_lifecycle
from spotify_ai.ai.memory.hindsight import (
    HindsightMemoryStore,
    reset_hindsight_memory_scope,
    reset_hindsight_mirroring_enabled,
    set_hindsight_memory_scope,
    set_hindsight_mirroring_enabled,
)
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
from spotify_ai.config.validation import ConfigError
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
from spotify_ai.services.chat_store import ChatStore
from spotify_ai.services import prompt_feedback

logger = logging.getLogger(__name__)

#: Outer budget for memory recall in chat/suggestions.  Hindsight reranks and
#: calls an LLM (healthy recall ~2-4s), so a 1-2s outer timeout cancels it
#: before it can answer and silently forces the Postgres fallback.
_HINDSIGHT_RECALL_BUDGET_S = 10.0
_SUGGESTION_RECALL_QUERY_MAX_CHARS = 300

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


async def _read_pinned_memories() -> dict[int, str]:
    """Read the owner's pinned memory timestamps on a short-lived session."""
    from spotify_ai.db.session import async_session_factory

    async with async_session_factory() as session:
        return await memory_lifecycle.read_pinned(session)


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
    # Hindsight is the default memory backend; falls back gracefully to Postgres.
    settings = Settings()
    memory_store = build_memory_store(local_store, settings=settings)
    from os import environ
    from spotify_ai.ai.memory.remote import RemoteMemoryStore

    remote_url = environ.get("SEMANTIC_MEMORY_URL", "")
    remote_token = environ.get("SEMANTIC_MEMORY_TOKEN", "")
    remote_id_token = environ.get("SEMANTIC_MEMORY_ID_TOKEN", "1") != "0"
    recall_store = (
        RemoteMemoryStore(
            memory_store,
            remote_url,
            remote_token,
            google_id_token=remote_id_token,
        )
        if remote_url and remote_token
        else memory_store
    )
    # Memory extraction is bulk, post-turn work — it belongs on the background
    # rail so it never competes with the interactive chat model.
    memory_extractor = MemoryExtractor(
        llm=build_background_client(), memory_store=memory_store
    )
    memory_injector = MemoryInjector(
        memory_store=recall_store,
        retirement=_read_retired_memories,
        pinned=_read_pinned_memories,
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


async def _record_chat_turn(
    conversation: ConversationManager,
    session_id: str,
    question: str,
    answer: str,
    *,
    intent: str,
    provider: str | None,
    model: str | None,
    latency_ms: int,
    tool_calls: list[Any],
    sources: list[Any],
) -> None:
    """Record the turn in memory and durably, including its measured latency.

    ``ConversationManager.add_turn_async`` predates the latency column, so the
    durable write calls ``ChatStore`` directly to persist ``latency_ms`` on the
    assistant row; a database failure still degrades to the in-memory store.
    """
    conversation.add_turn(session_id, question, answer)
    if not getattr(conversation, "_enable_persistence", True):
        return
    try:
        await ChatStore.ensure_session(session_id)
        await ChatStore.append_turn(
            session_id,
            question,
            answer,
            intent=intent,
            provider=provider,
            model=model,
            latency_ms=latency_ms,
            tool_calls=tool_calls,
            sources=sources,
        )
    except (OperationalError, DBAPIError, Exception) as exc:
        logger.warning(
            "Database unavailable for chat turn persistence for session %s (%s); "
            "degraded to in-memory store",
            session_id,
            exc,
        )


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
    fallback_provider: str = Field(
        "",
        max_length=64,
        description="Optional 2nd/fallback LLM provider if the primary model fails.",
    )
    fallback_model: str = Field(
        "",
        max_length=255,
        description="Optional 2nd/fallback LLM model if the primary model fails.",
    )
    temperature: float | None = Field(
        default=None,
        ge=0.0,
        le=2.0,
        description="v0.2 · generation temperature for this turn (0–2).",
    )
    max_tokens: int | None = Field(
        default=None,
        ge=64,
        le=8192,
        description="v0.2 · maximum output tokens for this turn.",
    )
    reasoning_effort: str = Field(
        "",
        max_length=16,
        description="v0.2 · fast | balanced | deep reasoning effort for this turn.",
    )
    persona: str = Field(
        "",
        max_length=32,
        description="v0.2 · analyst | critic | curator | sql system persona for this turn.",
    )
    progress: bool = Field(
        False,
        description=(
            "v0.2 · when true the stream emits 'status' progress beats while the "
            "planner runs. Off by default so existing SSE event contracts stay "
            "exactly intent/tool_call/sql/text/done."
        ),
    )
    preferences: dict[str, Any] | None = Field(
        default=None,
        description="Chatbox preference overrides for this turn (see /api/chat/settings).",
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
# Chatbox preferences  (GET/PUT/DELETE /api/chat/settings)
# ---------------------------------------------------------------------------


def _prefs_settings(request: Request) -> Settings:
    """Settings for the preference store, even before chat services boot."""
    cs = getattr(request.app.state, "chat_services", None)
    settings = getattr(getattr(cs, "llm", None), "settings", None)
    return settings if settings is not None else Settings()


def _settings_payload(settings: Settings) -> dict[str, Any]:
    return {
        "settings": load_preferences(settings),
        "defaults": dict(DEFAULT_PREFERENCES),
    }


@router.get("/settings", summary="Read persisted chatbox preferences")
async def get_chat_settings(request: Request) -> JSONResponse:
    payload = _settings_payload(_prefs_settings(request))
    payload["settings"] = normalize_preferences(payload["settings"])
    return JSONResponse(content=payload, headers={"Cache-Control": "no-store"})


@router.put("/settings", summary="Update persisted chatbox preferences")
async def put_chat_settings(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except Exception as exc:  # noqa: BLE001 — malformed JSON is a client error
        raise HTTPException(status_code=400, detail="Invalid JSON body") from exc
    if not isinstance(body, dict):
        raise HTTPException(
            status_code=400, detail="Preferences body must be an object"
        )
    updates = body.get("settings") if isinstance(body.get("settings"), dict) else body
    settings = _prefs_settings(request)
    saved = save_preferences(settings, updates)
    return JSONResponse(
        content={"settings": saved, "defaults": dict(DEFAULT_PREFERENCES)},
        headers={"Cache-Control": "no-store"},
    )


@router.delete("/settings", summary="Reset chatbox preferences to defaults")
async def delete_chat_settings(request: Request) -> JSONResponse:
    saved = reset_preferences(_prefs_settings(request))
    return JSONResponse(
        content={"settings": saved, "defaults": dict(DEFAULT_PREFERENCES)},
        headers={"Cache-Control": "no-store"},
    )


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
    - ``{"type": "sql_none", "content": "..."}`` — show_sql was requested but
      the selected tool did not produce SQL for this turn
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
        prefs = effective_preferences(svc.llm.settings, body.preferences)
        generation_token = runtime_llm.set_generation_options(
            runtime_llm.generation_from_request(
                temperature=body.temperature,
                max_tokens=body.max_tokens,
                reasoning_effort=body.reasoning_effort,
                persona=body.persona,
                preferences=prefs,
            )
        )
        turn_started = time.monotonic()
        reset_usage(svc.llm)
        answer = ""
        answer_latency_ms: float | None = None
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

            # First visible feedback in under a second: the planner runs several
            # sequential model calls before the first answer token, so without
            # this the UI looks stalled for 30s+ on tool-using questions. Gated by
            # ``progress`` so the default SSE event contract is unchanged.
            if body.progress:
                lifecycle.record_message()
                global_telemetry.track_sse_message()
                yield _sse_event("status", "Reading your question…")

            with anyio.fail_after(lifecycle.seconds_remaining()):
                # F-2 · what the owner is looking at pins the question's deictic
                # references ("this playlist") to the entity the sheet's chip
                # names.  With no context -- a cleared chip, or a page that names
                # no entity -- this is the question exactly as it was typed.  The
                # turn is still *stored* as the owner wrote it, so the transcript
                # and the replay of it read the way the owner remembers them.
                asking = resolve_question(body.question, body.context)

                # History reload and memory recall are independent: overlap them
                # so a cold session pays the slower of the two, not the sum.
                # Recall stays in this task so its ContextVar provenance
                # (injector.used_memories) is visible to the rest of the turn.
                # Bound recall so a slow Hindsight rerank never stalls the turn.
                history_task = asyncio.create_task(
                    conversation.get_context_async(body.session_id, n_last=60)
                )
                injector = svc.memory_injector
                use_local_memory = bool(prefs.get("memory_enabled", True))
                use_hindsight_memory = bool(prefs.get("hindsight_enabled", True))
                if use_local_memory or use_hindsight_memory:
                    scope_token = set_hindsight_memory_scope(
                        str(prefs.get("memory_scope") or "all")
                    )
                    try:
                        memory_prefix = await asyncio.wait_for(
                            injector.inject(
                                body.session_id,
                                asking,
                                [],
                                top_k=prefs.get("memory_top_k"),
                                use_local=use_local_memory,
                                use_hindsight=use_hindsight_memory,
                            ),
                            timeout=_HINDSIGHT_RECALL_BUDGET_S,
                        )
                    except TimeoutError:
                        logger.warning(
                            "Memory recall exceeded %.1fs budget for session=%s; continuing without prefix",
                            _HINDSIGHT_RECALL_BUDGET_S,
                            body.session_id,
                        )
                        memory_prefix = []
                    finally:
                        reset_hindsight_memory_scope(scope_token)
                else:
                    memory_prefix = []
                context = await history_task
                ctx_usage: dict[str, Any] = {
                    "turns": len(context) // 2,
                    "estimated_tokens": sum(
                        len(str(m.get("content", ""))) for m in context
                    )
                    // 4,
                    "max_tokens": 6000,
                    "pct": 0,
                    "compacted": False,
                }
                if hasattr(conversation, "get_compacted_context"):
                    context, ctx_usage = conversation.get_compacted_context(
                        body.session_id, keep_recent_turns=8, max_chars=24000
                    )
                context = memory_prefix + context

                if body.progress:
                    lifecycle.record_message()
                    global_telemetry.track_sse_message()
                    yield _sse_event("status", "Searching your listening history…")

                # Step 1: Classify and dispatch (with optional user-selected 2nd/fallback model retry).
                # The planner makes several sequential model calls, so emit a
                # visible progress beat every ~2.5 s instead of leaving the
                # transcript silent while waiting on the provider (opt-in via
                # ``progress`` so the default event list stays unchanged).
                # Answer deltas streamed by the agent are forwarded as small
                # `text` SSE frames while the turn is still running.
                event_queue: asyncio.Queue[tuple[str, str] | None] = asyncio.Queue()
                streamed_parts: list[str] = []

                async def on_text(delta: str) -> None:
                    if delta:
                        streamed_parts.append(delta)
                        event_queue.put_nowait(("text", delta))

                async def on_status(message: str) -> None:
                    if body.progress and message:
                        event_queue.put_nowait(("status", message))

                async def on_curation(payload: dict[str, Any]) -> None:
                    if payload:
                        event_queue.put_nowait(("curation", json.dumps(payload)))

                def _on_route_done(_task: asyncio.Task[Any]) -> None:
                    # Sentinel: every queued event was put before this runs.
                    event_queue.put_nowait(None)

                progress_beats = (
                    "Finding the right query…",
                    "Working through your listening history…",
                    "Almost there — composing the answer…",
                )
                beat = 0
                last_beat = ""
                attempt = 0
                fallback_token = None
                try:
                    while True:
                        attempt += 1
                        route_kwargs: dict[str, Any] = {
                            "context": context,
                            "session_id": body.session_id,
                            "on_text": on_text,
                        }
                        # Pass on_status / on_curation only when the router accepts them
                        # (preserves compatibility with simple test doubles).
                        route_sig = inspect.signature(router_inst.route).parameters
                        if "on_status" in route_sig:
                            route_kwargs["on_status"] = on_status
                        if "on_curation" in route_sig:
                            route_kwargs["on_curation"] = on_curation
                        if (
                            "secondary_provider" in route_sig
                            and body.fallback_provider
                            and body.fallback_model
                            and prefs.get("multi_model_mode") != "single"
                        ):
                            route_kwargs["secondary_provider"] = body.fallback_provider
                            route_kwargs["secondary_model"] = body.fallback_model
                        route_task = asyncio.create_task(
                            router_inst.route(asking, **route_kwargs)
                        )
                        route_task.add_done_callback(_on_route_done)
                        try:
                            while True:
                                try:
                                    item = await asyncio.wait_for(
                                        event_queue.get(), timeout=2.5
                                    )
                                except TimeoutError:
                                    if route_task.done():
                                        break
                                    if not body.progress:
                                        continue
                                    if beat < len(progress_beats):
                                        message = progress_beats[beat]
                                    elif beat % 2 == 0:
                                        message = (
                                            "Still working — composing the answer…"
                                        )
                                    else:
                                        message = progress_beats[-1]
                                    beat += 1
                                    if message == last_beat:
                                        continue
                                    last_beat = message
                                    lifecycle.record_message()
                                    global_telemetry.track_sse_message()
                                    yield _sse_event("status", message)
                                    continue
                                if item is None:
                                    break
                                ev_type, ev_data = item
                                if ev_type == "status":
                                    if ev_data == last_beat:
                                        continue
                                    last_beat = ev_data
                                lifecycle.record_message()
                                global_telemetry.track_sse_message()
                                yield _sse_event(ev_type, ev_data)
                            # Drain anything queued ahead of the sentinel.
                            while not event_queue.empty():
                                item = event_queue.get_nowait()
                                if item is None:
                                    continue
                                ev_type, ev_data = item
                                lifecycle.record_message()
                                global_telemetry.track_sse_message()
                                yield _sse_event(ev_type, ev_data)
                        except asyncio.CancelledError:
                            route_task.cancel()
                            raise
                        primary_exc = (
                            route_task.exception()
                            if route_task.done() and not route_task.cancelled()
                            else None
                        )
                        if primary_exc is None:
                            intent_result, handler_result = route_task.result()
                            break
                        if (
                            attempt == 1
                            and body.fallback_provider
                            and body.fallback_model
                            and prefs.get("multi_model_mode") != "single"
                        ):
                            logger.warning(
                                "Primary model failed (%s); retrying with 2nd model %s/%s",
                                primary_exc,
                                body.fallback_provider,
                                body.fallback_model,
                            )
                            fallback_token = runtime_llm.set_override(
                                runtime_llm.selection_from_request(
                                    svc.llm.settings,
                                    provider=body.fallback_provider,
                                    model=body.fallback_model,
                                )
                            )
                            continue
                        raise primary_exc
                finally:
                    if fallback_token is not None:
                        runtime_llm.reset_override(fallback_token)
                # I-13: what the trace says this turn turned out to be — the
                # first thing a person diagnosing a chat complaint wants.
                turn.set_attribute("intent", intent_result.intent.value)
                turn.set_attribute("tool_calls", len(handler_result.tool_calls or []))

                # Emit intent event (always, regardless of show_sql)
                lifecycle.record_message()
                global_telemetry.track_sse_message()
                yield _sse_event("intent", intent_result.intent.value)

                # Emit tool_call if present. When SQL visibility is off, any
                # SQL-bearing tool parameters are redacted too — the separate
                # `sql` event is not the only place a query can leak.
                if handler_result.tool_calls:
                    lifecycle.record_message()
                    global_telemetry.track_sse_message()
                    safe_calls = _redact_tool_call_sql(
                        handler_result.tool_calls, show_sql=body.show_sql
                    )
                    yield _sse_event("tool_call", json.dumps(safe_calls))

                # Emit SQL if requested. A turn whose selected tool did not
                # produce SQL gets an explicit notice rather than silence or a
                # fake/empty SQL block.
                if body.show_sql:
                    lifecycle.record_message()
                    global_telemetry.track_sse_message()
                    if handler_result.sql:
                        yield _sse_event("sql", handler_result.sql)
                    else:
                        yield _sse_event(
                            "sql_none",
                            "The selected tool did not produce SQL for this turn.",
                        )

                # Emit memory events
                if handler_result.memory_entries:
                    for entry in handler_result.memory_entries:
                        lifecycle.record_message()
                        global_telemetry.track_sse_message()
                        yield _sse_event("memory", json.dumps(entry))

                # S3 · the tool's structured artifact, emitted *after* the
                # handler and *before* the text: the card is what makes the
                # answer actionable (play a track, open the playlist), and the
                # order lets the browser draw it while the sentence streams in.
                # The type is read off the artifact rather than asserted here, so
                # a future artifact ships server-side without breaking a client
                # that does not know it yet — and a client that does know one the
                # server has not shipped yet simply never sees it.
                artifact = getattr(handler_result, "artifact", None)
                artifacts_to_emit: list[dict[str, Any]] = []
                if isinstance(artifact, dict):
                    artifacts_to_emit.append(artifact)
                extra_artifacts = getattr(handler_result, "extra_artifacts", None)
                if isinstance(extra_artifacts, (list, tuple)):
                    artifacts_to_emit.extend(
                        item for item in extra_artifacts if isinstance(item, dict)
                    )
                for item in artifacts_to_emit:
                    artifact_type = item.get("type")
                    if artifact_type in ARTIFACT_EVENT_TYPES:
                        lifecycle.record_message()
                        global_telemetry.track_sse_message()
                        yield _sse_event(artifact_type, json.dumps(item))

                # Step 2: Generate natural language response.
                # Some handlers (e.g. SQLQueryHandler) already produce a final
                # NL answer during router.route() — use it directly to avoid a
                # redundant LLM call.
                if handler_result.answer is not None:
                    answer = handler_result.answer
                else:
                    answer = await router_inst.generate_response(handler_result)
                answer_latency_ms = round((time.monotonic() - turn_started) * 1000, 1)
                # Capture the answer turn's provider usage before background
                # memory extraction can make another LLM call on the same client.
                provider_usage = get_last_usage(svc.llm)
                # Incremental `text` frames were already sent while the agent
                # streamed; emit only what the client has not seen yet, so the
                # bubble is never rendered twice.
                streamed_text = "".join(streamed_parts)
                pending_text = ""
                if streamed_text.strip():
                    norm_streamed = streamed_text.strip()
                    norm_answer = (answer or "").strip()
                    if (
                        norm_answer
                        and len(norm_answer) > len(norm_streamed)
                        and norm_answer.startswith(norm_streamed)
                    ):
                        pending_text = norm_answer[len(norm_streamed) :]
                else:
                    pending_text = answer
                if pending_text:
                    lifecycle.record_message()
                    global_telemetry.track_sse_message()
                    yield _sse_event("text", pending_text)

                # S4's contract, landed defensively (S3): the pill the bubble
                # carries after the answer says how many memories the turn
                # recalled.  ``used_memories`` is *optional* — the injector grew
                # it for the pill, and this turn must stream exactly the same on
                # an injector that has never heard of it.
                used = await _used_memories(injector)
                if used:
                    lifecycle.record_message()
                    global_telemetry.track_sse_message()
                    yield _sse_event("memory_used", json.dumps(used))

                telemetry_fn = getattr(injector, "recall_telemetry", None)
                if callable(telemetry_fn):
                    try:
                        telemetry = telemetry_fn()
                        if isinstance(telemetry, dict) and isinstance(
                            telemetry.get("source"), str
                        ):
                            lifecycle.record_message()
                            global_telemetry.track_sse_message()
                            yield _sse_event("memory_status", json.dumps(telemetry))
                    except Exception:  # noqa: BLE001 — telemetry never breaks reply
                        pass

                # Record the turn in memory (prompt context) and durably (history UI)
                active_provider = getattr(svc.llm, "_active_provider", None)
                active_model = getattr(svc.llm, "_active_model", None)
                elapsed_ms = (
                    answer_latency_ms
                    if answer_latency_ms is not None
                    else round((time.monotonic() - turn_started) * 1000, 1)
                )
                await _record_chat_turn(
                    conversation,
                    body.session_id,
                    body.question,
                    answer,
                    intent=intent_result.intent.value,
                    provider=active_provider,
                    model=active_model,
                    latency_ms=int(round(elapsed_ms)),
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
                saved_memories = 0
                saved_memory_ids: list[str] = []
                extractor = svc.memory_extractor
                stored: list[Any] = []
                memory_write_enabled = bool(
                    prefs.get("learning_enabled", True)
                    and prefs.get("memory_enabled", True)
                    and prefs.get("memory_auto_save", True)
                )
                if memory_write_enabled:
                    # Hindsight off must suppress Hindsight mirroring even while
                    # the local Postgres memory store keeps learning.
                    mirror_token = set_hindsight_mirroring_enabled(
                        bool(prefs.get("hindsight_enabled", True))
                    )
                    try:
                        extract_task = asyncio.create_task(
                            extractor.extract(body.session_id, body.question, answer)
                        )
                    finally:
                        reset_hindsight_mirroring_enabled(mirror_token)
                    # Don't hold the completed answer hostage to the memory
                    # extractor's LLM round-trip: give it a short grace window so
                    # fast/local extractors still surface the "Saved N to Memory"
                    # pill, then let the rest finish in the background.
                    try:
                        stored = await asyncio.wait_for(
                            asyncio.shield(extract_task), timeout=1.5
                        )
                    except TimeoutError:
                        stored = []
                        logger.info(
                            "Memory extraction still running for %s; continuing in background",
                            body.session_id,
                        )

                        def _finish_extraction(task: asyncio.Task[Any]) -> None:
                            try:
                                result = task.result()
                                logger.info(
                                    "Background memory extraction saved %s for %s",
                                    len(result) if isinstance(result, list) else 0,
                                    body.session_id,
                                )
                            except Exception:  # noqa: BLE001 — background best-effort
                                logger.warning(
                                    "Background memory extraction failed for %s",
                                    body.session_id,
                                )

                        extract_task.add_done_callback(_finish_extraction)
                    except Exception:  # noqa: BLE001 — remembering is decoration
                        logger.warning(
                            "Memory write-back failed for %s; the reply stands",
                            body.session_id,
                        )
                if isinstance(stored, list):
                    saved_memories = len(stored)
                    saved_memory_ids = [
                        str(item.get("id"))
                        for item in stored
                        if isinstance(item, dict) and item.get("id")
                    ]

                # v0.2 · per-turn telemetry as an SSE comment so the client can
                # draw a compact footer (model · latency · tokens · cost) without
                # changing the typed event contract other clients/tests drive.
                global_telemetry.record_chat_turn(saved_memories)
                meta = build_chat_meta(
                    question=body.question,
                    answer=answer,
                    model=active_model
                    or body.model
                    or getattr(svc.llm.settings, "llm_model", ""),
                    provider=active_provider
                    or body.provider
                    or getattr(svc.llm.settings, "llm_provider", ""),
                    latency_ms=elapsed_ms,
                    memories_saved=saved_memories,
                    memory_ids=saved_memory_ids,
                    context_usage=ctx_usage,
                    provider_usage=provider_usage,
                    pricing=pricing_from_settings(getattr(svc.llm, "settings", None)),
                )
                yield {"comment": f"meta {json.dumps(meta)}"}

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
            # Same envelope every other frame uses, so the client's `error`
            # branch renders a sentence instead of dropping the frame.
            yield _sse_event(
                "error",
                "Your listening database is temporarily unavailable. Try again in a moment.",
            )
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

        except ConfigError as exc:
            close_reason = REASON_ERROR
            turn.set_status(STATUS_ERROR)
            turn.set_attribute("error", type(exc).__name__)
            logger.error("Configuration error in chat query stream: %s", exc)
            lifecycle.record_message()
            global_telemetry.track_sse_message()
            # The variable name is the one piece of the fault a person can act
            # on, and it is a name, never a value: the message is built here
            # rather than echoed from the exception (I-5).
            if exc.variable:
                content = (
                    f"The assistant is not configured: {exc.variable} is "
                    "missing or invalid. Set it and try again."
                )
            else:
                content = (
                    "The assistant is not configured. Check the server's "
                    "environment and try again."
                )
            yield _sse_event("error", content)
            lifecycle.record_message()
            global_telemetry.track_sse_message()
            yield _sse_event("done")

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
            # Never echo an exception string: it can carry a DSN or a key.
            yield _sse_event(
                "error",
                "The assistant hit an internal error. Try again, or switch on "
                "Verbose to see where it stopped.",
            )
            lifecycle.record_message()
            global_telemetry.track_sse_message()
            yield _sse_event("done")

        finally:
            # Runs on the normal path, on error, on the deadline, and on a client
            # abort (the generator is cancelled) — always exactly once, so the
            # active-connection count cannot leak.  Nothing is yielded here: a
            # cancelled generator cannot write to a client that is gone.
            runtime_llm.reset_override(override_token)
            runtime_llm.reset_generation_options(generation_token)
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
    limit: int = Query(
        300,
        ge=1,
        le=500,
        description="Maximum messages to return (a long thread is not truncated)",
    ),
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
    from spotify_ai.services.chat_store import ChatStore
    from spotify_ai.services.chat_thread import new_thread_id, owner_thread_id

    owner_id = owner_thread_id(get_session_settings(request))
    thread_id = new_thread_id(owner_id)
    # Persist the empty thread immediately.  ``resolve_thread`` resumes the
    # owner's newest session row, so without this a "Clear" followed by a reload
    # would fall back to the previous conversation.  The row is what makes an
    # explicit clear survive the page being closed before the first message.
    try:
        await ChatStore.ensure_session(thread_id, title="New chat")
    except Exception:  # noqa: BLE001 — a broken database must not block a new chat
        logger.warning("Could not persist new chat thread %s", thread_id)
    return {
        "thread_id": thread_id,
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

    rows = await owner_sessions(
        get_session_settings(request), limit=limit, include_archived=include_archived
    )
    cleaned: list[dict[str, Any]] = []
    kept_empty = False
    for row in rows:
        turns = int(row.get("turn_count") or 0)
        if turns > 0:
            cleaned.append(row)
        elif not kept_empty:
            cleaned.append(row)
            kept_empty = True
    return cleaned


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


#: The artifact ``type`` values that pass through to the browser as their own SSE
#: event.  A closed list on purpose: an artifact type nobody renders is a silent
#: no-op in the client, and an open list would let a handler's typo become a
#: stream event no code path has ever tested.
ARTIFACT_EVENT_TYPES = frozenset(
    {"playlist", "playlist_diff", "player", "tracks", "dj_mix"}
)


async def _used_memories(injector: Any) -> dict[str, Any] | None:
    """The memories this turn recalled, as the ``memory_used`` payload.

    ``MemoryInjector`` records the recall for the chat pill as
    ``used_memories`` — either the rows themselves or a zero-argument callable
    returning them (sync or async; a store that has to be asked is a store that
    can be asked lazily).  None of that exists yet on every injector, so the
    lookup is a ``getattr`` and a shape-tolerant normalisation rather than an
    assumption: an injector without the attribute emits nothing, which is the
    same stream an older server produced.

    Returns:
        ``{"count": n, "memories": [{"id", "text", "category", "confidence"}]}``,
        or ``None`` when there is nothing to report (including a zero count — a
        "0 memories used" chip is noise, not information).
    """
    source = getattr(injector, "used_memories", None)
    if source is None:
        return None
    try:
        payload = source() if callable(source) else source
        if inspect.isawaitable(payload):
            payload = await payload
    except Exception:  # noqa: BLE001 — the pill is decoration, the reply is not
        logger.warning("Reading used memories failed; answering without the pill.")
        return None

    rows: Any = payload
    if isinstance(payload, dict):
        rows = payload.get("memories")
    # Anything that is not a sequence of rows is not a recall result — a mock, a
    # sentinel, a store that answered ``True``.  Refusing it here is what keeps a
    # test double (or a half-built injector) from breaking the stream.
    if not isinstance(rows, (list, tuple)):
        return None

    memories: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        memories.append(
            {
                "id": row.get("id"),
                "text": row.get("text") or row.get("content") or "",
                "category": row.get("category") or row.get("memory_type"),
                "confidence": row.get("confidence"),
            }
        )
    if not memories:
        return None
    return {"count": len(memories), "memories": memories}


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


def _redact_tool_call_sql(tool_calls: list[Any], *, show_sql: bool) -> list[Any]:
    """Hide SQL-bearing tool parameters when ``show_sql`` is disabled."""
    if show_sql:
        return tool_calls
    safe: list[Any] = []
    for call in tool_calls:
        if not isinstance(call, dict):
            safe.append(call)
            continue
        entry = dict(call)
        params = entry.get("params")
        if isinstance(params, dict):
            entry["params"] = {
                key: ("[redacted]" if "sql" in str(key).lower() else value)
                for key, value in params.items()
            }
        safe.append(entry)
    return safe


# ---------------------------------------------------------------------------
# GET /api/chat/suggestions — the welcome's chips, built from real data
# ---------------------------------------------------------------------------
#
# A starter prompt that names nothing is a placeholder; a starter prompt that
# names what the owner actually played is the difference between an empty
# search box and a conversation.  So the chips are *derived* on every request
# from the listening history, the last 30 days of top artists/tracks, the last
# chat intent, and whether a Spotify token exists at all — and every chip says
# which of those produced it (``why``), so a suggestion that sounds invented
# can be checked against the data instead of argued about.
#
# Two rules this section keeps:
#
# * **no invented names.**  Every artist/track in a chip's label came out of a
#   row this request read.  When the database cannot be read, the endpoint
#   says so (``degraded`` + ``explanation``) and returns a small generic set
#   flagged ``kind="fallback"`` — never a plausible-looking artist nobody
#   played.
# * **two opens differ.**  The pool is rotated by a cheap deterministic offset
#   (a 45 s time bucket + a per-session counter + a CRC of the session id), and
#   a per-session fingerprint guard rotates once more if the rotation ever
#   repeated itself.  ``test_chat_suggestions.py`` asserts the second call is
#   never byte-identical to the first.
# ---------------------------------------------------------------------------

SUGGESTION_SURFACES = ("page", "sheet", "context")
SUGGESTION_RECENT_PLAYS = 60
SUGGESTION_LOOKBACK_DAYS = 30
SUGGESTION_REDISCOVER_DAYS = 60
#: How many consecutive calls share a rotation bucket.  Short enough that a
#: person re-opening the sheet a minute later sees a different set, long enough
#: that two surfaces drawn in the same second agree on one offset.
SUGGESTION_ROTATION_SECONDS = 45

#: Generic starters, used only when the data cannot be read.  Deliberately
#: about the *shape* of a question rather than about any artist: there is
#: nothing here that could be mistaken for a fact about the owner's listening.
FALLBACK_SUGGESTIONS: tuple[dict[str, str], ...] = (
    {
        "label": "What did I listen to most this month?",
        "query": "What artists did I listen to most this month?",
        "kind": "fallback",
        "why": "a generic starter — your listening data could not be read just now",
    },
    {
        "label": "My top tracks of all time",
        "query": "Show me my top 10 tracks of all time",
        "kind": "fallback",
        "why": "a generic starter — your listening data could not be read just now",
    },
    {
        "label": "Morning vs evening listening",
        "query": "What genre do I listen to most in the morning?",
        "kind": "fallback",
        "why": "a generic starter — your listening data could not be read just now",
    },
    {
        "label": "Weekdays vs weekends",
        "query": "Compare my listening on weekdays vs weekends",
        "kind": "fallback",
        "why": "a generic starter — your listening data could not be read just now",
    },
)

#: Generic prompts used to top a short pool up to ``limit``.  ``kind="general"``
#: rather than ``fallback``: the data *was* read, it simply did not produce
#: enough specific chips.
GENERAL_SUGGESTIONS: tuple[dict[str, str], ...] = (
    {
        "label": "What changed lately?",
        "query": "What has changed in my listening in the last month?",
        "kind": "general",
        "why": "a general prompt — your recent history did not suggest anything sharper",
    },
    {
        "label": "Listening by time of day",
        "query": "When during the day do I listen to the most music?",
        "kind": "general",
        "why": "a general prompt — your recent history did not suggest anything sharper",
    },
    {
        "label": "Artists I have drifted from",
        "query": "Which artists did I listen to heavily before but not lately?",
        "kind": "general",
        "why": "a general prompt — your recent history did not suggest anything sharper",
    },
)

#: Feature-tour prompts: each showcases a real capability of the chat
#: powerhouse (playlist studio, recommendations, Hindsight recall/save, Liked
#: Songs, insights).  They are rotated in alongside the data-derived chips so
#: the suggestion rail shows what the app can do, not only play counts.
FEATURE_SUGGESTIONS: tuple[dict[str, str], ...] = (
    {
        "label": "Build a playlist from this month",
        "query": "Make me a playlist from what I listened to this month",
        "kind": "feature",
        "why": "Playlist Studio can write it straight to your Spotify account",
    },
    {
        "label": "Recommend something new",
        "query": "Recommend something I have not played in a while",
        "kind": "feature",
        "why": "recommendation engine grounded in your listening history",
    },
    {
        "label": "What's in my Hindsight?",
        "query": "What do you remember about my taste from Hindsight?",
        "kind": "feature",
        "why": "recall your saved preferences, patterns and memories",
    },
    {
        "label": "Remember my taste",
        "query": "Remember that I love discovering new music late at night",
        "kind": "feature",
        "why": "saves a durable preference to Hindsight from chat",
    },
    {
        "label": "Check my Liked Songs",
        "query": "Show my Liked Songs and which ones I have not played lately",
        "kind": "feature",
        "why": "Liked Songs library joined with your play history",
    },
    {
        "label": "Find my top insights",
        "query": "What are the most interesting patterns in my listening this year?",
        "kind": "feature",
        "why": "insights across moods, sessions and taste drift",
    },
)

#: A last-turn intent is a signal about what the owner is doing, not a topic to
#: repeat: the prompt it produces asks the *next* question in that vein.
INTENT_PROMPTS: dict[str, tuple[str, str]] = {
    "playback_control": (
        "What would I put on right now?",
        "What should I put on right now, given what I have been playing?",
    ),
    "create_playlist": (
        "Make a playlist from this month",
        "Make me a playlist from what I listened to this month",
    ),
    "playlist_creation": (
        "Make a playlist from this month",
        "Make me a playlist from what I listened to this month",
    ),
    "recommend": (
        "What should I listen to next?",
        "Recommend something I have not played in a while",
    ),
    "query_db": (
        "Keep digging into my history",
        "What else stands out in my listening history this year?",
    ),
}

#: Which kinds lead on which surface.  The page is a reading surface, so the
#: analytics chips lead; the sheet is a layer over whatever the owner was
#: doing, so the one-tap actions do.
#: Per-surface slot order.  Repeated kinds widen that kind's share of the
#: rail, and the builder walks the sequence picking one chip per slot from
#: each kind group (rotated by ``offset``), so the first slots stay on the
#: surface's own topics while the rest mix memory, conversation and context
#: instead of filling the whole rail with one kind.
SURFACE_PRIORITY: dict[str, tuple[str, ...]] = {
    "page": (
        "top_artist",
        "top_artist",
        "memory",
        "top_track",
        "recent_play",
        "action",
        "action",
        "read_only",
        "conversation",
        "context",
        "rediscover",
        "taste",
        "intent",
        "feature",
        "general",
    ),
    "sheet": (
        "action",
        "action",
        "now_playing",
        "now_playing",
        "recent_play",
        "top_track",
        "top_artist",
        "top_artist",
        "memory",
        "memory",
        "conversation",
        "conversation",
        "conversation",
        "context",
        "intent",
        "rediscover",
        "feature",
        "read_only",
        "taste",
        "general",
    ),
    # The always-on rail above the composer: continuity first, then the next
    # action in the current surface, then the usual history signals.
    "context": (
        "memory",
        "memory",
        "conversation",
        "conversation",
        "conversation",
        "conversation",
        "context",
        "intent",
        "now_playing",
        "now_playing",
        "recent_play",
        "top_track",
        "top_artist",
        "top_artist",
        "action",
        "read_only",
        "taste",
        "rediscover",
        "feature",
        "general",
    ),
}

#: Per-session rotation bookkeeping.  Bounded so a long-lived process cannot
#: grow it without limit; the cost of forgetting an entry is one repeat, never
#: a wrong answer.
_ROTATION_COUNTER: dict[str, int] = {}
_ROTATION_LAST: dict[str, tuple[str, ...]] = {}
_DISMISSED_SUGGESTIONS: dict[str, set[str]] = {}
_ROTATION_MAX_KEYS = 512

#: Short-TTL cache for the expensive listening aggregates behind the suggestion
#: rail.  The conversation/memory reads stay fresh on every refresh; only the
#: heavy rollups (recent plays, 30-day top lists, rediscovery count) are reused
#: for a few seconds so a refresh per reply costs a fraction of the queries.
_SUGGESTION_FACTS_TTL_S = 45.0
_SUGGESTION_FACTS_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


def clear_suggestion_facts_cache() -> None:
    """Drop the suggestion-fact cache (used by tests and manual invalidation)."""
    _SUGGESTION_FACTS_CACHE.clear()


def _norm_query(value: Any) -> str:
    """Canonical form used to compare suggestion queries for exclusion."""
    return " ".join(str(value or "").split()).strip().lower()


def _parse_exclude(exclude: str | Sequence[str] | None) -> set[str]:
    """Parse recently-shown queries.

    Accepts a JSON array (preferred when queries contain commas), a
    newline/pipe/comma separated string, or a sequence of queries.  Queries can
    contain commas, so JSON/newline/pipe is unambiguous; comma remains
    supported for simple callers.
    """
    if not exclude:
        return set()
    parts: list[str] = []
    if isinstance(exclude, str):
        raw = exclude.strip()
        if raw.startswith("["):
            try:
                parsed = json.loads(raw)
            except ValueError:
                parsed = None
            if isinstance(parsed, list):
                parts = [str(item) for item in parsed]
            else:
                parts = [raw]
        elif "\n" in raw:
            parts = raw.split("\n")
        elif "|" in raw:
            parts = raw.split("|")
        else:
            parts = raw.split(",")
    else:
        parts = [str(item) for item in exclude]
    return {normalized for part in parts if (normalized := _norm_query(part))}


def _filter_excluded(
    chips: list[dict[str, Any]], excluded: set[str]
) -> list[dict[str, Any]]:
    """Drop chips already shown, preserving order."""
    if not excluded:
        return chips
    return [chip for chip in chips if _norm_query(chip.get("query")) not in excluded]


@dataclass
class SuggestionFacts:
    """Everything the builder is allowed to know, read once per request.

    Kept as plain dictionaries rather than ORM rows so the builder is a pure
    function: ``tests/test_chat_suggestions.py`` seeds it directly and asserts
    on the output without a database, a server or a clock.
    """

    #: Newest plays, ``{"track", "artist", "uri", "ts"}`` — newest first.
    plays: list[dict[str, Any]] = dataclass_field(default_factory=list)
    #: Last 30 days, ``{"name", "plays"}`` — most played first.
    top_artists: list[dict[str, Any]] = dataclass_field(default_factory=list)
    #: Last 30 days, ``{"name", "artist", "uri", "plays"}``.
    top_tracks: list[dict[str, Any]] = dataclass_field(default_factory=list)
    #: The intent of the owner's most recent chat turn, when one was stored.
    last_intent: str | None = None
    #: The newest chat message content — keeps LLM suggestions in context.
    last_message: str | None = None
    #: How many turns this thread already holds.  A longer thread earns deeper,
    #: more specific follow-ups instead of the same opening starters.
    turn_count: int = 0
    #: The newest turns, oldest first, ``{"role", "content"}`` — bounded.
    recent_messages: list[dict[str, Any]] = dataclass_field(default_factory=list)
    #: Whether ``spotify_tokens`` holds a row — i.e. whether acting is possible.
    has_token: bool = False
    #: Tracks with no play in the rediscovery window, and the library size.
    rediscover_count: int = 0
    total_tracks: int = 0
    #: Newest durable chat memories, ``{"text", "type"}`` — continuity signals.
    memories: list[dict[str, Any]] = dataclass_field(default_factory=list)
    taste_narrative: str | None = None
    #: The entity the page the owner is looking at named (F-2 surface context).
    active_context_kind: str | None = None
    active_context_label: str | None = None
    #: Currently playing Spotify track / active Connect device (live context).
    active_track_name: str | None = None
    active_track_artist: str | None = None
    active_device_name: str | None = None
    #: Why the facts are empty, when they are.
    unavailable_reason: str | None = None


def _clean_name(value: Any) -> str:
    """A usable display name, or ``""``.  Never a placeholder for a real name."""
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())


def _int_or_zero(value: Any) -> int:
    try:
        return int(value)
    except TypeError, ValueError:
        return 0


def _rotate(pool: list[dict[str, Any]], offset: int) -> list[dict[str, Any]]:
    """Rotate *pool* by *offset* — a different slice per call, same members."""
    if not pool:
        return []
    step = offset % len(pool)
    return pool[step:] + pool[:step]


def _answer_excerpt(text: str | None, max_chars: int = 56) -> str:
    """A short, readable phrase from the last answer for a follow-up chip.

    Markdown scaffolding and leading connectives are stripped first: a chip
    that starts with ``**`` or "Here are" names nothing clickable.  The excerpt
    is only ever a *quotation* of the owner's own transcript, never a claim
    synthesised from it.
    """
    value = _clean_name(text)
    if not value:
        return ""
    value = re.sub(r"```.*?```", " ", value, flags=re.DOTALL)
    value = re.sub(r"[*_`#>\[\]]+", "", value)
    value = re.sub(
        r"^\s*(?:here(?:'s| is| are)|sure|certainly|okay)[,:\s]+",
        "",
        value,
        flags=re.IGNORECASE,
    )
    value = " ".join(value.split())
    if len(value) <= max_chars:
        return value
    cut = value[:max_chars].rsplit(" ", 1)[0].rstrip(",.;:")
    return (cut or value[:max_chars]).rstrip() + "…"


def _weekday_signal(plays: list[dict[str, Any]]) -> tuple[str, int] | None:
    """The weekday with the most plays among the recent rows, and that count."""
    counts: dict[str, int] = {}
    order: list[str] = []
    for row in plays:
        ts = row.get("ts")
        if not isinstance(ts, datetime):
            continue
        name = ts.strftime("%A")
        if name not in counts:
            counts[name] = 0
            order.append(name)
        counts[name] += 1
    if not counts:
        return None
    best = max(order, key=lambda name: (counts[name], -order.index(name)))
    return best, counts[best]


def build_insights(facts: SuggestionFacts) -> list[dict[str, Any]]:
    """Ground 2-4 short, checkable insights in the facts the rail already read.

    Pure and deterministic: every number and name comes from *facts*, never
    from a model.  An insight with a ``query`` is one-tap sendable, so the
    insight strip doubles as a suggestion rail.
    """
    insights: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(
        text: str,
        kind: str,
        query: str | None = None,
        label: str | None = None,
    ) -> None:
        cleaned = _clean_name(text)
        if not cleaned:
            return
        key = _norm_query(cleaned)
        if key in seen:
            return
        seen.add(key)
        insights.append(
            {
                "label": label or kind.replace("_", " ").title(),
                "text": cleaned[:180],
                "kind": kind,
                "query": query[:200] if query else None,
            }
        )

    now_track = _clean_name(facts.active_track_name)
    now_artist = _clean_name(facts.active_track_artist)
    if now_track:
        byline = f" by {now_artist}" if now_artist else ""
        add(
            f"Now playing: {now_track}{byline}",
            "live",
            f'Tell me more about "{now_track}"{byline}',
            label="Now playing",
        )

    top_artists = facts.top_artists or []
    if top_artists:
        first = top_artists[0]
        name = _clean_name(first.get("name"))
        plays = _int_or_zero(first.get("plays"))
        if name and plays > 0:
            add(
                f"{name} leads your last 30 days with {plays} plays",
                "listening",
                f"What do I listen to most from {name}, and when did I last play them?",
                label="Top artist",
            )

    for memory in (facts.memories or [])[:1]:
        if not isinstance(memory, dict):
            continue
        text = _clean_name(memory.get("text"))
        if len(text) < 8:
            continue
        snippet = text if len(text) <= 80 else text[:77].rstrip() + "…"
        add(
            f"From memory: {snippet}",
            str(memory.get("type") or "memory"),
            f'Given that I told you "{snippet}", what should I listen to next?',
            label="Memory",
        )

    narrative = _clean_name(facts.taste_narrative)
    if narrative:
        add(
            narrative[:200],
            "taste",
            "What does my taste profile say about me?",
            label="Taste profile",
        )

    if int(facts.turn_count or 0) >= 3:
        add(
            f"{facts.turn_count} turns in this thread — prompts now build on "
            "earlier context and get more specific.",
            "learning",
            "What have you learned about my listening lately?",
            label="Learning",
        )

    top_tracks = facts.top_tracks or []
    if top_tracks:
        first = top_tracks[0]
        name = _clean_name(first.get("name"))
        artist = _clean_name(first.get("artist"))
        plays = _int_or_zero(first.get("plays"))
        if name and plays > 0:
            byline = f" by {artist}" if artist else ""
            add(
                f"Top track: {name}{byline} ({plays} plays in 30 days)",
                "top_track",
                f'How often did I play "{name}"{byline}?',
                label="Top track",
            )

    if facts.rediscover_count > 0:
        total = max(facts.total_tracks, facts.rediscover_count)
        add(
            f"{facts.rediscover_count} of your {total} tracks have had no play "
            f"in {SUGGESTION_REDISCOVER_DAYS} days",
            "rediscover",
            "Which tracks have I not played in the last two months?",
            label="Rediscover",
        )

    if int(facts.turn_count or 0) >= 1 and facts.last_message:
        excerpt = _answer_excerpt(facts.last_message, max_chars=48)
        if excerpt:
            add(
                f"Latest answer touched: “{excerpt}”",
                "conversation",
                "Show the evidence behind that answer — tracks, dates and counts.",
                label="Thread",
            )

    context_label = _clean_name(facts.active_context_label)
    if context_label:
        add(
            f"Viewing {context_label}",
            "context",
            f"What stands out about {context_label}, and what should I listen to from there?",
            label="Context",
        )

    if not insights:
        add(
            "Listening data is not loaded yet — showing generic starters.",
            "fallback",
            label="Heads up",
        )
    return insights[:4]


_ENTITY_BOLD_RE = re.compile(r"\*\*([^*\n]{2,48})\*\*")
_ENTITY_QUOTE_RE = re.compile(r'["“]([^"\n”]{2,48})["”]')
_ENTITY_STOPWORDS = frozenset(
    {
        "summary",
        "tracks",
        "artists",
        "playlist",
        "playlists",
        "note",
        "tip",
        "result",
        "results",
        "total",
        "plays",
        "hours",
        "genres",
        "memory",
        "hindsight",
        "spotify",
        "recommendations",
        "next",
        "why",
    }
)


def _extract_conversation_entities(text_val: str, limit: int = 4) -> list[str]:
    """Extract likely artist/track/playlist entities from recent chat text."""
    raw = (text_val or "").strip()
    if not raw:
        return []
    found: list[str] = []
    seen: set[str] = set()
    for pattern in (_ENTITY_QUOTE_RE, _ENTITY_BOLD_RE):
        for match in pattern.findall(raw):
            cleaned = _clean_name(match).strip(" :.-,;")
            low = cleaned.casefold()
            if (
                len(cleaned) < 2
                or len(cleaned) > 46
                or low in _ENTITY_STOPWORDS
                or low in seen
                or cleaned.isdigit()
            ):
                continue
            seen.add(low)
            found.append(cleaned)
            if len(found) >= limit:
                return found
    return found


def _build_conversational_and_hindsight_chips(
    facts: SuggestionFacts,
    *,
    nonce: int = 0,
) -> list[dict[str, Any]]:
    """Synthesize dynamic suggestions from live chat turns, Hindsight memories & recent trends."""
    chips: list[dict[str, Any]] = []

    last_assistant = next(
        (
            str(m.get("content") or "").strip()
            for m in reversed(facts.recent_messages or [])
            if isinstance(m, dict)
            and str(m.get("role") or "") == "assistant"
            and str(m.get("content") or "").strip()
        ),
        "",
    )
    last_user = _clean_name(facts.last_message)
    entities = _extract_conversation_entities(
        last_assistant
    ) or _extract_conversation_entities(last_user)

    # 1. Live conversation follow-ups tied directly to what was just discussed
    if entities:
        primary = entities[0]
        chips.extend(
            [
                {
                    "label": f"Playlist around {primary}"[:44],
                    "query": f'Build a 15-track Spotify playlist inspired by "{primary}" and my Hindsight taste',
                    "kind": "chat_followup",
                    "why": f"continues this thread from {primary}",
                },
                {
                    "label": f"Play a mix like {primary}"[:44],
                    "query": f'Play an instant mood mix inspired by "{primary}"',
                    "kind": "chat_followup",
                    "why": "one-tap Instant DJ from this conversation",
                },
                {
                    "label": f"Deeper cuts like {primary}"[:44],
                    "query": f'Find 8 overlooked deep cuts similar to "{primary}" I rarely play',
                    "kind": "chat_followup",
                    "why": "goes deeper into what we just discussed",
                },
                {
                    "label": f"Memory on {primary}"[:44],
                    "query": f'What do my Hindsight memories and listening history say about "{primary}"?',
                    "kind": "hindsight",
                    "why": "connects this chat to your Hindsight memory",
                },
            ]
        )
        if len(entities) >= 2:
            second = entities[1]
            chips.append(
                {
                    "label": f"Blend {primary} & {second}"[:44],
                    "query": f'Create a transition mix bridging "{primary}" and "{second}"',
                    "kind": "chat_followup",
                    "why": "blends two picks from this conversation",
                }
            )
    elif last_user or last_assistant:
        chips.extend(
            [
                {
                    "label": "Turn this into a playlist",
                    "query": "Turn what we just discussed into a 15-track Spotify playlist",
                    "kind": "chat_followup",
                    "why": "acts directly on this conversation",
                },
                {
                    "label": "Go deeper & surprise me",
                    "query": "Go deeper on this topic with 6 surprising tracks from my taste profile",
                    "kind": "chat_followup",
                    "why": "expands the current thread with fresh cuts",
                },
                {
                    "label": "Connect to my recent week",
                    "query": "How does what we just talked about connect to what I played this week?",
                    "kind": "recent_trend",
                    "why": "ties this thread to your live weekly pulse",
                },
            ]
        )

    # 2. Hindsight memory continuity chips (specific snippets, not generic)
    for mem in (facts.memories or [])[:4]:
        if not isinstance(mem, dict):
            continue
        m_text = _clean_name(mem.get("text"))
        if len(m_text) < 12:
            continue
        short = m_text[:34].rstrip(" ,.;:-")
        chips.append(
            {
                "label": f"✦ {short}…"[:44] if len(m_text) > 34 else f"✦ {short}"[:44],
                "query": f'Using my Hindsight memory ("{m_text[:110]}"), recommend 6 fresh tracks right now',
                "kind": "hindsight",
                "why": "personalized from your Hindsight memory",
            }
        )

    # 3. Rotating recent-trend & multi-horizon knowledge angles
    top_a = [
        _clean_name(r.get("name"))
        for r in (facts.top_artists or [])[:5]
        if _clean_name(r.get("name"))
    ]
    top_t = [
        (_clean_name(r.get("name")), _clean_name(r.get("artist")))
        for r in (facts.top_tracks or [])[:5]
        if _clean_name(r.get("name"))
    ]
    trend_angles: list[dict[str, Any]] = [
        {
            "label": "This week's rising trend",
            "query": "What artists or vibes have been trending up in my listening this week vs last month?",
            "kind": "recent_trend",
            "why": "spot shifts in your recent listening",
        },
        {
            "label": "Turn my week into a playlist",
            "query": "Build a 15-track playlist expanding on the songs I played most this week",
            "kind": "recent_trend",
            "why": "recent listening → instant playlist",
        },
        {
            "label": "This month vs last year",
            "query": "Compare my music taste this month against the same time last year",
            "kind": "knowledge",
            "why": "multi-year taste evolution insight",
        },
        {
            "label": "Late-night Hindsight DJ",
            "query": "Play a late-night mood mix tuned to my Hindsight memories and recent saves",
            "kind": "hindsight",
            "why": "instant playback tuned to your memory",
        },
        {
            "label": "Hidden gems I forgot",
            "query": "Surface 8 tracks I loved in previous years that I haven't played in 6 months",
            "kind": "knowledge",
            "why": "rediscovery from your full history",
        },
        {
            "label": "What have you learned lately?",
            "query": "Summarize the most interesting things Hindsight has learned about my music taste lately",
            "kind": "hindsight",
            "why": "inspect your evolving taste model",
        },
    ]
    if top_a:
        artist_pick = top_a[nonce % len(top_a)]
        trend_angles.insert(
            0,
            {
                "label": f"Fresh picks beyond {artist_pick}"[:44],
                "query": f"I've been playing {artist_pick} lately — recommend 8 fresh artists with a similar energy",
                "kind": "recent_trend",
                "why": f"expands on your recent {artist_pick} streak",
            },
        )
    if top_t:
        t_name, t_art = top_t[nonce % len(top_t)]
        by = f" by {t_art}" if t_art else ""
        trend_angles.insert(
            1,
            {
                "label": f"Deep cuts like {t_name}"[:44],
                "query": f'Find 8 tracks with the same sonic texture as "{t_name}"{by}',
                "kind": "recent_trend",
                "why": "sonic expansion from your top recent track",
            },
        )

    # Rotate trend_angles deterministically by nonce so Reload always surfaces new angles
    if nonce > 0 and len(trend_angles) > 1:
        shift = (nonce * 2) % len(trend_angles)
        trend_angles = trend_angles[shift:] + trend_angles[:shift]

    chips.extend(trend_angles)
    return chips


def build_suggestions(
    facts: SuggestionFacts,
    *,
    surface: str = "page",
    limit: int = 4,
    offset: int = 0,
    exclude: str | Sequence[str] | None = None,
    nonce: int = 0,
) -> list[dict[str, Any]]:
    """Turn *facts* into at most *limit* chips, rotated by *offset* and *nonce*.

    Pure: no database, no clock, no randomness.  Every chip is
    ``{"label", "query", "kind", "why"}``; a chip that can act without a chat
    turn also carries ``action`` (and ``uri`` for ``play_uri``).  Queries in
    *exclude* (recently shown by this thread) are filtered out so a refresh
    never repeats stale chips.
    """
    limit = max(1, min(int(limit), 8))
    surface = surface if surface in SUGGESTION_SURFACES else "page"
    excluded = _parse_exclude(exclude)
    pool: list[dict[str, Any]] = []

    # Prioritize live conversational, Hindsight & recent-trend chips when in an
    # active thread or when the user explicitly clicks Reload (nonce > 0).
    living_chips = _build_conversational_and_hindsight_chips(facts, nonce=nonce)
    if surface == "context" or facts.turn_count > 0 or facts.last_message or nonce > 0:
        pool.extend(living_chips)

    # ── Live currently playing Spotify track & active device ─────────────
    now_track = _clean_name(facts.active_track_name)
    now_artist = _clean_name(facts.active_track_artist)
    now_device = _clean_name(facts.active_device_name)
    if now_track:
        byline = f" by {now_artist}" if now_artist else ""
        pool.append(
            {
                "label": f"More like {now_track}"[:44],
                "query": f'Find 5 tracks with a similar vibe to "{now_track}"{byline}',
                "kind": "now_playing",
                "why": f"currently playing on {now_device or 'Spotify'}",
            }
        )
        pool.append(
            {
                "label": f"Save {now_track} to Liked"[:44],
                "query": f'Save "{now_track}"{byline} to my Liked Songs',
                "kind": "now_playing",
                "why": "one-tap library action for your active track",
            }
        )
    if now_device:
        pool.append(
            {
                "label": f"Shuffle on {now_device}"[:44],
                "query": f"Turn on shuffle on {now_device}",
                "kind": "now_playing",
                "why": f"active Spotify Connect device: {now_device}",
            }
        )

    # ── The last 30 days' top artists ───────────────────────────────────
    for row in facts.top_artists[:2]:
        name = _clean_name(row.get("name"))
        plays = _int_or_zero(row.get("plays"))
        if not name or plays <= 0:
            continue
        pool.append(
            {
                "label": f"Dig into {name}",
                "query": f"What do I listen to most from {name}, and when did I last play them?",
                "kind": "top_artist",
                "why": f"you played {name} {plays} times in the last 30 days",
            }
        )

    # ── The last 30 days' top tracks ────────────────────────────────────
    for row in facts.top_tracks[:2]:
        name = _clean_name(row.get("name"))
        artist = _clean_name(row.get("artist"))
        plays = _int_or_zero(row.get("plays"))
        if not name or plays <= 0:
            continue
        byline = f" by {artist}" if artist else ""
        pool.append(
            {
                "label": f"Play history for {name}",
                "query": f'How often did I play "{name}"{byline}?',
                "kind": "top_track",
                "why": f"you played it {plays} times in the last 30 days",
            }
        )

    # ── The weekday the recent rows actually cluster on ─────────────────
    weekday = _weekday_signal(facts.plays)
    if weekday is not None:
        day, count = weekday
        unit = "track" if count == 1 else "tracks"
        pool.append(
            {
                "label": f"What I played on {day}",
                "query": f"What did I play on {day}?",
                "kind": "recent_play",
                "why": f"you played {count} {unit} on {day}",
            }
        )

    # ── Tracks the library holds but the last two months do not ─────────
    if facts.rediscover_count > 0:
        total = max(facts.total_tracks, facts.rediscover_count)
        pool.append(
            {
                "label": "What have I not played in a while?",
                "query": "Which tracks have I not played in the last two months?",
                "kind": "rediscover",
                "why": (
                    f"{facts.rediscover_count} of your {total} tracks have had "
                    f"no play in {SUGGESTION_REDISCOVER_DAYS} days"
                ),
            }
        )

    # ── Continuity: what this chat already learned about the owner ──────
    # One continuity chip, not two: the rest of the rail belongs to the data
    # and to the conversation itself, or every refresh looks like a memory dump.
    if facts.taste_narrative:
        preview = _clean_name(facts.taste_narrative)[:80]
        pool.append(
            {
                "label": "Explore my taste profile",
                "query": "What does my music taste profile say about me, and what should I explore next?",
                "kind": "taste",
                "why": preview or "from your latest computed taste profile",
            }
        )
    memory_templates: tuple[tuple[str, str], ...] = (
        (
            "More like what you remember",
            'Based on what you remember — "{snippet}" — recommend 5 tracks I would love next and say why each fits.',
        ),
        (
            "Turn that into a playlist",
            "Build a 12-track playlist from this memory of my taste: {snippet}",
        ),
        (
            "Test that memory against my history",
            "You remember that {snippet} — check that against my recent listening and tell me what still fits.",
        ),
    )
    for idx, memory in enumerate(facts.memories[:3]):
        text = _clean_name(memory.get("text"))
        if len(text) < 8:
            continue
        snippet = text if len(text) <= 64 else text[:61].rstrip() + "…"
        label, template = memory_templates[idx % len(memory_templates)]
        raw_type = str(memory.get("type") or "chat").replace("_", " ").strip()
        short_snippet = snippet if len(snippet) <= 48 else snippet[:45].rstrip() + "…"
        pool.append(
            {
                "label": label,
                "query": template.format(snippet=snippet),
                "kind": "memory",
                "why": f"from your saved {raw_type} memory: {short_snippet}",
            }
        )

    # ── Depth: the longer the thread, the more specific the next question ──
    # These chips quote the owner's own last answer, so a long conversation
    # earns follow-ups about what was actually said instead of another generic
    # feature tour.  They stay out of a first-turn welcome (turn_count == 0).
    turns = int(facts.turn_count or 0)
    if turns >= 1:
        answer_text = _clean_name(facts.last_message)
        # Prefer a named artist the last answer already mentioned: it makes a
        # much sharper follow-up than a truncated sentence.
        named_artist = next(
            (
                _clean_name(row.get("name"))
                for row in facts.top_artists
                if _clean_name(row.get("name"))
                and _clean_name(row.get("name")).lower() in answer_text.lower()
            ),
            "",
        )
        named_track = next(
            (
                _clean_name(row.get("name"))
                for row in facts.top_tracks
                if _clean_name(row.get("name"))
                and _clean_name(row.get("name")).lower() in answer_text.lower()
            ),
            "",
        )
        last_question = next(
            (
                _clean_name(str(message.get("content")))
                for message in reversed(facts.recent_messages)
                if str(message.get("role")) == "user"
            ),
            "",
        )
        excerpt = _answer_excerpt(facts.last_message)
        if named_artist:
            pool.append(
                {
                    "label": f"Go deeper on {named_artist}"[:60],
                    "query": (
                        f"Go deeper on {named_artist}: when do I play them most, "
                        "what else sounds like them, and how do they fit what your "
                        "last answer said?"
                    ),
                    "kind": "conversation",
                    "why": (
                        f"turn {turns} — {named_artist} was named in your last answer"
                    ),
                }
            )
        elif last_question:
            question = (
                last_question if len(last_question) <= 60 else last_question[:57] + "…"
            )
            pool.append(
                {
                    "label": "Go deeper on my last question",
                    "query": (
                        f'Go deeper on my last question, "{question}" — show the '
                        "tracks, dates and numbers behind your answer."
                    ),
                    "kind": "conversation",
                    "why": f"turn {turns} — continues the thread from what you asked",
                }
            )
        elif excerpt:
            pool.append(
                {
                    "label": f"Go deeper on: {excerpt}"[:60],
                    "query": (
                        f'Expand on your last answer, especially "{excerpt}" — '
                        "give me the exact tracks, dates and play counts behind it."
                    ),
                    "kind": "conversation",
                    "why": f"turn {turns} of this thread — asks for the evidence",
                }
            )
        pool.append(
            {
                "label": "Show the evidence behind that",
                "query": (
                    "Break your last answer down into the tracks, dates and play "
                    "counts it came from."
                ),
                "kind": "conversation",
                "why": f"turn {turns} — make the answer checkable",
            }
        )
        if turns >= 3:
            pool.append(
                {
                    "label": "Cross-check that with my memories",
                    "query": (
                        "Compare your last answer with what you remember about my "
                        "taste — where do they disagree, and which is right now?"
                    ),
                    "kind": "conversation",
                    "why": f"{turns} turns in — tests continuity against Hindsight",
                }
            )
        if turns >= 6:
            pool.append(
                {
                    "label": "Summarise this thread",
                    "query": (
                        "Summarise this conversation so far and list the three "
                        "most useful next questions for me."
                    ),
                    "kind": "conversation",
                    "why": f"{turns} turns deep — consolidate before moving on",
                }
            )
        if named_track:
            pool.append(
                {
                    "label": f"Build a set around {named_track}"[:60],
                    "query": (
                        f'Build a 10-track set around "{named_track}" from your last '
                        "answer — keep the vibe, add discoveries I have not played."
                    ),
                    "kind": "conversation",
                    "why": f"turn {turns} — {named_track} came up in your last answer",
                }
            )
        if last_question:
            question = (
                last_question if len(last_question) <= 48 else last_question[:45] + "…"
            )
            pool.append(
                {
                    "label": "Next step on this thread"[:60],
                    "query": (
                        f'Take "{question}" one step further with specific tracks, '
                        "numbers and a concrete next action."
                    ),
                    "kind": "conversation",
                    "why": f"turn {turns} — continues the conversation topic",
                }
            )
        if turns >= 2:
            pool.append(
                {
                    "label": "Build a playlist from this thread",
                    "query": (
                        "Turn this conversation into a cohesive playlist: use the "
                        "artists, moods and constraints we discussed, and explain "
                        "each pick."
                    ),
                    "kind": "conversation",
                    "why": f"{turns} turns in — turn the thread into music",
                }
            )

    # ── The entity the current page named (surface context) ─────────────
    context_label = _clean_name(facts.active_context_label)
    if context_label:
        pool.append(
            {
                "label": f"What stands out about {context_label}?",
                "query": (
                    f"What stands out about {context_label}, and what should I "
                    "listen to from there?"
                ),
                "kind": "context",
                "why": f"you are looking at {context_label}",
            }
        )

    # ── Feature tour: what the chatbox can actually do for this owner ────
    # Only when there is real listening data, so an empty dataset still yields
    # honest read-only/general starters (pinned by test_chat_suggestions).
    has_data = bool(
        facts.plays
        or facts.top_artists
        or facts.top_tracks
        or facts.total_tracks
        or facts.rediscover_count
    )
    if has_data:
        for _feature in FEATURE_SUGGESTIONS:
            pool.append(dict(_feature))

    # ── The last turn's intent: the next question in that vein ──────────
    intent = (facts.last_intent or "").strip().lower()
    if intent in INTENT_PROMPTS:
        label, query = INTENT_PROMPTS[intent]
        _INTENT_LABELS = {
            "query_db": "listening history",
            "recommend": "recommendations",
            "playlist": "playlist curation",
            "chat": "music chat",
            "insights": "listening insights",
        }
        intent_label = _INTENT_LABELS.get(intent, intent.replace("_", " "))
        pool.append(
            {
                "label": label,
                "query": query,
                "kind": "intent",
                "why": f"continuing from your last {intent_label} question",
            }
        )

    # ── Acting, only when a token makes acting possible ─────────────────
    recent = facts.plays[0] if facts.plays else None
    recent_track = _clean_name(recent.get("track")) if recent else ""
    recent_artist = _clean_name(recent.get("artist")) if recent else ""
    recent_uri = _clean_name(recent.get("uri")) if recent else ""
    if facts.has_token:
        pool.append(
            {
                "label": "Pause my music",
                "query": "Pause my music",
                "kind": "action",
                "why": "Spotify is connected — this sends a real pause to your device",
                "action": "pause",
            }
        )
        if recent_track:
            byline = f" by {recent_artist}" if recent_artist else ""
            chip = {
                "label": f"Play {recent_track}",
                "query": f"Play {recent_track}{byline}",
                "kind": "action",
                "why": f"the newest play in your history is {recent_track}{byline}",
                "action": "play_uri",
            }
            if recent_uri.startswith("spotify:track:"):
                chip["uri"] = recent_uri
            pool.append(chip)
    else:
        pool.append(
            {
                "label": "What could I make from this month?",
                "query": "Suggest a playlist from what I listened to this month",
                "kind": "read_only",
                "why": "no Spotify token is connected — this only reads your history",
            }
        )
        pool.append(
            {
                "label": "Why can't I control playback?",
                "query": "Why can't the assistant control my Spotify playback?",
                "kind": "read_only",
                "why": "spotify_tokens is empty — playback control needs a connected token",
            }
        )

    # ── Filter recently shown chips before ranking/rotation ─────────────
    pool = _filter_excluded(pool, excluded)

    # ── Lead with the kinds this surface is for, then rotate ────────────
    # Pin live now_playing chips ahead of rotation so currently playing track
    # actions always surface immediately when Spotify Connect is active.
    # Rotation happens *inside* each kind group: rotating the sorted list
    # itself let low-priority feature/general chips jump ahead of the
    # context-backed ones on every offset.
    now_playing_chips = [c for c in pool if c.get("kind") == "now_playing"]
    other_chips = [c for c in pool if c.get("kind") != "now_playing"]
    priority = SURFACE_PRIORITY.get(surface, SURFACE_PRIORITY["page"])
    groups: dict[str, list[dict[str, Any]]] = {}
    for chip in other_chips:
        groups.setdefault(str(chip.get("kind") or ""), []).append(chip)
    queues = {kind: _rotate(chips, offset) for kind, chips in groups.items()}

    pinned = now_playing_chips[: min(2, limit)]
    selected: list[dict[str, Any]] = [dict(chip) for chip in pinned]
    used_queries = {str(chip.get("query") or "") for chip in selected}

    # Walk the surface slot order, taking the next chip from that kind's
    # rotated queue.  The same kind can appear more than once in the order so
    # e.g. the page leads with two artists and a memory before tracks/actions.
    for kind in priority:
        if len(selected) >= limit:
            break
        bucket = queues.get(kind)
        if not bucket:
            continue
        chip = bucket.pop(0)
        query = str(chip.get("query") or "")
        if not query or query in used_queries:
            continue
        used_queries.add(query)
        selected.append(dict(chip))

    # Any slots left over (a surface whose groups were sparse, or a kind not
    # named in the order) are filled from the remaining rotated chips.
    for kind in list(priority) + [k for k in queues if k not in priority]:
        if len(selected) >= limit:
            break
        bucket = queues.get(kind)
        while bucket and len(selected) < limit:
            chip = bucket.pop(0)
            query = str(chip.get("query") or "")
            if not query or query in used_queries:
                continue
            used_queries.add(query)
            selected.append(dict(chip))

    # Top the list up — with honest general prompts, never with invented data.
    if len(selected) < limit:
        for general in GENERAL_SUGGESTIONS:
            if len(selected) >= limit:
                break
            if _norm_query(general["query"]) in excluded:
                continue
            if any(chip["query"] == general["query"] for chip in selected):
                continue
            selected.append(dict(general))
    return selected[:limit]


def _top_up_suggestions(
    selected: list[dict[str, Any]],
    facts: SuggestionFacts,
    *,
    surface: str,
    limit: int,
    offset: int,
    exclude: str | Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """Keep the LLM's chips first, then fill the rail from the facts.

    A model that returns fewer chips than asked (or one with a slow rail) must
    not shrink the follow-up rail.  The deterministic builder supplies the
    missing slots without repeating a query the model already chose or one in
    *exclude*.
    """
    excluded = _parse_exclude(exclude)
    selected = _filter_excluded(selected, excluded)
    if len(selected) >= limit:
        return selected[:limit]
    seen = {_norm_query(chip.get("query")) for chip in selected}
    out = list(selected)
    for chip in build_suggestions(
        facts,
        surface=surface,
        limit=max(limit, len(selected) + 3),
        offset=offset,
        exclude=excluded,
    ):
        query = _norm_query(chip.get("query"))
        if not query or query in seen:
            continue
        seen.add(query)
        out.append(chip)
        if len(out) >= limit:
            break
    # If exclusion emptied the deterministic pool, fall back to general
    # starters that were not shown yet; never repeat an excluded query.
    if len(out) < limit:
        for general in GENERAL_SUGGESTIONS:
            query = _norm_query(general["query"])
            if query in seen or query in excluded:
                continue
            seen.add(query)
            out.append(dict(general))
            if len(out) >= limit:
                break
    return out[:limit]


def _rotation_key(request: Request, session_id: str | None) -> str:
    """Whose rotation is this — the chat session, or the owner's identity."""
    if session_id:
        return session_id
    try:
        from spotify_ai.api.session import get_session_settings
        from spotify_ai.services.chat_thread import owner_thread_id

        return owner_thread_id(get_session_settings(request))
    except Exception:  # noqa: BLE001 — an unnamed session still rotates
        return "anonymous"


def _next_rotation_offset(key: str) -> int:
    """A cheap determinant that differs on every call for one session."""
    if len(_ROTATION_COUNTER) > _ROTATION_MAX_KEYS:
        _ROTATION_COUNTER.clear()
        _ROTATION_LAST.clear()
    seen = _ROTATION_COUNTER.get(key, 0)
    _ROTATION_COUNTER[key] = seen + 1
    bucket = int(time.time() // SUGGESTION_ROTATION_SECONDS)
    return bucket + seen + (zlib.crc32(key.encode("utf-8")) & 0xFFFF)


async def _generate_llm_suggestions(
    llm: Any,
    facts: SuggestionFacts,
    *,
    surface: str = "context",
    limit: int = 4,
    exclude: str | Sequence[str] | None = None,
) -> list[dict[str, Any]] | None:
    """Ask the configured LLM for fresh suggestion chips grounded in *facts*.

    Best-effort: returns ``None`` on any failure so the deterministic builder
    remains the fallback (latency and correctness over cleverness).
    """
    excluded = _parse_exclude(exclude)
    artists = ", ".join(
        f"{_clean_name(row.get('name'))} ({_int_or_zero(row.get('plays'))} plays)"
        for row in facts.top_artists[:5]
    )
    tracks = ", ".join(
        f"{_clean_name(row.get('name'))} — {_clean_name(row.get('artist'))}"
        for row in facts.top_tracks[:5]
    )
    memories = "; ".join(
        _clean_name(m.get("text"))[:100]
        for m in facts.memories[:4]
        if isinstance(m, dict)
    )
    context = ""
    if facts.active_context_label:
        context = (
            f"The owner is looking at {facts.active_context_kind or 'context'}: "
            f"{facts.active_context_label}."
        )
    transcript = "\n".join(
        f"{_clean_name(str(message.get('role')) or 'chat')}: "
        f"{_clean_name(str(message.get('content')))[:320]}"
        for message in facts.recent_messages[-8:]
        if isinstance(message, dict)
    )
    depth = (
        "This is an early turn: stay close to the owner's data."
        if facts.turn_count < 3
        else (
            "This is a long thread: reference earlier turns, connect threads of "
            "thought, and make each question more specific than the last."
        )
    )
    last_assistant = next(
        (
            _clean_name(str(message.get("content")))
            for message in reversed(facts.recent_messages)
            if isinstance(message, dict)
            and str(message.get("role")) == "assistant"
            and str(message.get("content") or "").strip()
        ),
        "",
    )
    asked_in_thread = {
        _norm_query(str(message.get("content") or ""))
        for message in facts.recent_messages
        if isinstance(message, dict) and str(message.get("role")) == "user"
    }
    excluded = excluded | {q for q in asked_in_thread if q}
    recently_shown = ", ".join(sorted(excluded)[:24]) or "none"
    listening_summary_parts: list[str] = []
    if isinstance(facts.plays, int) and facts.plays > 0:
        listening_summary_parts.append(f"{facts.plays:,} total plays")
    elif isinstance(facts.plays, (list, tuple)) and facts.plays:
        listening_summary_parts.append(f"{len(facts.plays):,} recent plays")
    if getattr(facts, "top_genre", None):
        listening_summary_parts.append(f"top genre: {facts.top_genre}")
    if getattr(facts, "peak_hour", None) is not None:
        listening_summary_parts.append(f"peak hour: {facts.peak_hour}:00")
    if facts.active_track_name:
        now_playing = facts.active_track_name
        if facts.active_track_artist:
            now_playing = f"{now_playing} by {facts.active_track_artist}"
        listening_summary_parts.append(f"now playing: {now_playing}")
    listening_summary = "; ".join(listening_summary_parts) or "none"
    system = (
        "You generate short, high-signal follow-up suggestions for a personal "
        "Spotify analytics chat. Return ONLY a JSON array of objects "
        '{"label": short chip text (<= 42 chars), "query": user question (<= 110 chars), '
        '"kind": one of "followup" | "memory" | "insight" | "explore", '
        '"why": why it fits (<= 80 chars)}. '
        "Spread chips across distinct intents: "
        '(1) "followup": go deeper on a specific artist, metric, or finding from the just-completed answer; '
        '(2) "memory": connect to a recalled Hindsight memory, observation, or cross-era taste shift; '
        '(3) "insight": surface an unexpected comparison, anomaly, or pattern from the user\'s real listening data; '
        '(4) "explore": a concrete discovery, rediscovery, or playlist action. '
        "Never repeat a question already asked or listed as recently shown. "
        "As turn count increases, evolve from broad overview into sharp, specific follow-ups. "
        "Do not invent artist/track names or numbers; ground every chip in the context below."
    )
    user = (
        f"Surface: {surface}. {context}\n"
        f"Turn count: {facts.turn_count}. {depth}\n"
        f"Last intent: {facts.last_intent or 'none'}\n"
        f"Last user message: {_clean_name(facts.last_message)[:300] or 'none'}\n"
        f"Just-completed assistant answer:\n{last_assistant[:900] or 'none'}\n"
        f"Conversation so far (oldest first):\n{transcript or 'none'}\n"
        f"Listening profile: {listening_summary}\n"
        f"Top artists: {artists or 'none'}\n"
        f"Top tracks: {tracks or 'none'}\n"
        f"Hindsight memories & observations: {memories or 'none'}\n"
        f"Recently shown or already asked (never return these): {recently_shown}\n"
        f"Return exactly {max(1, min(limit, 8))} suggestions spanning distinct kinds "
        "(followup, memory, insight, explore), clearly tied to this turn and never repeating prior items."
    )
    options = runtime_llm.generation_from_request(
        temperature=0.6,
        max_tokens=600,
        reasoning_effort="fast",
        persona="analyst",
    )
    token = runtime_llm.set_generation_options(options)
    try:
        # Suggestions refresh after every turn: a stalled rail must not hold
        # the follow-up rail for the full 35 s attempt timeout. Past the cap
        # the deterministic builder takes over.
        raw = await asyncio.wait_for(
            llm.invoke(system, [{"role": "user", "content": user}], max_tokens=600),
            timeout=6.5,
        )
    except Exception:  # noqa: BLE001 — suggestions must never fail a refresh
        return None
    finally:
        runtime_llm.reset_generation_options(token)
    text_value = (raw or "").strip()
    if text_value.startswith("```"):
        text_value = re.sub(r"^```(?:json)?\s*", "", text_value)
        text_value = re.sub(r"\s*```$", "", text_value)
    try:
        parsed = json.loads(text_value)
    except ValueError:
        start, end = text_value.find("["), text_value.rfind("]")
        if start == -1 or end <= start:
            return None
        try:
            parsed = json.loads(text_value[start : end + 1])
        except ValueError:
            return None
    if not isinstance(parsed, list):
        return None
    allowed_kinds = {"followup", "memory", "insight", "explore"}
    out: list[dict[str, Any]] = []
    seen_queries: set[str] = set()
    for item in parsed:
        if not isinstance(item, dict):
            continue
        query = _clean_name(item.get("query"))
        label = _clean_name(item.get("label")) or query[:42]
        normalized = _norm_query(query)
        if not query or normalized in excluded or normalized in seen_queries:
            continue
        seen_queries.add(normalized)
        raw_kind = _clean_name(item.get("kind")).lower()
        kind = raw_kind if raw_kind in allowed_kinds else "llm"
        out.append(
            {
                "label": label[:60],
                "query": query[:160],
                "kind": kind,
                "source": "llm",
                "why": _clean_name(item.get("why"))[:120],
            }
        )
        if len(out) >= limit:
            break
    return out or None


async def load_suggestion_facts(session_id: str | None = None) -> SuggestionFacts:
    """Read the real data the chips are built from, in one short session.

    Its own connection and its own short timeout path: a database that is slow
    here must not hold the welcome screen open.  Any failure is the caller's to
    turn into the degraded, honestly-labelled fallback.
    """
    from spotify_ai.db.models import (
        Artist,
        ChatMessage,
        ChatSession,
        ConversationMemory,
        ListeningHistory,
        SpotifyToken,
        Track,
    )
    from spotify_ai.db.session import async_session_factory

    now = datetime.now(UTC)
    cutoff = now - timedelta(days=SUGGESTION_LOOKBACK_DAYS)
    rediscover_cutoff = now - timedelta(days=SUGGESTION_REDISCOVER_DAYS)

    facts = SuggestionFacts()
    cache_entry = _SUGGESTION_FACTS_CACHE.get("listening")
    cached = (
        cache_entry[1]
        if cache_entry is not None and cache_entry[0] > time.monotonic()
        else None
    )
    if cached is not None:
        facts.plays = [dict(row) for row in cached.get("plays") or []]
        facts.top_artists = [dict(row) for row in cached.get("top_artists") or []]
        facts.top_tracks = [dict(row) for row in cached.get("top_tracks") or []]
        facts.has_token = bool(cached.get("has_token"))
        facts.total_tracks = int(cached.get("total_tracks") or 0)
        facts.rediscover_count = int(cached.get("rediscover_count") or 0)

    async with async_session_factory() as db:
        if cached is None:
            recent_rows = (
                await db.execute(
                    select(
                        Track.name.label("track"),
                        Artist.name.label("artist"),
                        Track.spotify_uri.label("uri"),
                        ListeningHistory.ts.label("ts"),
                    )
                    .join(Track, Track.id == ListeningHistory.track_id)
                    .outerjoin(Artist, Artist.id == Track.artist_id)
                    .order_by(ListeningHistory.ts.desc())
                    .limit(SUGGESTION_RECENT_PLAYS)
                )
            ).all()
            for row in recent_rows:
                facts.plays.append(
                    {
                        "track": row.track,
                        "artist": row.artist,
                        "uri": row.uri,
                        "ts": row.ts,
                    }
                )

            artist_rows = (
                await db.execute(
                    select(
                        Artist.name.label("name"),
                        func.count(ListeningHistory.id).label("plays"),
                    )
                    .join(Track, Track.artist_id == Artist.id)
                    .join(ListeningHistory, ListeningHistory.track_id == Track.id)
                    .where(ListeningHistory.ts >= cutoff)
                    .group_by(Artist.name)
                    .order_by(func.count(ListeningHistory.id).desc())
                    .limit(5)
                )
            ).all()
            facts.top_artists = [
                {"name": row.name, "plays": row.plays} for row in artist_rows
            ]

            track_rows = (
                await db.execute(
                    select(
                        Track.name.label("name"),
                        Artist.name.label("artist"),
                        Track.spotify_uri.label("uri"),
                        func.count(ListeningHistory.id).label("plays"),
                    )
                    .join(ListeningHistory, ListeningHistory.track_id == Track.id)
                    .outerjoin(Artist, Artist.id == Track.artist_id)
                    .where(ListeningHistory.ts >= cutoff)
                    .group_by(Track.name, Artist.name, Track.spotify_uri)
                    .order_by(func.count(ListeningHistory.id).desc())
                    .limit(5)
                )
            ).all()
            facts.top_tracks = [
                {
                    "name": row.name,
                    "artist": row.artist,
                    "uri": row.uri,
                    "plays": row.plays,
                }
                for row in track_rows
            ]

        intent_stmt = (
            select(ChatMessage.intent)
            .where(ChatMessage.intent.is_not(None))
            .order_by(ChatMessage.id.desc())
            .limit(1)
        )
        if session_id:
            intent_stmt = intent_stmt.where(ChatMessage.session_id == session_id)
        last_intent = (await db.execute(intent_stmt)).scalar_one_or_none()
        facts.last_intent = last_intent

        # One bounded read for both continuity and depth: the newest turns of
        # this thread (or of the table when no thread is named).  The LLM pass
        # gets a transcript; the deterministic builder gets a quoted excerpt.
        message_stmt = (
            select(ChatMessage.role, ChatMessage.content)
            .order_by(ChatMessage.id.desc())
            .limit(10)
        )
        if session_id:
            message_stmt = message_stmt.where(ChatMessage.session_id == session_id)
        recent_rows = (await db.execute(message_stmt)).all()
        facts.recent_messages = [
            {"role": row.role, "content": str(row.content or "")}
            for row in reversed(recent_rows)
        ]
        facts.last_message = (
            facts.recent_messages[-1]["content"] if facts.recent_messages else None
        )
        facts.turn_count = sum(
            1 for row in facts.recent_messages if row.get("role") == "user"
        )
        if session_id:
            stored_turns = (
                await db.execute(
                    select(ChatSession.turn_count).where(
                        ChatSession.session_id == session_id
                    )
                )
            ).scalar_one_or_none()
            if stored_turns:
                facts.turn_count = max(facts.turn_count, int(stored_turns))

        if cached is None:
            facts.has_token = (
                await db.execute(select(SpotifyToken.id).limit(1))
            ).first() is not None

            facts.total_tracks = (
                await db.execute(select(func.count(Track.id)))
            ).scalar() or 0
            facts.rediscover_count = (
                await db.execute(
                    select(func.count(Track.id)).where(
                        ~exists(
                            select(1).where(
                                ListeningHistory.track_id == Track.id,
                                ListeningHistory.ts >= rediscover_cutoff,
                            )
                        )
                    )
                )
            ).scalar() or 0
            if facts.plays or facts.top_artists or facts.top_tracks:
                if len(_SUGGESTION_FACTS_CACHE) > 8:
                    _SUGGESTION_FACTS_CACHE.clear()
                _SUGGESTION_FACTS_CACHE["listening"] = (
                    time.monotonic() + _SUGGESTION_FACTS_TTL_S,
                    {
                        "plays": [dict(row) for row in facts.plays],
                        "top_artists": [dict(row) for row in facts.top_artists],
                        "top_tracks": [dict(row) for row in facts.top_tracks],
                        "has_token": facts.has_token,
                        "total_tracks": facts.total_tracks,
                        "rediscover_count": facts.rediscover_count,
                    },
                )

        # Continuity for the always-on rail: the newest durable memories.  One
        # bounded query, newest first; the endpoint never scans the whole store.
        memory_rows = (
            await db.execute(
                select(
                    ConversationMemory.memory_text,
                    ConversationMemory.memory_type,
                )
                .order_by(ConversationMemory.created_at.desc())
                .limit(5)
            )
        ).all()
        # Drop stale activity claims that contradict the live data (e.g. an old
        # "0 plays in the last 30 days" memory while the owner has recent
        # plays) and collapse exact duplicates so one memory cannot fill the
        # whole rail.
        has_recent_listening = bool(facts.top_artists or facts.top_tracks)
        seen_memory_texts: set[str] = set()
        memories: list[dict[str, Any]] = []
        for row in memory_rows:
            if not row.memory_text:
                continue
            text_value = str(row.memory_text).strip()
            low = text_value.lower()
            if has_recent_listening and (
                "0 plays in the last 30 days" in low
                or "zero plays" in low
                or "inactive recent listening" in low
                or "16 plays recorded" in low
            ):
                continue
            key = " ".join(low.split()).strip(".! ")
            if key in seen_memory_texts:
                continue
            seen_memory_texts.add(key)
            memories.append({"text": text_value, "type": row.memory_type})
        facts.memories = memories
        try:
            from spotify_ai.db.models import TasteProfile

            taste_row = (
                await db.execute(
                    select(TasteProfile.narrative)
                    .order_by(
                        TasteProfile.version.desc(), TasteProfile.computed_at.desc()
                    )
                    .limit(1)
                )
            ).scalar_one_or_none()
            facts.taste_narrative = str(taste_row).strip() if taste_row else None
        except Exception:  # noqa: BLE001
            facts.taste_narrative = None

    return facts


def _suggestion_recall_query(facts: SuggestionFacts) -> str:
    """A short user-authored recall query for suggestion grounding.

    ``facts.last_message`` is the newest message of either role, so on a fresh
    poll it can be a long assistant reply (markdown, track lists, thousands of
    tokens).  Prefer the last user message and cap the length so Hindsight does
    not receive assistant output as its search query.
    """
    for message in reversed(facts.recent_messages or []):
        if message.get("role") == "user":
            text_value = _clean_name(message.get("content"))
            if text_value:
                return text_value[:_SUGGESTION_RECALL_QUERY_MAX_CHARS]
    return _clean_name(facts.last_message)[:_SUGGESTION_RECALL_QUERY_MAX_CHARS]


async def _augment_memories_with_hindsight(
    request: Request,
    facts: SuggestionFacts,
    session_id: str | None,
) -> None:
    """Best-effort bounded Hindsight recall so chips/insights use durable memory.

    Wraps every failure (missing service, timeout, non-dict rows): the rail is
    decoration on top of the facts and must never fail or stall the endpoint.
    """
    query_text = _suggestion_recall_query(facts)
    if not query_text:
        return
    services = getattr(request.app.state, "chat_services", None)
    store = getattr(services, "memory_store", None) if services is not None else None
    recall = getattr(store, "recall_memories", None)
    if not callable(recall):
        return
    try:
        rows = await asyncio.wait_for(
            recall(session_id or "default", query_text, top_k=3),
            timeout=_HINDSIGHT_RECALL_BUDGET_S,
        )
    except Exception:  # noqa: BLE001 — Hindsight is best-effort grounding
        return
    if not isinstance(rows, list):
        return
    existing = {
        _norm_query(memory.get("text"))
        for memory in facts.memories
        if isinstance(memory, dict)
    }
    extra: list[dict[str, str]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        text_value = _clean_name(
            row.get("memory_text") or row.get("text") or row.get("content")
        )
        if len(text_value) < 8:
            continue
        normalized = _norm_query(text_value)
        if normalized in existing:
            continue
        existing.add(normalized)
        extra.append(
            {
                "text": text_value,
                "type": str(row.get("memory_type") or row.get("type") or "hindsight"),
            }
        )
        if len(extra) >= 2:
            break
    if extra:
        facts.memories = (extra + list(facts.memories))[:6]


_HEAVY_CHIP_KINDS = {"conversation", "playlist", "deep_analysis"}
_HEAVY_QUERY_TERMS = (
    "playlist",
    "compare",
    "summar",
    "why ",
    "trend",
    "over time",
    "deep",
    "discover",
    "recommend",
    "build",
    "plan",
)


def _mark_chip_weight(chips: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Attach a ``heavy`` flag without disturbing the existing chip shape."""
    marked: list[dict[str, Any]] = []
    for chip in chips:
        item = dict(chip)
        kind = str(item.get("kind") or "")
        haystack = f"{item.get('label') or ''} {item.get('query') or ''}".lower()
        item["heavy"] = bool(
            item.get("heavy")
            or kind in _HEAVY_CHIP_KINDS
            or any(term in haystack for term in _HEAVY_QUERY_TERMS)
        )
        marked.append(item)
    return marked


def _suggestion_insights(facts: SuggestionFacts) -> list[dict[str, str]]:
    """Compact, honest insight lines derived only from loaded facts."""
    insights: list[dict[str, str]] = []
    if facts.memories:
        text = _clean_name(facts.memories[0].get("text"))
        if text:
            insights.append(
                {
                    "label": "Memory",
                    "text": text[:180],
                    "kind": str(facts.memories[0].get("type") or "memory"),
                }
            )
    narrative = _clean_name(facts.taste_narrative)
    if narrative:
        insights.append(
            {"label": "Taste profile", "text": narrative[:200], "kind": "taste"}
        )
    if facts.top_artists:
        artist = _clean_name(facts.top_artists[0].get("name"))
        plays = _int_or_zero(facts.top_artists[0].get("plays"))
        if artist:
            text = f"{artist} — {plays} plays in the last 30 days" if plays else artist
            insights.append({"label": "Top artist", "text": text, "kind": "listening"})
    elif facts.top_tracks:
        track = facts.top_tracks[0]
        name = _clean_name(track.get("name"))
        artist = _clean_name(track.get("artist"))
        if name:
            insights.append(
                {
                    "label": "Top track",
                    "text": f"{name}{' — ' + artist if artist else ''}",
                    "kind": "listening",
                }
            )
    if facts.turn_count >= 3:
        insights.append(
            {
                "label": "Learning",
                "text": (
                    f"{facts.turn_count} turns in this thread — prompts now build on "
                    "earlier context and get more specific."
                ),
                "kind": "learning",
            }
        )
    if facts.active_track_name:
        track_text = _clean_name(facts.active_track_name)
        artist_text = _clean_name(facts.active_track_artist)
        if track_text:
            insights.append(
                {
                    "label": "Now playing",
                    "text": f"{track_text}{' — ' + artist_text if artist_text else ''}",
                    "kind": "live",
                }
            )
    return insights


@router.get("/suggestions", summary="Welcome chips built from real listening data")
async def chat_suggestions(
    request: Request,
    surface: str = Query("page", description="page | sheet"),
    limit: int = Query(4, ge=1, le=8, description="How many chips to return"),
    session_id: str | None = Query(
        None, description="Chat session the rotation belongs to (optional)"
    ),
    exclude: str | None = Query(
        None,
        description="Comma/newline separated queries already shown in this thread (optional)",
    ),
    context_kind: str | None = Query(
        None, description="Surface context kind the page named (optional)"
    ),
    context_label: str | None = Query(
        None, description="Human label of the surface context (optional)"
    ),
    context_reference: str | None = Query(
        None, description="Opaque reference for the surface context (optional)"
    ),
    active_track: str | None = Query(
        None, description="Currently playing Spotify track name (optional)"
    ),
    active_artist: str | None = Query(
        None, description="Currently playing Spotify artist name (optional)"
    ),
    active_device: str | None = Query(
        None, description="Active Spotify Connect device name (optional)"
    ),
    llm: bool = Query(
        False,
        description="When true, ask the configured LLM for fresh grounded chips (falls back to deterministic).",
    ),
    refresh: bool = Query(
        False,
        description="Bypass and refresh the 5-minute suggestion input cache.",
    ),
    last_user: str | None = Query(
        None,
        max_length=600,
        description="Live latest user prompt in this chat thread for real-time follow-ups",
    ),
    last_assistant: str | None = Query(
        None,
        max_length=1400,
        description="Live latest assistant reply in this chat thread for entity-grounded follow-ups",
    ),
    turn_count: int | None = Query(
        None,
        ge=0,
        le=500,
        description="Current conversation turn depth",
    ),
    nonce: int = Query(
        0,
        ge=0,
        le=100000,
        description="Monotonic reload counter incremented on Reload clicks so chips always rotate",
    ),
) -> JSONResponse:
    """The suggested prompts for a welcome screen or active chat thread, rotated per open/reload."""
    surface = surface if surface in SUGGESTION_SURFACES else "page"
    key = _rotation_key(request, session_id)
    offset = _next_rotation_offset(key) + (nonce * 2 if nonce > 0 else 0)
    excluded = _parse_exclude(exclude)
    dismissed = _DISMISSED_SUGGESTIONS.get(key)
    if dismissed:
        excluded = excluded | dismissed
    try:
        persisted_dismissed = await prompt_feedback.dismissed_queries(key)
        if persisted_dismissed:
            excluded = excluded | persisted_dismissed
    except Exception:  # noqa: BLE001 — persistence must never fail suggestions
        pass

    # Ground suggestions in the server's live playback snapshot when the caller
    # did not pass active_track explicitly.
    if not active_track:
        poller = getattr(request.app.state, "playback_poller", None)
        snap = poller.get_snapshot() if poller is not None else None
        if snap is not None and snap.available and snap.track is not None:
            active_track = snap.track.name or active_track
            active_artist = active_artist or snap.track.artists or None
            if not active_device and snap.device is not None:
                active_device = snap.device.name or None

    if refresh:
        clear_suggestion_facts_cache()
    degraded = False
    explanation: str | None = None
    facts = SuggestionFacts()
    if not getattr(request.app.state, "db_available", True):
        degraded = True
        explanation = (
            "Your database is unreachable right now, so these are generic "
            "starters — the assistant will answer the same questions from "
            "cached context where it can."
        )
    else:
        try:
            facts = await load_suggestion_facts(session_id)
            # Inject live client-supplied turn context immediately so follow-ups
            # never lag behind DB flush or the 5-minute facts cache.
            if last_user and last_user.strip():
                facts.last_message = last_user.strip()[:600]
                facts.recent_messages = list(facts.recent_messages or []) + [
                    {"role": "user", "content": facts.last_message}
                ]
            if last_assistant and last_assistant.strip():
                facts.recent_messages = list(facts.recent_messages or []) + [
                    {"role": "assistant", "content": last_assistant.strip()[:1400]}
                ]
            if turn_count is not None and turn_count > facts.turn_count:
                facts.turn_count = turn_count

            cs_ctx = getattr(request.app.state, "chat_services", None)
            store_ctx = (
                getattr(cs_ctx, "memory_store", None) if cs_ctx is not None else None
            )
            recall_ctx = (
                getattr(store_ctx, "recall_hybrid", None)
                if store_ctx is not None
                else None
            )
            hindsight_recall_used = False
            if callable(recall_ctx):
                try:
                    recall_query = (
                        f"{_suggestion_recall_query(facts)} {(last_assistant or '')[:120]}".strip()
                        or facts.active_context_label
                        or "recent music taste and listening patterns"
                    )[:_SUGGESTION_RECALL_QUERY_MAX_CHARS]
                    h_rows = await asyncio.wait_for(
                        recall_ctx(
                            session_id=session_id or "default",
                            query_text=recall_query,
                            top_k=5,
                        ),
                        timeout=_HINDSIGHT_RECALL_BUDGET_S,
                    )
                    hindsight_recall_used = True
                    seen_h = {str(m.get("text", "")).strip() for m in facts.memories}
                    for h_row in h_rows or []:
                        h_text = str(
                            h_row.get("memory_text")
                            or h_row.get("content")
                            or h_row.get("text")
                            or ""
                        ).strip()
                        if h_text and h_text not in seen_h:
                            seen_h.add(h_text)
                            facts.memories.insert(
                                0,
                                {
                                    "text": h_text,
                                    "type": h_row.get("memory_type") or "hindsight",
                                },
                            )
                except Exception:  # noqa: BLE001
                    pass
            facts.active_context_kind = context_kind
            facts.active_context_label = context_label or context_reference
            facts.active_track_name = active_track
            facts.active_track_artist = active_artist
            facts.active_device_name = active_device
            if (
                facts.plays or facts.top_artists or facts.top_tracks
            ) and not hindsight_recall_used:
                await _augment_memories_with_hindsight(request, facts, session_id)
            if not facts.plays and not facts.top_artists and not facts.top_tracks:
                degraded = True
                explanation = (
                    "There is no listening history to draw on yet, so these are "
                    "generic starters — import your Spotify history and they "
                    "will name what you actually played."
                )
        except (
            DatabaseTimeoutError,
            DatabaseUnavailableError,
            OperationalError,
            DBAPIError,
        ):
            logger.warning("Chat suggestions: database unavailable; degrading")
            degraded = True
            explanation = (
                "Your database did not answer in time, so these are generic "
                "starters rather than prompts about your listening."
            )
        except Exception:  # noqa: BLE001 — the welcome must always render
            logger.warning("Chat suggestions: could not read listening data")
            degraded = True
            explanation = (
                "Your listening data could not be read just now, so these are "
                "generic starters rather than prompts about what you played."
            )

    if degraded:
        pool = [dict(chip) for chip in FALLBACK_SUGGESTIONS]
        selected = pool[: max(1, min(limit, len(pool)))]
    else:
        selected = None
        if llm:
            cs = getattr(request.app.state, "chat_services", None)
            llm_client = getattr(cs, "llm", None) if cs is not None else None
            if llm_client is not None:
                try:
                    selected = await _generate_llm_suggestions(
                        llm_client,
                        facts,
                        surface=surface,
                        limit=limit,
                        exclude=excluded,
                    )
                except Exception:  # noqa: BLE001 — fall back to deterministic
                    selected = None
        if selected:
            selected = _top_up_suggestions(
                selected,
                facts,
                surface=surface,
                limit=limit,
                offset=offset,
                exclude=excluded,
            )
        else:
            selected = build_suggestions(
                facts,
                surface=surface,
                limit=limit,
                offset=offset,
                exclude=excluded,
                nonce=nonce,
            )

    # A rotation can only repeat when the pool is smaller than it looks
    # (one distinct chip, or a limit that covers the whole pool and the offset
    # landed on the same slice).  The guard is cheap and makes "never twice in
    # a row" true rather than likely.
    fingerprint = tuple(chip["query"] for chip in selected)
    if _ROTATION_LAST.get(key) == fingerprint and not degraded:
        for bump in range(1, 8):
            candidate = build_suggestions(
                facts,
                surface=surface,
                limit=limit,
                offset=offset + bump,
                exclude=excluded,
                nonce=nonce + bump,
            )
            candidate_fp = tuple(chip["query"] for chip in candidate)
            if candidate_fp != fingerprint:
                selected = candidate
                fingerprint = candidate_fp
                break
    _ROTATION_LAST[key] = fingerprint
    selected = _mark_chip_weight(selected)

    insights = build_insights(facts)
    if excluded:
        excluded_norm = {q.strip().lower() for q in excluded if q.strip()}
        insights = [
            ins
            for ins in insights
            if str(ins.get("query") or "").strip().lower() not in excluded_norm
        ]

    return JSONResponse(
        content={
            "surface": surface,
            "limit": limit,
            "degraded": degraded,
            "explanation": explanation,
            "suggestions": selected,
            "insights": insights,
            "depth": facts.turn_count,
        },
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "Pragma": "no-cache",
        },
    )


class PromptFeedbackRequest(BaseModel):
    """Tap-through or dismissal feedback for a dynamic suggested prompt (P3.2)."""

    action: str = Field(..., description="'click' | 'accept' | 'dismiss'")
    label: str = Field("", max_length=200)
    query: str = Field("", max_length=500)
    kind: str | None = Field(None, max_length=64)
    session_id: str | None = Field(None, max_length=128)


@router.post(
    "/suggestions/feedback",
    summary="Record prompt tap-through or dismissal so suggestions adapt immediately",
)
async def suggestion_feedback(
    body: PromptFeedbackRequest,
    request: Request,
) -> dict[str, Any]:
    """Track dynamic prompt engagement and feed Hindsight write-back (best-effort)."""
    action = body.action.strip().lower()
    if action not in ("click", "accept", "dismiss"):
        raise HTTPException(
            status_code=422, detail="action must be 'click', 'accept', or 'dismiss'"
        )
    key = _rotation_key(request, body.session_id)
    if action == "dismiss" and body.query.strip():
        if len(_DISMISSED_SUGGESTIONS) >= _ROTATION_MAX_KEYS:
            _DISMISSED_SUGGESTIONS.clear()
        _DISMISSED_SUGGESTIONS.setdefault(key, set()).add(body.query.strip())
    try:
        await prompt_feedback.record_feedback(
            session_key=key,
            action=action,
            label=body.label,
            query=body.query,
            kind=body.kind,
        )
    except Exception:  # noqa: BLE001 — persistence is best-effort
        pass

    clear_suggestion_facts_cache()

    remembered = False
    if getattr(request.app.state, "db_available", True):
        try:
            cs_ctx = getattr(request.app.state, "chat_services", None)
            wb = getattr(cs_ctx, "write_back", None) if cs_ctx is not None else None
            if wb is None and cs_ctx is not None:
                extractor = getattr(cs_ctx, "memory_extractor", None)
                wb = (
                    getattr(extractor, "write_back", None)
                    if extractor is not None
                    else None
                )
            if wb is not None and hasattr(wb, "from_prompt_feedback"):
                mid = await wb.from_prompt_feedback(
                    action,
                    body.label,
                    body.query,
                    session_id=body.session_id or "default",
                )
                remembered = mid is not None
        except Exception as exc:  # noqa: BLE001 - feedback write-back never fails UI
            logger.debug("Prompt feedback memory write-back skipped (%s).", exc)

    return {"ok": True, "action": action, "remembered": remembered}
