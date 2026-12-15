"""Conversation history manager for the AI chat system with PostgreSQL persistence.

Provides an in-memory session cache that maintains a list of (question, answer)
turns per session, backed by PostgreSQL `chat_sessions` and `chat_messages` tables.
Gracefully degrades to purely in-memory storage if PostgreSQL is offline or unreachable.
"""

from collections import defaultdict
import logging
import math
import re
import time
from typing import Any, Callable, Optional

from sqlalchemy import select
from sqlalchemy.exc import DBAPIError, OperationalError

from spotify_ai.db.models import ChatMessage

logger = logging.getLogger(__name__)

# How many turns (user+assistant pairs) to pull from the DB on a cold load.
# The returned window is still sliced by *n_last*; the extra rows populate the
# in-memory cache so compaction can summarise the real thread instead of only
# the slice the caller happened to ask for.
DEFAULT_LOAD_TURNS = 60

SUMMARY_ASSISTANT_ACK = "Understood — I have the context from our earlier turns."

_NUMBER_RE = re.compile(r"(?<![\w])[+-]?\d[\d,]*(?:\.\d+)?%?(?![\w])")
_QUOTED_RE = re.compile(r'"([^"\n]{2,80})"|“([^”\n]{2,80})”|`([^`\n]{2,80})`')
_PROPER_RE = re.compile(r"\b[A-Z][A-Za-z0-9'’&-]*(?:\s+[A-Z][A-Za-z0-9'’&-]*)+\b")
_UNDERSCORE_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]+\b")
_DECISION_RE = re.compile(
    r"\b(?:decid\w*|chose|choose|prefer\w*|switch\w*|keep|kept|add\w*|remove\w*|"
    r"drop\w*|avoid\w*|plan\w*|goal|set\w*|using|use|want\w*|like\w*|dislike\w*|"
    r"playlist\w*|theme|recommend\w*|compare\w*|favorite|top)\b",
    re.IGNORECASE,
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")

# Common sentence-initial words that are capitalised but are not entities.
_STOP_ENTITY_WORDS = {
    "The",
    "Your",
    "You",
    "This",
    "That",
    "These",
    "Those",
    "And",
    "But",
    "For",
    "From",
    "With",
    "Here",
    "There",
    "What",
    "When",
    "Where",
    "Which",
    "Who",
    "How",
    "Why",
    "Yes",
    "No",
    "Based",
    "Sure",
    "Okay",
    "Ok",
    "I",
    "A",
    "An",
    "In",
    "On",
    "At",
    "To",
    "Of",
    "It",
    "If",
    "My",
    "Our",
    "Their",
    "Is",
    "Are",
    "Was",
    "Were",
    "Do",
    "Did",
    "Does",
    "Can",
    "Could",
    "Would",
    "Should",
    "Will",
    "Have",
    "Has",
    "Had",
}


def _clean_text(value: Any) -> str:
    """Collapse whitespace and newlines into a single line of text."""
    return " ".join(str(value or "").split())


def _truncate_text(text: str, max_chars: int) -> str:
    """Trim *text* to *max_chars* at a word boundary where possible."""
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    if max_chars <= 1:
        return "…"[:max_chars]
    cut = text[: max_chars - 1]
    space = cut.rfind(" ")
    if space > max_chars * 0.6:
        cut = cut[:space]
    return cut.rstrip(" ,;:-") + "…"


def _extract_entities(text: str) -> list[str]:
    """Return ordered, de-duplicated key entities (numbers, names, quoted text)."""
    found: list[tuple[int, str]] = []
    raw = str(text or "")

    for match in _QUOTED_RE.finditer(raw):
        value = next((g for g in match.groups() if g), None)
        if value:
            found.append((match.start(), _clean_text(value).strip(" .,;:!?")))

    for match in _UNDERSCORE_RE.finditer(raw):
        found.append((match.start(), match.group(0).strip("_")))

    for match in _PROPER_RE.finditer(raw):
        words = match.group(0).split()
        if words[0] in _STOP_ENTITY_WORDS and len(words) == 1:
            continue
        if words[0] in _STOP_ENTITY_WORDS:
            words = words[1:]
        if words:
            found.append((match.start(), " ".join(words)))

    for match in _NUMBER_RE.finditer(raw):
        found.append((match.start(), match.group(0)))

    found.sort(key=lambda item: item[0])
    seen: set[str] = set()
    entities: list[str] = []
    for _, value in found:
        value = value.strip(" .,;:!?")
        key = value.lower()
        if not value or key in seen or len(value) > 80:
            continue
        seen.add(key)
        entities.append(value)
    return entities


def _key_answer(text: Any, max_chars: int) -> str:
    """Keep the answer sentences that carry entities/decisions, bounded by *max_chars*."""
    clean = _clean_text(text)
    if len(clean) <= max_chars:
        return clean
    sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(clean) if s.strip()]
    if not sentences:
        return _truncate_text(clean, max_chars)

    scored: list[tuple[int, int]] = []
    for idx, sentence in enumerate(sentences):
        score = len(_extract_entities(sentence)) * 2
        score += len(_DECISION_RE.findall(sentence)) * 2
        if idx == 0:
            score += 3
        scored.append((score, idx))
    scored.sort(key=lambda item: (-item[0], item[1]))

    chosen: list[int] = []
    used = 0
    for _, idx in scored:
        sentence = sentences[idx]
        extra = len(sentence) + (1 if chosen else 0)
        if chosen and used + extra > max_chars:
            continue
        if not chosen and len(sentence) > max_chars:
            return _truncate_text(sentence, max_chars)
        chosen.append(idx)
        used += extra
        if used >= max_chars * 0.9:
            break
    if not chosen:
        return _truncate_text(clean, max_chars)
    chosen.sort()
    return _truncate_text(" ".join(sentences[i] for i in chosen), max_chars)


