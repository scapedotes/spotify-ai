"""Tests for the cloud-agnostic AI/LLM abstraction layer.

Tests the interfaces, factory, config, service modules, and the
UniversalLLMService's integration into LLMClient — without requiring
real LLM endpoints or API keys.
"""

import asyncio
import importlib
from dataclasses import asdict
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from spotify_ai.ai.abstract.factory import LLMClientFactory
from spotify_ai.ai.abstract.interfaces import (
    LLMClient,
    LLMConfig,
    LLMResponse,
    ToolCall,
)
from spotify_ai.ai.abstract.service import UniversalLLMService


class _MissingAttrMock(MagicMock):
    """MagicMock that raises AttributeError for names in ``_missing``.

    Real modules raise ``ImportError`` for ``from module import missing``;
    a bare MagicMock silently auto-creates the attribute instead. This mock
    reproduces the real-module behavior so import-gated code paths can be
    exercised.
    """

    _missing: frozenset[str] = frozenset()

    def __getattr__(self, name: str):
        if name in type(self)._missing:
            raise AttributeError(name)
        return super().__getattr__(name)


class _NoChatModels(_MissingAttrMock):
    """OCI models namespace lacking the chat-API classes."""

    _missing = frozenset({"ChatDetails", "CohereChatRequest"})


class _NoToolModels(_MissingAttrMock):
    """VertexAI models namespace lacking Tool/FunctionDeclaration."""

    _missing = frozenset({"FunctionDeclaration", "Tool"})


# ==============================================================================
# Shared fixtures
# ==============================================================================


@pytest.fixture
def aws_config_dict():
    return {
        "model_id": "anthropic.claude-sonnet-5-v2:0",
        "region": "us-east-1",
        "claude_model_id": "anthropic.claude-sonnet-5-v2:0",
        "fallback_model_id": "amazon.nova-lite-v1:0",
    }


@pytest.fixture
def oracle_config_dict():
    return {
        "endpoint": "https://inference.generativeai.us-chicago-1.oci.oraclecloud.com",
        "compartment_id": "ocid1.compartment..xxxx",
        "model_id": "cohere.command-r-plus",
    }


@pytest.fixture
def alibaba_config_dict():
    return {
        "api_key": "sk-test-key",
        "endpoint": "https://dashscope.aliyuncs.com/api/v1/services/aigc/text-generation/generation",
        "model_id": "qwen-plus",
    }


@pytest.fixture
def azure_config_dict():
    return {
        "endpoint": "https://my-resource.openai.azure.com",
        "api_key": "test-api-key",
        "deployment_name": "gpt-4",
        "api_version": "2024-02-15-preview",
    }


@pytest.fixture
def google_config_dict():
    return {
        "project_id": "test-project",
        "location": "us-central1",
        "model_id": "gemini-1.5-pro",
    }


@pytest.fixture
def sample_messages():
    return [
        {"role": "user", "content": "What is the capital of France?"},
    ]


@pytest.fixture
def sample_tools():
    return [
        {
            "name": "get_weather",
            "description": "Get the current weather for a location",
            "parameters": {
                "type": "object",
                "properties": {
                    "location": {
                        "type": "string",
                        "description": "City and country",
                    },
                },
                "required": ["location"],
            },
        },
    ]


# ==============================================================================
# Helper: collect async generator chunks
# ==============================================================================


async def _collect_stream(stream_gen):
    """Collect all chunks from an async generator or async iterable."""
    chunks = []
    async for chunk in stream_gen:
        chunks.append(chunk)
    return chunks


# ==============================================================================
# Helper: async-iterable wrapper for streaming mocks
# ==============================================================================


class _FakeAsyncStream:
    """An async-iterable that yields the given items (one per iteration)."""

    def __init__(self, items):
        self._items = items

    def __aiter__(self):
        self._idx = 0
        return self

    async def __anext__(self):
        if self._idx >= len(self._items):
            raise StopAsyncIteration
        item = self._items[self._idx]
        self._idx += 1
        return item


def _make_async_stream(*items):
    """Return a coroutine that resolves to a _FakeAsyncStream of *items."""

    async def _coro(*args, **kwargs):
        return _FakeAsyncStream(items)

    return _coro


# ==============================================================================
# Existing tests — interfaces, factory, service
# ==============================================================================


class TestLLMInterfaces:
    """Verify LLMClient and LLMConfig abstract interfaces."""

    def test_llm_client_is_abstract(self):
        try:
            LLMClient({})  # type: ignore[abstract]
            assert False, "Expected TypeError"
        except TypeError:
            pass

    def test_llm_config_is_abstract(self):
        try:
            LLMConfig()  # type: ignore[abstract]
            assert False, "Expected TypeError"
        except TypeError:
            pass


class TestFactory:
    """Verify LLMClientFactory mappings."""

    def test_create_config_aws(self):
        cfg = LLMClientFactory.create_config(
            "aws",
            {
                "model_id": "claude-sonnet-5-v2",
                "region": "us-east-1",
            },
        )
        from spotify_ai.ai.abstract.aws_bedrock import AWSBedrockConfig

        assert isinstance(cfg, AWSBedrockConfig)

    def test_create_config_oracle(self):
        cfg = LLMClientFactory.create_config(
            "oracle",
            {
                "endpoint": "https://inference.generativeai.us-chicago-1.oci.oraclecloud.com",
                "compartment_id": "ocid1.compartment..xxxx",
            },
        )
        from spotify_ai.ai.abstract.oracle_genai import OracleGenAIConfig

        assert isinstance(cfg, OracleGenAIConfig)

    def test_create_config_alibaba(self):
        cfg = LLMClientFactory.create_config(
            "alibaba",
            {
                "api_key": "sk-xxx",
                "endpoint": "https://dashscope.aliyuncs.com",
            },
        )
        from spotify_ai.ai.abstract.alibaba_tongyi import AlibabaTongyiConfig

        assert isinstance(cfg, AlibabaTongyiConfig)

    def test_create_config_azure(self):
        cfg = LLMClientFactory.create_config(
            "azure",
            {
                "endpoint": "https://my-resource.openai.azure.com",
                "api_key": "key123",
                "deployment_name": "gpt-4",
            },
        )
        from spotify_ai.ai.abstract.azure_openai import AzureOpenAIConfig

        assert isinstance(cfg, AzureOpenAIConfig)

    def test_create_config_google(self):
        cfg = LLMClientFactory.create_config(
            "google",
            {
                "project_id": "my-project",
                "location": "us-central1",
                "model_id": "gemini-1.5-pro",
            },
        )
        from spotify_ai.ai.abstract.google_vertexai import GoogleVertexAIConfig

        assert isinstance(cfg, GoogleVertexAIConfig)

    def test_create_client_returns_llm_client(self):
        client = LLMClientFactory.create_client(
            "aws",
            {
                "model_id": "claude-sonnet-5-v2",
                "region": "us-east-1",
            },
        )
        assert isinstance(client, LLMClient)

    def test_create_client_raises_for_unknown(self):
        try:
            LLMClientFactory.create_client("nonexistent", {})
            assert False
        except ValueError:
            pass

    def test_create_config_raises_for_unknown(self):
        """create_config should raise ValueError for unknown providers."""
        try:
            LLMClientFactory.create_config("nonexistent", {})
            assert False, "Expected ValueError"
        except ValueError:
            pass

    # Provider alias tests
    @pytest.mark.parametrize("alias", ["aws", "aws_bedrock", "bedrock", "proxy"])
    def test_normalize_aws_aliases(self, alias):
        """All AWS aliases should map to the same normalized key."""
        assert LLMClientFactory._normalize_provider(alias) == "aws"

    @pytest.mark.parametrize("alias", ["oracle", "oracle_genai"])
    def test_normalize_oracle_aliases(self, alias):
        assert LLMClientFactory._normalize_provider(alias) == "oracle"

    @pytest.mark.parametrize("alias", ["alibaba", "alibaba_tongyi"])
    def test_normalize_alibaba_aliases(self, alias):
        assert LLMClientFactory._normalize_provider(alias) == "alibaba"

    @pytest.mark.parametrize("alias", ["azure", "azure_openai"])
    def test_normalize_azure_aliases(self, alias):
        assert LLMClientFactory._normalize_provider(alias) == "azure"

    @pytest.mark.parametrize("alias", ["google", "google_vertexai"])
    def test_normalize_google_aliases(self, alias):
        assert LLMClientFactory._normalize_provider(alias) == "google"

    def test_normalize_unknown_passthrough(self):
        """Unknown provider names pass through unchanged."""
        assert (
            LLMClientFactory._normalize_provider("custom_provider") == "custom_provider"
        )


