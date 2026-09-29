"""MemoryInjector — pre-turn memory recall into conversation context.

Recalls relevant memories from MemoryStore and prepends them to the
conversation context as a synthetic system message, enabling
the LLM to reference them during response generation.

Roadmap **F-5** made the recall itself hybrid (Postgres full-text + pgvector,
fused and reranked — see :mod:`spotify_ai.ai.memory.retrieval`); the vector-only
path stays reachable as the always-available fallback F-6 is built against.
"""

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from spotify_ai.ai.memory.lifecycle import filter_unretired

logger = logging.getLogger(__name__)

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
    ) -> None:
        if retrieval not in RETRIEVAL_MODES:
            raise ValueError(
                f"retrieval must be one of {sorted(RETRIEVAL_MODES)}, got {retrieval!r}"
            )
        self._store = memory_store
        self._retirement = retirement
        self._retrieval = retrieval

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

    async def _recall_for_question(
        self, session_id: str, question: str
    ) -> list[dict[str, Any]]:
        """Recall memories for a real question — hybrid by default (F-5).

        ``recall_hybrid`` runs both lanes and fuses them; the vector-only path is
        the fallback, kept because F-6's service implements the same interface and
        needs the always-available Postgres path behind it, and because a store
        that does not implement ``recall_hybrid`` (an older store, a test double,
        another implementation) must keep working rather than lose the turn's
        memories.
        """
        recall_hybrid: Any = (
            getattr(self._store, "recall_hybrid", None)
            if self._retrieval == "hybrid"
            else None
        )
        if callable(recall_hybrid):
            return await recall_hybrid(
                session_id=session_id,
                query_text=question,
                top_k=5,
            )
        return await self._store.recall_memories(
            session_id=session_id,
            query_text=question,
            top_k=5,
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

        Returns:
            A new context list with a ``system`` message prepended
            if memories were found; the original *context* otherwise.
        """
        try:
            if mood_filter:
                memories = await self._store.recall_by_mood(
                    session_id=session_id,
                    mood_tags=mood_filter,
                    top_k=5,
                )
            elif sentimental_only:
                memories = await self._store.recall_sentimental(
                    session_id=session_id,
                    top_k=5,
                    polarity_threshold=polarity_threshold or 0.3,
                )
            elif (question.strip() and not self._is_trivial(question)) or always_inject:
                memories = await self._recall_for_question(session_id, question)
                if not memories:
                    logger.debug(
                        "No matching memories for session %s, trying freshness",
                        session_id,
                    )
                    memories = await self._store.recall_all(
                        session_id=session_id,
                        top_k=3,
                    )
            else:
                memories = await self._store.recall_all(
                    session_id=session_id,
                    top_k=3,
                )
        except Exception:
            logger.exception("Memory recall failed for session %s", session_id)
            return context

        memories = await self._without_retired(memories)
        if not memories:
            return context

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
