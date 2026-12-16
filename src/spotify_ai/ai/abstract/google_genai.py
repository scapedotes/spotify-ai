"""Google Gen AI SDK implementation of the LLM abstraction layer (Vertex AI).

Uses the modern ``google-genai`` SDK rather than the deprecated
``vertexai.generative_models`` package.  The Gen AI SDK is the only supported
path for Gemini 3.x thinking models, where a large share of the output budget
is consumed by reasoning tokens before any text is emitted.
"""

import logging
from collections.abc import AsyncGenerator
from typing import Any, Dict, List

from spotify_ai.ai.abstract.interfaces import (
    LLMClient,
    LLMConfig,
    LLMResponse,
    ToolCall,
)

logger = logging.getLogger(__name__)

# Thinking models spend output budget on reasoning tokens.  A small
# ``max_output_tokens`` (say 20) can be consumed entirely by thinking, which
# returns a candidate with no text parts at all.  Floor every request so short
# answers still come back.
_THINKING_TOKEN_FLOOR = 1024


class GoogleGenAIConfig(LLMConfig):
    """Configuration for the Google Gen AI SDK on Vertex AI."""

    def __init__(
        self,
        project_id: str,
        location: str = "global",
        model_id: str = "gemini-3.7-flash",
    ):
        self.project_id = project_id
        self.location = location
        self.model_id = model_id

    def get_config(self) -> Dict[str, Any]:
        """Return the configuration dictionary for the Google Gen AI client."""
        return {
            "project_id": self.project_id,
            "location": self.location,
            "model_id": self.model_id,
        }


