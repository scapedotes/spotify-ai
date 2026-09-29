"""Unit tests for the two new LLM rails.

The chat rail (``google_genai``) and the OpenAI-compatible rail (LiteLLM,
OpenCode Go) are the only paths that talk to models now, so their request shaping
and response parsing are pinned here without touching the network.
"""

import json

import pytest

from spotify_ai.ai.abstract.factory import LLMClientFactory
from spotify_ai.ai.abstract.google_genai import (
    _THINKING_TOKEN_FLOOR,
    GoogleGenAIClient,
)
from spotify_ai.ai.abstract.openai_compatible import OpenAICompatibleClient
from spotify_ai.ai.client import LLMClient, build_background_client
from spotify_ai.config.settings import Settings


class TestProviderRouting:
    """Provider names must resolve to the right client class."""

    @pytest.mark.parametrize(
        ("alias", "expected"),
        [
            ("vertex", "google_genai"),
            ("gemini", "google_genai"),
            ("google_genai", "google_genai"),
            ("litellm", "openai_compatible"),
            ("opencode-go", "openai_compatible"),
            ("openai", "openai_compatible"),
        ],
    )
    def test_aliases_normalise(self, alias: str, expected: str) -> None:
        """Aliases map onto the canonical factory keys."""
        assert LLMClientFactory._normalize_provider(alias) == expected

    def test_unknown_provider_passes_through(self) -> None:
        """An unknown name is preserved so the factory can raise clearly."""
        assert LLMClientFactory._normalize_provider("nope") == "nope"


class TestOpenAICompatibleClient:
    """Request shaping and response parsing for OpenAI-compatible endpoints."""

    def _client(self, model: str = "gemini-flash-proxy", headers: dict | None = None):
        return OpenAICompatibleClient(
            {
                "endpoint": "http://127.0.0.1:8000/v1/chat/completions",
                "api_key": "sk-test",
                "model_id": model,
                "headers": headers or {},
            }
        )

    def test_headers_include_bearer_and_extras(self) -> None:
        """Auth plus any endpoint-specific affinity headers are sent."""
        client = self._client(headers={"x-opencode-session": "spotify-ai"})
        headers = client._headers()
        assert headers["Authorization"] == "Bearer sk-test"
        assert headers["x-opencode-session"] == "spotify-ai"

    def test_body_prepends_system_message(self) -> None:
        """The system prompt becomes the first message for the model."""
        body = self._client()._body("be terse", [{"role": "user", "content": "hi"}], 64)
        assert body["messages"][0] == {"role": "system", "content": "be terse"}
        assert body["messages"][1]["role"] == "user"
        assert body["max_tokens"] == 64

    def test_body_translates_tools_to_function_schema(self) -> None:
        """Anthropic-style tool definitions become OpenAI function tools."""
        tools = [
            {
                "name": "play_count",
                "description": "plays for an artist",
                "parameters": {
                    "type": "object",
                    "properties": {"artist": {"type": "string"}},
                },
            }
        ]
        body = self._client()._body(
            "sys", [{"role": "user", "content": "x"}], 32, tools
        )
        assert body["tools"][0]["type"] == "function"
        assert body["tools"][0]["function"]["name"] == "play_count"

    def test_body_omits_temperature_when_unset(self) -> None:
        """No temperature means the endpoint default is used, not a guess."""
        assert "temperature" not in self._client()._body("s", [], 16)


