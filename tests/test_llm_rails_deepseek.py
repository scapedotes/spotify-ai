"""Tests for the OpenCode Go DeepSeek default rail, latency telemetry and
fail-fast ``/api/system/llm/test``.

Covers:

* the default-selection policy order in ``runtime_llm.get_selection``
  (env alias → persisted selection → smart default → env rail);
* the ``/api/system/llm/health`` payload shape: per-rail rolling p50/p95
  latency history and the ``recommended`` flag on the OpenCode rail;
* that no secret is echoed by either endpoint, even when monkeypatched
  selections carry a key and a provider error quotes it back;
* that ``POST /api/system/llm/test`` fails fast with ``error_kind: timeout``
  when a rail hangs.
"""

import asyncio
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.ai import runtime_llm
from spotify_ai.api import llm_routes
from spotify_ai.api.llm_routes import models_router
from spotify_ai.api.llm_routes import router as llm_router
from spotify_ai.config.settings import Settings

_KEY_ENV_VARS = (
    "OPENCODE_GO_API_KEY",
    "OPENCODE_API_KEY",
    "OPENAI_API_KEY",
    "DEEPSEEK_API_KEY",
    "LLM_API_KEY",
    "NINEROUTER_API_KEY",
    "SPOTIFY_LLM_PROVIDER",
    "SPOTIFY_LLM_MODEL",
    "RUNTIME_LLM_PROVIDER",
    "RUNTIME_LLM_MODEL",
)


@pytest.fixture()
def settings(tmp_path, monkeypatch) -> Settings:
    """Settings pointed at a throwaway runtime dir, no provider env keys."""
    for name in _KEY_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    return Settings(
        runtime_dir=str(tmp_path),
        llm_provider="proxy",
        llm_model="spotify-chat",
        gcp_vertexai_project_id="test-project",
        gcp_vertexai_location="us-central1",
    )


