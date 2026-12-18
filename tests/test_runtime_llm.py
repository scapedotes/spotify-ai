"""Tests for the runtime LLM provider selection (LLM-1).

Two layers are covered: the storage/translation module
(``spotify_ai.ai.runtime_llm``) and the HTTP surface the chat page calls
(``spotify_ai.api.llm_routes``).  The contract that matters most is that an API
key goes in and never comes back out.
"""

import json
import stat

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.ai import runtime_llm
from spotify_ai.api.llm_routes import models_router, router as llm_router
from spotify_ai.config.settings import Settings


@pytest.fixture()
def settings(tmp_path, monkeypatch) -> Settings:
    """Settings pointed at a throwaway runtime dir so real state is untouched."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENCODE_GO_API_KEY", raising=False)
    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("NINEROUTER_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("XAI_API_KEY", raising=False)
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


class TestRuntimeSelection:
    """Persistence, key handling, and request-local overrides."""

    def test_no_selection_until_one_is_saved(self, settings: Settings) -> None:
        assert runtime_llm.get_selection(settings) is None

    def test_set_and_get_roundtrip(self, settings: Settings) -> None:
        saved = runtime_llm.set_selection(
            settings, provider="opencode_go", model="deepseek-v4.1-flash"
        )

        assert saved.provider == "opencode_go"
        assert saved.model == "deepseek-v4.1-flash"
        # The registry default is applied when no base URL is given.
        assert saved.base_url == "https://opencode.ai/zen/go/v1"

        loaded = runtime_llm.get_selection(settings)
        assert loaded is not None
        assert (loaded.provider, loaded.model, loaded.base_url) == (
            "opencode_go",
            "deepseek-v4.1-flash",
            "https://opencode.ai/zen/go/v1",
        )

    def test_state_file_is_private(self, settings: Settings) -> None:
        runtime_llm.set_selection(
            settings,
            provider="openai",
            model="gpt-5-mini",
            api_key="sk-secret",
        )

        path = runtime_llm._state_path(settings)
        mode = stat.S_IMODE(path.stat().st_mode)
        assert mode == 0o600

        raw = json.loads(path.read_text(encoding="utf-8"))
        assert raw["keys"]["openai"] == "sk-secret"

    def test_key_is_never_part_of_the_public_selection(
        self, settings: Settings
    ) -> None:
        selection = runtime_llm.set_selection(
            settings,
            provider="openai",
            model="gpt-5-mini",
            api_key="sk-secret",
        )

        public = selection.as_public()
        assert "sk-secret" not in json.dumps(public)
        assert public["has_key"] is True

    def test_empty_key_leaves_the_stored_one_alone(self, settings: Settings) -> None:
        runtime_llm.set_selection(
            settings, provider="openai", model="gpt-5-mini", api_key="sk-keep"
        )
        runtime_llm.set_selection(settings, provider="openai", model="gpt-5.1")

        loaded = runtime_llm.get_selection(settings)
        assert loaded is not None
        assert loaded.api_key == "sk-keep"

    def test_clear_key_and_selection(self, settings: Settings) -> None:
        runtime_llm.set_selection(
            settings, provider="openai", model="gpt-5-mini", api_key="sk-secret"
        )
        runtime_llm.clear_key(settings, "openai")
        loaded = runtime_llm.get_selection(settings)
        assert loaded is not None
        assert loaded.api_key == ""

        runtime_llm.clear_selection(settings)
        assert runtime_llm.get_selection(settings) is None

    def test_unknown_provider_and_empty_model_are_rejected(
        self, settings: Settings
    ) -> None:
        with pytest.raises(ValueError, match="Unknown provider"):
            runtime_llm.set_selection(settings, provider="nope", model="m")
        with pytest.raises(ValueError, match="model id is required"):
            runtime_llm.set_selection(settings, provider="openai", model="   ")

    def test_env_key_is_used_and_reported(
        self, settings: Settings, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("OPENCODE_GO_API_KEY", "env-key")
        rows = {row["provider"]: row for row in runtime_llm.list_providers(settings)}
        assert rows["opencode_go"]["has_key"] is True
        assert "env-key" not in json.dumps(rows)

        selection = runtime_llm.set_selection(
            settings, provider="opencode_go", model="deepseek-v4.1-flash"
        )
        assert selection.api_key == "env-key"

    def test_override_wins_for_one_request(self, settings: Settings) -> None:
        runtime_llm.set_selection(settings, provider="openai", model="gpt-5-mini")
        override = runtime_llm.RuntimeSelection(provider="opencode_go", model="x")
        token = runtime_llm.set_override(override)
        try:
            current = runtime_llm.current_selection(settings)
            assert current is not None
            assert current.provider == "opencode_go"
        finally:
            runtime_llm.reset_override(token)
        current = runtime_llm.current_selection(settings)
        assert current is not None
        assert current.provider == "openai"

    def test_selection_from_request_supplies_the_key_from_the_store(
        self, settings: Settings
    ) -> None:
        runtime_llm.set_selection(
            settings, provider="openai", model="gpt-5-mini", api_key="sk-store"
        )

        selection = runtime_llm.selection_from_request(
            settings, provider=None, model=None
        )
        assert selection is None  # nothing named in the request

        selection = runtime_llm.selection_from_request(
            settings, provider="openai", model=None
        )
        assert selection is not None
        assert selection.model == "gpt-5-mini"
        assert selection.api_key == "sk-store"

    def test_apply_to_config_targets_the_openai_compatible_rail(
        self, settings: Settings
    ) -> None:
        selection = runtime_llm.RuntimeSelection(
            provider="9router",
            model="gemini-3.6-strict",
            base_url="http://127.0.0.1:20128/v1",
            api_key="router-key",
        )
        merged = runtime_llm.apply_to_config(selection, {}, settings)
        assert merged["provider"] == "openai_compatible"
        assert merged["model"] == "gemini-3.6-strict"
        assert merged["endpoint"] == "http://127.0.0.1:20128/v1/chat/completions"
        assert merged["api_key"] == "router-key"

    def test_apply_to_config_targets_vertex(self, settings: Settings) -> None:
        selection = runtime_llm.RuntimeSelection(
            provider="vertex_ai", model="gemini-3.7-flash"
        )
        merged = runtime_llm.apply_to_config(selection, {}, settings)
        assert merged["provider"] == "google_vertexai"
        assert merged["project_id"] == "test-project"
        assert merged["location"] == "us-central1"
        assert merged["model_id"] == "gemini-3.7-flash"

    def test_config_signature_changes_with_the_selection(self) -> None:
        first = runtime_llm.RuntimeSelection(provider="openai", model="a")
        second = runtime_llm.RuntimeSelection(provider="openai", model="b")
        assert runtime_llm.config_signature(None) == ""
        assert runtime_llm.config_signature(first) != runtime_llm.config_signature(
            second
        )


class TestLLMRoutes:
    """The HTTP surface the chat panel drives."""

    def test_get_lists_providers_and_reports_no_secret(
        self, client: TestClient, settings: Settings
    ) -> None:
        runtime_llm.set_selection(
            settings, provider="openai", model="gpt-5-mini", api_key="sk-secret"
        )

        resp = client.get("/api/system/llm")

        assert resp.status_code == 200
        data = resp.json()
        assert data["default"] == {"provider": "proxy", "model": "spotify-chat"}
        providers = {row["provider"] for row in data["providers"]}
        assert {"opencode_go", "litellm", "9router", "google", "openai"} <= providers
        assert data["selection"]["provider"] == "openai"
        assert data["selection"]["has_key"] is True
        assert "sk-secret" not in resp.text

    def test_post_persists_and_returns_the_public_selection(
        self, client: TestClient, settings: Settings
    ) -> None:
        resp = client.post(
            "/api/system/llm",
            json={
                "provider": "opencode_go",
                "model": "deepseek-v4.1-flash",
                "api_key": "sk-live",
            },
        )

        assert resp.status_code == 200
        assert resp.json()["selection"]["provider"] == "opencode_go"
        assert resp.json()["selection"]["has_key"] is True
        assert "sk-live" not in resp.text

        stored = runtime_llm.get_selection(settings)
        assert stored is not None
        assert stored.api_key == "sk-live"

    def test_post_rejects_a_bad_provider(self, client: TestClient) -> None:
        resp = client.post(
            "/api/system/llm", json={"provider": "nope", "model": "whatever"}
        )
        assert resp.status_code == 400
        assert "Unknown provider" in resp.json()["detail"]

    def test_clear_key_endpoint(self, client: TestClient, settings: Settings) -> None:
        runtime_llm.set_selection(
            settings, provider="openai", model="gpt-5-mini", api_key="sk-secret"
        )

        resp = client.post("/api/system/llm/key/clear", json={"provider": "openai"})

        assert resp.status_code == 200
        assert resp.json() == {"cleared": "openai"}
        loaded = runtime_llm.get_selection(settings)
        assert loaded is not None
        assert loaded.api_key == ""

    def test_delete_drops_the_selection(
        self, client: TestClient, settings: Settings
    ) -> None:
        runtime_llm.set_selection(settings, provider="openai", model="gpt-5-mini")

        resp = client.delete("/api/system/llm")

        assert resp.status_code == 200
        assert resp.json() == {"selection": None}
        assert runtime_llm.get_selection(settings) is None

    def test_test_endpoint_requires_a_selection(self, client: TestClient) -> None:
        resp = client.post("/api/system/llm/test")
        assert resp.status_code == 400

    def test_test_endpoint_reports_the_probe(
        self,
        client: TestClient,
        settings: Settings,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        runtime_llm.set_selection(settings, provider="openai", model="gpt-5-mini")

        class FakeClient:
            def __init__(self, settings: Settings) -> None:
                self._active_provider = "openai"
                self._active_model = "gpt-5-mini"

            async def invoke(self, *_args, **_kwargs) -> str:
                return "OK"

        monkeypatch.setattr("spotify_ai.api.llm_routes.LLMClient", FakeClient)

        resp = client.post("/api/system/llm/test")

        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["model"] == "gpt-5-mini"
        assert data["reply"] == "OK"

    def test_test_endpoint_reports_a_failure_without_a_500(
        self,
        client: TestClient,
        settings: Settings,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        runtime_llm.set_selection(settings, provider="openai", model="gpt-5-mini")

        class FailingClient:
            def __init__(self, settings: Settings) -> None:
                pass

            async def invoke(self, *_args, **_kwargs) -> str:
                raise RuntimeError("upstream refused")

        monkeypatch.setattr("spotify_ai.api.llm_routes.LLMClient", FailingClient)

        resp = client.post("/api/system/llm/test")

        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is False
        assert "upstream refused" in data["error"]


class TestRailHealth:
    """``GET /api/system/llm/health`` — the header chips' probe.

    The probe is monkeypatched: this suite must never make a network call, and
    what matters is the payload shape the tooltip reads, the cache behaviour,
    and that no key can leak into it.
    """

    @pytest.fixture()
    def probed(self, monkeypatch: pytest.MonkeyPatch) -> list[str]:
        """Replace the probe and reset the module cache; returns probed URLs."""
        from spotify_ai.api import llm_routes

        probed: list[str] = []

        async def fake_probe(base_url: str, api_key: str) -> dict[str, object]:
            probed.append(base_url)
            return {
                "status": "ok",
                "ok": True,
                "http_status": 200,
                "latency_ms": 1.0,
                "detail": "1 models",
            }

        async def fake_probe_agy() -> dict[str, object]:
            return {
                "status": "ok",
                "ok": True,
                "http_status": None,
                "latency_ms": 1.0,
                "detail": "CLI test",
            }

        monkeypatch.setattr(llm_routes, "_probe_rail", fake_probe)
        monkeypatch.setattr(llm_routes, "_probe_agy", fake_probe_agy)
        monkeypatch.setattr(
            llm_routes, "_health_cache", {"key": "", "at": 0.0, "payload": None}
        )
        return probed

    def test_reports_the_rails_in_display_order(
        self, client: TestClient, probed: list[str]
    ) -> None:
        from spotify_ai.api.llm_routes import RAIL_PROVIDERS

        resp = client.get("/api/system/llm/health")

        assert resp.status_code == 200
        data = resp.json()
        assert [rail["provider"] for rail in data["rails"]] == list(RAIL_PROVIDERS)
        assert list(RAIL_PROVIDERS) == [
            "opencode_go",
            "opencode",
            "agy",
            "google",
            "hermes",
            "litellm",
            "9router",
            "deepseek",
            "vertex_ai",
            "openai",
            "anthropic",
            "xai",
            "openrouter",
        ]
        assert all(rail["status"] == "ok" for rail in data["rails"])
        assert all(
            rail["base_url"]
            for rail in data["rails"]
            if rail["provider"] not in ("google", "agy", "vertex_ai")
        )
        assert data["cached"] is False
        assert len(probed) == 12

    def test_second_call_is_served_from_cache(
        self, client: TestClient, probed: list[str]
    ) -> None:
        client.get("/api/system/llm/health")
        resp = client.get("/api/system/llm/health")

        assert resp.status_code == 200
        assert resp.json()["cached"] is True
        assert len(probed) == 12  # no second fan-out

    def test_never_serialises_a_key(
        self, client: TestClient, settings: Settings, probed: list[str]
    ) -> None:
        runtime_llm.set_selection(
            settings,
            provider="opencode_go",
            model="deepseek-v4.1-flash",
            api_key="sk-super-secret-value",
        )

        resp = client.get("/api/system/llm/health")

        assert resp.status_code == 200
        assert "sk-super-secret-value" not in resp.text
        assert "api_key" not in resp.text
        rails = {rail["provider"]: rail for rail in resp.json()["rails"]}
        assert rails["opencode_go"]["has_key"] is True

    def test_a_failing_probe_degrades_to_unreachable(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from spotify_ai.api import llm_routes

        async def fake_probe(base_url: str, api_key: str) -> dict[str, object]:
            return {
                "status": "unreachable",
                "ok": False,
                "http_status": None,
                "latency_ms": 2.5,
                "detail": "ConnectError",
            }

        async def fake_probe_agy() -> dict[str, object]:
            return {
                "status": "unreachable",
                "ok": False,
                "http_status": None,
                "latency_ms": 2.5,
                "detail": "ConnectError",
            }

        monkeypatch.setattr(llm_routes, "_probe_rail", fake_probe)
        monkeypatch.setattr(llm_routes, "_probe_agy", fake_probe_agy)
        monkeypatch.setattr(
            llm_routes, "_health_cache", {"key": "", "at": 0.0, "payload": None}
        )

        resp = client.get("/api/system/llm/health")

        assert resp.status_code == 200
        assert all(rail["status"] == "unreachable" for rail in resp.json()["rails"])


class TestProviderKeyAliases:
    """A rail must not look key-less when its documented alias is exported."""

    def test_ninerouter_alias_key_is_read(
        self, settings: Settings, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("NINEROUTER_API_KEY", raising=False)
        monkeypatch.delenv("NINE_ROUTER_API_KEY", raising=False)
        monkeypatch.setenv("NINEROUTER_KEY", "alias-secret")

        assert runtime_llm.provider_key(settings, "9router") == "alias-secret"

    def test_documented_env_name_wins_over_alias(
        self, settings: Settings, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("NINEROUTER_API_KEY", "documented")
        monkeypatch.setenv("NINEROUTER_KEY", "alias")

        assert runtime_llm.provider_key(settings, "9router") == "documented"

    def test_stored_key_wins_over_every_env_name(
        self, settings: Settings, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("NINEROUTER_API_KEY", "documented")
        runtime_llm.set_selection(
            settings,
            provider="9router",
            model="gemini-3.6-strict",
            api_key="stored-secret",
        )

        assert runtime_llm.provider_key(settings, "9router") == "stored-secret"


class TestModelsEndpointAndProviders:
    """Verify deepseek, litellm port 4000, and GET /api/models."""

    def test_deepseek_provider_registered(self) -> None:
        assert "deepseek" in runtime_llm.PROVIDERS
        spec = runtime_llm.PROVIDERS["deepseek"]
        assert spec["kind"] == "openai_compatible"
        assert spec["default_base_url"] == "https://api.deepseek.com/v1"
        assert spec["default_model"] == "deepseek-chat"

    def test_openrouter_provider_uses_live_flash_lite_default(self) -> None:
        assert "openrouter" in runtime_llm.PROVIDERS
        spec = runtime_llm.PROVIDERS["openrouter"]
        assert spec["kind"] == "openai_compatible"
        assert spec["default_base_url"] == "https://openrouter.ai/api/v1"
        assert spec["default_model"] == "google/gemini-2.5-flash-lite"
        assert spec["key_env"] == "OPENROUTER_API_KEY"

    def test_litellm_default_base_url_port_4000(self, monkeypatch) -> None:
        # The default is only observable with the operator's overrides cleared;
        # .env may legitimately point the gateway at another port.
        monkeypatch.delenv("LITELLM_BASE_URL", raising=False)
        monkeypatch.delenv("LLM_ENDPOINT", raising=False)
        assert runtime_llm._litellm_base_url() == "http://127.0.0.1:4000/v1"

    def test_get_api_models_returns_all_five_providers(
        self, client: TestClient
    ) -> None:
        resp = client.get("/api/models")
        assert resp.status_code == 200
        data = resp.json()

        assert "models" in data
        assert "providers" in data
        assert "current_selection" in data

        expected_providers = [
            "opencode_go",
            "opencode",
            "agy",
            "google",
            "hermes",
            "litellm",
            "9router",
            "deepseek",
            "vertex_ai",
            "openai",
            "anthropic",
            "xai",
            "openrouter",
        ]
        assert data["providers"] == expected_providers

        # Ensure all 5 providers have models listed
        represented = {m["provider"] for m in data["models"]}
        for p in expected_providers:
            assert p in represented, f"Provider {p} missing from /api/models output"

        # Check required fields for model items
        for m in data["models"]:
            assert "id" in m
            assert "provider" in m
            assert "name" in m

    def test_model_catalog_has_no_dead_or_blocked_models(self) -> None:
        from spotify_ai.api.llm_routes import MODEL_CATALOG

        flat = [mid for ids in MODEL_CATALOG.values() for mid in ids]
        assert "deepseek-v4.1-pro" not in flat
        assert "router9-fast" not in flat
        assert not any(
            mid.lower().startswith(("gpt-4.1", "azure/", "az6/")) for mid in flat
        )

    def test_probe_rail_extracts_filtered_live_models(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import asyncio
        import httpx
        from spotify_ai.api import llm_routes

        def handler(request: httpx.Request) -> httpx.Response:
            assert str(request.url) == "http://127.0.0.1:8000/v1/models"
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "gemini-3.8-flash"},
                        {"id": "azure/gpt-4.1"},
                        {"id": "vertex-gemini-3.8-flash"},
                    ]
                },
            )

        orig_client = httpx.AsyncClient

        def _fake_client(*args, **kwargs):
            return orig_client(transport=httpx.MockTransport(handler))

        monkeypatch.setattr(llm_routes.httpx, "AsyncClient", _fake_client)
        result = asyncio.run(llm_routes._probe_rail("http://127.0.0.1:8000/v1", "k"))
        assert result["ok"] is True
        assert result["models"] == ["gemini-3.8-flash", "vertex-gemini-3.8-flash"]

    def test_openrouter_base_url_env_override_applies_to_runtime_selection(
        self, settings: Settings, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        custom_url = "https://proxy.example.test/openrouter/v1"
        monkeypatch.setenv("OPENROUTER_BASE_URL", custom_url)
        monkeypatch.setenv("OPENROUTER_API_KEY", "or-test-key")
        monkeypatch.setenv("SPOTIFY_LLM_PROVIDER", "openrouter")
        monkeypatch.delenv("SPOTIFY_LLM_MODEL", raising=False)

        env_sel = runtime_llm.env_alias_selection(settings)
        assert env_sel is not None
        assert env_sel.provider == "openrouter"
        assert env_sel.base_url == custom_url

        req_sel = runtime_llm.selection_from_request(
            settings, provider="openrouter", model="google/gemini-2.5-flash-lite"
        )
        assert req_sel is not None
        assert req_sel.base_url == custom_url
