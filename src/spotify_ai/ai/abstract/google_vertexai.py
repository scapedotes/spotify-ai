"""Google Vertex AI implementation of the LLM abstraction layer.

This is the legacy ``vertexai.generative_models`` rail.  The modern rail is
``google_genai`` (see ``google_genai.py``); this one is kept for providers that
only ship the older SDK.

Two request-shaping rules matter here, because getting either wrong turns every
answer into an error or an empty reply:

* The system prompt is passed to ``GenerativeModel`` as ``system_instruction``.
  Appending it to ``contents`` as a bare string makes Gemini reject the request
  ("Please use a valid role: user, model.").
* ``contents`` only accepts the roles ``user`` and ``model``.  Anything else —
  retrieved context, a tool transcript — is folded in, never passed through.
"""

import asyncio
import logging
from collections.abc import AsyncGenerator
from typing import Any, Dict, List

from spotify_ai.ai.abstract.interfaces import (
    LLMClient,
    LLMConfig,
    ToolCall,
    LLMResponse,
)

logger = logging.getLogger(__name__)

#: Roles the Vertex ``contents`` array accepts.  ``assistant`` is normalised to
#: ``model``; ``tool``/``function`` messages are kept so they can be turned into
#: ``function_response`` parts; every other role is folded into a user turn.
_CHAT_ROLES = frozenset({"user", "model"})

#: Roles that carry a tool result rather than a turn.
_TOOL_ROLES = frozenset({"tool", "function"})

#: Thinking models spend output budget on reasoning tokens before emitting any
#: text, so a small allowance (the health check's, say) can produce a candidate
#: with no text part at all.  Floor every request.
_THINKING_TOKEN_FLOOR = 1024


class GoogleVertexAIConfig(LLMConfig):
    """Configuration for Google Vertex AI."""

    def __init__(
        self,
        project_id: str,
        location: str = "us-central1",
        model_id: str = "gemini-1.5-pro",
    ):
        self.project_id = project_id
        self.location = location
        self.model_id = model_id

    def get_config(self) -> Dict[str, Any]:
        """Return the configuration dictionary for Google Vertex AI client."""
        return {
            "project_id": self.project_id,
            "location": self.location,
            "model_id": self.model_id,
        }


