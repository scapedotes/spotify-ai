"""Abstract LLM interfaces for cloud-agnostic LLM operations."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, AsyncGenerator, Dict, List, Optional


@dataclass
class ToolCall:
    """A single tool-use block returned by the LLM."""

    id: str
    name: str
    input: Dict[str, Any]

    #: Provider round-trip payload.  Some providers (Gemini 3.x) reject a
    #: replayed tool call unless the model's own part comes back byte-for-byte —
    #: rebuilding it from ``name``/``input`` loses the signature they attach to
    #: it.  Replay this dict verbatim when feeding the call into the next turn;
    #: it is ``None`` for providers that do not need one.
    signature: Dict[str, Any] | None = None


@dataclass
class LLMResponse:
    """Parsed response from an LLM invocation, possibly including tool calls."""

    text: str
    tool_calls: List[ToolCall] = field(default_factory=list)
    stop_reason: Optional[str] = None
    usage: Dict[str, Any] = field(default_factory=dict)


class LLMClient(ABC):
    """Abstract base class for LLM clients across providers."""

    @abstractmethod
    def __init__(self, config: Dict[str, Any]) -> None:
        """Initialize the LLM client with configuration."""
        pass

    @abstractmethod
    async def invoke(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> str:
        """Send a prompt to the LLM and return the concatenated text response."""
        pass

    @abstractmethod
    async def invoke_with_tools(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> LLMResponse:
        """Send a prompt with tool definitions and return a parsed response."""
        pass

    @abstractmethod
    async def stream(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> AsyncGenerator[str, None]:
        """Stream a response from the LLM, yielding text chunks incrementally."""
        pass

    @abstractmethod
    async def health_check(self) -> bool:
        """Check if the LLM service is healthy."""
        pass


class LLMConfig(ABC):
    """Abstract base class for LLM configuration across providers."""

    @abstractmethod
    def get_config(self) -> Dict[str, Any]:
        """Return the configuration dictionary for the LLM client."""
        pass
