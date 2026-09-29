"""Handler base protocol, result types, and intent definitions for the agentic tool framework."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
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