class TestUniversalLLMService:
    """Verify UniversalLLMService delegates correctly."""

    def test_invoke_delegates(self):
        mock_client = MagicMock(spec=LLMClient)
        mock_client.invoke = AsyncMock(return_value="Hello, world!")

        svc = UniversalLLMService("aws", {"model_id": "test"})
        svc.client = mock_client

        async def run():
            result = await svc.invoke("system", [{"role": "user", "content": "hi"}])
            assert result == "Hello, world!"

        asyncio.run(run())

    def test_invoke_with_tools_delegates(self):
        mock_client = MagicMock(spec=LLMClient)
        mock_client.invoke_with_tools = AsyncMock(
            return_value=LLMResponse(
                text="Using tool",
                tool_calls=[ToolCall(id="1", name="test_tool", input={"arg": "val"})],
            )
        )

        svc = UniversalLLMService("aws", {"model_id": "test"})
        svc.client = mock_client

        async def run():
            result = await svc.invoke_with_tools(
                "system",
                [{"role": "user", "content": "use tool"}],
                [{"name": "test_tool", "description": "A test"}],
            )
            assert result.text == "Using tool"
            assert len(result.tool_calls) == 1
            assert result.tool_calls[0].name == "test_tool"

        asyncio.run(run())

    def test_stream_delegates(self):
        mock_client = MagicMock(spec=LLMClient)

        # Directly set stream to the async generator — bypass MagicMock
        async def mock_stream(*args, **kwargs):
            yield "chunk1"
            yield "chunk2"

        mock_client.stream = mock_stream

        svc = UniversalLLMService("aws", {"model_id": "test"})
        svc.client = mock_client

        async def run():
            chunks = []
            async for chunk in svc.stream("sys", [{"role": "user", "content": "hi"}]):
                chunks.append(chunk)
            assert chunks == ["chunk1", "chunk2"]

        asyncio.run(run())

    def test_health_check_delegates(self):
        mock_client = MagicMock(spec=LLMClient)
        mock_client.health_check = AsyncMock(return_value=True)

        svc = UniversalLLMService("aws", {"model_id": "test"})
        svc.client = mock_client

        async def run():
            result = await svc.health_check()
            assert result is True

        asyncio.run(run())

    def test_get_provider_info(self):
        mock_client = MagicMock(spec=LLMClient)
        mock_client.health_check = AsyncMock(return_value=True)

        svc = UniversalLLMService("aws", {"model_id": "test"})
        svc.client = mock_client

        async def run():
            info = await svc.get_provider_info()
            assert info["provider"] == "aws"
            assert info["status"] == "connected"

        asyncio.run(run())

    def test_get_provider_info_disconnected(self):
        """When health_check returns False, status should be 'disconnected'."""
        mock_client = MagicMock(spec=LLMClient)
        mock_client.health_check = AsyncMock(return_value=False)

        svc = UniversalLLMService("aws", {"model_id": "test"})
        svc.client = mock_client

        async def run():
            info = await svc.get_provider_info()
            assert info["status"] == "disconnected"

        asyncio.run(run())


# ==============================================================================
# ToolCall and LLMResponse data-class contract tests
# ==============================================================================


class TestToolCall:
    """Verify ToolCall data-class contract."""

    def test_default_construction(self):
        tc = ToolCall(id="1", name="test", input={"key": "val"})
        assert tc.id == "1"
        assert tc.name == "test"
        assert tc.input == {"key": "val"}

    def test_empty_input(self):
        tc = ToolCall(id="t1", name="fn", input={})
        assert tc.input == {}

    def test_asdict_roundtrip(self):
        tc = ToolCall(id="abc", name="search", input={"query": "hello"})
        d = asdict(tc)
        assert d == {
            "id": "abc",
            "name": "search",
            "input": {"query": "hello"},
            "signature": None,
        }

    def test_signature_defaults_to_none(self):
        """Only providers that attach a round-trip payload set it."""
        assert ToolCall(id="1", name="fn", input={}).signature is None
        signature = {"function_call": {"name": "fn", "args": {}}}
        assert (
            ToolCall(id="1", name="fn", input={}, signature=signature).signature
            == signature
        )


class TestLLMResponseContract:
    """Verify LLMResponse data-class contract."""

    def test_defaults(self):
        resp = LLMResponse(text="Hello")
        assert resp.text == "Hello"
        assert resp.tool_calls == []
        assert resp.stop_reason is None
        assert resp.usage == {}

    def test_with_tool_calls(self):
        tc = ToolCall(id="t1", name="fn", input={})
        resp = LLMResponse(text="Using tool", tool_calls=[tc], stop_reason="tool_use")
        assert len(resp.tool_calls) == 1
        assert resp.tool_calls[0].name == "fn"
        assert resp.stop_reason == "tool_use"

    def test_with_usage(self):
        resp = LLMResponse(
            text="ok",
            usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        )
        assert resp.usage["total_tokens"] == 15

    def test_empty_text(self):
        resp = LLMResponse(text="")
        assert resp.text == ""


# ==============================================================================
# Config contract tests — each config's get_config() round-trip
# ==============================================================================


class TestAWSBedrockConfigContract:
    """Verify AWSBedrockConfig serialization contract."""

    def test_get_config_roundtrip(self):
        from spotify_ai.ai.abstract.aws_bedrock import AWSBedrockConfig

        cfg = AWSBedrockConfig(
            model_id="claude-v2",
            region="us-west-2",
            claude_model_id="anthropic.claude-3",
            fallback_model_id="amazon.nova",
        )
        d = cfg.get_config()
        assert d["model_id"] == "claude-v2"
        assert d["region"] == "us-west-2"
        assert d["claude_model_id"] == "anthropic.claude-3"
        assert d["fallback_model_id"] == "amazon.nova"

    def test_get_config_defaults(self):
        from spotify_ai.ai.abstract.aws_bedrock import AWSBedrockConfig

        cfg = AWSBedrockConfig(model_id="m1")
        d = cfg.get_config()
        assert d["region"] == "us-east-1"

    def test_factory_create_config_populates_all_fields(self, aws_config_dict):
        from spotify_ai.ai.abstract.aws_bedrock import AWSBedrockConfig

        cfg = LLMClientFactory.create_config("aws", aws_config_dict)
        assert isinstance(cfg, AWSBedrockConfig)
        d = cfg.get_config()
        assert d["model_id"] == aws_config_dict["model_id"]
        assert d["region"] == aws_config_dict["region"]
        assert "claude_model_id" in d
        assert "fallback_model_id" in d


class TestOracleGenAIConfigContract:
    """Verify OracleGenAIConfig serialization contract."""

    def test_get_config_roundtrip(self):
        from spotify_ai.ai.abstract.oracle_genai import OracleGenAIConfig

        cfg = OracleGenAIConfig(
            endpoint="https://example.com",
            compartment_id="ocid1..xxx",
            model_id="cohere.command-r-plus",
        )
        d = cfg.get_config()
        assert d["endpoint"] == "https://example.com"
        assert d["compartment_id"] == "ocid1..xxx"
        assert d["model_id"] == "cohere.command-r-plus"

    def test_get_config_defaults(self):
        from spotify_ai.ai.abstract.oracle_genai import OracleGenAIConfig

        cfg = OracleGenAIConfig(endpoint="https://e.com", compartment_id="ocid1..x")
        d = cfg.get_config()
        assert d["model_id"] == "cohere.command-r-plus"

    def test_factory_create_config_populates_all_fields(self, oracle_config_dict):
        from spotify_ai.ai.abstract.oracle_genai import OracleGenAIConfig

        cfg = LLMClientFactory.create_config("oracle", oracle_config_dict)
        assert isinstance(cfg, OracleGenAIConfig)
        d = cfg.get_config()
        assert d["endpoint"] == oracle_config_dict["endpoint"]
        assert d["compartment_id"] == oracle_config_dict["compartment_id"]


class TestAlibabaTongyiConfigContract:
    """Verify AlibabaTongyiConfig serialization contract."""

    def test_get_config_roundtrip(self):
        from spotify_ai.ai.abstract.alibaba_tongyi import AlibabaTongyiConfig

        cfg = AlibabaTongyiConfig(
            api_key="sk-abc",
            endpoint="https://custom.example.com",
            model_id="qwen-max",
        )
        d = cfg.get_config()
        assert d["api_key"] == "sk-abc"
        assert d["endpoint"] == "https://custom.example.com"
        assert d["model_id"] == "qwen-max"

    def test_factory_create_config_populates_all_fields(self, alibaba_config_dict):
        from spotify_ai.ai.abstract.alibaba_tongyi import AlibabaTongyiConfig

        cfg = LLMClientFactory.create_config("alibaba", alibaba_config_dict)
        assert isinstance(cfg, AlibabaTongyiConfig)
        d = cfg.get_config()
        assert d["api_key"] == alibaba_config_dict["api_key"]


