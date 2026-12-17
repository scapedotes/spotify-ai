"""MemoryInjector — pre-turn memory recall into conversation context.

Recalls relevant memories from MemoryStore and prepends them to the
conversation context as a synthetic system message, enabling
the LLM to reference them during response generation.

Roadmap **F-5** made the recall itself hybrid (Postgres full-text + pgvector,
fused and reranked — see :mod:`spotify_ai.ai.memory.retrieval`); the vector-only
path stays reachable as the always-available fallback F-6 is built against.
"""

import logging
from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar
from typing import Any

from spotify_ai.ai.memory.lifecycle import filter_unretired, prioritise_pinned

logger = logging.getLogger(__name__)

#: Which memories the *last* :meth:`MemoryInjector.inject` actually put in front
#: of the model, in the shape the chat surface publishes (A11).
#:
#: A ``ContextVar`` rather than an attribute on the injector: the injector is a
#: singleton shared by every turn in the process, so an attribute would let one
#: conversation's recall leak into another's answer.  A context variable is
#: copied per task, which is exactly the scope of one turn, and it survives the
#: ``await`` chain inside ``ai/routes.py`` because that code runs in the same
#: task that called ``inject``.
#:
#: Empty until a recall actually happens: "no memories shaped this answer" is
#: the honest reading before then, and a stale list would be a lie.
used: ContextVar[tuple[dict[str, Any], ...]] = ContextVar("memory_used", default=())


def reset_used() -> None:
    """Forget the last turn's recall — called at the top of every injection."""
    used.set(())


def note_used(memories: list[Mapping[str, Any]]) -> None:
    """Record the memories that were handed to the model.

    Only what this turn really injected belongs here: the caller passes the
    post-retirement list, not the raw recall, so a retired memory can never
    appear in an answer's provenance.
    """
    used.set(tuple(_payload(memory) for memory in memories if memory))


def used_memories() -> list[dict[str, Any]]:
    """The memories the last injection used, as ``{id, text, category, confidence}``.

    A copy, so a caller cannot mutate the record of what happened.  ``confidence``
    is the memory's stored provenance confidence when the store supplies one and
    ``None`` when it does not — unknown is a state, not a zero.
    """
    return _snapshot()


def _snapshot() -> list[dict[str, Any]]:
    """The current turn's record, copied — the one body the reader calls."""
    return [dict(memory) for memory in used.get()]


def _payload(memory: Mapping[str, Any]) -> dict[str, Any]:
    """One recalled memory in the display shape, taking either key vocabulary.

    ``memory_text``/``memory_type`` are ``MemoryStore``'s column names;
    ``text``/``category`` are what retrieval rows carry alongside them.  Accepting
    both keeps the record honest for a store that was never taught the new keys.
    """
    confidence = memory.get("confidence")
    return {
        "id": memory.get("id"),
        "text": memory.get("text") or memory.get("memory_text") or "",
        "category": memory.get("category") or memory.get("memory_type"),
        "confidence": (
            round(float(confidence), 4)
            if isinstance(confidence, (int, float))
            else None
        ),
    }


#: Retrieval strategies this injector can be built with.
RETRIEVAL_MODES = frozenset({"hybrid", "vector"})

#: The cosine floor the vector-only path applies.  F-5 does not use it: a floor
#: is a statement about one lane, and it was emptying recall for questions whose
#: best match sat just under it.  Kept for ``retrieval="vector"`` so that path
#: behaves exactly as it did before this item.
VECTOR_FLOOR = 0.7


