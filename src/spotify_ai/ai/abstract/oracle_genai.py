"""Oracle Cloud Infrastructure Generative AI implementation of the LLM abstraction layer."""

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


def _build_inference_kwargs(
    request_cls: type,
    *,
    prompt: str,
    chat_history: list[dict[str, Any]] | None,
    max_tokens: int,
    temperature: float,
    top_p: float,
    frequency_penalty: float | None = None,
    is_stream: bool = False,
) -> dict[str, Any]:
    """Build ``CohereLlmInferenceRequest`` kwargs, feature-detecting optional fields.

    The ``chat_history`` field is only supported on newer OCI SDK releases
    (it belongs to the Cohere chat API, not the text-generation request).
    Older SDK versions raise ``TypeError`` for unrecognized keywords, so the
    field is included only when the installed SDK declares it in
    ``attribute_map``.
    """
    kwargs: dict[str, Any] = {
        "prompt": prompt,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "top_p": top_p,
        "is_stream": is_stream,
    }
    if frequency_penalty is not None:
        kwargs["frequency_penalty"] = frequency_penalty
    if chat_history and "chat_history" in getattr(request_cls, "attribute_map", {}):
        kwargs["chat_history"] = chat_history
    return kwargs


class OracleGenAIConfig(LLMConfig):
    """Configuration for Oracle Cloud Infrastructure Generative AI."""

    def __init__(
        self,
        endpoint: str,
        compartment_id: str,
        model_id: str = "cohere.command-r-plus",
    ):
        self.endpoint = endpoint
        self.compartment_id = compartment_id
        self.model_id = model_id

    def get_config(self) -> Dict[str, Any]:
        """Return the configuration dictionary for Oracle GenAI client."""
        return {
            "endpoint": self.endpoint,
            "compartment_id": self.compartment_id,
            "model_id": self.model_id,
        }