def _group_turns(history: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Group a message list into turns, tolerating odd/stray message counts.

    A ``user`` message starts a new turn; any other role joins the current turn
    (or forms its own turn when it arrives first). Concatenating the groups
    always reproduces *history* in order.
    """
    groups: list[list[dict[str, Any]]] = []
    for message in history:
        role = str(message.get("role", ""))
        if role == "user" or not groups:
            groups.append([message])
        else:
            groups[-1].append(message)
    return groups


class ConversationManager:
    """Conversation history per session with PostgreSQL persistence and in-memory fallback.

    Each session stores a chronological list of message dicts compatible with
    the Anthropic Messages API format:

        {"role": "user", "content": "..."}
        {"role": "assistant", "content": "..."}

    Usage (synchronous / in-memory):

        manager = ConversationManager()
        manager.add_turn("session-1", "What is my top artist?", "Your top artist is ...")
        context = manager.get_context("session-1", n_last=5)

    Usage (async / persistent with DB fallback):

        manager = ConversationManager()
        await manager.add_turn_async("session-1", "What is my top artist?", "Your top artist is ...")
        context = await manager.get_context_async("session-1", n_last=5)
    """

    def __init__(
        self,
        session_factory: Optional[Callable[[], Any]] = None,
        enable_persistence: bool = True,
    ) -> None:
        self._sessions: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self._session_factory = session_factory
        self._enable_persistence = enable_persistence
        # Rolling-summary store. In-memory today; if the app later persists
        # summaries in PostgreSQL it can swap these two methods for DB calls
        # without touching compaction logic.
        self._summaries: dict[str, dict[str, Any]] = {}

    def _get_session_factory(self) -> Callable[[], Any]:
        """Lazy load async_session_factory from spotify_ai.db.session."""
        if self._session_factory is not None:
            return self._session_factory
        from spotify_ai.db.session import async_session_factory

        return async_session_factory

    # -----------------------------------------------------------------------
    # Rolling-summary storage hooks (durable-ready, DB-free implementation)
    # -----------------------------------------------------------------------

    def store_summary(
        self,
        session_id: str,
        summary: str,
        *,
        up_to_turn: Optional[int] = None,
        total_turns: Optional[int] = None,
    ) -> None:
        """Store the latest rolling summary for *session_id* in memory."""
        text = str(summary or "")
        if not text:
            return
        self._summaries[session_id] = {
            "session_id": session_id,
            "summary": text,
            "up_to_turn": up_to_turn,
            "total_turns": total_turns,
            "updated_at": time.time(),
        }

    def get_summary(self, session_id: str) -> Optional[dict[str, Any]]:
        """Return a copy of the stored rolling summary, or ``None``."""
        record = self._summaries.get(session_id)
        if record is None:
            return None
        return dict(record)

    async def store_summary_async(
        self,
        session_id: str,
        summary: str,
        *,
        up_to_turn: Optional[int] = None,
        total_turns: Optional[int] = None,
    ) -> None:
        """Async wrapper around :meth:`store_summary` (DB-free for now)."""
        self.store_summary(
            session_id, summary, up_to_turn=up_to_turn, total_turns=total_turns
        )

    async def get_summary_async(self, session_id: str) -> Optional[dict[str, Any]]:
        """Async wrapper around :meth:`get_summary` (DB-free for now)."""
        return self.get_summary(session_id)

    # -----------------------------------------------------------------------
    # Compaction helpers
    # -----------------------------------------------------------------------

    @staticmethod
    def _summary_turn_number(index: int) -> int:
        return index + 1

    def _build_summary(
        self,
        older_groups: list[list[dict[str, Any]]],
        older_turn_numbers: list[int],
        max_chars: int,
    ) -> tuple[str, list[str]]:
        """Build an entity-preserving rolling summary for the older turns.

        Returns ``(summary_text, all_entities)``. The summary keeps per-turn
        lines with condensed questions and the entity-bearing answer sentences;
        when the character budget is tight the oldest lines are folded into an
        aggregated entity rollup so numbers/artist/track names/decisions are
        not silently lost.
        """
        max_chars = max(120, max_chars)
        header = f"[Rolling summary of {len(older_groups)} earlier turns]"
        all_entities: list[str] = []
        seen_entities: set[str] = set()
        lines: list[tuple[str, list[str]]] = []

        for position, group in enumerate(older_groups):
            turn_no = (
                older_turn_numbers[position]
                if position < len(older_turn_numbers)
                else self._summary_turn_number(position)
            )
            user_text = " ".join(
                _clean_text(m.get("content", ""))
                for m in group
                if str(m.get("role", "")) == "user"
            ).strip()
            assistant_text = " ".join(
                _clean_text(m.get("content", ""))
                for m in group
                if str(m.get("role", "")) != "user"
            ).strip()

            entities = _extract_entities(f"{user_text} {assistant_text}")
            for entity in entities:
                if entity.lower() not in seen_entities:
                    seen_entities.add(entity.lower())
                    all_entities.append(entity)

            line_entities: list[str] = []
            if user_text and assistant_text:
                q_part = _truncate_text(user_text, 110)
                a_part = _key_answer(assistant_text, 200)
                line = f"- T{turn_no}: Q: {q_part} | A: {a_part}"
            elif user_text:
                line = f"- T{turn_no}: Q: {_truncate_text(user_text, 180)}"
            else:
                line = f"- T{turn_no}: A: {_key_answer(assistant_text, 220)}"

            missing = [
                e for e in entities if e.lower() not in line.lower() and len(e) <= 40
            ]
            if missing and len(line) + 24 < 280:
                line_entities = missing[:6]
                line += f" [keys: {', '.join(line_entities)}]"
            lines.append((line, entities))

        def rollup_text(extra_entities: list[str]) -> str:
            merged: list[str] = []
            seen: set[str] = set()
            for entity in all_entities + extra_entities:
                key = entity.lower()
                if key in seen or len(entity) > 48:
                    continue
                seen.add(key)
                merged.append(entity)
            if not merged:
                return ""
            body = ", ".join(merged[:40])
            return "Key entities from earlier turns: " + _truncate_text(body, 900)

        kept_lines = list(lines)
        dropped_entities: list[str] = []
        dropped_lines: list[str] = []
        max_lines = 30
        if len(kept_lines) > max_lines:
            overflow = kept_lines[:-max_lines]
            kept_lines = kept_lines[-max_lines:]
            dropped_lines.extend(line for line, _ in overflow)
            dropped_entities.extend(e for _, ents in overflow for e in ents)

        def assemble() -> str:
            extra = list(dropped_entities)
            for line in dropped_lines[-6:]:
                extra.extend(_extract_entities(line))
            rollup = rollup_text(extra)
            parts = [header, *[line for line, _ in kept_lines]]
            if rollup:
                parts.append(rollup)
            return "\n".join(parts)

        summary = assemble()
        # Drop oldest lines (recording their entities) until the budget fits.
        while len(summary) > max_chars and kept_lines:
            dropped_line, dropped_ents = kept_lines.pop(0)
            dropped_lines.append(dropped_line)
            dropped_entities.extend(dropped_ents)
            summary = assemble()
        if len(summary) > max_chars:
            summary = _truncate_text(summary, max_chars)
        return summary, all_entities

    @staticmethod
    def _flatten_groups(groups: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
        return [dict(message) for group in groups for message in group]

    @staticmethod
    def _chars(messages: list[dict[str, Any]]) -> int:
        return sum(len(str(m.get("content", ""))) for m in messages)

    # -----------------------------------------------------------------------
    # Synchronous API (preserves full backwards compatibility)
    # -----------------------------------------------------------------------

    def get_context(
        self,
        session_id: str,
        n_last: int = 10,
    ) -> list[dict[str, Any]]:
        """Return the last *n_last* turns for a session from in-memory cache."""
        history = self._sessions.get(session_id, [])
        if n_last <= 0:
            return list(history)
        return history[-n_last * 2 :]  # each turn = 2 messages

    def get_compacted_context(
        self,
        session_id: str,
        *,
        keep_recent_turns: int = 8,
        max_chars: int = 24000,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Return a token-safe sliding context window with automatic rolling summary.

        When a conversation exceeds *keep_recent_turns* or *max_chars*, older turns
        are compressed into an entity-preserving rolling-summary pair at the head
        of the window so 20+ turn threads never crash on token limits while
        preserving key entities (numbers, artist/track names, decisions).
        """
        history = [dict(m) for m in self._sessions.get(session_id, [])]
        groups = _group_turns(history)
        total_turns = len(groups)
        total_chars = self._chars(history)
        keep_recent = max(1, int(keep_recent_turns))
        summary_budget = min(4000, max(200, max_chars // 5))

        recent_groups = groups[-keep_recent:]
        older_groups = groups[:-keep_recent]
        older_turn_numbers = list(range(1, len(older_groups) + 1))

        compacted = False
        summary_pair: list[dict[str, Any]] = []
        summary_text = ""

        if len(groups) > keep_recent or total_chars > max_chars:
            compacted = True
            # If the kept recent turns alone blow the budget, move the oldest
            # kept turns into the summarised prefix until it fits.
            while True:
                summary_text, _ = self._build_summary(
                    older_groups, older_turn_numbers, summary_budget
                )
                summary_pair = []
                if older_groups:
                    summary_pair = [
                        {"role": "user", "content": summary_text},
                        {
                            "role": "assistant",
                            "content": SUMMARY_ASSISTANT_ACK,
                        },
                    ]
                candidate = summary_pair + self._flatten_groups(recent_groups)
                if self._chars(candidate) <= max_chars or len(recent_groups) <= 1:
                    break
                older_groups.append(recent_groups.pop(0))
                older_turn_numbers.append(len(older_groups))
            # Rebuild once more after the loop in case older_groups changed.
            if summary_pair:
                summary_text, _ = self._build_summary(
                    older_groups, older_turn_numbers, summary_budget
                )
                summary_pair[0]["content"] = summary_text
            result = summary_pair + self._flatten_groups(recent_groups)
        else:
            result = history

        # Final hard budget enforcement (shrink summary first, then longest msg).
        result = self._enforce_char_budget(result, max_chars)

        total_chars = self._chars(result)
        est_tokens = math.ceil(total_chars / 4) if total_chars else 0
        max_tokens = max(1024, max_chars // 4)
        usage = {
            "turns": total_turns,
            "window_messages": len(result),
            "window_turns": len(_group_turns(result)),
            "estimated_tokens": est_tokens,
            "max_tokens": max_tokens,
            "chars": total_chars,
            "pct": min(100, round((est_tokens / max_tokens) * 100)),
            "compacted": compacted,
            "summarized_turns": len(older_groups) if compacted else 0,
            "summary_present": bool(summary_pair),
        }

        if compacted and summary_pair:
            self.store_summary(
                session_id,
                str(summary_pair[0].get("content", "")),
                up_to_turn=len(older_groups),
                total_turns=total_turns,
            )

        return result, usage

    def _enforce_char_budget(
        self,
        result: list[dict[str, Any]],
        max_chars: int,
    ) -> list[dict[str, Any]]:
        """Trim message contents (oldest-first) until total chars <= *max_chars*."""
        total = self._chars(result)
        if total <= max_chars:
            return result
        guard = 0
        while total > max_chars and guard < len(result) * 4 + 8:
            guard += 1
            excess = total - max_chars
            # Prefer trimming the earliest message that can give up *excess*.
            target = -1
            for idx, message in enumerate(result):
                if len(str(message.get("content", ""))) > 1:
                    target = idx
                    break
            if target < 0:
                break
            content = str(result[target].get("content", ""))
            new_len = max(1, len(content) - excess - 1)
            trimmed = _truncate_text(content, new_len)
            if len(trimmed) >= len(content):
                # Could not shrink further; move to next message if possible.
                for idx in range(target + 1, len(result)):
                    if len(str(result[idx].get("content", ""))) > 1:
                        target = idx
                        content = str(result[target].get("content", ""))
                        trimmed = _truncate_text(
                            content, max(1, len(content) - excess - 1)
                        )
                        break
                else:
                    break
            result[target] = {**result[target], "content": trimmed}
            total = self._chars(result)
        return result

    def context_usage(self, session_id: str, max_chars: int = 24000) -> dict[str, Any]:
        """Return lightweight context-window usage stats for UI telemetry."""
        _, usage = self.get_compacted_context(session_id, max_chars=max_chars)
        return usage

    def add_turn(self, session_id: str, question: str, answer: str) -> None:
        """Record a user question and the assistant answer in memory."""
        self._sessions[session_id].append({"role": "user", "content": question})
        self._sessions[session_id].append({"role": "assistant", "content": answer})

    def get_history(
        self,
        session_id: str,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Return conversation history as ordered list of turn summaries from memory."""
        history = self._sessions.get(session_id, [])
        pairs: list[dict[str, Any]] = []
        for i in range(0, len(history), 2):
            if i + 1 >= len(history):
                break
            pairs.append(
                {
                    "question": history[i].get("content", ""),
                    "answer": history[i + 1].get("content", ""),
                    "turn": len(pairs) + 1,
                }
            )
            if len(pairs) >= limit:
                break
        return pairs

    def clear(self, session_id: str) -> None:
        """Remove in-memory history for a session."""
        self._sessions.pop(session_id, None)
        self._summaries.pop(session_id, None)

    @property
    def active_sessions(self) -> list[str]:
        """Return a list of session IDs that have stored in-memory history."""
        return list(self._sessions.keys())

    # -----------------------------------------------------------------------
    # Asynchronous Persistent API (PostgreSQL backed with graceful fallback)
    # -----------------------------------------------------------------------

    @staticmethod
    def _merge_history(
        db_messages: list[dict[str, Any]],
        memory_messages: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Merge DB rows with in-memory turns, de-duplicating and staying chronological.

        The DB holds the durable prefix; memory can hold local turns not yet
        persisted (or a stale slice of the same thread). Returns a single
        chronological list.
        """
        if not memory_messages:
            return list(db_messages)
        if not db_messages:
            return list(memory_messages)

        db = [{"role": m.get("role"), "content": m.get("content")} for m in db_messages]
        mem = [
            {"role": m.get("role"), "content": m.get("content")}
            for m in memory_messages
        ]

        # Memory fully contained in the DB (DB is newer and/or longer).
        if len(db) >= len(mem):
            for start in range(0, len(db) - len(mem) + 1):
                if db[start : start + len(mem)] == mem:
                    return db
        else:
            # DB fully contained in memory (memory has newer local turns).
            for start in range(0, len(mem) - len(db) + 1):
                if mem[start : start + len(db)] == db:
                    return mem

        # Overlap: DB tail equals a memory prefix -> append only the new memory tail.
        for k in range(min(len(db), len(mem)), 0, -1):
            if db[-k:] == mem[:k]:
                return db + mem[k:]

        # No detectable overlap: trust chronological append (DB older, memory newer).
        return db + mem

    async def get_context_async(
        self,
        session_id: str,
        n_last: int = 10,
        load_turns: int = DEFAULT_LOAD_TURNS,
    ) -> list[dict[str, Any]]:
        """Return context turns, merging PostgreSQL rows with the in-memory cache.

        Loads up to *load_turns* turns (at least *n_last*) from the DB and merges
        them with any in-memory turns instead of replacing the window, so long
        sessions keep their full thread for compaction. Returns the last *n_last*
        turns. If the database is unavailable, logs a warning and returns from
        in-memory.
        """
        if not self._enable_persistence:
            return self.get_context(session_id, n_last=n_last)

        memory = list(self._sessions.get(session_id, []))
        try:
            factory = self._get_session_factory()
            turns_to_load = (
                load_turns if load_turns and load_turns > 0 else DEFAULT_LOAD_TURNS
            )
            if n_last > 0:
                turns_to_load = max(turns_to_load, n_last)
            limit = turns_to_load * 2

            async with factory() as db:
                stmt = (
                    select(ChatMessage)
                    .where(ChatMessage.session_id == session_id)
                    .order_by(ChatMessage.id.desc())
                    .limit(limit)
                )
                result = await db.execute(stmt)
                rows = list(result.scalars().all())
                if rows:
                    # Rows are newest first; reverse for chronological order.
                    db_messages = [
                        {"role": r.role, "content": r.content} for r in reversed(rows)
                    ]
                    merged = self._merge_history(db_messages, memory)
                    max_msgs = turns_to_load * 2
                    if len(merged) > max_msgs:
                        merged = merged[-max_msgs:]
                    self._sessions[session_id] = merged
        except (OperationalError, DBAPIError, Exception) as exc:
            logger.warning(
                "Database unavailable for chat context retrieval for session %s (%s); "
                "degrading to in-memory store",
                session_id,
                exc,
            )

        return self.get_context(session_id, n_last=n_last)

    async def add_turn_async(
        self,
        session_id: str,
        question: str,
        answer: str,
        intent: Optional[str] = None,
        provider: Optional[str] = None,
        model: Optional[str] = None,
        tool_calls: Optional[list] = None,
        sources: Optional[list] = None,
    ) -> None:
        """Record turn in in-memory cache and persist to PostgreSQL.

        If PostgreSQL is offline or unreachable, degradation is automatic and
        the exception is caught and logged.
        """
        # Always update memory first (zero latency, zero-risk fallback)
        self.add_turn(session_id, question, answer)

        if not self._enable_persistence:
            return

        try:
            from spotify_ai.services.chat_store import ChatStore

            await ChatStore.ensure_session(session_id)
            await ChatStore.append_turn(
                session_id,
                question,
                answer,
                intent=intent,
                provider=provider,
                model=model,
                tool_calls=tool_calls or [],
                sources=sources or [],
            )
        except (OperationalError, DBAPIError, Exception) as exc:
            logger.warning(
                "Database unavailable for chat turn persistence for session %s (%s); "
                "degraded to in-memory store",
                session_id,
                exc,
            )

    async def get_history_async(
        self,
        session_id: str,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Return turn history from PostgreSQL, falling back to in-memory on error."""
        if self._enable_persistence:
            try:
                from spotify_ai.services.chat_store import ChatStore

                stored = await ChatStore.history(session_id, limit=limit)
                if stored:
                    return stored
            except (OperationalError, DBAPIError, Exception) as exc:
                logger.warning(
                    "Database unavailable for chat history retrieval for %s (%s); "
                    "falling back to in-memory",
                    session_id,
                    exc,
                )

        return self.get_history(session_id, limit=limit)

    async def clear_async(self, session_id: str) -> None:
        """Clear session in-memory and in PostgreSQL if available."""
        self.clear(session_id)
        if self._enable_persistence:
            try:
                from spotify_ai.services.chat_store import ChatStore

                await ChatStore.delete(session_id)
            except Exception as exc:
                logger.warning(
                    "Failed to delete chat session %s in DB: %s", session_id, exc
                )
