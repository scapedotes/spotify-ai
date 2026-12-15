"""Handler base protocol, result types, and intent definitions for the agentic tool framework."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class Intent(StrEnum):
    """Known intent types for user query classification."""

    QUERY_DB = "query_db"
    RECOMMEND = "recommend"
    SEARCH_ARTIST = "search_artist"
    SEARCH_WEB = "search_web"
    SEARCH_LYRICS = "search_lyrics"
    NOSTALGIA = "nostalgia"
    GAP_ANALYSIS = "gap_analysis"
    STORE_MEMORY = "store_memory"
    RECALL_MEMORY = "recall_memory"
    AGENTIC_RECOMMEND = "agentic_recommend"
    DISCOVER = "discover"
    QUEUE_CURATE = "queue_curate"
    TASTE = "taste"
    #: S3 · a transport command aimed at the owner's Spotify Connect device
    #: ("pause", "next", "turn it up").  Distinct from QUEUE_CURATE, which
    #: *chooses* tracks; this one acts on what is already playing.
    PLAYBACK_CONTROL = "playback_control"
    #: S3 · write a curated playlist back to Spotify (the tool
    #: ``create_spotify_playlist``).  Distinct from AGENTIC_RECOMMEND, which
    #: answers with a list of tracks and writes nothing.
    CREATE_PLAYLIST = "create_playlist"
    UNKNOWN = "unknown"


@dataclass
class IntentResult:
    """Result of intent classification."""

    intent: Intent
    confidence: float
    params: dict[str, Any]


@dataclass
class HandlerResult:
    """Result from a tool handler execution.

    The handler executes its tool logic and returns the raw output,
    which the Router then passes to the LLM for natural language generation.

    When *answer* is set, ``Router.generate_response`` returns it directly
    without an additional LLM call — the handler already produced a final
    NL answer (e.g. ``SQLQueryHandler`` interprets results inline).
    """

    intent: Intent
    context: dict[str, Any]
    sql: str | None = None
    answer: str | None = None
    tool_calls: list[dict[str, Any]] | None = None
    memory_entries: list[dict[str, Any]] | None = None
    #: A structured artifact the chat renders as UI rather than prose (S3).
    #: ``{"type": "playlist", ...card...}`` or ``{"type": "player", ...}``; the
    #: stream reads it *after* the handler and *before* the text event, and the
    #: browser ignores a type it does not know — so a new artifact can ship
    #: without a matching client, and a client can ship ahead of the server.
    artifact: dict[str, Any] | None = None
    #: Additional structured artifacts emitted during a multi-tool agent turn.
    extra_artifacts: list[dict[str, Any]] = field(default_factory=list)


class HandlerBase(ABC):
    """Abstract base for all tool handlers.

    Each handler receives an LLMClient for any LLM calls it needs
    during execution (e.g., re-ranking, text generation).

    Args:
        llm: The LLM client for this handler.
    """

    def __init__(
        self, llm: Any
    ) -> None:  # typed as Any to avoid circular import at base level
        self.llm = llm

    @abstractmethod
    async def execute(self, params: dict[str, Any]) -> HandlerResult:
        """Execute the handler's tool logic and return results.

        Args:
            params: Parameters extracted by the intent classifier,
                specific to each handler.

        Returns:
            A HandlerResult with the execution output.
        """
