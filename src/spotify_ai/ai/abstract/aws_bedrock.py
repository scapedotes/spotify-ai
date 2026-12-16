"""AWS Bedrock implementation of the LLM abstraction layer."""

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


class AWSBedrockConfig(LLMConfig):
    """Configuration for AWS Bedrock LLM."""

    def __init__(
        self,
        model_id: str,
        region: str = "us-east-1",
        claude_model_id: str = "anthropic.claude-sonnet-5-v2:0",
        fallback_model_id: str = "amazon.nova-lite-v1:0",
    ):
        self.model_id = model_id
        self.region = region
        self.claude_model_id = claude_model_id
        self.fallback_model_id = fallback_model_id

    def get_config(self) -> Dict[str, Any]:
        """Return the configuration dictionary for AWS Bedrock client."""
        return {
            "model_id": self.model_id,
            "region": self.region,
            "claude_model_id": self.claude_model_id,
            "fallback_model_id": self.fallback_model_id,
        }


class AWSBedrockClient(LLMClient):
    """AWS Bedrock LLM client implementation."""

    def __init__(self, config: Dict[str, Any]):
        self._model_id = config.get("model_id", "")
        self._region = config.get("region", "us-east-1")
        self._claude_model_id = config.get(
            "claude_model_id", "anthropic.claude-sonnet-5-v2:0"
        )
        self._fallback_model_id = config.get(
            "fallback_model_id", "amazon.nova-lite-v1:0"
        )

        try:
            import boto3
        except ModuleNotFoundError as exc:
            msg = (
                "boto3 is not installed. Install it with: "
                "uv pip install 'spotify-ai[ai]'  or  pip install 'spotify-ai[ai]'"
            )
            raise RuntimeError(msg) from exc

        self._client = boto3.client("bedrock-runtime", region_name=self._region)
        self._active_model = self._claude_model_id

    def _ensure_bedrock_client(self) -> Any:
        """Return the boto3 bedrock-runtime client."""
        return self._client

    def _invoke_bedrock_sync(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        inference_config: Dict[str, Any],
        model_id: str = "",
    ) -> Dict[str, Any]:
        """Synchronous Bedrock Converse call (runs in thread executor)."""
        client = self._ensure_bedrock_client()
        resolved_model_id = model_id or self._claude_model_id

        # Convert message format to Bedrock Converse format
        bedrock_messages: List[Dict[str, Any]] = []
        for msg in messages:
            role = msg.get("role", "user")
            content_text = msg.get("content", "")
            bedrock_messages.append(
                {
                    "role": "user" if role == "user" else "assistant",
                    "content": [{"text": content_text}],
                }
            )

        system_list = [{"text": system_prompt}] if system_prompt else []

        try:
            resp = client.converse(
                modelId=resolved_model_id,
                messages=bedrock_messages,
                system=system_list,
                inferenceConfig=inference_config,
            )
        except Exception as exc:
            raise RuntimeError(f"Bedrock API error: {exc}") from exc

        output = resp.get("output", {})
        message = output.get("message", {})
        content = message.get("content", [])
        return {
            "content": [{"type": "text", "text": b.get("text", "")} for b in content],
            "stop_reason": message.get("stopReason"),
            "usage": resp.get("usage", {}),
        }

    async def invoke(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        max_tokens: int = 4096,
        model_id: str = "",
        **kwargs: Any,
    ) -> str:
        """Send a prompt to Bedrock and return the concatenated text response."""
        # Convert kwargs for Bedrock inference config
        inference_config: Dict[str, Any] = {"maxTokens": max_tokens}
        if "temperature" in kwargs:
            inference_config["temperature"] = kwargs["temperature"]
        if "top_p" in kwargs:
            inference_config["topP"] = kwargs["top_p"]

        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(
            None,
            self._invoke_bedrock_sync,
            system_prompt,
            messages,
            inference_config,
            model_id or self._claude_model_id,
        )

        # Extract text from content blocks
        usage = result.get("usage")
        if isinstance(usage, dict) and usage:
            self.last_usage = dict(usage)
        texts: List[str] = []
        for block in result.get("content", []):
            if block.get("type") == "text":
                texts.append(block.get("text", ""))

        return "\n".join(texts)

    async def invoke_with_tools(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> LLMResponse:
        """Send a prompt with tool definitions and return a parsed response."""
        client = self._ensure_bedrock_client()
        resolved_model_id = kwargs.get("model_id", self._claude_model_id)

        bedrock_messages: List[Dict[str, Any]] = []
        for msg in messages:
            role = msg.get("role", "user")
            content_text = msg.get("content", "")
            bedrock_messages.append(
                {
                    "role": "user" if role == "user" else "assistant",
                    "content": [{"text": content_text}],
                }
            )

        system_list = [{"text": system_prompt}] if system_prompt else []
        inference_config: Dict[str, Any] = {"maxTokens": max_tokens}
        if "temperature" in kwargs:
            inference_config["temperature"] = kwargs["temperature"]
        if "top_p" in kwargs:
            inference_config["topP"] = kwargs["top_p"]

        def _invoke():
            return client.converse(
                modelId=resolved_model_id,
                messages=bedrock_messages,
                system=system_list,
                inferenceConfig=inference_config,
                toolConfig={"tools": tools},
            )

        loop = asyncio.get_running_loop()
        resp = await loop.run_in_executor(None, _invoke)

        output = resp.get("output", {})
        message = output.get("message", {})
        content = message.get("content", [])
        stop_reason = message.get("stopReason")

        text_parts: List[str] = []
        tool_calls: List[ToolCall] = []
        for block in content:
            if "text" in block:
                text_parts.append(block["text"])
            if "toolUse" in block:
                tu = block["toolUse"]
                tool_calls.append(
                    ToolCall(
                        id=tu.get("toolUseId", ""),
                        name=tu.get("name", ""),
                        input=tu.get("input", {}),
                    )
                )

        usage = resp.get("usage", {})
        return LLMResponse(
            text="\n".join(text_parts),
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
        """Stream a response from Bedrock, yielding text chunks incrementally."""
        client = self._ensure_bedrock_client()
        resolved_model_id = kwargs.get("model_id", self._claude_model_id)

        bedrock_messages: List[Dict[str, Any]] = []
        for msg in messages:
            role = msg.get("role", "user")
            content_text = msg.get("content", "")
            bedrock_messages.append(
                {
                    "role": "user" if role == "user" else "assistant",
                    "content": [{"text": content_text}],
                }
            )

        system_list = [{"text": system_prompt}] if system_prompt else []

        inference_config: Dict[str, Any] = {"maxTokens": max_tokens}
        if "temperature" in kwargs:
            inference_config["temperature"] = kwargs["temperature"]
        if "top_p" in kwargs:
            inference_config["topP"] = kwargs["top_p"]

        loop = asyncio.get_running_loop()

        def _sync_stream():
            response = client.converse_stream(
                modelId=resolved_model_id,
                messages=bedrock_messages,
                system=system_list,
                inferenceConfig=inference_config,
            )
            stream = response.get("stream", {})
            for event in stream:
                if "contentBlockDelta" in event:
                    delta = event["contentBlockDelta"].get("delta", {})
                    if "text" in delta:
                        yield delta["text"]
                elif "metadata" in event:
                    usage = event["metadata"].get("usage")
                    if isinstance(usage, dict) and usage:
                        self.last_usage = dict(usage)

        chunks = await loop.run_in_executor(None, lambda: list(_sync_stream()))
        for chunk in chunks:
            yield chunk

    async def health_check(self) -> bool:
        """Check if the Bedrock connection is healthy."""
        try:
            # Try to list available models to check connectivity
            client = self._ensure_bedrock_client()
            await asyncio.to_thread(client.list_foundation_models)
            return True
        except Exception:
            return False
