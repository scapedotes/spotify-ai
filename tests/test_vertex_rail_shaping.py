"""Unit tests for the legacy Vertex rail's request shaping.

The chat rail (``google_genai``) and the OpenAI-compatible rail (LiteLLM,
OpenCode Go) are the paths that talk to models in production; the legacy
``google_vertexai`` rail is kept working for providers that only ship the older
SDK.  Its shaping rules are pinned here without touching the network: the system
prompt must travel as a system instruction, ``contents`` may only carry the
roles ``user`` and ``model``, and a replayed tool call must keep the signature
Gemini 3.x attaches to it.
"""

import asyncio
import base64
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

# The rails here are shaped by the Gen AI SDK types; without them the module
# cannot even be imported, and a missing optional extra is an environment fact
# rather than a failing assertion.  Skip with that reason instead of erroring in
# setup (which is what a bare `uv sync` used to produce).
pytest.importorskip("google.genai", reason="needs the gcp extra: uv sync --extra gcp")

from spotify_ai.ai.abstract.factory import LLMClientFactory
from spotify_ai.ai.abstract.google_genai import (
    _THINKING_TOKEN_FLOOR,
    GoogleGenAIClient,
)

#: A real signature is base64, and the SDK round-trips base64 stably.
_SIGNATURE = base64.b64encode(b"a-thought-signature").decode()

_TOOLS = [
    {
        "name": "track_count",
        "description": "Count tracks for an artist.",
        "parameters": {"type": "object", "properties": {}},
    }
]


def _function_call_part(signature: str | None = None) -> dict:
    """A response part dict shaped the way the SDK serialises a function call."""
    part: dict = {
        "function_call": {"name": "track_count", "args": {"artist": "Radiohead"}}
    }
    if signature is not None:
        part["thought_signature"] = signature
    return part


def _response_with_parts(*parts: dict) -> MagicMock:
    """A ``GenerateContentResponse`` carrying real ``Part`` objects."""
    from vertexai.generative_models import Part

    response = MagicMock()
    response.text = ""
    response.candidates = [
        SimpleNamespace(
            content=SimpleNamespace(parts=[Part.from_dict(part) for part in parts]),
            finish_reason="STOP",
        )
    ]
    return response


class _Sdk:
    """A stubbed ``vertexai.generative_models`` surface.

    Only the model class is faked — ``Content``, ``Part`` and
    ``GenerationConfig`` stay real, so these tests assert the shapes that would
    actually be sent rather than the shapes a mock was told to return.
    """

    def __init__(self, text: str = "42") -> None:
        self.model = MagicMock()
        self.response = MagicMock()
        self.response.text = text
        self.response.candidates = []
        self.model.generate_content.return_value = self.response
        self._patch = patch(
            "vertexai.generative_models.GenerativeModel", return_value=self.model
        )
        self._init_patch = patch("vertexai.init")

    def __enter__(self) -> "_Sdk":
        self._init_patch.start()
        self.constructor = self._patch.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._patch.stop()
        self._init_patch.stop()

    def client(self, model_id: str = "gemini-3.7-flash") -> Any:
        """Build the legacy Vertex client against the stubbed SDK."""
        return LLMClientFactory.create_client(
            "google_vertexai",
            {"project_id": "p", "location": "global", "model_id": model_id},
        )

    def contents(self) -> list:
        """The ``contents`` argument of the last ``generate_content`` call."""
        return self.model.generate_content.call_args.kwargs["contents"]

    def instruction(self) -> str:
        """The ``system_instruction`` of the last model construction."""
        return self.constructor.call_args.kwargs.get("system_instruction", "")

    def generation_config(self) -> dict:
        """The last call's ``generation_config`` as a dict.

        The legacy ``GenerationConfig`` exposes its values only through
        ``to_dict()``.
        """
        return self.model.generate_content.call_args.kwargs[
            "generation_config"
        ].to_dict()


