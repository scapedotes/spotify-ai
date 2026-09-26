"""Google Vertex AI implementation of the LLM abstraction layer."""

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
            from vertexai.generative_models import GenerativeModel
        except ModuleNotFoundError as exc:
            msg = (
                "google-cloud-aiplatform is not installed. Install it with: "
                "pip install google-cloud-aiplatform"
            )
            raise RuntimeError(msg) from exc

        # Initialize Vertex AI
        vertexai.init(project=self._project_id, location=self._location)
        self._model = GenerativeModel(self._model_id)

    async def invoke(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> str:
        """Send a prompt to Google Vertex AI and return the concatenated text response."""
        # Prepare the content in the format expected by Vertex AI
        contents = []

        # Add system prompt if provided
        if system_prompt:
            contents.append(system_prompt)

        # Add messages
        for msg in messages:
            content = msg.get("content", "")
            # Vertex AI expects a simple list of strings or structured content
            contents.append(content)

        # Make the API call
        from vertexai.generative_models import GenerationConfig

        generation_config = GenerationConfig(
            max_output_tokens=max_tokens,
            temperature=kwargs.get("temperature", 0.7),
            top_p=kwargs.get("top_p", 0.95),
        )

        # Since Vertex AI is synchronous, we need to run it in a thread executor
        loop = asyncio.get_event_loop()
        response = await loop.run_in_executor(
            None,
            lambda: self._model.generate_content(
                contents=contents, generation_config=generation_config
            ),
        )

        # Extract the response text
        if response.text:
            return response.text
        else:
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
        try:
            from vertexai.generative_models import (
                FunctionDeclaration,
                GenerationConfig,
                Tool,
            )
        except ImportError as exc:
            raise NotImplementedError(
                "Google Vertex AI tool calling requires the google-cloud-aiplatform "
                "SDK with Tool/FunctionDeclaration support (>=1.47.0). "
                "Install it with: pip install 'google-cloud-aiplatform>=1.47.0'"
            ) from exc

        # Prepare content parts
        contents: List[Any] = []
        if system_prompt:
            contents.append(system_prompt)
        for msg in messages:
            content = msg.get("content", "")
            contents.append(content)

        # Convert tool definitions to Vertex AI Tool objects
        vertex_tools: List[Any] = []
        for tool in tools:
            function_declaration = FunctionDeclaration(
                name=tool["name"],
                description=tool.get("description", ""),
                parameters=tool.get("parameters", {}),
            )
            vertex_tools.append(Tool(function_declarations=[function_declaration]))

        generation_config = GenerationConfig(
            max_output_tokens=max_tokens,
            temperature=kwargs.get("temperature", 0.7),
            top_p=kwargs.get("top_p", 0.95),
        )

        loop = asyncio.get_running_loop()
        response = await loop.run_in_executor(
            None,
            lambda: self._model.generate_content(
                contents=contents,
                generation_config=generation_config,
                tools=vertex_tools if vertex_tools else None,
            ),
        )

        # Parse response for text and function calls
        text_parts: List[str] = []
        tool_calls: List[ToolCall] = []

        if response.candidates:
            for part in response.candidates[0].content.parts:
                # Check for text content
                if hasattr(part, "text") and part.text:
                    text_parts.append(part.text)

                # Check for function call
                if hasattr(part, "function_call") and part.function_call:
                    fc = part.function_call
                    tool_calls.append(
                        ToolCall(
                            id=getattr(fc, "name", ""),
                            name=getattr(fc, "name", ""),
                            input=dict(fc.args) if hasattr(fc, "args") else {},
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
        contents = []
        if system_prompt:
            contents.append(system_prompt)
        for msg in messages:
            content = msg.get("content", "")
            contents.append(content)

        from vertexai.generative_models import GenerationConfig

        generation_config = GenerationConfig(
            max_output_tokens=max_tokens,
            temperature=kwargs.get("temperature", 0.7),
            top_p=kwargs.get("top_p", 0.95),
        )

        loop = asyncio.get_running_loop()

        def _sync_stream():
            responses = self._model.generate_content(
                contents=contents, generation_config=generation_config, stream=True
            )
            for response in responses:
                if response.text:
                    yield response.text

        chunks = await loop.run_in_executor(None, lambda: list(_sync_stream()))
        for chunk in chunks:
            yield chunk

    async def health_check(self) -> bool:
        """Check if the Google Vertex AI connection is healthy."""
        try:
            from vertexai.generative_models import GenerationConfig

            response = await asyncio.to_thread(
                self._model.generate_content,
                "health check",
                generation_config=GenerationConfig(max_output_tokens=10),
            )
            return bool(response and response.text)
        except Exception:
            return False