class GoogleGenAIClient(LLMClient):
    """Vertex AI client backed by the ``google-genai`` SDK."""

    def __init__(self, config: Dict[str, Any]):
        try:
            from google import genai
            from google.genai import types
        except ModuleNotFoundError as exc:
            msg = (
                "google-genai is not installed. Install it with: "
                "pip install 'google-genai>=2.0'"
            )
            raise RuntimeError(msg) from exc

        self._genai = genai
        self._types = types
        self._project_id = config.get("project_id", "")
        self._location = config.get("location", "global")
        self._model_id = config.get("model_id", "gemini-3.7-flash")
        self._client = genai.Client(
            vertexai=True,
            project=self._project_id or None,
            location=self._location or "global",
        )

    # ── Internal helpers ────────────────────────────────────────────────────

    #: Roles the Gen AI ``contents`` array accepts.  Anything else — a retrieved
    #: context entry, a tool transcript — must be folded into the system
    #: instruction: Gemini rejects the whole request with
    #: "Please use a valid role: user, model." otherwise, which surfaces to the
    #: user as a chat that answers every question with an error message.
    _CHAT_ROLES = frozenset({"user", "model"})

    @classmethod
    def _split_context(
        cls, messages: List[Dict[str, Any]]
    ) -> tuple[List[str], List[Dict[str, Any]]]:
        """Separate system entries from chat turns and normalise the roles.

        Returns ``(system_texts, chat_messages)``: retrieved context becomes
        system-instruction text, and every remaining message carries a role the
        API accepts (``assistant`` → ``model``).
        """
        system_texts: List[str] = []
        chat: List[Dict[str, Any]] = []
        for msg in messages:
            role = str(msg.get("role", "user")).lower()
            if role == "system":
                text = msg.get("content", "")
                if text:
                    system_texts.append(text if isinstance(text, str) else str(text))
                continue
            if role == "assistant":
                role = "model"
            elif role not in cls._CHAT_ROLES:
                logger.warning(
                    "Folding unsupported message role %r into a user turn", role
                )
                role = "user"
            chat.append({**msg, "role": role})
        return system_texts, chat

    @classmethod
    def _system_instruction(cls, system_prompt: str, system_texts: List[str]) -> str:
        """Join the caller's prompt with any context that arrived as messages."""
        parts = [system_prompt, *system_texts]
        return "\n\n".join(part for part in parts if part)

    @staticmethod
    def _to_contents(messages: List[Dict[str, Any]]) -> List[Any]:
        """Convert chat messages to Gen AI ``contents`` entries."""
        contents: List[Any] = []
        for msg in messages:
            role = msg.get("role", "user")
            if role == "assistant":
                role = "model"
            text = msg.get("content", "")
            if not isinstance(text, str):
                text = str(text)
            contents.append({"role": role, "parts": [{"text": text}]})
        return contents

    def _build_config(
        self,
        system_prompt: str,
        max_tokens: int,
        tools: List[Dict[str, Any]] | None,
        **kwargs: Any,
    ) -> Any:
        """Build a ``GenerateContentConfig`` honouring the thinking-token floor."""
        types = self._types
        options: Dict[str, Any] = {
            "temperature": kwargs.get("temperature", 0.7),
            "top_p": kwargs.get("top_p", 0.95),
            "max_output_tokens": max(max_tokens, _THINKING_TOKEN_FLOOR),
        }
        if system_prompt:
            options["system_instruction"] = system_prompt
        if tools:
            declarations = []
            for tool in tools:
                schema = tool.get("parameters") or tool.get("input_schema") or {}
                declarations.append(
                    types.FunctionDeclaration(
                        name=tool["name"],
                        description=tool.get("description", ""),
                        parameters_json_schema=schema,
                    )
                )
            options["tools"] = [types.Tool(function_declarations=declarations)]
        return types.GenerateContentConfig(**options)

    @staticmethod
    def _usage_dict(response: Any) -> Dict[str, Any]:
        """Return normalized provider usage from a GenerateContent response."""
        metadata = getattr(response, "usage_metadata", None)
        if metadata is None:
            return {}
        return {
            "prompt_tokens": getattr(metadata, "prompt_token_count", 0) or 0,
            "completion_tokens": getattr(metadata, "candidates_token_count", 0) or 0,
            "total_tokens": getattr(metadata, "total_token_count", 0) or 0,
        }

    @staticmethod
    def _extract_text(response: Any) -> str:
        """Return all text parts of a response, ignoring thinking-only parts."""
        parts: List[str] = []
        for candidate in getattr(response, "candidates", None) or []:
            content = getattr(candidate, "content", None)
            for part in getattr(content, "parts", None) or []:
                text = getattr(part, "text", None)
                if text and not getattr(part, "thought", False):
                    parts.append(text)
        if parts:
            return "".join(parts).strip()
        # Fall back to the SDK convenience accessor when available.
        try:
            return (response.text or "").strip()
        except Exception:  # noqa: BLE001 — SDK raises when no text part exists
            return ""

    # ── Public API ──────────────────────────────────────────────────────────

    async def invoke(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> str:
        """Send a prompt to Vertex AI and return the concatenated text response."""
        self.last_usage = None
        system_texts, chat = self._split_context(messages)
        contents = self._to_contents(chat)
        instruction = self._system_instruction(system_prompt, system_texts)
        budget = max(max_tokens, _THINKING_TOKEN_FLOOR)
        for attempt in range(2):
            response = await self._client.aio.models.generate_content(
                model=self._model_id,
                contents=contents,
                config=self._build_config(instruction, budget, None, **kwargs),
            )
            usage = self._usage_dict(response)
            if usage:
                self.last_usage = usage
            text = self._extract_text(response)
            if text:
                return text
            # Empty text: the thinking budget swallowed the answer — retry once
            # with double the allowance before giving up.
            logger.warning(
                "Google Gen AI returned no text (attempt %d, budget %d) — retrying.",
                attempt + 1,
                budget,
            )
            budget *= 2
        return ""

    async def invoke_with_tools(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> LLMResponse:
        """Send a prompt with tool definitions and return a parsed response."""
        system_texts, chat = self._split_context(messages)
        contents = self._to_contents(chat)
        instruction = self._system_instruction(system_prompt, system_texts)
        response = await self._client.aio.models.generate_content(
            model=self._model_id,
            contents=contents,
            config=self._build_config(instruction, max_tokens, tools, **kwargs),
        )

        tool_calls: List[ToolCall] = []
        for index, call in enumerate(getattr(response, "function_calls", None) or []):
            name = getattr(call, "name", "") or ""
            tool_calls.append(
                ToolCall(
                    # Positional id: two calls to the same function in one
                    # response must not collide, or a replayed transcript
                    # cannot tell their results apart.
                    id=f"{name}-{index}",
                    name=name,
                    input=dict(getattr(call, "args", None) or {}),
                )
            )

        usage = self._usage_dict(response)

        stop_reason = None
        candidates = getattr(response, "candidates", None) or []
        if candidates:
            finish = getattr(candidates[0], "finish_reason", None)
            stop_reason = getattr(finish, "name", None) or (
                str(finish) if finish is not None else None
            )

        return LLMResponse(
            text=self._extract_text(response),
            tool_calls=tool_calls,
            stop_reason=stop_reason,
            usage=usage,
        )

    async def stream(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> AsyncGenerator[str, None]:
        """Stream a Vertex AI response, yielding text chunks incrementally."""
        self.last_usage = None
        system_texts, chat = self._split_context(messages)
        contents = self._to_contents(chat)
        instruction = self._system_instruction(system_prompt, system_texts)
        stream = await self._client.aio.models.generate_content_stream(
            model=self._model_id,
            contents=contents,
            config=self._build_config(instruction, max_tokens, None, **kwargs),
        )
        async for chunk in stream:
            usage = self._usage_dict(chunk)
            if usage:
                self.last_usage = usage
            text = self._extract_text(chunk)
            if text:
                yield text

    async def health_check(self) -> bool:
        """Check that the Vertex AI model answers a trivial prompt."""
        try:
            response = await self._client.aio.models.generate_content(
                model=self._model_id,
                contents=[{"role": "user", "parts": [{"text": "ping"}]}],
                config=self._build_config("", 16, None),
            )
            return bool(self._extract_text(response))
        except Exception as exc:  # noqa: BLE001 — health checks never raise
            logger.warning("Google Gen AI health check failed: %s", exc)
            return False