class TestVertexLegacyRailShaping:
    """Request shaping for the legacy ``vertexai.generative_models`` rail."""

    @pytest.mark.asyncio
    async def test_system_prompt_is_passed_as_a_system_instruction(self) -> None:
        """The prompt must not become a content part with no role."""
        with _Sdk() as sdk:
            await sdk.client().invoke(
                "You are terse.", [{"role": "user", "content": "hi"}]
            )
            assert sdk.instruction() == "You are terse."
            assert [content.role for content in sdk.contents()] == ["user"]

    @pytest.mark.asyncio
    async def test_system_role_messages_join_the_instruction(self) -> None:
        """Retrieved context that arrives as a message is system text, not a turn."""
        with _Sdk() as sdk:
            await sdk.client().invoke(
                "BASE",
                [
                    {"role": "system", "content": "context"},
                    {"role": "user", "content": "hi"},
                ],
            )
            assert sdk.instruction() == "BASE\n\ncontext"
            assert len(sdk.contents()) == 1

    @pytest.mark.asyncio
    async def test_assistant_role_becomes_model(self) -> None:
        """Gemini accepts ``model``, not ``assistant``."""
        with _Sdk() as sdk:
            await sdk.client().invoke(
                "sys",
                [
                    {"role": "user", "content": "hi"},
                    {"role": "assistant", "content": "hello"},
                    {"role": "user", "content": "again"},
                ],
            )
            assert [content.role for content in sdk.contents()] == [
                "user",
                "model",
                "user",
            ]

    @pytest.mark.asyncio
    async def test_tool_result_becomes_a_function_response(self) -> None:
        """A tool result is replayed to the model as a function response."""
        with _Sdk() as sdk:
            await sdk.client().invoke(
                "sys",
                [
                    {"role": "user", "content": "count them"},
                    {"role": "tool", "name": "track_count", "content": "1337"},
                ],
            )
            response_part = sdk.contents()[1].parts[0]
            assert response_part.function_response.name == "track_count"
            assert "1337" in str(response_part.function_response)

    @pytest.mark.asyncio
    async def test_unknown_role_is_folded_into_a_user_turn(self) -> None:
        """An unsupported role never reaches the API as-is."""
        with _Sdk() as sdk:
            await sdk.client().invoke("sys", [{"role": "retrieval", "content": "ctx"}])
            assert [content.role for content in sdk.contents()] == ["user"]

    @pytest.mark.asyncio
    async def test_two_calls_to_one_function_get_distinct_ids(self) -> None:
        """Ids are positional, so a replayed transcript can tell them apart."""
        with _Sdk() as sdk:
            sdk.model.generate_content.return_value = _response_with_parts(
                _function_call_part(), _function_call_part()
            )
            result = await sdk.client().invoke_with_tools(
                "sys", [{"role": "user", "content": "count two artists"}], _TOOLS
            )
            ids = [call.id for call in result.tool_calls]
            assert len(ids) == 2
            assert len(set(ids)) == 2
            assert [call.name for call in result.tool_calls] == [
                "track_count",
                "track_count",
            ]

    @pytest.mark.asyncio
    async def test_tool_call_carries_a_replayable_signature(self) -> None:
        """The model's own part is kept, because rebuilding it loses the signature."""
        with _Sdk() as sdk:
            sdk.model.generate_content.return_value = _response_with_parts(
                _function_call_part(signature=_SIGNATURE)
            )
            result = await sdk.client().invoke_with_tools(
                "sys", [{"role": "user", "content": "count"}], _TOOLS
            )
            signature = result.tool_calls[0].signature
            assert signature is not None
            assert signature["thought_signature"] == _SIGNATURE
            assert signature["function_call"]["name"] == "track_count"

    @pytest.mark.asyncio
    async def test_two_turn_tool_loop_replays_the_signature_verbatim(self) -> None:
        """Turn two must send the model's own function-call part back.

        Gemini 3.x refuses the turn otherwise: "Function call is missing a
        thought_signature in functionCall parts" (HTTP 400, measured live).
        """
        with _Sdk() as sdk:
            client = sdk.client()
            sdk.model.generate_content.return_value = _response_with_parts(
                _function_call_part(signature=_SIGNATURE)
            )
            first = await client.invoke_with_tools(
                "sys", [{"role": "user", "content": "count"}], _TOOLS
            )
            call = first.tool_calls[0]

            sdk.model.generate_content.return_value = _response_with_parts(
                {"text": "Radiohead has 1337 tracks."}
            )
            second = await client.invoke_with_tools(
                "sys",
                [
                    {"role": "user", "content": "count"},
                    {
                        "role": "assistant",
                        "tool_calls": [
                            {
                                "name": call.name,
                                "input": call.input,
                                "signature": call.signature,
                            }
                        ],
                    },
                    {"role": "tool", "name": call.name, "content": "1337"},
                ],
                _TOOLS,
            )

            replayed = sdk.contents()[1]
            assert replayed.role == "model"
            assert replayed.parts[0].to_dict()["thought_signature"] == _SIGNATURE
            assert sdk.contents()[2].parts[0].function_response.name == "track_count"
            assert second.text == "Radiohead has 1337 tracks."
            assert second.tool_calls == []

    @pytest.mark.asyncio
    async def test_thinking_budget_is_floored(self) -> None:
        """A small allowance would be eaten by reasoning tokens."""
        with _Sdk() as sdk:
            await sdk.client().invoke(
                "sys", [{"role": "user", "content": "hi"}], max_tokens=16
            )
            assert sdk.generation_config()["max_output_tokens"] == _THINKING_TOKEN_FLOOR

    @pytest.mark.asyncio
    async def test_invoke_retries_when_reasoning_eats_the_answer(self) -> None:
        """An empty first answer is retried with double the budget."""
        with _Sdk() as sdk:
            empty = MagicMock()
            empty.text = ""
            empty.candidates = []
            answer = MagicMock()
            answer.text = "here it is"
            answer.candidates = []
            sdk.model.generate_content.side_effect = [empty, answer]

            client = sdk.client()
            assert (
                await client.invoke("sys", [{"role": "user", "content": "hi"}])
                == "here it is"
            )
            assert sdk.model.generate_content.call_count == 2

    @pytest.mark.asyncio
    async def test_text_extraction_survives_a_function_call_only_response(self) -> None:
        """The SDK raises on ``.text`` when no part carries text."""
        with _Sdk() as sdk:
            sdk.model.generate_content.return_value = _response_with_parts(
                _function_call_part()
            )
            assert (
                await sdk.client().invoke("sys", [{"role": "user", "content": "hi"}])
                == ""
            )

    @pytest.mark.asyncio
    async def test_health_check_reports_a_thinking_model_as_healthy(self) -> None:
        """The check's own budget must clear the reasoning floor."""
        with _Sdk() as sdk:
            assert await sdk.client().health_check() is True
            assert sdk.generation_config()["max_output_tokens"] == _THINKING_TOKEN_FLOOR


