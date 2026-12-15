"""Tests for the AGY (Antigravity CLI) and Hermes Agent provider rails."""

import asyncio
import os
import stat

from spotify_ai.ai import runtime_llm
from spotify_ai.ai.abstract.agy_cli import AgyCLIClient, AgyConfig, resolve_agy_bin
from spotify_ai.ai.abstract.factory import LLMClientFactory
from spotify_ai.config.settings import Settings


class TestProviderRegistry:
    def test_agy_and_hermes_are_registered(self) -> None:
        assert "agy" in runtime_llm.PROVIDERS
        assert "hermes" in runtime_llm.PROVIDERS
        agy = runtime_llm.PROVIDERS["agy"]
        assert agy["kind"] == "agy"
        assert agy["default_model"]
        assert agy["needs_key"] is False
        hermes = runtime_llm.PROVIDERS["hermes"]
        assert hermes["kind"] == "openai_compatible"
        assert hermes["default_base_url"] == "http://127.0.0.1:8642/v1"
        assert hermes["default_model"] == "hermes-agent"
        assert hermes["key_env"] == "HERMES_API_SERVER_KEY"
        assert "API_SERVER_KEY" in hermes["key_env_aliases"]

    def test_hermes_key_aliases_resolve(self, tmp_path, monkeypatch) -> None:
        monkeypatch.delenv("HERMES_API_SERVER_KEY", raising=False)
        monkeypatch.delenv("API_SERVER_KEY", raising=False)
        settings = Settings(runtime_dir=str(tmp_path))
        assert runtime_llm.provider_key(settings, "hermes") == ""
        monkeypatch.setenv("API_SERVER_KEY", "hermes-secret-key")
        assert runtime_llm.provider_key(settings, "hermes") == "hermes-secret-key"

    def test_opencode_alias_key_resolves(self, tmp_path, monkeypatch) -> None:
        monkeypatch.delenv("OPENCODE_GO_API_KEY", raising=False)
        monkeypatch.setenv("OPENCODE_API_KEY", "opencode-secret-key")
        settings = Settings(runtime_dir=str(tmp_path))
        assert (
            runtime_llm.provider_key(settings, "opencode_go") == "opencode-secret-key"
        )

    def test_apply_to_config_routes_agy_to_cli(self, tmp_path) -> None:
        settings = Settings(runtime_dir=str(tmp_path))
        selection = runtime_llm.RuntimeSelection(
            provider="agy", model="Gemini 4 Hydrogen (High)", base_url="agy://cli"
        )
        merged = runtime_llm.apply_to_config(selection, {}, settings)
        assert merged["provider"] == "agy"
        assert merged["model_id"] == "Gemini 4 Hydrogen (High)"

    def test_apply_to_config_keeps_opencode_session_header(self, tmp_path) -> None:
        settings = Settings(runtime_dir=str(tmp_path))
        selection = runtime_llm.RuntimeSelection(
            provider="opencode_go",
            model="deepseek-v4.1-flash",
            base_url="https://opencode.ai/zen/go/v1",
            api_key="k",
            extra_headers={"x-opencode-session": "spotify-ai-chat"},
        )
        merged = runtime_llm.apply_to_config(selection, {}, settings)
        assert merged["provider"] == "openai_compatible"
        assert merged["extra_headers"]["x-opencode-session"] == "spotify-ai-chat"


class TestAgyCliClient:
    def _fake_agy(self, tmp_path):
        script = tmp_path / "agy"
        script.write_text(
            "#!/usr/bin/env bash\n"
            'if [ "$1" = "--version" ]; then echo "1.5.31"; exit 0; fi\n'
            'printf "CLI-OK"\n'
        )
        script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        return str(script)

    def test_factory_routes_agy_to_cli_client(self) -> None:
        assert LLMClientFactory._normalize_provider("agy") == "agy_cli"
        config = LLMClientFactory.create_config("agy", {"model_id": "m"})
        assert isinstance(config, AgyConfig)
        client = LLMClientFactory.create_client("agy", {"model_id": "m"})
        assert isinstance(client, AgyCLIClient)

    def test_prompt_and_command_shaping(self) -> None:
        client = AgyCLIClient({"model_id": "Gemini 4 Hydrogen (High)", "agy_bin": "/x"})
        prompt = client._build_prompt("be terse", [{"role": "user", "content": "hi"}])
        assert prompt == "be terse\n\nhi"
        command = client._command(prompt)
        assert "--model" in command
        assert "Gemini 4 Hydrogen (High)" in command
        auto = AgyCLIClient({"model_id": "agy-auto", "agy_bin": "/x"})
        assert "--model" not in auto._command("hi")

    def test_invoke_returns_cli_output(self, tmp_path) -> None:
        client = AgyCLIClient({"model_id": "auto", "agy_bin": self._fake_agy(tmp_path)})
        text = asyncio.run(
            client.invoke("sys", [{"role": "user", "content": "say hi"}])
        )
        assert text == "CLI-OK"
        assert asyncio.run(client.health_check()) is True

    def test_invoke_with_tools_and_stream(self, tmp_path) -> None:
        client = AgyCLIClient({"model_id": "auto", "agy_bin": self._fake_agy(tmp_path)})
        response = asyncio.run(
            client.invoke_with_tools("sys", [{"role": "user", "content": "hi"}], [])
        )
        assert response.text == "CLI-OK"
        assert response.stop_reason == "end_turn"

        async def collect() -> str:
            chunks = []
            async for chunk in client.stream(
                "sys", [{"role": "user", "content": "hi"}]
            ):
                chunks.append(chunk)
            return "".join(chunks)

        assert asyncio.run(collect()) == "CLI-OK"

    def test_resolve_agy_bin_env_override(self, tmp_path, monkeypatch) -> None:
        script = self._fake_agy(tmp_path)
        monkeypatch.setenv("AGY_BIN", script)
        assert resolve_agy_bin() == script
        assert os.access(script, os.X_OK)