class OracleGenAIClient(LLMClient):
    """Oracle Cloud Infrastructure Generative AI client implementation."""

    def __init__(self, config: Dict[str, Any]):
        self._endpoint = config.get("endpoint", "")
        self._compartment_id = config.get("compartment_id", "")
        self._model_id = config.get("model_id", "cohere.command-r-plus")

        try:
            import oci
        except ModuleNotFoundError as exc:
            msg = "oci is not installed. Install it with: pip install oci"
            raise RuntimeError(msg) from exc

        # Initialize the Generative AI client
        self._client = oci.generative_ai_inference.GenerativeAiInferenceClient(
            config=oci.config.from_file(), service_endpoint=self._endpoint
        )

    async def invoke(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> str:
        """Send a prompt to Oracle GenAI and return the concatenated text response."""
        try:
            import oci
            from oci.generative_ai_inference.models import (
                CohereLlmInferenceRequest,
                GenerateTextDetails,
            )
        except ModuleNotFoundError as exc:
            msg = "oci is not installed. Install it with: pip install oci"
            raise RuntimeError(msg) from exc

        # Build OCI message format — last user message as prompt, rest as chat_history
        oci_messages = []
        for msg in messages:
            role = msg.get("role", "USER")
            content = msg.get("content", "")
            oci_messages.append({"role": role.upper(), "content": [{"text": content}]})

        chat_history = oci_messages[:-1] if len(oci_messages) > 1 else []
        current_prompt = oci_messages[-1]["content"][0]["text"] if oci_messages else ""

        llm_inference_request = CohereLlmInferenceRequest(
            **_build_inference_kwargs(
                CohereLlmInferenceRequest,
                prompt=current_prompt if current_prompt else system_prompt,
                chat_history=chat_history if chat_history else None,
                max_tokens=max_tokens,
                temperature=kwargs.get("temperature", 0.7),
                top_p=kwargs.get("top_p", 0.75),
                frequency_penalty=kwargs.get("frequency_penalty", 1.0),
            )
        )

        generate_text_details = GenerateTextDetails(
            compartment_id=self._compartment_id,
            serving_mode=oci.generative_ai_inference.models.OnDemandServingMode(
                model_id=self._model_id
            ),
            inference_request=llm_inference_request,
        )

        # Run synchronous API call in executor
        loop = asyncio.get_running_loop()
        response = await loop.run_in_executor(
            None, self._client.generate_text, generate_text_details
        )

        if response.data and response.data.inference_response:
            return response.data.inference_response[0].generated_texts[0].text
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
            import oci
            from oci.generative_ai_inference.models import (
                ChatDetails,
                CohereChatRequest,
                CohereTool,
            )

            try:
                # SDK >= ~2.13x renamed the parameter-definition model.
                from oci.generative_ai_inference.models import (
                    CohereParameterDefinition,
                )
            except ImportError:
                from oci.generative_ai_inference.models import (
                    CohereToolParameterDefinition as CohereParameterDefinition,
                )
        except (ModuleNotFoundError, ImportError) as exc:
            raise NotImplementedError(
                "Oracle GenAI tool calling requires the OCI Python SDK with chat API "
                "support (oci>=2.130). Install it with: pip install 'oci>=2.130'"
            ) from exc

        # Build message history
        oci_messages: List[Dict[str, Any]] = []
        for msg in messages:
            role = msg.get("role", "USER")
            content = msg.get("content", "")
            oci_messages.append({"role": role.upper(), "content": [{"text": content}]})

        chat_history = oci_messages[:-1] if len(oci_messages) > 1 else []
        current_message = oci_messages[-1]["content"][0]["text"] if oci_messages else ""
        if not current_message:
            current_message = system_prompt

        # Convert tool definitions to Cohere format
        cohere_tools: List[Any] = []
        for tool in tools:
            param_defs: Dict[str, Any] = {}
            params = tool.get("parameters", {})
            properties = params.get("properties", {})
            required_params = params.get("required", [])
            for param_name, param_schema in properties.items():
                param_defs[param_name] = CohereParameterDefinition(
                    description=param_schema.get("description", ""),
                    type=param_schema.get("type", "string"),
                    is_required=param_name in required_params,
                )
            cohere_tools.append(
                CohereTool(
                    name=tool["name"],
                    description=tool.get("description", ""),
                    parameter_definitions=param_defs if param_defs else None,
                )
            )

        chat_request = CohereChatRequest(
            message=current_message,
            chat_history=chat_history if chat_history else None,
            tools=cohere_tools if cohere_tools else None,
            max_tokens=max_tokens,
            temperature=kwargs.get("temperature", 0.7),
            top_p=kwargs.get("top_p", 0.75),
        )

        chat_details = ChatDetails(
            compartment_id=self._compartment_id,
            serving_mode=oci.generative_ai_inference.models.OnDemandServingMode(
                model_id=self._model_id
            ),
            chat_request=chat_request,
        )

        loop = asyncio.get_running_loop()
        response = await loop.run_in_executor(None, self._client.chat, chat_details)

        # Parse response — the data is the CohereChatResponse
        cr = response.data
        text = getattr(cr, "text", "") or ""

        tool_calls: List[ToolCall] = []
        raw_tool_calls = getattr(cr, "tool_calls", None)
        if raw_tool_calls:
            for tc in raw_tool_calls:
                tool_calls.append(
                    ToolCall(
                        id=getattr(tc, "name", ""),
                        name=getattr(tc, "name", ""),
                        input=getattr(tc, "parameters", {}),
                    )
                )

        stop_reason = getattr(cr, "finish_reason", None)
        return LLMResponse(
            text=text,
            tool_calls=tool_calls,
            stop_reason=stop_reason,
        )

    async def stream(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> AsyncGenerator[str, None]:
        """Stream a response from Oracle GenAI, yielding text chunks incrementally."""
        try:
            import oci
            from oci.generative_ai_inference.models import (
                CohereLlmInferenceRequest,
                GenerateTextDetails,
            )
        except ModuleNotFoundError as exc:
            msg = "oci is not installed. Install it with: pip install oci"
            raise RuntimeError(msg) from exc

        oci_messages = []
        for msg in messages:
            role = msg.get("role", "USER")
            content = msg.get("content", "")
            oci_messages.append({"role": role.upper(), "content": [{"text": content}]})

        chat_history = oci_messages[:-1] if len(oci_messages) > 1 else []
        current_prompt = oci_messages[-1]["content"][0]["text"] if oci_messages else ""

        llm_inference_request = CohereLlmInferenceRequest(
            **_build_inference_kwargs(
                CohereLlmInferenceRequest,
                prompt=current_prompt if current_prompt else system_prompt,
                chat_history=chat_history if chat_history else None,
                max_tokens=max_tokens,
                temperature=kwargs.get("temperature", 0.7),
                top_p=kwargs.get("top_p", 0.75),
                frequency_penalty=kwargs.get("frequency_penalty", 1.0),
                is_stream=True,
            )
        )

        generate_text_details = GenerateTextDetails(
            compartment_id=self._compartment_id,
            serving_mode=oci.generative_ai_inference.models.OnDemandServingMode(
                model_id=self._model_id
            ),
            inference_request=llm_inference_request,
        )

        loop = asyncio.get_running_loop()

        def _sync_stream():
            response = self._client.generate_text(generate_text_details)
            for event in response.data.events():
                if hasattr(event, "text") and event.text:
                    yield event.text

        stream_data = await loop.run_in_executor(None, lambda: list(_sync_stream()))
        for chunk in stream_data:
            yield chunk

    async def health_check(self) -> bool:
        """Check if the Oracle GenAI connection is healthy."""
        try:
            # Try to make a simple call to check connectivity
            import oci
            from oci.generative_ai_inference.models import (
                CohereLlmInferenceRequest,
                GenerateTextDetails,
            )

            llm_inference_request = CohereLlmInferenceRequest(
                prompt="health check", max_tokens=10
            )

            generate_text_details = GenerateTextDetails(
                compartment_id=self._compartment_id,
                serving_mode=oci.generative_ai_inference.models.OnDemandServingMode(
                    model_id=self._model_id
                ),
                inference_request=llm_inference_request,
            )

            await asyncio.to_thread(self._client.generate_text, generate_text_details)
            return True
        except Exception:
            return False