class TestAzureOpenAIConfigContract:
    """Verify AzureOpenAIConfig serialization contract."""

    def test_get_config_roundtrip(self):
        from spotify_ai.ai.abstract.azure_openai import AzureOpenAIConfig

        cfg = AzureOpenAIConfig(
            endpoint="https://x.openai.azure.com",
            api_key="key-xyz",
            deployment_name="gpt-4-turbo",
            api_version="2024-06-01",
        )
        d = cfg.get_config()
        assert d["endpoint"] == "https://x.openai.azure.com"
        assert d["api_key"] == "key-xyz"
        assert d["deployment_name"] == "gpt-4-turbo"
        assert d["api_version"] == "2024-06-01"

    def test_get_config_defaults(self):
        from spotify_ai.ai.abstract.azure_openai import AzureOpenAIConfig

        cfg = AzureOpenAIConfig(
            endpoint="https://e.com", api_key="k", deployment_name="d"
        )
        d = cfg.get_config()
        assert d["api_version"] == "2024-02-15-preview"

    def test_factory_create_config_populates_all_fields(self, azure_config_dict):
        from spotify_ai.ai.abstract.azure_openai import AzureOpenAIConfig

        cfg = LLMClientFactory.create_config("azure", azure_config_dict)
        assert isinstance(cfg, AzureOpenAIConfig)
        d = cfg.get_config()
        assert d["endpoint"] == azure_config_dict["endpoint"]
        assert d["deployment_name"] == azure_config_dict["deployment_name"]


class TestGoogleVertexAIConfigContract:
    """Verify GoogleVertexAIConfig serialization contract."""

    def test_get_config_roundtrip(self):
        from spotify_ai.ai.abstract.google_vertexai import GoogleVertexAIConfig

        cfg = GoogleVertexAIConfig(
            project_id="proj-123",
            location="europe-west4",
            model_id="gemini-1.5-flash",
        )
        d = cfg.get_config()
        assert d["project_id"] == "proj-123"
        assert d["location"] == "europe-west4"
        assert d["model_id"] == "gemini-1.5-flash"

    def test_get_config_defaults(self):
        from spotify_ai.ai.abstract.google_vertexai import GoogleVertexAIConfig

        cfg = GoogleVertexAIConfig(project_id="p")
        d = cfg.get_config()
        assert d["location"] == "us-central1"
        assert d["model_id"] == "gemini-1.5-pro"

    def test_factory_create_config_populates_all_fields(self, google_config_dict):
        from spotify_ai.ai.abstract.google_vertexai import GoogleVertexAIConfig

        cfg = LLMClientFactory.create_config("google", google_config_dict)
        assert isinstance(cfg, GoogleVertexAIConfig)
        d = cfg.get_config()
        assert d["project_id"] == google_config_dict["project_id"]
        assert d["location"] == google_config_dict["location"]


# ==============================================================================
# AWS Bedrock contract tests — patching boto3.client (boto3 IS installed)
# ==============================================================================


class TestAWSBedrockImplementation:
    """Verify AWS Bedrock LLM client construction (mocked)."""

    def test_client_construction(self):
        client = LLMClientFactory.create_client(
            "aws",
            {
                "model_id": "anthropic.claude-sonnet-5-v2:0",
                "region": "us-east-1",
            },
        )
        assert client._region == "us-east-1"


class TestAWSBedrockContract:
    """Contract tests for AWS Bedrock client — method signatures, types, and error handling."""

    @pytest.fixture(autouse=True)
    def _mock_boto3(self):
        """Patch boto3.client to return a mock bedrock client. No sys.modules replacement."""
        mock_bedrock = MagicMock()
        mock_bedrock.list_foundation_models.return_value = {"modelSummaries": []}
        mock_bedrock.converse.return_value = {
            "output": {
                "message": {
                    "role": "assistant",
                    "content": [{"text": "Paris is the capital of France."}],
                    "stopReason": "end_turn",
                },
            },
            "usage": {"inputTokens": 10, "outputTokens": 5, "totalTokens": 15},
        }
        mock_bedrock.converse_stream.return_value = {
            "stream": [
                {"contentBlockDelta": {"delta": {"text": "Paris "}}},
                {"contentBlockDelta": {"delta": {"text": "is the capital."}}},
            ],
        }

        with patch("boto3.client", return_value=mock_bedrock):
            self._mock_bedrock = mock_bedrock
            yield

    @pytest.fixture
    def client(self, aws_config_dict):
        """Create a mocked AWS Bedrock client via the factory."""
        return LLMClientFactory.create_client("aws", aws_config_dict)

    # --- Construction & config tests ---

    def test_factory_create_client_returns_aws_client(self, client):
        from spotify_ai.ai.abstract.aws_bedrock import AWSBedrockClient

        assert isinstance(client, AWSBedrockClient)
        assert isinstance(client, LLMClient)

    def test_constructor_stores_config_fields(self, client):
        assert client._region == "us-east-1"
        assert client._model_id == "anthropic.claude-sonnet-5-v2:0"

    def test_constructor_defaults(self):
        """Verify defaults when config dict is empty."""
        with patch("boto3.client"):
            from spotify_ai.ai.abstract.aws_bedrock import AWSBedrockClient

            client = AWSBedrockClient({})
            assert client._region == "us-east-1"
            assert client._claude_model_id == "anthropic.claude-sonnet-5-v2:0"
            assert client._fallback_model_id == "amazon.nova-lite-v1:0"

    # --- invoke contract ---

    @pytest.mark.asyncio
    async def test_invoke_returns_string(self, client, sample_messages):
        result = await client.invoke("You are helpful.", sample_messages)
        assert isinstance(result, str)
        assert "Paris" in result

    @pytest.mark.asyncio
    async def test_invoke_passes_temperature_and_top_p(self, client, sample_messages):
        """verify kwargs are forwarded to inference_config"""
        result = await client.invoke("sys", sample_messages, temperature=0.3, top_p=0.9)
        assert isinstance(result, str)
        call_args = self._mock_bedrock.converse.call_args
        ic = call_args[1]["inferenceConfig"]
        assert ic["temperature"] == 0.3
        assert ic["topP"] == 0.9

    @pytest.mark.asyncio
    async def test_invoke_empty_messages(self, client):
        result = await client.invoke("sys", [])
        assert isinstance(result, str)

    @pytest.mark.asyncio
    async def test_invoke_no_content_blocks(self, client):
        self._mock_bedrock.converse.return_value = {
            "output": {"message": {"content": []}},
            "usage": {},
        }
        result = await client.invoke("sys", [{"role": "user", "content": "hi"}])
        assert result == ""

    # --- invoke_with_tools contract ---

    @pytest.mark.asyncio
    async def test_invoke_with_tools_returns_llm_response(
        self, client, sample_messages, sample_tools
    ):
        result = await client.invoke_with_tools("sys", sample_messages, sample_tools)
        assert isinstance(result, LLMResponse)
        assert isinstance(result.text, str)
        assert isinstance(result.tool_calls, list)

    @pytest.mark.asyncio
    async def test_invoke_with_tools_parses_tool_use(self, client):
        self._mock_bedrock.converse.return_value = {
            "output": {
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "toolUse": {
                                "toolUseId": "tooluse_abc123",
                                "name": "get_weather",
                                "input": {"location": "Paris"},
                            }
                        }
                    ],
                    "stopReason": "tool_use",
                },
            },
            "usage": {"inputTokens": 20, "outputTokens": 10, "totalTokens": 30},
        }
        result = await client.invoke_with_tools(
            "sys",
            [{"role": "user", "content": "weather?"}],
            [{"name": "get_weather"}],
        )
        assert result.stop_reason == "tool_use"
        assert len(result.tool_calls) == 1
        assert result.tool_calls[0].name == "get_weather"
        assert result.tool_calls[0].id == "tooluse_abc123"
        assert result.tool_calls[0].input == {"location": "Paris"}
        assert result.usage["totalTokens"] == 30

    @pytest.mark.asyncio
    async def test_invoke_with_tools_mixed_content(self, client):
        """Tool use and text can appear together in content blocks."""
        self._mock_bedrock.converse.return_value = {
            "output": {
                "message": {
                    "role": "assistant",
                    "content": [
                        {"text": "Let me look that up."},
                        {
                            "toolUse": {
                                "toolUseId": "tu_1",
                                "name": "search",
                                "input": {"q": "test"},
                            }
                        },
                    ],
                },
            },
            "usage": {},
        }
        result = await client.invoke_with_tools(
            "sys",
            [{"role": "user", "content": "search"}],
            [{"name": "search"}],
        )
        assert "Let me look that up" in result.text
        assert len(result.tool_calls) == 1

    # --- stream contract ---

    @pytest.mark.asyncio
    async def test_stream_returns_async_generator(self, client, sample_messages):
        gen = client.stream("sys", sample_messages)
        chunks = await _collect_stream(gen)
        assert len(chunks) > 0
        assert all(isinstance(c, str) for c in chunks)
        assert "".join(chunks) == "Paris is the capital."

    @pytest.mark.asyncio
    async def test_stream_no_text_deltas(self, client, sample_messages):
        """Stream with no text deltas should yield nothing."""
        self._mock_bedrock.converse_stream.return_value = {
            "stream": [{"contentBlockDelta": {"delta": {}}}],
        }
        gen = client.stream("sys", sample_messages)
        chunks = await _collect_stream(gen)
        assert chunks == []

    # --- health_check contract ---

    @pytest.mark.asyncio
    async def test_health_check_returns_bool(self, client):
        result = await client.health_check()
        assert isinstance(result, bool)
        assert result is True

    @pytest.mark.asyncio
    async def test_health_check_returns_false_on_exception(self, client):
        self._mock_bedrock.list_foundation_models.side_effect = RuntimeError("down")
        result = await client.health_check()
        assert result is False

    # --- error handling ---

    def test_missing_boto3_raises_runtime_error(self):
        """If boto3 is not installed, RuntimeError is raised on construction."""
        import spotify_ai.ai.abstract.aws_bedrock as aws_mod

        with patch.dict("sys.modules", {"boto3": None}):
            importlib.reload(aws_mod)
            try:
                aws_mod.AWSBedrockClient({"region": "us-east-1"})
                assert False, "Expected RuntimeError"
            except RuntimeError as exc:
                assert "boto3" in str(exc).lower()

        importlib.reload(aws_mod)

    @pytest.mark.asyncio
    async def test_invoke_wraps_api_error(self, client):
        """When the Bedrock API itself raises, it should be wrapped in RuntimeError."""
        self._mock_bedrock.converse.side_effect = RuntimeError("service unavailable")
        try:
            await client.invoke("sys", [{"role": "user", "content": "hi"}])
            assert False, "Expected RuntimeError"
        except RuntimeError as exc:
            assert "Bedrock API error" in str(exc)


