"""Conversation history manager for the AI chat system.

Provides an in-memory session store that maintains a list of (question, answer)
turns per session.  This is designed as an initial implementation; a persistent
DB-backed store should replace it for production use.
"""

from collections import defaultdict
from typing import Any


class ConversationManager:
    """In-memory conversation history per session.

    Each session stores a chronological list of message dicts compatible with
    the Anthropic Messages API format::

        {"role": "user", "content": "..."}
        {"role": "assistant", "content": "..."}

    Usage::

        manager = ConversationManager()
        manager.add_turn("session-1", "What is my top artist?", "Your top artist is ...")
        context = manager.get_context("session-1", n_last=5)
    """

    def __init__(self) -> None:
        self._sessions: dict[str, list[dict[str, Any]]] = defaultdict(list)

    def get_context(
        self,
        session_id: str,
        n_last: int = 10,
    ) -> list[dict[str, Any]]:
        """Return the last *n_last* turns for a session.

        Args:
            session_id: Unique session identifier.
            n_last: Maximum number of recent message pairs to include.
                Pass ``0`` or a negative value to return the full history.

        Returns:
            A list of ``{"role": …, "content": …}`` dicts suitable for
            inclusion in the LLM ``messages`` array.  Returns an empty list
            when the session has no history.
        """
        history = self._sessions.get(session_id, [])
        if n_last <= 0:
            return list(history)
        return history[-n_last * 2 :]  # each turn = 2 messages

    def add_turn(self, session_id: str, question: str, answer: str) -> None:
        """Record a user question and the assistant answer for a session.

        Args:
            session_id: Unique session identifier.
            question: The user's natural-language question.
            answer: The assistant's response text.
        """
        self._sessions[session_id].append({"role": "user", "content": question})
        self._sessions[session_id].append({"role": "assistant", "content": answer})

    def get_history(
        self,
        session_id: str,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Return conversation history as an ordered list of turn summaries.

        Each entry contains the question and answer for a single turn::

            {"question": "…", "answer": "…", "turn": 1}

        Args:
            session_id: Unique session identifier.
            limit: Maximum number of turns to return.

        Returns:
            A list of turn dicts, oldest first, up to *limit* entries.
        """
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
        """Remove all history for a session.

        Args:
            session_id: Unique session identifier.
        """
        self._sessions.pop(session_id, None)

    @property
    def active_sessions(self) -> list[str]:
        """Return a list of session IDs that have stored history."""
        return list(self._sessions.keys())
