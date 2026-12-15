"""Factory for creating LLM clients based on configuration."""

from typing import Dict, Any
from spotify_ai.ai.abstract.interfaces import LLMClient
from spotify_ai.ai.abstract.aws_bedrock import AWSBedrockClient, AWSBedrockConfig
from spotify_ai.ai.abstract.oracle_genai import OracleGenAIClient, OracleGenAIConfig
from spotify_ai.ai.abstract.alibaba_tongyi import (
    AlibabaTongyiClient,
    AlibabaTongyiConfig,
)
from spotify_ai.ai.abstract.azure_openai import AzureOpenAIClient, AzureOpenAIConfig
from spotify_ai.ai.abstract.google_genai import (
    GoogleGenAIClient,
    GoogleGenAIConfig,
)
from spotify_ai.ai.abstract.google_vertexai import (
    GoogleVertexAIClient,
    GoogleVertexAIConfig,
)
from spotify_ai.ai.abstract.openai_compatible import (
    OpenAICompatibleClient,
    OpenAICompatibleConfig,
)
from spotify_ai.ai.abstract.agy_cli import AgyCLIClient, AgyConfig


class LLMClientFactory:
    """Factory for creating LLM clients based on provider configuration."""

    @staticmethod
    def _normalize_provider(provider: str) -> str:
        """Map settings-style provider names to factory keys."""
        _ALIASES = {
            "oracle_genai": "oracle",
            "alibaba_tongyi": "alibaba",
            "azure_openai": "azure",
            "google_vertexai": "google",
            "google_genai": "google_genai",
            "gemini": "google_genai",
            "vertex": "google_genai",
            "aws_bedrock": "aws",
            "bedrock": "aws",
            "proxy": "aws",
            "litellm": "openai_compatible",
            "opencode_go": "openai_compatible",
            "opencode-go": "openai_compatible",
            "openai": "openai_compatible",
            "agy": "agy_cli",
            "antigravity": "agy_cli",
        }
        return _ALIASES.get(provider.lower(), provider.lower())

    @staticmethod
    def create_config(provider: str, config_dict: Dict[str, Any]):
        provider = LLMClientFactory._normalize_provider(provider)
        """Create an LLM configuration based on the provider and config dictionary."""
        if provider == "aws":
            return AWSBedrockConfig(
                model_id=config_dict.get("model_id", ""),
                region=config_dict.get("region", "us-east-1"),
                claude_model_id=config_dict.get(
                    "claude_model_id", "anthropic.claude-sonnet-5-v2:0"
                ),
                fallback_model_id=config_dict.get(
                    "fallback_model_id", "amazon.nova-lite-v1:0"
                ),
            )
        elif provider == "oracle":
            return OracleGenAIConfig(
                endpoint=config_dict.get("endpoint", ""),
                compartment_id=config_dict.get("compartment_id", ""),
                model_id=config_dict.get("model_id", "cohere.command-r-plus"),
            )
        elif provider == "alibaba":
            return AlibabaTongyiConfig(
                api_key=config_dict.get("api_key", ""),
                endpoint=config_dict.get(
                    "endpoint",
                    "https://dashscope.aliyuncs.com/api/v1/services/aigc/text-generation/generation",
                ),
                model_id=config_dict.get("model_id", "qwen-plus"),
            )
        elif provider == "azure":
            return AzureOpenAIConfig(
                endpoint=config_dict.get("endpoint", ""),
                api_key=config_dict.get("api_key", ""),
                deployment_name=config_dict.get("deployment_name", ""),
                api_version=config_dict.get("api_version", "2024-02-15-preview"),
            )
        elif provider == "google":
            return GoogleVertexAIConfig(
                project_id=config_dict.get("project_id", ""),
                location=config_dict.get("location", "us-central1"),
                model_id=config_dict.get("model_id", "gemini-1.5-pro"),
            )
        elif provider == "google_genai":
            return GoogleGenAIConfig(
                project_id=config_dict.get("project_id", ""),
                location=config_dict.get("location", "global"),
                model_id=config_dict.get("model_id", "gemini-3.7-flash"),
            )
        elif provider == "openai_compatible":
            return OpenAICompatibleConfig(
                endpoint=config_dict.get("endpoint", ""),
                api_key=config_dict.get("api_key", ""),
                model_id=config_dict.get("model_id", ""),
            )
        elif provider == "agy_cli":
            return AgyConfig(
                model_id=config_dict.get("model_id", ""),
                agy_bin=config_dict.get("agy_bin", ""),
                timeout=config_dict.get("timeout", 0.0),
            )
        else:
            raise ValueError(f"Unsupported LLM provider: {provider}")

    @staticmethod
    def create_client(provider: str, config_dict: Dict[str, Any]) -> LLMClient:
        """Create an LLM client based on the provider and config dictionary."""
        provider = LLMClientFactory._normalize_provider(provider)
        if provider == "aws":
            return AWSBedrockClient(config_dict)
        elif provider == "oracle":
            return OracleGenAIClient(config_dict)
        elif provider == "alibaba":
            return AlibabaTongyiClient(config_dict)
        elif provider == "azure":
            return AzureOpenAIClient(config_dict)
        elif provider == "google":
            return GoogleVertexAIClient(config_dict)
        elif provider == "google_genai":
            return GoogleGenAIClient(config_dict)
        elif provider == "openai_compatible":
            return OpenAICompatibleClient(config_dict)
        elif provider == "agy_cli":
            return AgyCLIClient(config_dict)
        else:
            raise ValueError(f"Unsupported LLM provider: {provider}")
