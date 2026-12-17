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
from collections.abc import Mapping, Sequence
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
                stored.append(
                    {
                        "type": mem_type,
                        "content": content,
                        "id": str(memory_id),
                    }
                )
            except Exception:
                logger.exception("Failed to store extracted memory")

        return stored

    async def extract_playback_session(
        self,
        session_id: str,
        played: Sequence[Mapping[str, Any]],
        *,
        use_llm: bool = True,
    ) -> list[dict[str, str]]:
        """At most one memory for one playback session (S4-C).

        The session, not the track, is the unit: a hundred plays that all point
        the same way are one preference, and emitting a memory per track would
        bury the journal in duplicates of the same fact.

        The candidate is *returned*, not stored.  ``MemorySource`` has no
        ``playback`` member yet and writing these as ``chat`` would mislabel the
        provenance this module exists to keep honest, so persistence waits for a
        write-back that can say ``playback``.  Nothing is invented along the way:
        the pure reading comes from the plays that were actually fetched, and the
        model's reading is validated before it is accepted.

        Args:
            session_id: The session the plays belong to (for the log line).
            played: Track dicts as the playback history returns them — at least
                ``artist``, optionally ``name``/``genre``.
            use_llm: ``False`` forces the deterministic reading (the pure path).

        Returns:
            ``[]``, or one ``{"type", "content", "source": "playback"}`` dict.
        """
        if not played:
            return []
        insight: dict[str, str] | None
        if use_llm and self.llm is not None:
            insight = await extract_playback_insight(self.llm, played)
        else:
            insight = playback_memory(played)
        if insight is None:
            logger.debug("No playback insight for session %s", session_id)
            return []
        return [insight]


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
    cleaned = (raw or "").strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if len(lines) >= 2:
            cleaned = "\n".join(lines[1:])
        if cleaned.rstrip().endswith("```"):
            cleaned = cleaned.rstrip()[:-3]
    try:
        memories = json.loads(cleaned.strip())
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


# ── Playback-session insight (S4-C) ──────────────────────────────────────────
#
# The chat extractor reads a turn; this reads a *session*.  "Nine of eleven plays
# were the same artist" is something the row of plays says on its own, so the
# deterministic reading is the default and the model is an optional second
# opinion — a playback session should never need an LLM call to produce nothing.

#: A session needs at least this many plays before a preference is a claim worth
#: making: two tracks are a mood, three is a pattern.
_PLAYBACK_MIN_PLAYS = 3

#: And one artist (or genre) must carry at least this share of them.  Below it the
#: session was varied, and "varied" is not a preference to remember.
_PLAYBACK_SHARE = 0.6

#: The model's sentence is a memory, not an essay; anything longer is a summary.
_PLAYBACK_MAX_CHARS = 240

_PLAYBACK_SYSTEM_PROMPT = (
    "You read one listening session and state, in one sentence, what it says "
    "about the listener's taste. Return ONLY JSON: "
    '{"type": "preference" | "behavioral_pattern" | "observation", "content": "..."} '
    "or null when the session says nothing in particular. "
    "Rules:\n"
    "- One sentence, at most 240 characters, about the listener — not a track list.\n"
    "- Only what the plays support; never invent a reason or a feeling.\n"
    "- Prefer the specific over the vague: name the artist or genre that dominated."
)


def playback_summary(played: Sequence[Mapping[str, Any]], limit: int = 40) -> str:
    """The session as lines of ``artist — track (genre)``, capped for a prompt."""
    lines: list[str] = []
    for entry in played[:limit]:
        artist = str(entry.get("artist") or "").strip()
        if not artist:
            continue
        track = str(entry.get("name") or entry.get("track") or "").strip()
        genre = str(entry.get("genre") or "").strip()
        line = artist + (" — " + track if track else "")
        if genre:
            line += " (" + genre + ")"
        lines.append(line)
    return "\n".join(lines)