class MemoryInjector:
    """Recall relevant memories and blend them into conversation context.

    Args:
        memory_store: A ``MemoryStore`` instance for memory recall.
        retirement: Optional async reader returning the retired memory ids
            (``{id: retired_at}``).  When given, a retired memory is dropped from
            the recall result before it is handed to the model, which is what
            "a retired memory stops being recalled" means in practice (F-11).
            When omitted, no filtering happens — the injector is usable with a
            store alone, which is how the unit tests drive it.
        retrieval: ``"hybrid"`` (default) recalls through
            ``memory_store.recall_hybrid`` when the store provides it;
            ``"vector"`` forces the cosine-only path.  A store without
            ``recall_hybrid`` falls back to cosine automatically, so an older
            store or a test double is never the reason a turn loses its
            memories.

    Raises:
        ValueError: If *retrieval* is not one of :data:`RETRIEVAL_MODES`.
    """

    def __init__(
        self,
        memory_store: Any,
        retirement: Callable[[], Awaitable[dict[int, str]]] | None = None,
        *,
        retrieval: str = "hybrid",
        pinned: Callable[[], Awaitable[dict[int, str]]] | None = None,
    ) -> None:
        if retrieval not in RETRIEVAL_MODES:
            raise ValueError(
                f"retrieval must be one of {sorted(RETRIEVAL_MODES)}, got {retrieval!r}"
            )
        self._store = memory_store
        self._retirement = retirement
        self._retrieval = retrieval
        self._pinned = pinned

    def used_memories(self) -> list[dict[str, Any]]:
        """What this turn injected, for the chat's ``memory_used`` payload (A11).

        The record itself lives in a module-level :class:`~contextvars.ContextVar`
        — one turn's recall must not leak into another's reply — and this method is
        how a caller holding the injector reads it.  ``ai/routes.py`` asks the
        instance, so both access paths have to exist and both have to agree.
        """
        return _snapshot()

    def recall_telemetry(self) -> dict[str, Any]:
        """Return safe Hindsight/Postgres recall telemetry without MagicMock leaks."""
        scoped = getattr(self._store, "get_recall_telemetry", None)
        if callable(scoped):
            try:
                telemetry = scoped()
                if isinstance(telemetry, dict):
                    raw_source = telemetry.get("source")
                    raw_reason = telemetry.get("fallback_reason")
                    source = (
                        raw_source
                        if isinstance(raw_source, str) and raw_source
                        else "postgres"
                    )
                    reason = (
                        raw_reason
                        if isinstance(raw_reason, str) and raw_reason
                        else None
                    )
                    return {
                        "source": source,
                        "fallback_reason": reason,
                        "bank": getattr(self._store, "_bank", None),
                    }
            except Exception:  # noqa: BLE001
                pass
        raw_source = getattr(self._store, "last_recall_source", None)
        source = (
            raw_source if isinstance(raw_source, str) and raw_source else "postgres"
        )
        raw_reason = getattr(self._store, "last_fallback_reason", None)
        reason = raw_reason if isinstance(raw_reason, str) and raw_reason else None
        raw_bank = getattr(self._store, "_bank", None)
        bank = raw_bank if isinstance(raw_bank, str) and raw_bank else None
        return {
            "source": source,
            "fallback_reason": reason,
            "bank": bank,
        }

    async def _prioritise_pinned(
        self, memories: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        if not memories or self._pinned is None:
            return memories
        try:
            pinned = await self._pinned()
        except Exception:  # noqa: BLE001
            logger.exception("pin flags unreadable — recalling in default order")
            return memories
        return prioritise_pinned(memories, pinned)

    async def _without_retired(
        self, memories: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Drop memories the owner has retired, failing open if the flag is unreadable.

        A flag store that cannot be read is not evidence that nothing is retired,
        but the alternative — blanking recall entirely — is worse for the owner
        than recalling a memory they had retired (the same reasoning KI-026 records
        for the first-run gate).  So the failure is logged and recall proceeds
        unfiltered, which the owner can see and correct.
        """
        if not memories or self._retirement is None:
            return memories
        try:
            retired = await self._retirement()
        except Exception:  # noqa: BLE001
            logger.exception("retirement flags unreadable — recalling unfiltered")
            return memories
        kept = filter_unretired(memories, retired)
        if len(kept) != len(memories):
            logger.debug(
                "dropped %d retired memory(ies) from recall", len(memories) - len(kept)
            )
        return kept

    def _local_store(self) -> Any:
        """Unwrap wrappers (Hindsight / remote) to the Postgres-backed store."""
        store = self._store
        seen: set[int] = set()
        while id(store) not in seen:
            seen.add(id(store))
            attrs = getattr(store, "__dict__", {})
            nxt = attrs.get("_local") or attrs.get("local")
            if nxt is None or nxt is store:
                break
            store = nxt
        return store

    async def _recall_hindsight_only(
        self, session_id: str, question: str, top_k: int
    ) -> list[dict[str, Any]]:
        """Recall from Hindsight alone, never falling back to Postgres."""
        store = self._store
        seen: set[int] = set()
        while id(store) not in seen:
            seen.add(id(store))
            method = getattr(type(store), "recall_hindsight_only", None)
            if callable(method):
                return await getattr(store, "recall_hindsight_only")(
                    session_id=session_id,
                    query_text=question,
                    top_k=top_k,
                )
            attrs = getattr(store, "__dict__", {})
            nxt = attrs.get("local") or attrs.get("_local")
            if nxt is None or nxt is store:
                break
            store = nxt
        return []

    async def _recall_for_question(
        self,
        session_id: str,
        question: str,
        top_k: int = 5,
        store: Any | None = None,
    ) -> list[dict[str, Any]]:
        """Recall memories for a real question — hybrid by default (F-5).

        ``recall_hybrid`` runs both lanes and fuses them; the vector-only path is
        the fallback, kept because F-6's service implements the same interface and
        needs the always-available Postgres path behind it, and because a store
        that does not implement ``recall_hybrid`` (an older store, a test double,
        another implementation) must keep working rather than lose the turn's
        memories.
        """
        target = store if store is not None else self._store
        recall_hybrid: Any = (
            getattr(target, "recall_hybrid", None)
            if self._retrieval == "hybrid"
            else None
        )
        if callable(recall_hybrid):
            return await recall_hybrid(
                session_id=session_id,
                query_text=question,
                top_k=top_k,
            )
        return await target.recall_memories(
            session_id=session_id,
            query_text=question,
            top_k=top_k,
            threshold=VECTOR_FLOOR,
        )

    async def inject(
        self,
        session_id: str,
        question: str,
        context: list[dict[str, Any]],
        always_inject: bool = False,
        mood_filter: list[str] | None = None,
        sentimental_only: bool = False,
        polarity_threshold: float | None = None,
        top_k: int | None = None,
        use_hindsight: bool = True,
        use_local: bool = True,
    ) -> list[dict[str, Any]]:
        """Recall memories and prepend them to *context*.

        If the question is meaningful (non-empty and not a greeting), recalls
        through the configured strategy — hybrid retrieval by default (F-5),
        cosine similarity for ``retrieval="vector"``.  Falls back to
        ``recall_all`` (freshness-based) when there is no query context or
        nothing matched.

        Args:
            session_id: The session identifier.
            question: The user's current question (used for embedding).
            context: The existing conversation context list.
            always_inject: If True, always attempt injection even when
                the question seems trivial (for cold-start scenarios).
            mood_filter: Optional list of mood tags to filter by (e.g.
                ``["happy", "excited"]``). When set, uses ``recall_by_mood``
                instead of the default recall path.
            sentimental_only: If True, uses ``recall_sentimental`` to
                retrieve only emotionally strong memories.
            polarity_threshold: Deviation from 0.5 neutral for
                sentimental_only mode (default 0.3).
            top_k: Maximum memories to recall (default 5; freshness fallback 3).
            use_hindsight: When False, recall only from the local Postgres store.
            use_local: When False, recall only from Hindsight (never Postgres).

        Returns:
            A new context list with a ``system`` message prepended
            if memories were found; the original *context* otherwise.
        """
        # A fresh turn starts with no memories used: a previous turn's list must
        # never be read as this answer's provenance (A11).
        reset_used()
        if not use_hindsight and not use_local:
            return context
        limit = max(1, int(top_k)) if top_k is not None else 5
        fallback_limit = limit if top_k is not None else 3
        local_store = self._local_store()
        effective_store = local_store if not use_hindsight else self._store
        hindsight_only = use_hindsight and not use_local
        try:
            if mood_filter:
                if hindsight_only:
                    memories = await self._recall_hindsight_only(
                        session_id,
                        " ".join(str(tag) for tag in mood_filter),
                        limit,
                    )
                else:
                    memories = await effective_store.recall_by_mood(
                        session_id=session_id,
                        mood_tags=mood_filter,
                        top_k=limit,
                    )
            elif sentimental_only:
                if hindsight_only:
                    memories = await self._recall_hindsight_only(
                        session_id, question, limit
                    )
                else:
                    memories = await effective_store.recall_sentimental(
                        session_id=session_id,
                        top_k=limit,
                        polarity_threshold=polarity_threshold or 0.3,
                    )
            elif (question.strip() and not self._is_trivial(question)) or always_inject:
                if hindsight_only:
                    memories = await self._recall_hindsight_only(
                        session_id, question, limit
                    )
                else:
                    memories = await self._recall_for_question(
                        session_id, question, top_k=limit, store=effective_store
                    )
                if not memories and use_local:
                    logger.debug(
                        "No matching memories for session %s, trying freshness",
                        session_id,
                    )
                    memories = await local_store.recall_all(
                        session_id=session_id,
                        top_k=fallback_limit,
                    )
            else:
                memories = (
                    await local_store.recall_all(
                        session_id=session_id,
                        top_k=fallback_limit,
                    )
                    if use_local
                    else []
                )
        except Exception:
            logger.exception("Memory recall failed for session %s", session_id)
            return context

        memories = await self._without_retired(memories)
        if not memories:
            return context
        memories = await self._prioritise_pinned(memories)

        # What is recorded is exactly what the prompt gets below — after the
        # retirement filter and before formatting.
        note_used(memories)

        formatted = self._format_memories(memories)
        # ``system``, not a bespoke role: this entry travels into the LLM's
        # ``messages`` array, and providers only accept roles they know.  A
        # custom role made Gemini reject the whole request with
        # "Please use a valid role: user, model." — every question on a session
        # with memories came back as an error message.
        return [{"role": "system", "content": formatted}, *context]

    def _is_trivial(self, question: str) -> bool:
        """Return True for trivial queries that don't warrant memory recall."""
        trivial = frozenset(
            {
                "hi",
                "hello",
                "hey",
                "thanks",
                "thank you",
                "ok",
                "okay",
                "yes",
                "no",
                "bye",
                "goodbye",
            }
        )
        return question.strip().lower() in trivial

    def _format_memories(self, memories: list[dict[str, Any]]) -> str:
        """Format recalled memories into a readable context block."""
        lines: list[str] = ["Relevant memories about this user:"]
        for m in memories:
            sim = m.get("similarity")
            sim_str = f" (relevance: {sim:.2f})" if sim is not None else ""
            mood_tag = m.get("mood_tag")
            mood_str = f" ({mood_tag})" if mood_tag else ""
            lines.append(
                f"- [{m['memory_type']}{mood_str}] {m['memory_text']}{sim_str}"
            )
        return "\n".join(lines)