@pytest.fixture()
def client(settings: Settings) -> TestClient:
    app = FastAPI()
    app.state.session_settings = settings
    app.include_router(models_router)
    app.include_router(llm_router)
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture(autouse=True)
def clean_latency_ring(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test starts with an empty per-rail latency ring."""
    monkeypatch.setattr(llm_routes, "_rail_latency_history", {})


class TestDefaultSelectionPolicy:
    """``get_selection``: env alias → persisted → smart default → env rail."""

    def test_no_key_and_no_selection_falls_back_to_env_rail(
        self, settings: Settings
    ) -> None:
        assert runtime_llm.get_selection(settings) is None

    def test_opencode_go_key_activates_the_deepseek_default(
        self, settings: Settings, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("OPENCODE_GO_API_KEY", "oc_primary")

        selection = runtime_llm.get_selection(settings)

        assert selection is not None
        assert selection.provider == "opencode_go"
        assert selection.model == "deepseek-v4.1-flash"
        assert selection.base_url == "https://opencode.ai/zen/go/v1"
        assert selection.api_key == "oc_primary"
        assert selection.extra_headers.get("x-opencode-session")

    def test_key_alias_also_activates_the_default(
        self, settings: Settings, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("OPENCODE_API_KEY", "oc_alias")

        selection = runtime_llm.get_selection(settings)

        assert selection is not None
        assert (selection.provider, selection.model) == (
            "opencode_go",
            "deepseek-v4.1-flash",
        )
        assert selection.api_key == "oc_alias"

    def test_persisted_selection_wins_over_the_smart_default(
        self, settings: Settings, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("OPENCODE_GO_API_KEY", "oc_primary")
        runtime_llm.set_selection(settings, provider="openai", model="gpt-5-mini")

        selection = runtime_llm.get_selection(settings)

        assert selection is not None
        assert (selection.provider, selection.model) == ("openai", "gpt-5-mini")

    def test_env_alias_wins_over_persisted_selection(
        self, settings: Settings, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        runtime_llm.set_selection(settings, provider="openai", model="gpt-5-mini")
        monkeypatch.setenv("SPOTIFY_LLM_PROVIDER", "opencode_go")
        monkeypatch.setenv("SPOTIFY_LLM_MODEL", "glm-5.3")

        selection = runtime_llm.get_selection(settings)

        assert selection is not None
        assert (selection.provider, selection.model) == ("opencode_go", "glm-5.3")

    def test_env_alias_uses_the_registry_default_model_when_unset(
        self, settings: Settings, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("SPOTIFY_LLM_PROVIDER", "opencode_go")

        selection = runtime_llm.get_selection(settings)

        assert selection is not None
        assert selection.model == runtime_llm.PROVIDERS["opencode_go"]["default_model"]

    def test_unknown_env_alias_is_ignored(
        self, settings: Settings, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("SPOTIFY_LLM_PROVIDER", "not-a-provider")
        monkeypatch.setenv("OPENCODE_GO_API_KEY", "oc_primary")

        selection = runtime_llm.get_selection(settings)

        assert selection is not None
        assert selection.provider == "opencode_go"

    def test_clearing_selection_returns_to_the_smart_default(
        self, settings: Settings, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("OPENCODE_GO_API_KEY", "oc_primary")
        runtime_llm.set_selection(settings, provider="openai", model="gpt-5-mini")

        runtime_llm.clear_selection(settings)
        selection = runtime_llm.get_selection(settings)

        assert selection is not None
        assert (selection.provider, selection.model) == (
            "opencode_go",
            "deepseek-v4.1-flash",
        )


class TestHealthPayload:
    """``/api/system/llm/health`` adds latency telemetry and recommendation."""

    @pytest.fixture()
    def probed(self, monkeypatch: pytest.MonkeyPatch) -> list[str]:
        from spotify_ai.api import llm_routes as routes

        probed: list[str] = []

        async def fake_probe(base_url: str, api_key: str) -> dict[str, object]:
            probed.append(base_url)
            return {
                "status": "ok",
                "ok": True,
                "http_status": 200,
                "latency_ms": 12.5,
                "detail": "1 models",
            }

        async def fake_probe_agy() -> dict[str, object]:
            return {
                "status": "ok",
                "ok": True,
                "http_status": None,
                "latency_ms": 30.0,
                "detail": "CLI test",
            }

        monkeypatch.setattr(routes, "_probe_rail", fake_probe)
        monkeypatch.setattr(routes, "_probe_agy", fake_probe_agy)
        monkeypatch.setattr(
            routes, "_health_cache", {"key": "", "at": 0.0, "payload": None}
        )
        return probed

    def test_payload_has_latency_history_and_recommended_flag(
        self, client: TestClient, probed: list[str]
    ) -> None:
        resp = client.get("/api/system/llm/health")

        assert resp.status_code == 200
        data = resp.json()
        assert data["cached"] is False
        assert data["recommended"] == {
            "provider": "opencode_go",
            "model": "deepseek-v4.1-flash",
        }
        rails = {rail["provider"]: rail for rail in data["rails"]}
        for provider, rail in rails.items():
            latency = rail["latency"]
            assert set(latency) == {"samples", "last_ms", "p50_ms", "p95_ms"}
            assert latency["samples"] >= 1
            assert latency["p50_ms"] > 0
            assert latency["p95_ms"] >= latency["p50_ms"]
            assert rail["recommended"] is (provider == "opencode_go")

    def test_ring_is_bounded_and_percentiles_use_recent_probes(self) -> None:
        from spotify_ai.api import llm_routes as routes

        for value in range(1, 26):  # 1..25 ms
            routes._record_latency("litellm", float(value))

        summary = routes.latency_summary("litellm")
        assert summary["samples"] == routes.LATENCY_HISTORY_LIMIT
        # Ring keeps the last 20 values (6..25).
        assert summary["last_ms"] == 25.0
        assert summary["p50_ms"] == 15.5
        assert summary["p95_ms"] == 24.1
        assert routes.latency_summary("never-probed") == {
            "samples": 0,
            "last_ms": None,
            "p50_ms": 0.0,
            "p95_ms": 0.0,
        }

    def test_health_never_echoes_the_key(
        self,
        client: TestClient,
        settings: Settings,
        probed: list[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        secret = "oc_sk_super_secret_value"
        monkeypatch.setenv("OPENCODE_GO_API_KEY", secret)

        resp = client.get("/api/system/llm/health")

        assert resp.status_code == 200
        assert secret not in resp.text
        assert "api_key" not in resp.text
        rails = {rail["provider"]: rail for rail in resp.json()["rails"]}
        assert rails["opencode_go"]["has_key"] is True


class TestFailFastTestEndpoint:
    """``POST /api/system/llm/test`` is timeout-bounded and redacted."""

    def test_hung_rail_fails_fast_with_timeout_kind(
        self,
        client: TestClient,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        selection = runtime_llm.RuntimeSelection(
            provider="opencode_go",
            model="deepseek-v4.1-flash",
            base_url="https://opencode.ai/zen/go/v1",
            api_key="oc_hang_key",
        )
        monkeypatch.setattr(runtime_llm, "get_selection", lambda _s: selection)

        class HangingClient:
            def __init__(self, settings: Settings) -> None:
                pass

            async def invoke(self, *_args, **_kwargs) -> str:
                await asyncio.sleep(30)
                return "never"

        monkeypatch.setattr(llm_routes, "LLMClient", HangingClient)
        monkeypatch.setattr(llm_routes, "TEST_TIMEOUT_SECONDS", 0.2)

        started = time.monotonic()
        resp = client.post("/api/system/llm/test")
        elapsed = time.monotonic() - started

        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is False
        assert data["error_kind"] == "timeout"
        assert data["timeout_seconds"] == 0.2
        assert elapsed < 3.0
        assert "oc_hang_key" not in resp.text
        assert llm_routes.latency_summary("opencode_go")["samples"] == 1

    def test_error_quoting_the_key_is_redacted(
        self,
        client: TestClient,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        secret = "oc_sk_quoted_secret"
        selection = runtime_llm.RuntimeSelection(
            provider="opencode_go",
            model="deepseek-v4.1-flash",
            base_url="https://opencode.ai/zen/go/v1",
            api_key=secret,
        )
        monkeypatch.setattr(runtime_llm, "get_selection", lambda _s: selection)

        class LeakyClient:
            def __init__(self, settings: Settings) -> None:
                pass

            async def invoke(self, *_args, **_kwargs) -> str:
                raise RuntimeError(f"401 Unauthorized for key {secret}")

        monkeypatch.setattr(llm_routes, "LLMClient", LeakyClient)

        resp = client.post("/api/system/llm/test")

        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is False
        assert data["error_kind"] == "auth"
        assert secret not in resp.text
        assert "[redacted]" in data["detail"]

    def test_successful_probe_records_latency(
        self,
        client: TestClient,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        selection = runtime_llm.RuntimeSelection(
            provider="opencode_go",
            model="deepseek-v4.1-flash",
            base_url="https://opencode.ai/zen/go/v1",
            api_key="oc_ok_key",
        )
        monkeypatch.setattr(runtime_llm, "get_selection", lambda _s: selection)

        class OkClient:
            def __init__(self, settings: Settings) -> None:
                self._active_provider = "opencode_go"
                self._active_model = "deepseek-v4.1-flash"

            async def invoke(self, *_args, **_kwargs) -> str:
                return "OK"

        monkeypatch.setattr(llm_routes, "LLMClient", OkClient)

        resp = client.post("/api/system/llm/test")

        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["reply"] == "OK"
        assert "oc_ok_key" not in resp.text
        assert llm_routes.latency_summary("opencode_go")["samples"] == 1