def _dominant(
    played: Sequence[Mapping[str, Any]], key: str
) -> tuple[str, int, int] | None:
    """The most common value of *key*, its count and the session's total.

    Case-insensitive counting with the first spelling kept: ``Radiohead`` and
    ``radiohead`` are one artist, and the reader should see the name as it was
    written.  Entries without the key are not plays for this purpose.
    """
    counts: dict[str, int] = {}
    names: dict[str, str] = {}
    total = 0
    for entry in played:
        value = str(entry.get(key) or "").strip()
        if not value:
            continue
        total += 1
        folded = value.casefold()
        counts[folded] = counts.get(folded, 0) + 1
        names.setdefault(folded, value)
    if not counts:
        return None
    top = max(counts, key=lambda folded: (counts[folded], folded))
    return names[top], counts[top], total


def playback_memory(played: Sequence[Mapping[str, Any]]) -> dict[str, str] | None:
    """One durable statement about a session, read from the plays alone.

    Deterministic and pure — no client, no clock, no database — so a test can
    assert it exactly, and the LLM path has something honest to fall back to.

    The artist is checked before the genre because an artist is the more specific
    claim: ``Beach House`` says more than ``dream pop``, and the two usually fire
    together on the same session.
    """
    artist = _dominant(played, "artist")
    if artist is not None:
        name, count, total = artist
        if (
            total >= _PLAYBACK_MIN_PLAYS
            and count >= _PLAYBACK_MIN_PLAYS
            and count / total >= _PLAYBACK_SHARE
        ):
            times = "once" if count == 1 else f"{count} times"
            return {
                "type": "preference",
                "content": f"Listened to {name} {times} in one session ({count} of {total} plays)",
                "source": "playback",
            }

    genre = _dominant(played, "genre")
    if genre is not None:
        name, count, total = genre
        if (
            total >= _PLAYBACK_MIN_PLAYS
            and count >= _PLAYBACK_MIN_PLAYS
            and count / total >= _PLAYBACK_SHARE
        ):
            return {
                "type": "behavioral_pattern",
                "content": (
                    f"A whole session stayed in {name} ({count} of {total} plays)"
                ),
                "source": "playback",
            }
    return None


def parse_playback_insight(raw: str) -> dict[str, str] | None:
    """The one valid insight in a model response, or ``None``.

    A response that is not a JSON object, names a type this system does not store,
    carries no sentence, or runs past the cap is not a memory — it is discarded
    rather than trimmed into one.
    """
    try:
        value = json.loads(raw.strip())
    except json.JSONDecodeError, AttributeError:
        logger.warning("Playback extractor received unusable JSON: %.200s", raw)
        return None
    if not isinstance(value, dict):
        return None
    mem_type = str(value.get("type") or "").strip()
    content = str(value.get("content") or "").strip()
    if mem_type not in _VALID_MEMORY_TYPES or not content:
        return None
    if len(content) > _PLAYBACK_MAX_CHARS:
        return None
    return {"type": mem_type, "content": content, "source": "playback"}


async def extract_playback_insight(
    llm: Any, played: Sequence[Mapping[str, Any]]
) -> dict[str, str] | None:
    """Ask the model what a session says; fall back to the deterministic reading.

    The LLM path stays behind the caller's client — a fake client with an
    ``invoke`` coroutine is all a test needs — and a failure or an unusable answer
    degrades to :func:`playback_memory` rather than losing the insight.
    """
    summary = playback_summary(played)
    if not summary:
        return None
    try:
        raw = await llm.invoke(
            _PLAYBACK_SYSTEM_PROMPT,
            [{"role": "user", "content": summary}],
            max_tokens=256,
            temperature=0.1,
        )
    except Exception:  # noqa: BLE001 — the deterministic reading still stands
        logger.exception("Playback insight LLM call failed")
        return playback_memory(played)
    return parse_playback_insight(raw) or playback_memory(played)