class TestGoogleGenAIClient:
    """Contents conversion and thinking-aware text extraction."""

    @staticmethod
    def _client() -> GoogleGenAIClient:
        return GoogleGenAIClient(
            {
                "project_id": "project-x",
                "location": "global",
                "model_id": "gemini-3.7-flash",
            }
        )

    def test_assistant_role_becomes_model(self) -> None:
        """Gemini expects the assistant role to be called 'model'."""
        contents = GoogleGenAIClient._to_contents(
            [
                {"role": "user", "content": "hi"},
                {"role": "assistant", "content": "hello"},
            ]
        )
        assert [c["role"] for c in contents] == ["user", "model"]

    def test_retrieved_context_becomes_system_instruction(self) -> None:
        """A system entry is instruction text, not a turn in ``contents``."""
        system_texts, chat = GoogleGenAIClient._split_context(
            [
                {"role": "system", "content": "MEMORIES: user likes IDM"},
                {"role": "user", "content": "what should I play?"},
            ]
        )
        assert system_texts == ["MEMORIES: user likes IDM"]
        assert [m["role"] for m in chat] == ["user"]
        instruction = GoogleGenAIClient._system_instruction("be brief", system_texts)
        assert instruction == "be brief\n\nMEMORIES: user likes IDM"

    def test_no_message_keeps_an_unsupported_role(self) -> None:
        """Every role leaving the adapter must be one the API accepts.

        The memory injector used to prepend a ``memory_context`` entry; Gemini
        answered the whole conversation with "Please use a valid role: user,
        model." instead of an answer.
        """
        _, chat = GoogleGenAIClient._split_context(
            [
                {"role": "memory_context", "content": "MEMORIES: …"},
                {"role": "user", "content": "hi"},
                {"role": "assistant", "content": "hello"},
                {"role": "tool", "content": "{}"},
            ]
        )
        assert [m["role"] for m in chat] == ["user", "user", "model", "user"]
        assert all(m["role"] in GoogleGenAIClient._CHAT_ROLES for m in chat)

    def test_injected_memory_context_survives_as_instruction_text(self) -> None:
        """The memory text must still reach the model — folded, not dropped."""
        system_texts, chat = GoogleGenAIClient._split_context(
            [{"role": "system", "content": "MEMORIES: loves cold wave"}]
        )
        assert chat == []
        assert "loves cold wave" in GoogleGenAIClient._system_instruction(
            "", system_texts
        )

    def test_thinking_floor_is_enforced(self) -> None:
        """Small token budgets are raised so thinking tokens cannot eat the answer."""
        client = self._client()
        config = client._build_config("system", 8, None)
        assert config.max_output_tokens == _THINKING_TOKEN_FLOOR

    def test_extract_text_skips_thought_parts(self) -> None:
        """Thought parts are reasoning, not the answer."""

        class Part:
            def __init__(self, text: str, thought: bool = False) -> None:
                self.text = text
                self.thought = thought

        class Content:
            def __init__(self, parts: list[Part]) -> None:
                self.parts = parts

        class Candidate:
            def __init__(self, parts: list[Part]) -> None:
                self.content = Content(parts)

        class Response:
            def __init__(self, parts: list[Part]) -> None:
                self.candidates = [Candidate(parts)]
                self.text = "fallback"

        response = Response([Part("let me think", True), Part("the answer")])
        assert GoogleGenAIClient._extract_text(response) == "the answer"

    def test_extract_text_handles_empty_candidates(self) -> None:
        """A blocked or empty response yields an empty string, never a crash."""

        class Response:
            candidates = []
            text = ""

        assert GoogleGenAIClient._extract_text(Response()) == ""


class TestRails:
    """Settings-level rail wiring."""

    def test_background_rail_defaults_to_litellm(self) -> None:
        """Bulk work defaults to the rotating-key proxy, not the chat model."""
        settings = Settings()
        config = settings.get_llm_config("background")
        assert config["provider"] == "openai_compatible"
        assert config["endpoint"].endswith("/v1/chat/completions")

    def test_fallback_rail_is_opt_in(self) -> None:
        """No failover endpoint configured means no failover attempted."""
        settings = Settings(llm_fallback_endpoint="", llm_fallback_model="")
        assert settings.has_fallback_rail() is False

    def test_headers_parse_from_json(self) -> None:
        """Header overrides come from a JSON string and ignore junk."""
        assert Settings._parse_headers('{"x-opencode-session": "spotify-ai"}') == {
            "x-opencode-session": "spotify-ai"
        }
        assert Settings._parse_headers("not json") == {}
        assert Settings._parse_headers("") == {}

    def test_background_client_uses_background_rail(self) -> None:
        """build_background_client binds the background rail."""
        settings = Settings(llm_background_provider="openai_compatible")
        client = build_background_client(settings)
        assert isinstance(client, LLMClient)
        assert client.rail == "background"

    def test_chat_client_defaults_to_the_chat_rail(self) -> None:
        """A plain client speaks on the chat rail."""
        assert LLMClient(Settings()).rail == "chat"

    def test_rail_config_round_trips_through_json(self) -> None:
        """Rail configs stay JSON-serialisable for logging and telemetry."""
        config = Settings().get_llm_config("background")
        assert json.loads(json.dumps(config))["provider"] == config["provider"]
