"""MemoryExtractor — post-conversation LLM-based memory extraction.

After each chat turn, the extractor asks the LLM to identify noteworthy
information (preferences, observations, patterns, and emotional/sentimental
reactions) and stores them in the conversation_memory table via MemoryStore.

Roadmap **F-9** made this the *chat* half of the write-back: every memory it
stores carries provenance (``source='chat'``, the turn's ``observed_at``, the
extractor's confidence) and it decides, deterministically, what is worth
remembering at all — see :mod:`spotify_ai.ai.memory.write_back`.  It writes
through ``MemoryWriteBack`` so that rule exists in one place and a failure to
remember can never escape into the chat turn that triggered it.
"""

import json
import logging
from typing import Any

from spotify_ai.ai.memory.scorer import score_memory_text
from spotify_ai.ai.memory.write_back import MemoryWriteBack

logger = logging.getLogger(__name__)

_VALID_MEMORY_TYPES = frozenset(
    {"preference", "observation", "behavioral_pattern", "sentimental"}
)

_EXTRACT_SYSTEM_PROMPT = (
    "You are a conversation memory analyst. Given a user's question and the "
    "assistant's answer, extract any notable preferences, observations, "
    "behavioral patterns, or sentimental/emotional reactions about the user. "
    "Return a JSON array of objects, each with:\n"
    '  - "type": one of "preference", "observation", "behavioral_pattern", or "sentimental"\n'
    '  - "content": a concise statement about the user (e.g. "User enjoys jazz")\n\n'
    "Rules:\n"
    "- Only include information that is explicitly stated or clearly implied.\n"
    "- Each memory should be a single, self-contained fact.\n"
    "- Use type 'sentimental' for emotional reactions, mood statements, or "
    "emotionally-charged preferences (e.g. 'User loves the nostalgic feeling "
    "of 90s hip-hop', 'User finds lo-fi music relaxing').\n"
    "- If nothing noteworthy is found, return null.\n"
    "- Return ONLY the JSON array or null — no additional text."
)


class MemoryExtractor:
    """Extract and persist memories from conversation turns.

    Args:
        llm: An ``LLMClient`` instance for text generation.
        memory_store: A ``MemoryStore`` instance for persistence.
        write_back: The F-9 write-back that enforces the "worth remembering"
            rule and the provenance on every write.  Defaults to one wrapping
            *memory_store*.
    """

    def __init__(
        self, llm: Any, memory_store: Any, *, write_back: MemoryWriteBack | None = None
    ) -> None:
        self.llm = llm
        self._store = memory_store
        self.write_back = write_back or MemoryWriteBack(memory_store)

    async def extract(
        self,
        session_id: str,
        question: str,
        answer: str,
    ) -> list[dict[str, str]]:
        """Analyze a conversation turn and store any discovered memories.

        Args:
            session_id: The session identifier.
            question: The user's original question.
            answer: The assistant's response text.

        Returns:
            A list of extracted memory dicts with keys ``type`` and ``content``.
            Returns an empty list when no memories were found or on error.
        """
        try:
            facts = await extract_facts(self.llm, question, answer)
        except Exception:
            logger.exception("Memory extraction LLM call failed")
            return []

        return await self._store_facts(session_id, facts, question)

    async def _store_facts(
        self,
        session_id: str,
        facts: list[dict[str, str]],
        question: str = "",
    ) -> list[dict[str, str]]:
        """Store already-parsed facts, through the F-9 write-back."""
        stored: list[dict[str, str]] = []
        for entry in facts:
            mem_type = entry.get("type", "")
            content = entry.get("content", "")

            try:
                sent_score, mood = score_memory_text(content)
                memory_id = await self.write_back.from_chat_turn(
                    session_id,
                    mem_type,
                    content,
                    question=question,
                    sentiment_score=sent_score,
                    mood_tag=mood,
                )
                if memory_id is None:
                    # The rule refused it (too short, an acknowledgement) or the
                    # write failed; either way it is not a stored memory.
                    continue
                stored.append({"type": mem_type, "content": content})
            except Exception:
                logger.exception("Failed to store extracted memory")

        return stored


async def extract_facts(
    llm: Any,
    question: str,
    answer: str,
) -> list[dict[str, str]]:
    """Ask the model what one turn says about the listener, and parse it.

    The *read* half of :meth:`MemoryExtractor.extract`, split out for roadmap
    **F-7**: rebuilding the index from ``chat_messages`` alone means re-running
    this extraction over a stored turn, and a rebuild must use the same prompt
    and the same parse as the live path rather than a second copy of them.

    Returns:
        The valid facts (``{"type", "content"}`` each).  Malformed output is
        logged and yields ``[]``; an LLM failure propagates, so the caller
        decides (the chat path swallows it, a rebuild records it per turn).
    """
    prompt = (
        f"User question: {question}\n\n"
        f"Assistant answer: {answer}\n\n"
        "Extract notable memories from this exchange."
    )
    raw = await llm.invoke(
        _EXTRACT_SYSTEM_PROMPT,
        [{"role": "user", "content": prompt}],
        max_tokens=2048,
        temperature=0.1,
    )
    return parse_facts(raw)


def parse_facts(raw: str) -> list[dict[str, str]]:
    """The valid facts in an extraction response; ``[]`` when it is unusable."""
    try:
        memories = json.loads(raw.strip())
    except json.JSONDecodeError:
        logger.warning("Memory extractor received malformed JSON: %.200s", raw)
        return []

    if memories is None:
        return []

    if not isinstance(memories, list):
        logger.warning("Memory extractor expected array, got: %.200s", raw)
        return []

    facts: list[dict[str, str]] = []
    for entry in memories:
        mem_type = entry.get("type", "")
        content = entry.get("content", "")

        if mem_type not in _VALID_MEMORY_TYPES or not content:
            continue
        facts.append({"type": mem_type, "content": content})
    return facts