# ==============================================================================
# Oracle GenAI contract tests — patching oci functions (oci IS installed)
# ==============================================================================


class TestOracleGenAIImplementation:
    """Verify Oracle GenAI client construction (mocked)."""

    def test_client_construction(self):
        """Oracle client should init without requiring real SDK when mocked."""
        with patch.dict("sys.modules", {"oci": MagicMock()}):
            import spotify_ai.ai.abstract.oracle_genai as oracle_genai

            importlib.reload(oracle_genai)
            client = LLMClientFactory.create_client(
                "oracle",
                {
                    "endpoint": "https://inference.generativeai.us-chicago-1.oci.oraclecloud.com",
                    "compartment_id": "ocid1.compartment..xxxx",
                    "model_id": "cohere.command-r-plus",
                },
            )
            assert "oraclecloud.com" in client._endpoint
            importlib.reload(oracle_genai)


class TestOracleGenAIContract:
    """Contract tests for Oracle GenAI client — method signatures, types, and error handling."""

    @pytest.fixture(autouse=True)
    def _mock_oci(self):
        """Patch oci functions so no real Oracle calls are made. No sys.modules replacement."""
        mock_inference_client = MagicMock()

        # Default generate_text response
        mock_gen_resp = MagicMock()
        mock_gen_resp.data.inference_response = [
            MagicMock(generated_texts=[MagicMock(text="Paris is the capital.")])
        ]
        mock_inference_client.generate_text.return_value = mock_gen_resp

        # Default chat response for invoke_with_tools
        mock_chat_data = MagicMock()
        mock_chat_data.text = "Using tools"
        mock_chat_data.tool_calls = []
        mock_chat_data.finish_reason = None
        mock_chat_resp = MagicMock()
        mock_chat_resp.data = mock_chat_data
        mock_inference_client.chat.return_value = mock_chat_resp

        with (
            patch("oci.config.from_file", return_value={}),
            patch(
                "oci.generative_ai_inference.GenerativeAiInferenceClient",
                return_value=mock_inference_client,
            ),
        ):
            self._mock_inference = mock_inference_client
            yield

    @pytest.fixture
    def client(self, oracle_config_dict):
        return LLMClientFactory.create_client("oracle", oracle_config_dict)

    # --- Construction & factory ---

    def test_factory_create_client_returns_oracle_client(self, client):
        # The construction tests reload oracle_genai, which recreates the class
        # object; assert on identity-agnostic properties instead of isinstance
        # against a possibly-stale import.
        assert type(client).__name__ == "OracleGenAIClient"
        assert type(client).__module__ == "spotify_ai.ai.abstract.oracle_genai"
        assert isinstance(client, LLMClient)

    def test_constructor_stores_config_fields(self, client):
        assert "oraclecloud.com" in client._endpoint
        assert client._compartment_id == "ocid1.compartment..xxxx"

    def test_constructor_aliases_create_client(self):
        """create_client via oracle_genai alias should work."""
        with (
            patch("oci.config.from_file", return_value={}),
            patch("oci.generative_ai_inference.GenerativeAiInferenceClient"),
        ):
            client = LLMClientFactory.create_client(
                "oracle_genai",
                {
                    "endpoint": "https://ep.com",
                    "compartment_id": "ocid",
                    "model_id": "cohere.command-r-plus",
                },
            )
            assert client._endpoint == "https://ep.com"

    # --- invoke contract ---

    @pytest.mark.asyncio
    async def test_invoke_returns_string(self, client, sample_messages):
        result = await client.invoke("You are helpful.", sample_messages)
        assert isinstance(result, str)
        assert "Paris" in result

    @pytest.mark.asyncio
    async def test_invoke_empty_messages(self, client):
        result = await client.invoke("sys prompt", [])
        assert isinstance(result, str)

    @pytest.mark.asyncio
    async def test_invoke_handles_missing_data(self, client):
        """When response has no data, return empty string."""
        mock_resp = MagicMock()
        mock_resp.data = None
        self._mock_inference.generate_text.return_value = mock_resp
        result = await client.invoke("sys", [{"role": "user", "content": "hi"}])
        assert result == ""

    @pytest.mark.asyncio
    async def test_invoke_passes_kwargs(self, client, sample_messages):
        result = await client.invoke("sys", sample_messages, temperature=0.1, top_p=0.5)
        assert isinstance(result, str)

    # --- invoke_with_tools contract ---

    @pytest.mark.asyncio
    async def test_invoke_with_tools_returns_llm_response(
        self, client, sample_messages, sample_tools
    ):
        result = await client.invoke_with_tools("sys", sample_messages, sample_tools)
        assert isinstance(result, LLMResponse)
        assert isinstance(result.text, str)
        assert isinstance(result.tool_calls, list)

    @pytest.mark.asyncio
    async def test_invoke_with_tools_parses_tool_calls(self, client):
        mock_tool_call = MagicMock()
        mock_tool_call.name = "get_weather"
        mock_tool_call.parameters = {"location": "London"}

        mock_chat_data = MagicMock()
        mock_chat_data.text = "Calling tool"
        mock_chat_data.tool_calls = [mock_tool_call]
        mock_chat_data.finish_reason = "COMPLETE"
        chat_resp = MagicMock()
        chat_resp.data = mock_chat_data
        self._mock_inference.chat.return_value = chat_resp

        result = await client.invoke_with_tools(
            "sys",
            [{"role": "user", "content": "weather London?"}],
            [{"name": "get_weather", "description": "Get weather"}],
        )
        assert len(result.tool_calls) == 1
        assert result.tool_calls[0].name == "get_weather"
        assert result.tool_calls[0].input == {"location": "London"}
        assert result.stop_reason == "COMPLETE"

    @pytest.mark.asyncio
    async def test_invoke_with_tools_empty_tools(self, client):
        result = await client.invoke_with_tools(
            "sys", [{"role": "user", "content": "hi"}], []
        )
        assert isinstance(result, LLMResponse)

    @pytest.mark.asyncio
    async def test_invoke_with_tools_uses_system_prompt_as_fallback(self, client):
        """When messages are empty, system_prompt becomes the message."""
        result = await client.invoke_with_tools(
            "use this as message", [], [{"name": "test"}]
        )
        assert isinstance(result, LLMResponse)

    # --- stream contract ---

    @pytest.mark.asyncio
    async def test_stream_returns_async_generator(self, client, sample_messages):
        mock_event1 = MagicMock(text="Hello ")
        mock_event2 = MagicMock(text="world")
        mock_stream_resp = MagicMock()
        mock_stream_resp.data.events.return_value = [mock_event1, mock_event2]
        self._mock_inference.generate_text.return_value = mock_stream_resp

        gen = client.stream("sys", sample_messages)
        chunks = await _collect_stream(gen)
        assert chunks == ["Hello ", "world"]

    @pytest.mark.asyncio
    async def test_stream_empty_response(self, client, sample_messages):
        mock_stream_resp = MagicMock()
        mock_stream_resp.data.events.return_value = []
        self._mock_inference.generate_text.return_value = mock_stream_resp

        gen = client.stream("sys", sample_messages)
        chunks = await _collect_stream(gen)
        assert chunks == []

    # --- health_check contract ---

    @pytest.mark.asyncio
    async def test_health_check_returns_bool(self, client):
        result = await client.health_check()
        assert isinstance(result, bool)

    @pytest.mark.asyncio
    async def test_health_check_returns_false_on_exception(self, client):
        self._mock_inference.generate_text.side_effect = RuntimeError("down")
        result = await client.health_check()
        assert result is False

    # --- error handling ---

    def test_missing_oci_raises_runtime_error(self):
        import spotify_ai.ai.abstract.oracle_genai as oracle_mod

        with patch.dict("sys.modules", {"oci": None}):
            importlib.reload(oracle_mod)
            try:
                oracle_mod.OracleGenAIClient({"endpoint": "e", "compartment_id": "c"})
                assert False, "Expected RuntimeError"
            except RuntimeError as exc:
                assert "oci" in str(exc).lower()

        importlib.reload(oracle_mod)

    @pytest.mark.asyncio
    async def test_tool_calling_import_error_raises_not_implemented(self):
        """If oci SDK version doesn't support chat, invoke_with_tools raises NotImplementedError."""
        mock_oci = MagicMock()
        mock_oci.config.from_file.return_value = {}
        mock_inference = MagicMock()
        mock_oci.generative_ai_inference.GenerativeAiInferenceClient.return_value = (
            mock_inference
        )
        mock_oci.generative_ai_inference.models = _NoChatModels()

        import spotify_ai.ai.abstract.oracle_genai as oracle_mod

        # Shadow the full dotted names too — earlier tests cache the real
        # ``oci.generative_ai_inference.models`` submodule in sys.modules, and
        # a top-level-only ``oci`` patch would let the from-import resolve it.
        with patch.dict(
            "sys.modules",
            {
                "oci": mock_oci,
                "oci.generative_ai_inference": mock_oci.generative_ai_inference,
                "oci.generative_ai_inference.models": (
                    mock_oci.generative_ai_inference.models
                ),
            },
        ):
            importlib.reload(oracle_mod)
            client = oracle_mod.OracleGenAIClient(
                {
                    "endpoint": "https://e.com",
                    "compartment_id": "ocid",
                }
            )
            try:
                await client.invoke_with_tools(
                    "sys",
                    [{"role": "user", "content": "hi"}],
                    [{"name": "test"}],
                )
                assert False, "Expected NotImplementedError"
            except NotImplementedError as exc:
                assert "oci>=2.130" in str(exc)

        importlib.reload(oracle_mod)