class GoogleVertexAIClient(LLMClient):
    """Google Vertex AI client implementation."""

    def __init__(self, config: Dict[str, Any]):
        self._project_id = config.get("project_id", "")
        self._location = config.get("location", "us-central1")
        self._model_id = config.get("model_id", "gemini-1.5-pro")

        try:
            import vertexai
            from vertexai.generative_models import (
                Content,
                GenerationConfig,
                GenerativeModel,
                Part,
            )
        except ModuleNotFoundError as exc:
            msg = (
                "google-cloud-aiplatform is not installed. Install it with: "
                "pip install google-cloud-aiplatform"
            )
            raise RuntimeError(msg) from exc

        # Initialize Vertex AI
        vertexai.init(project=self._project_id, location=self._location)
        self._Content = Content
        self._Part = Part
        self._GenerationConfig = GenerationConfig
        self._GenerativeModel = GenerativeModel
        self._model = GenerativeModel(self._model_id)

    # ── Request shaping ─────────────────────────────────────────────────────

    def _model_with(self, system_instruction: str) -> Any:
        """Return a model bound to ``system_instruction`` when one is given.

        A model without an instruction is reused; one with an instruction is
        built per call, since a Gemini request carries exactly one system
        instruction.
        """
        if not system_instruction:
            return self._model
        return self._GenerativeModel(
            self._model_id, system_instruction=system_instruction
        )

    @classmethod
    def _split_context(
        cls, messages: List[Dict[str, Any]]
    ) -> tuple[List[str], List[Dict[str, Any]]]:
        """Separate system entries from chat turns and normalise the roles.

        Returns ``(system_texts, chat_messages)``: ``system`` entries become
        system-instruction text, ``assistant`` becomes ``model``, and any other
        role is logged and folded into a user turn rather than passed through.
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
            elif role in _TOOL_ROLES:
                # Kept verbatim: _to_contents turns it into a function_response.
                pass
            elif role not in _CHAT_ROLES:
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

    def _to_contents(self, messages: List[Dict[str, Any]]) -> List[Any]:
        """Convert chat messages into Vertex ``Content`` objects.

        A ``tool``/``function`` message carrying a tool result becomes a
        ``function_response`` part, and an assistant turn carrying
        ``tool_calls`` becomes ``function_call`` parts — that is what makes a
        second turn (the model reading its own tool output) possible.
        """
        contents: List[Any] = []
        for msg in messages:
            role = msg.get("role", "user")
            if role in _TOOL_ROLES:
                contents.append(
                    self._Content(
                        role="user",
                        parts=[
                            self._Part.from_function_response(
                                name=msg.get("name", ""),
                                response={"content": msg.get("content", "")},
                            )
                        ],
                    )
                )
                continue
            calls = msg.get("tool_calls") or []
            if calls:
                parts = []
                for call in calls:
                    signature = call.get("signature")
                    if signature:
                        # Replay the model's own part, signature and all.
                        parts.append(self._Part.from_dict(signature))
                        continue
                    parts.append(
                        self._Part.from_dict(
                            {
                                "function_call": {
                                    "name": call.get("name", ""),
                                    "args": call.get("input", {}) or {},
                                }
                            }
                        )
                    )
                contents.append(self._Content(role="model", parts=parts))
                continue
            text = msg.get("content", "")
            if not isinstance(text, str):
                text = str(text)
            contents.append(
                self._Content(role=role, parts=[self._Part.from_text(text)])
            )
        return contents

    def _generation_config(self, max_tokens: int, **kwargs: Any) -> Any:
        """Build the generation config shared by every entry point."""
        return self._GenerationConfig(
            max_output_tokens=max(max_tokens, _THINKING_TOKEN_FLOOR),
            temperature=kwargs.get("temperature", 0.7),
            top_p=kwargs.get("top_p", 0.95),
        )

    @staticmethod
    def _response_text(response: Any) -> str:
        """Return a response's text, or ``""`` when it carries none.

        A bare ``.text`` access is not safe: the SDK raises
        ``AttributeError`` ("part has no text") for a candidate made only of
        thinking tokens or a function call, which is exactly what a
        thinking-model request with a small budget returns.
        """
        try:
            return response.text or ""
        except AttributeError, ValueError:
            parts: List[str] = []
            for candidate in getattr(response, "candidates", None) or []:
                content = getattr(candidate, "content", None)
                for part in getattr(content, "parts", None) or []:
                    text = getattr(part, "text", None)
                    if text and not getattr(part, "thought", False):
                        parts.append(text)
            return "".join(parts)

    @staticmethod
    def _part_dict(part: Any) -> Dict[str, Any] | None:
        """Return a response part as a replayable dict, or ``None`` if it cannot be.

        The dict carries the ``thought_signature`` Gemini 3.x attaches to a
        function call; without it the model rejects the replayed turn with
        "Function call is missing a thought_signature".
        """
        to_dict = getattr(part, "to_dict", None)
        if not callable(to_dict):
            return None
        try:
            data = to_dict()
        except Exception:  # noqa: BLE001 — a part we cannot serialise is skipped
            logger.warning("Could not serialise a response part for replay")
            return None
        return data if isinstance(data, dict) else None

    @staticmethod
    def _usage_dict(response: Any) -> Dict[str, Any]:
        """Return normalized provider usage from a Vertex response when present."""
        metadata = getattr(response, "usage_metadata", None)
        if metadata is None:
            return {}
        return {
            "prompt_tokens": getattr(metadata, "prompt_token_count", 0) or 0,
            "completion_tokens": getattr(metadata, "candidates_token_count", 0) or 0,
            "total_tokens": getattr(metadata, "total_token_count", 0) or 0,
        }

    # ── Public API ──────────────────────────────────────────────────────────

    async def invoke(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> str:
        """Send a prompt to Google Vertex AI and return the concatenated text response."""
        self.last_usage = None
        system_texts, chat = self._split_context(messages)
        contents = self._to_contents(chat)
        model = self._model_with(self._system_instruction(system_prompt, system_texts))
        budget = max(max_tokens, _THINKING_TOKEN_FLOOR)

        # Since Vertex AI is synchronous, we need to run it in a thread executor
        loop = asyncio.get_event_loop()
        text = ""
        for attempt in range(2):
            generation_config = self._generation_config(budget, **kwargs)
            response = await loop.run_in_executor(
                None,
                lambda: model.generate_content(
                    contents=contents, generation_config=generation_config
                ),
            )
            usage = self._usage_dict(response)
            if usage:
                self.last_usage = usage
            text = self._response_text(response)
            if text:
                return text
            # Empty text: the thinking budget swallowed the answer — retry once
            # with double the allowance before giving up.
            logger.warning(
                "Vertex AI returned no text (attempt %d, budget %d) — retrying.",
                attempt + 1,
                budget,
            )
            budget *= 2
        return text

    async def invoke_with_tools(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> LLMResponse:
        """Send a prompt with tool definitions and return a parsed response."""
        try:
            from vertexai.generative_models import (
                FunctionDeclaration,
                Tool,
            )
        except ImportError as exc:
            raise NotImplementedError(
                "Google Vertex AI tool calling requires the google-cloud-aiplatform "
                "SDK with Tool/FunctionDeclaration support (>=1.47.0). "
                "Install it with: pip install 'google-cloud-aiplatform>=1.47.0'"
            ) from exc

        system_texts, chat = self._split_context(messages)
        contents = self._to_contents(chat)
        model = self._model_with(self._system_instruction(system_prompt, system_texts))

        # Convert tool definitions to Vertex AI Tool objects
        vertex_tools: List[Any] = []
        for tool in tools:
            function_declaration = FunctionDeclaration(
                name=tool["name"],
                description=tool.get("description", ""),
                parameters=tool.get("parameters", {}),
            )
            vertex_tools.append(Tool(function_declarations=[function_declaration]))

        generation_config = self._generation_config(max_tokens, **kwargs)

        loop = asyncio.get_running_loop()
        response = await loop.run_in_executor(
            None,
            lambda: model.generate_content(
                contents=contents,
                generation_config=generation_config,
                tools=vertex_tools if vertex_tools else None,
            ),
        )

        # Parse response for text and function calls
        text_parts: List[str] = []
        tool_calls: List[ToolCall] = []

        if response.candidates:
            parts = response.candidates[0].content.parts or []
            for index, part in enumerate(parts):
                # Check for text content
                if getattr(part, "text", None):
                    text_parts.append(part.text)

                # Check for function call.  The id is positional: two calls to
                # the same function in one response must not share an id, or a
                # replayed transcript cannot tell their results apart.
                function_call = getattr(part, "function_call", None)
                if function_call is not None:
                    name = getattr(function_call, "name", "") or ""
                    args = getattr(function_call, "args", None)
                    tool_calls.append(
                        ToolCall(
                            id=f"{name}-{index}",
                            name=name,
                            input=dict(args) if args else {},
                            # Keep the model's own part: Gemini 3.x refuses a
                            # replayed call without its thought_signature.
                            signature=self._part_dict(part),
                        )
                    )

        return LLMResponse(
            text="\n".join(text_parts),
            tool_calls=tool_calls,
            stop_reason=getattr(response.candidates[0], "finish_reason", None)
            if response.candidates
            else None,
        )

    async def stream(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> AsyncGenerator[str, None]:
        """Stream a response from Google Vertex AI, yielding text chunks incrementally."""
        system_texts, chat = self._split_context(messages)
        contents = self._to_contents(chat)
        model = self._model_with(self._system_instruction(system_prompt, system_texts))
        generation_config = self._generation_config(max_tokens, **kwargs)

        loop = asyncio.get_running_loop()

        def _sync_stream():
            responses = model.generate_content(
                contents=contents, generation_config=generation_config, stream=True
            )
            for response in responses:
                usage = self._usage_dict(response)
                if usage:
                    self.last_usage = usage
                text = self._response_text(response)
                if text:
                    yield text

        chunks = await loop.run_in_executor(None, lambda: list(_sync_stream()))
        for chunk in chunks:
            yield chunk

    async def health_check(self) -> bool:
        """Check if the Google Vertex AI connection is healthy."""
        try:
            response = await asyncio.to_thread(
                self._model.generate_content,
                "health check",
                generation_config=self._generation_config(_THINKING_TOKEN_FLOOR),
            )
            return bool(response) and bool(self._response_text(response))
        except Exception:  # noqa: BLE001 — health checks never raise
            return False