class _StubGenAIClient:
    """The slice of ``genai.Client`` the Gen AI rail touches."""

    def __init__(self, response: Any) -> None:
        self._response = response

        async def _generate_content(**kwargs: Any) -> Any:
            return response

        self.aio = SimpleNamespace(
            models=SimpleNamespace(generate_content=_generate_content)
        )


class TestGenAIRailToolIds:
    """The production chat rail must also give distinct tool-call ids."""

    def _client(self, response: Any) -> GoogleGenAIClient:
        from google.genai import types

        client = GoogleGenAIClient.__new__(GoogleGenAIClient)
        client._types = types
        client._model_id = "gemini-3.7-flash"
        client._project_id = "p"
        client._location = "global"
        client._client = _StubGenAIClient(response)
        return client

    def test_duplicate_function_names_get_distinct_ids(self) -> None:
        """Two calls to one function in one response must not collide."""
        response = SimpleNamespace(
            function_calls=[
                SimpleNamespace(name="f", args={"a": 1}),
                SimpleNamespace(name="f", args={"a": 2}),
            ],
            candidates=[],
            usage_metadata=None,
            text="",
        )
        client = self._client(response)

        result = asyncio.run(
            client.invoke_with_tools("sys", [{"role": "user", "content": "hi"}], _TOOLS)
        )
        assert [call.id for call in result.tool_calls] == ["f-0", "f-1"]
        assert [call.input for call in result.tool_calls] == [{"a": 1}, {"a": 2}]

    def test_single_function_name_keeps_a_stable_id(self) -> None:
        """One call still gets a usable, deterministic id."""
        response = SimpleNamespace(
            function_calls=[SimpleNamespace(name="f", args={})],
            candidates=[],
            usage_metadata=None,
            text="",
        )
        client = self._client(response)

        result = asyncio.run(
            client.invoke_with_tools("sys", [{"role": "user", "content": "hi"}], _TOOLS)
        )
        assert [call.id for call in result.tool_calls] == ["f-0"]