# ==============================================================================
# Alibaba Tongyi contract tests — patching dashscope.Generation.call (dashscope IS installed)
# ==============================================================================


class TestAlibabaTongyiContract:
    """Contract tests for Alibaba Tongyi client — method signatures, types, and error handling."""

    @pytest.fixture(autouse=True)
    def _mock_dashscope(self):
        """Patch dashscope.Generation.call so no real API calls are made."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.message = ""
        mock_response.output = MagicMock()
        mock_response.output.text = "Paris is the capital of France."
        mock_response.output.tool_calls = None

        with patch("dashscope.Generation.call", return_value=mock_response):
            self._dashscope_response = mock_response
            yield

    @pytest.fixture
    def client(self, alibaba_config_dict):
        return LLMClientFactory.create_client("alibaba", alibaba_config_dict)

    # --- Construction & factory ---

    def test_factory_create_client_returns_alibaba_client(self, client):
        from spotify_ai.ai.abstract.alibaba_tongyi import AlibabaTongyiClient

        assert isinstance(client, AlibabaTongyiClient)
        assert isinstance(client, LLMClient)

    def test_constructor_stores_config_fields(self, client):
        assert client._api_key == "sk-test-key"
        assert client._model_id == "qwen-plus"

    def test_constructor_aliases_create_client(self):
        """create_client via alibaba_tongyi alias should work."""
        with patch("dashscope.Generation"):
            client = LLMClientFactory.create_client(
                "alibaba_tongyi",
                {
                    "api_key": "sk-xxx",
                    "endpoint": "https://ep.example.com",
                    "model_id": "qwen-max",
                },
            )
            assert client._api_key == "sk-xxx"
            assert client._model_id == "qwen-max"

    # --- invoke contract ---

    @pytest.mark.asyncio
    async def test_invoke_returns_string(self, client, sample_messages):
        result = await client.invoke("You are helpful.", sample_messages)
        assert isinstance(result, str)
        assert "Paris" in result

    @pytest.mark.asyncio
    async def test_invoke_empty_system_prompt(self, client, sample_messages):
        result = await client.invoke("", sample_messages)
        assert isinstance(result, str)

    @pytest.mark.asyncio
    async def test_invoke_api_error_raises_runtime_error(self, client):
        error_response = MagicMock()
        error_response.status_code = 400
        error_response.message = "Invalid request"

        import dashscope

        with patch.object(dashscope.Generation, "call", return_value=error_response):
            try:
                await client.invoke("sys", [{"role": "user", "content": "hi"}])
                assert False, "Expected RuntimeError"
            except RuntimeError as exc:
                assert "Tongyi API error" in str(exc)

    @pytest.mark.asyncio
    async def test_invoke_error_no_message(self, client):
        """When response.message is falsy, the error message says 'Unknown error'."""
        error_response = MagicMock()
        error_response.status_code = 500
        error_response.message = None

        import dashscope

        with patch.object(dashscope.Generation, "call", return_value=error_response):
            try:
                await client.invoke("sys", [{"role": "user", "content": "hi"}])
                assert False, "Expected RuntimeError"
            except RuntimeError as exc:
                assert "Tongyi API error" in str(exc)
                assert "Unknown error" in str(exc)

    # --- invoke_with_tools contract ---

    @pytest.mark.asyncio
    async def test_invoke_with_tools_returns_llm_response(
        self, client, sample_messages, sample_tools
    ):
        result = await client.invoke_with_tools("sys", sample_messages, sample_tools)
        assert isinstance(result, LLMResponse)
        assert isinstance(result.text, str)
        assert isinstance(result.tool_calls, list)

    @pytest.mark.asyncio
    async def test_invoke_with_tools_parses_tool_calls(self, client):
        """Test parsing tool_calls from the response output."""
        fn_attr = MagicMock()
        fn_attr.name = "get_weather"
        fn_attr.arguments = '{"location": "Paris"}'

        tc_attr = MagicMock()
        tc_attr.function = fn_attr

        tool_response = MagicMock()
        tool_response.status_code = 200
        tool_response.message = ""
        tool_response.output = MagicMock()
        tool_response.output.text = "Calling function"
        tool_response.output.tool_calls = [tc_attr]

        import dashscope

        with patch.object(dashscope.Generation, "call", return_value=tool_response):
            result = await client.invoke_with_tools(
                "sys",
                [{"role": "user", "content": "weather?"}],
                [{"name": "get_weather"}],
            )
        assert len(result.tool_calls) == 1
        assert result.tool_calls[0].name == "get_weather"
        assert result.tool_calls[0].input == {"location": "Paris"}

    @pytest.mark.asyncio
    async def test_invoke_with_tools_api_error(self, client):
        error_response = MagicMock()
        error_response.status_code = 401
        error_response.message = "Unauthorized"

        import dashscope

        with patch.object(dashscope.Generation, "call", return_value=error_response):
            try:
                await client.invoke_with_tools(
                    "sys", [{"role": "user", "content": "hi"}], []
                )
                assert False, "Expected RuntimeError"
            except RuntimeError as exc:
                assert "Tongyi API error" in str(exc)

    @pytest.mark.asyncio
    async def test_invoke_with_tools_invalid_json_args(self, client):
        """Tool call args that are not valid JSON should raise JSONDecodeError."""
        fn_attr = MagicMock()
        fn_attr.name = "bad_tool"
        fn_attr.arguments = "not valid json {{{"

        tc_attr = MagicMock()
        tc_attr.function = fn_attr

        bad_json_response = MagicMock()
        bad_json_response.status_code = 200
        bad_json_response.message = ""
        bad_json_response.output = MagicMock()
        bad_json_response.output.text = ""
        bad_json_response.output.tool_calls = [tc_attr]

        import dashscope
        import json

        with patch.object(dashscope.Generation, "call", return_value=bad_json_response):
            try:
                await client.invoke_with_tools(
                    "sys",
                    [{"role": "user", "content": "bad tool"}],
                    [{"name": "bad_tool"}],
                )
                assert False, "Expected JSONDecodeError"
            except json.JSONDecodeError:
                pass

    # --- stream contract ---

    @pytest.mark.asyncio
    async def test_stream_returns_async_generator(self, client, sample_messages):
        mock_chunk1 = MagicMock()
        mock_chunk1.status_code = 200
        mock_chunk1.output = MagicMock(text="Hello ")
        mock_chunk2 = MagicMock()
        mock_chunk2.status_code = 200
        mock_chunk2.output = MagicMock(text="world")

        import dashscope

        with patch.object(
            dashscope.Generation, "call", return_value=[mock_chunk1, mock_chunk2]
        ):
            gen = client.stream("sys", sample_messages)
            chunks = await _collect_stream(gen)
            assert chunks == ["Hello ", "world"]

    @pytest.mark.asyncio
    async def test_stream_error_chunk_raises(self, client, sample_messages):
        error_chunk = MagicMock()
        error_chunk.status_code = 429
        error_chunk.message = "Rate limited"
        error_chunk.output = MagicMock()
        error_chunk.output.text = None

        import dashscope

        with patch.object(dashscope.Generation, "call", return_value=[error_chunk]):
            try:
                gen = client.stream("sys", sample_messages)
                await _collect_stream(gen)
                assert False, "Expected RuntimeError"
            except RuntimeError as exc:
                assert "Tongyi API error" in str(exc)

    # --- health_check contract ---

    @pytest.mark.asyncio
    async def test_health_check_returns_bool(self, client):
        result = await client.health_check()
        assert isinstance(result, bool)
        assert result is True

    @pytest.mark.asyncio
    async def test_health_check_returns_false_on_non_200(self, client):
        error_resp = MagicMock()
        error_resp.status_code = 503

        import dashscope

        with patch.object(dashscope.Generation, "call", return_value=error_resp):
            result = await client.health_check()
            assert result is False

    @pytest.mark.asyncio
    async def test_health_check_returns_false_on_exception(self, client):
        import dashscope

        with patch.object(
            dashscope.Generation, "call", side_effect=RuntimeError("down")
        ):
            result = await client.health_check()
            assert result is False

    # --- error handling ---

    def test_missing_dashscope_raises_runtime_error(self):
        import spotify_ai.ai.abstract.alibaba_tongyi as alibaba_mod

        with patch.dict("sys.modules", {"dashscope": None}):
            importlib.reload(alibaba_mod)
            try:
                alibaba_mod.AlibabaTongyiClient({"api_key": "k"})
                assert False, "Expected RuntimeError"
            except RuntimeError as exc:
                assert "dashscope" in str(exc).lower()

        importlib.reload(alibaba_mod)


# ==============================================================================
# Azure OpenAI contract tests — openai is NOT installed, use sys.modules replacement
# ==============================================================================


class TestAzureOpenAIContract:
    """Contract tests for Azure OpenAI client — method signatures, types, and error handling.

    Since `openai` is NOT installed in this environment, we use sys.modules
    replacement + module reload for all Azure tests.
    """

    # ------------------------------------------------------------------
    # Mock helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _make_mock_openai(completion_response=None, stream_items=None):
        """Build a mock openai module suitable for patching sys.modules."""
        mock_openai = MagicMock()
        mock_async_azure_cls = MagicMock()
        mock_instance = MagicMock()

        # Default invoke / invoke_with_tools response
        if completion_response is not None:
            mock_completion = completion_response
        else:
            mock_choice = MagicMock()
            mock_choice.message.content = "Paris is the capital of France."
            mock_choice.message.tool_calls = None
            mock_choice.finish_reason = "stop"
            mock_usage = MagicMock()
            mock_usage.prompt_tokens = 15
            mock_usage.completion_tokens = 8
            mock_usage.total_tokens = 23
            mock_completion = MagicMock()
            mock_completion.choices = [mock_choice]
            mock_completion.usage = mock_usage

        # Default: non-streaming completion. Stream tests override `create`
        # with `_make_async_stream(...)` directly, so no side_effect list here —
        # isolated invoke() calls would otherwise pop the stream item first.
        mock_instance.chat.completions.create = AsyncMock(return_value=mock_completion)
        mock_async_azure_cls.return_value = mock_instance
        mock_openai.AsyncAzureOpenAI = mock_async_azure_cls
        return mock_openai

    @staticmethod
    def _make_delta_chunk(text):
        """Create a streaming chunk with delta content."""
        chunk = MagicMock()
        chunk.choices = [MagicMock()]
        chunk.choices[0].delta.content = text
        return chunk

    # ------------------------------------------------------------------
    # Fixtures
    # ------------------------------------------------------------------

    @pytest.fixture(autouse=True)
    def _setup_azure_mocks(self):
        """Replace openai in sys.modules and reload azure_openai + factory."""
        mock_openai = self._make_mock_openai()

        with patch.dict("sys.modules", {"openai": mock_openai}):
            import spotify_ai.ai.abstract.azure_openai as azure_mod
            import spotify_ai.ai.abstract.factory as factory_mod

            importlib.reload(azure_mod)
            importlib.reload(factory_mod)
            yield
            importlib.reload(azure_mod)
            importlib.reload(factory_mod)

    @pytest.fixture
    def client(self, azure_config_dict):
        return LLMClientFactory.create_client("azure", azure_config_dict)

    # --- Construction & factory ---

    def test_factory_create_client_returns_azure_client(self, client):
        from spotify_ai.ai.abstract.azure_openai import AzureOpenAIClient

        assert isinstance(client, AzureOpenAIClient)
        assert isinstance(client, LLMClient)

    def test_constructor_stores_config_fields(self, client):
        assert client._endpoint == "https://my-resource.openai.azure.com"
        assert client._deployment_name == "gpt-4"

    def test_constructor_aliases_create_client(self):
        """create_client via azure_openai alias should work."""
        mock_openai = self._make_mock_openai()
        with patch.dict("sys.modules", {"openai": mock_openai}):
            import spotify_ai.ai.abstract.azure_openai as azure_mod
            import spotify_ai.ai.abstract.factory as factory_mod

            importlib.reload(azure_mod)
            importlib.reload(factory_mod)
            client = LLMClientFactory.create_client(
                "azure_openai",
                {
                    "endpoint": "https://ep2.com",
                    "api_key": "key456",
                    "deployment_name": "gpt-4o",
                },
            )
            assert client._deployment_name == "gpt-4o"
            importlib.reload(azure_mod)
            importlib.reload(factory_mod)

    # --- invoke contract ---

    @pytest.mark.asyncio
    async def test_invoke_returns_string(self, client, sample_messages):
        result = await client.invoke("You are helpful.", sample_messages)
        assert isinstance(result, str)
        assert "Paris" in result

    @pytest.mark.asyncio
    async def test_invoke_empty_choices_returns_empty_string(self, client):
        """When choices is empty, invoke returns ''."""
        mock_completion = MagicMock()
        mock_completion.choices = []
        client._client.chat.completions.create = AsyncMock(return_value=mock_completion)
        result = await client.invoke("sys", [{"role": "user", "content": "hi"}])
        assert result == ""

    @pytest.mark.asyncio
    async def test_invoke_passes_temperature(self, client, sample_messages):
        result = await client.invoke("sys", sample_messages, temperature=0.2)
        assert isinstance(result, str)
        call_args = client._client.chat.completions.create.call_args
        assert call_args[1]["temperature"] == 0.2

    # --- invoke_with_tools contract ---

    @pytest.mark.asyncio
    async def test_invoke_with_tools_returns_llm_response(
        self, client, sample_messages, sample_tools
    ):
        result = await client.invoke_with_tools("sys", sample_messages, sample_tools)
        assert isinstance(result, LLMResponse)
        assert isinstance(result.text, str)
        assert isinstance(result.tool_calls, list)

    @pytest.mark.asyncio
    async def test_invoke_with_tools_parses_tool_calls(self, client):
        func = MagicMock()
        func.name = "get_weather"
        func.arguments = '{"location": "Tokyo"}'

        tc = MagicMock()
        tc.id = "call_abc123"
        tc.function = func

        message = MagicMock()
        message.content = None
        message.tool_calls = [tc]

        choice = MagicMock()
        choice.message = message
        choice.finish_reason = "tool_calls"

        usage = MagicMock()
        usage.prompt_tokens = 20
        usage.completion_tokens = 10
        usage.total_tokens = 30

        completion = MagicMock()
        completion.choices = [choice]
        completion.usage = usage

        client._client.chat.completions.create = AsyncMock(return_value=completion)

        result = await client.invoke_with_tools(
            "sys",
            [{"role": "user", "content": "weather Tokyo?"}],
            [{"name": "get_weather"}],
        )
        assert len(result.tool_calls) == 1
        assert result.tool_calls[0].name == "get_weather"
        assert result.tool_calls[0].id == "call_abc123"
        assert result.tool_calls[0].input == {"location": "Tokyo"}
        assert result.stop_reason == "tool_calls"
        assert result.usage["total_tokens"] == 30

    @pytest.mark.asyncio
    async def test_invoke_with_tools_null_content(self, client):
        """When message.content is None, text should be ''."""
        choice = MagicMock()
        choice.message.content = None
        choice.message.tool_calls = None
        choice.finish_reason = "stop"

        completion = MagicMock()
        completion.choices = [choice]
        completion.usage = None

        client._client.chat.completions.create = AsyncMock(return_value=completion)

        result = await client.invoke_with_tools(
            "sys", [{"role": "user", "content": "hi"}], []
        )
        assert result.text == ""
        assert result.usage["total_tokens"] == 0

    # --- stream contract ---

    @pytest.mark.asyncio
    async def test_stream_returns_async_generator(self, client, sample_messages):
        chunk1 = self._make_delta_chunk("Hello ")
        chunk2 = self._make_delta_chunk("world")

        client._client.chat.completions.create = _make_async_stream(chunk1, chunk2)

        gen = client.stream("sys", sample_messages)
        chunks = await _collect_stream(gen)
        assert chunks == ["Hello ", "world"]

    @pytest.mark.asyncio
    async def test_stream_skips_empty_delta(self, client, sample_messages):
        """Chunks with no delta content should be skipped."""
        empty_chunk = MagicMock()
        empty_chunk.choices = [MagicMock()]
        empty_chunk.choices[0].delta.content = None

        text_chunk = self._make_delta_chunk("Only text")

        client._client.chat.completions.create = _make_async_stream(
            empty_chunk, text_chunk
        )

        gen = client.stream("sys", sample_messages)
        chunks = await _collect_stream(gen)
        assert chunks == ["Only text"]

    # --- health_check contract ---

    @pytest.mark.asyncio
    async def test_health_check_returns_bool(self, client):
        """With httpx mocked via sys.modules, health check returns True on 200."""
        mock_httpx = MagicMock()
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_httpx.get.return_value = mock_response

        with patch.dict("sys.modules", {"httpx": mock_httpx}):
            result = await client.health_check()
            assert isinstance(result, bool)
            assert result is True

    @pytest.mark.asyncio
    async def test_health_check_returns_false_on_non_200(self, client):
        mock_httpx = MagicMock()
        mock_response = MagicMock()
        mock_response.status_code = 403
        mock_httpx.get.return_value = mock_response

        with patch.dict("sys.modules", {"httpx": mock_httpx}):
            result = await client.health_check()
            assert result is False

    @pytest.mark.asyncio
    async def test_health_check_returns_false_on_exception(self, client):
        mock_httpx = MagicMock()
        mock_httpx.get.side_effect = RuntimeError("network down")

        with patch.dict("sys.modules", {"httpx": mock_httpx}):
            result = await client.health_check()
            assert result is False

    # --- error handling ---

    def test_missing_openai_raises_runtime_error(self):
        import spotify_ai.ai.abstract.azure_openai as azure_mod

        with patch.dict("sys.modules", {"openai": None}):
            importlib.reload(azure_mod)
            try:
                azure_mod.AzureOpenAIClient(
                    {"endpoint": "e", "api_key": "k", "deployment_name": "d"}
                )
                assert False, "Expected RuntimeError"
            except RuntimeError as exc:
                assert "openai" in str(exc).lower()

        importlib.reload(azure_mod)


# ==============================================================================
# Google Vertex AI contract tests — patching vertexai.init + GenerativeModel (vertexai IS installed)
# ==============================================================================


class TestGoogleVertexAIContract:
    """Contract tests for Google Vertex AI client — method signatures, types, and error handling."""

    @pytest.fixture(autouse=True)
    def _mock_vertexai(self):
        """Patch vertexai.init and GenerativeModel to avoid real GCP calls."""
        mock_model = MagicMock()
        mock_response = MagicMock()
        mock_response.text = "Paris is the capital of France."
        mock_response.candidates = []
        mock_model.generate_content.return_value = mock_response

        with (
            patch("vertexai.init"),
            patch(
                "vertexai.generative_models.GenerativeModel", return_value=mock_model
            ),
            patch("vertexai.generative_models.GenerationConfig", MagicMock()),
            patch("vertexai.generative_models.FunctionDeclaration", MagicMock()),
            patch("vertexai.generative_models.Tool", MagicMock()),
        ):
            self._mock_model = mock_model
            self._mock_response = mock_response
            yield

    @pytest.fixture
    def client(self, google_config_dict):
        return LLMClientFactory.create_client("google", google_config_dict)

    # --- Construction & factory ---

    def test_factory_create_client_returns_google_client(self, client):
        from spotify_ai.ai.abstract.google_vertexai import GoogleVertexAIClient

        assert isinstance(client, GoogleVertexAIClient)
        assert isinstance(client, LLMClient)

    def test_constructor_stores_config_fields(self, client):
        assert client._project_id == "test-project"
        assert client._location == "us-central1"
        assert client._model_id == "gemini-1.5-pro"

    def test_constructor_aliases_create_client(self):
        """create_client via google_vertexai alias should work."""
        with (
            patch("vertexai.init"),
            patch("vertexai.generative_models.GenerativeModel"),
        ):
            client = LLMClientFactory.create_client(
                "google_vertexai",
                {
                    "project_id": "p2",
                    "location": "europe-west1",
                    "model_id": "gemini-2.0-flash",
                },
            )
            assert client._project_id == "p2"
            assert client._model_id == "gemini-2.0-flash"

    # --- invoke contract ---

    @pytest.mark.asyncio
    async def test_invoke_returns_string(self, client, sample_messages):
        result = await client.invoke("You are helpful.", sample_messages)
        assert isinstance(result, str)
        assert "Paris" in result

    @pytest.mark.asyncio
    async def test_invoke_empty_response_text(self, client):
        """When response.text is empty/falsy, invoke returns ''."""
        self._mock_response.text = None
        result = await client.invoke("sys", [{"role": "user", "content": "hi"}])
        assert result == ""

    @pytest.mark.asyncio
    async def test_invoke_passes_kwargs(self, client, sample_messages):
        result = await client.invoke("sys", sample_messages, temperature=0.1, top_p=0.5)
        assert isinstance(result, str)

    # --- invoke_with_tools contract ---

    @pytest.mark.asyncio
    async def test_invoke_with_tools_returns_llm_response(
        self, client, sample_messages, sample_tools
    ):
        mock_part = MagicMock()
        mock_part.text = "Using tools"
        mock_part.function_call = None

        mock_candidate = MagicMock()
        mock_candidate.content.parts = [mock_part]
        mock_candidate.finish_reason = None

        mock_resp = MagicMock()
        mock_resp.text = "Using tools"
        mock_resp.candidates = [mock_candidate]
        self._mock_model.generate_content.return_value = mock_resp

        result = await client.invoke_with_tools("sys", sample_messages, sample_tools)
        assert isinstance(result, LLMResponse)
        assert isinstance(result.text, str)
        assert isinstance(result.tool_calls, list)

    @pytest.mark.asyncio
    async def test_invoke_with_tools_parses_function_calls(self, client):
        mock_fc = MagicMock()
        mock_fc.name = "get_weather"
        mock_fc.args = {"location": "Berlin"}

        mock_part = MagicMock()
        mock_part.text = None
        mock_part.function_call = mock_fc

        mock_candidate = MagicMock()
        mock_candidate.content.parts = [mock_part]
        mock_candidate.finish_reason = "STOP"

        mock_resp = MagicMock()
        mock_resp.text = ""
        mock_resp.candidates = [mock_candidate]
        self._mock_model.generate_content.return_value = mock_resp

        result = await client.invoke_with_tools(
            "sys",
            [{"role": "user", "content": "weather Berlin?"}],
            [{"name": "get_weather", "description": "Get weather"}],
        )
        assert len(result.tool_calls) == 1
        assert result.tool_calls[0].name == "get_weather"
        assert result.tool_calls[0].input == {"location": "Berlin"}
        assert result.stop_reason == "STOP"

    @pytest.mark.asyncio
    async def test_invoke_with_tools_mixed_content(self, client):
        """Text and function_call can appear together in parts."""
        mock_fc = MagicMock()
        mock_fc.name = "search"
        mock_fc.args = {"q": "test"}

        mock_text_part = MagicMock()
        mock_text_part.text = "Let me search for that."
        mock_text_part.function_call = None

        mock_fc_part = MagicMock()
        mock_fc_part.text = None
        mock_fc_part.function_call = mock_fc

        mock_candidate = MagicMock()
        mock_candidate.content.parts = [mock_text_part, mock_fc_part]
        mock_candidate.finish_reason = None

        mock_resp = MagicMock()
        mock_resp.text = "Let me search for that."
        mock_resp.candidates = [mock_candidate]
        self._mock_model.generate_content.return_value = mock_resp

        result = await client.invoke_with_tools(
            "sys",
            [{"role": "user", "content": "search"}],
            [{"name": "search"}],
        )
        assert "Let me search" in result.text
        assert len(result.tool_calls) == 1
        assert result.tool_calls[0].name == "search"

    @pytest.mark.asyncio
    async def test_invoke_with_tools_no_candidates(self, client):
        """When response has no candidates, return empty text and no tool calls."""
        mock_resp = MagicMock()
        mock_resp.text = ""
        mock_resp.candidates = []
        self._mock_model.generate_content.return_value = mock_resp

        result = await client.invoke_with_tools(
            "sys", [{"role": "user", "content": "hi"}], []
        )
        assert result.text == ""
        assert result.tool_calls == []
        assert result.stop_reason is None

    # --- stream contract ---

    @pytest.mark.asyncio
    async def test_stream_returns_async_generator(self, client, sample_messages):
        mock_chunk1 = MagicMock(text="Hello ")
        mock_chunk2 = MagicMock(text="world")
        self._mock_model.generate_content.return_value = [mock_chunk1, mock_chunk2]

        gen = client.stream("sys", sample_messages)
        chunks = await _collect_stream(gen)
        assert chunks == ["Hello ", "world"]

    @pytest.mark.asyncio
    async def test_stream_skips_empty_text(self, client, sample_messages):
        mock_chunk1 = MagicMock(text=None)
        mock_chunk2 = MagicMock(text="Only this")
        self._mock_model.generate_content.return_value = [mock_chunk1, mock_chunk2]

        gen = client.stream("sys", sample_messages)
        chunks = await _collect_stream(gen)
        assert chunks == ["Only this"]

    # --- health_check contract ---

    @pytest.mark.asyncio
    async def test_health_check_returns_bool(self, client):
        result = await client.health_check()
        assert isinstance(result, bool)
        assert result is True

    @pytest.mark.asyncio
    async def test_health_check_returns_false_on_exception(self, client):
        self._mock_model.generate_content.side_effect = RuntimeError("down")
        result = await client.health_check()
        assert result is False

    # --- error handling ---

    def test_missing_vertexai_raises_runtime_error(self):
        import spotify_ai.ai.abstract.google_vertexai as google_mod

        with patch.dict("sys.modules", {"vertexai": None}):
            importlib.reload(google_mod)
            try:
                google_mod.GoogleVertexAIClient({"project_id": "p"})
                assert False, "Expected RuntimeError"
            except RuntimeError as exc:
                assert "google-cloud-aiplatform" in str(exc).lower()

        importlib.reload(google_mod)

    @pytest.mark.asyncio
    async def test_tool_calling_import_error_raises_not_implemented(self):
        """If vertexai SDK doesn't support Tool/FunctionDeclaration, raise NotImplementedError."""
        mock_vertexai = MagicMock()
        mock_vertexai.__path__ = ["/fake"]  # Make it look like a package
        mock_vertexai.init = MagicMock()

        mock_gen_models = _NoToolModels()
        mock_model_instance = MagicMock()
        mock_gen_models.GenerativeModel.return_value = mock_model_instance
        mock_gen_models.GenerationConfig = MagicMock()
        # Tool/FunctionDeclaration missing → ImportError in invoke_with_tools
        mock_vertexai.generative_models = mock_gen_models

        import spotify_ai.ai.abstract.google_vertexai as google_mod

        # Shadow the submodule too — earlier tests cache the real
        # ``vertexai.generative_models`` module in sys.modules, which would
        # otherwise satisfy the from-import with real classes.
        with patch.dict(
            "sys.modules",
            {
                "vertexai": mock_vertexai,
                "vertexai.generative_models": mock_gen_models,
            },
        ):
            importlib.reload(google_mod)
            client = google_mod.GoogleVertexAIClient({"project_id": "p"})
            try:
                await client.invoke_with_tools(
                    "sys",
                    [{"role": "user", "content": "hi"}],
                    [{"name": "test"}],
                )
                assert False, "Expected NotImplementedError"
            except NotImplementedError as exc:
                assert "google-cloud-aiplatform" in str(exc).lower()

        importlib.reload(google_mod)


# ==============================================================================
# Original integration tests (unchanged)
# ==============================================================================


class TestAWSBedrockClientConstruction:
    """Verify AWS Bedrock LLM client construction (legacy — kept for backward compat)."""

    def test_client_construction(self):
        client = LLMClientFactory.create_client(
            "aws",
            {
                "model_id": "anthropic.claude-sonnet-5-v2:0",
                "region": "us-east-1",
            },
        )
        assert client._region == "us-east-1"


class TestLLMClientIntegration:
    """Verify LLMClient uses UniversalLLMService for universal providers."""

    def test_llm_client_uses_universal_service_for_oracle(self):
        # Mock oci module before importing OracleGenAIClient
        mock_oci = MagicMock()
        mock_oci.config.from_file.return_value = {}
        mock_oci.generative_ai_inference.GenerativeAiInferenceClient = MagicMock()
        mock_oci.generative_ai_inference.models = MagicMock()
        mock_oci.generative_ai_inference.models.CohereLlmInferenceRequest = MagicMock()

        with patch.dict("sys.modules", {"oci": mock_oci}):
            import spotify_ai.ai.abstract.oracle_genai as og

            importlib.reload(og)

            from spotify_ai.ai.client import LLMClient

            settings = MagicMock()
            settings.llm_provider = "oracle_genai"
            settings.get_llm_config.return_value = {
                "endpoint": "https://inference.generativeai.us-chicago-1.oci.oraclecloud.com",
                "compartment_id": "ocid1.compartment..xxxx",
                "model_id": "cohere.command-r-plus",
            }

            client = LLMClient(settings=settings)
            svc = client._ensure_universal_service()
            assert svc.provider == "oracle_genai"

            importlib.reload(og)

    def test_llm_client_invoke_universal(self):
        from spotify_ai.ai.client import LLMClient

        settings = MagicMock()
        settings.llm_provider = "oracle_genai"
        settings.get_llm_config.return_value = {
            "endpoint": "https://example.com",
            "compartment_id": "ocid1..",
            "model_id": "cohere.command-r-plus",
        }

        client = LLMClient(settings=settings)
        mock_service = MagicMock()
        mock_service.invoke = AsyncMock(return_value="Oracle says hello")
        client._universal_service = mock_service

        async def run():
            result = await client.invoke("system", [{"role": "user", "content": "hi"}])
            assert result == "Oracle says hello"

        asyncio.run(run())
