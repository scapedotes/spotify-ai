"""A-8: fail-fast startup config validation.

Two halves, both owned here:

* the **development half** — nothing happens.  ``Settings()`` still constructs
  lazily and offline, ``create_app()`` still boots, and the validator returns
  without probing anything unless the environment is strict;
* the **production half** — a deliberately broken environment refuses to boot,
  raising a typed :class:`ConfigError` whose message names the offending
  variable, for each of the five cases the roadmap names: (a) a missing or
  unusable LLM rail, (b) a malformed or unreachable endpoint, (c) an unset and
  underivable data anchor, (d) an unsupported storage provider, (e) an unusable
  database config.

These tests are fully offline: the endpoint probe and the anchor derivation are
the only two places validation can touch the network, and both are replaced
with stubs here.
"""

import json
from collections.abc import Iterator
from datetime import date
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from spotify_ai.config.settings import Settings, _derived_anchor_cached
from spotify_ai.config.validation import (
    ConfigError,
    DatabaseConfigError,
    MissingDataAnchorError,
    MissingLLMRailError,
    StartupConfigError,
    UnreachableEndpointError,
    UnsupportedStorageProviderError,
    collect_config_errors,
    is_production_environment,
    is_strict_environment,
    validate_startup_config,
)

# Every endpoint in the healthy base answers; a test that wants an unreachable
# one passes its own probe instead.
_PROBE_OK = lambda url, timeout: True  # noqa: E731
_PROBE_DOWN = lambda url, timeout: False  # noqa: E731


#: A production environment that passes every check.  Each broken-case test
#: copies this and breaks exactly one thing, so the reported fault is the one
#: under test rather than a neighbour.
HEALTHY: dict[str, Any] = {
    "cloud_provider": "aws",
    "rds_host": "db.internal",
    "rds_db": "spotify",
    "rds_user": "app",
    "rds_password": "secret",
    "cloud_storage_provider": "aws",
    "s3_bucket": "spotify-ai-data",
    "llm_provider": "proxy",
    "proxy_endpoint": "http://llm.internal:4000/v1/chat/completions",
    "proxy_model": "gemini-2.5-flash",
    "llm_background_endpoint": "http://llm.internal:4000/v1/chat/completions",
    "llm_background_model": "gemini-flash-proxy",
    "data_anchor_date": date(2026, 3, 31),
}

PRODUCTION: dict[str, str] = {"APP_ENV": "production"}


def _healthy(**overrides: Any) -> Settings:
    return Settings(**{**HEALTHY, **overrides})


def _strict_faults(settings: Settings, probe=_PROBE_OK) -> list[StartupConfigError]:
    """Every fault the validator reports for a production environment."""
    return collect_config_errors(settings, environ=PRODUCTION, endpoint_probe=probe)


# =====================================================================
# The strict/dev switch
# =====================================================================


class TestTheStrictSwitch:
    def test_app_env_and_environment_both_name_production(self) -> None:
        assert is_production_environment({"APP_ENV": "production"})
        assert is_production_environment({"ENVIRONMENT": "production"})
        assert is_production_environment({"APP_ENV": "Production"})
        assert is_production_environment({"ENVIRONMENT": "prod"})
        assert not is_production_environment({"APP_ENV": "development"})
        assert not is_production_environment({})

    def test_the_explicit_flag_makes_a_shell_strict(self) -> None:
        assert is_strict_environment({"STARTUP_CONFIG_STRICT": "1"})
        assert is_strict_environment({"STARTUP_CONFIG_STRICT": "true"})
        assert not is_strict_environment({"STARTUP_CONFIG_STRICT": "0"})
        assert is_strict_environment(PRODUCTION)
        assert not is_strict_environment({"APP_ENV": "development"})


# =====================================================================
# Development and the test suite are not affected
# =====================================================================


class TestDevelopmentIsUntouched:
    def test_a_broken_dev_environment_reports_nothing(self) -> None:
        """Deliberately broken, and still no faults outside production."""
        broken = Settings(
            cloud_provider="nonexistent",
            cloud_storage_provider="nonexistent",
            llm_provider="nonexistent",
            data_anchor_date=None,
        )
        assert (
            collect_config_errors(
                broken, environ={"APP_ENV": "development"}, endpoint_probe=_PROBE_OK
            )
            == []
        )

    def test_validation_never_probes_or_reads_the_database_in_dev(self) -> None:
        """The dev path must not touch the network even to *check*."""
        broken = Settings(
            cloud_provider="nonexistent",
            cloud_storage_provider="nonexistent",
            llm_provider="nonexistent",
        )
        with (
            patch(
                "spotify_ai.config.validation._tcp_probe",
                side_effect=AssertionError("probed in dev"),
            ) as probe,
            patch(
                "spotify_ai.config.settings.derived_data_anchor_date",
                side_effect=AssertionError("read the database in dev"),
            ) as derive,
        ):
            assert (
                validate_startup_config(broken, environ={"APP_ENV": "development"})
                == []
            )
        probe.assert_not_called()
        derive.assert_not_called()

    def test_settings_construction_stays_lazy_offline(self) -> None:
        with patch(
            "sqlalchemy.create_engine",
            side_effect=AssertionError("constructed eagerly"),
        ):
            settings = Settings(cloud_provider="google", gcp_host="10.0.0.2")
        assert settings.data_anchor_date is None


# =====================================================================
# Production refuses each broken case
# =====================================================================


class TestProductionRefusesABrokenLlmRail:
    def test_an_unsupported_provider_is_rejected(self) -> None:
        with pytest.raises(ConfigError) as excinfo:
            validate_startup_config(
                _healthy(llm_provider="nonexistent"),
                environ=PRODUCTION,
                endpoint_probe=_PROBE_OK,
            )
        assert isinstance(excinfo.value, MissingLLMRailError)
        assert excinfo.value.variable == "LLM_PROVIDER"
        assert "LLM_PROVIDER" in str(excinfo.value)

    def test_a_cloud_rail_missing_its_key_is_rejected(self) -> None:
        with pytest.raises(MissingLLMRailError) as excinfo:
            validate_startup_config(
                _healthy(
                    llm_provider="azure_openai",
                    azure_openai_endpoint="https://x.openai.azure.com",
                    azure_openai_api_key="",
                    azure_openai_deployment_name="gpt-4o",
                ),
                environ=PRODUCTION,
                endpoint_probe=_PROBE_OK,
            )
        assert excinfo.value.variable == "AZURE_OPENAI_API_KEY"

    def test_a_half_configured_fallback_rail_is_rejected(self) -> None:
        with pytest.raises(MissingLLMRailError) as excinfo:
            validate_startup_config(
                _healthy(
                    llm_fallback_endpoint="http://fallback.internal/v1",
                    llm_fallback_model="",
                ),
                environ=PRODUCTION,
                endpoint_probe=_PROBE_OK,
            )
        assert excinfo.value.variable == "LLM_FALLBACK_MODEL"

    def test_a_healthy_rail_set_passes(self) -> None:
        assert _strict_faults(_healthy()) == []


class TestProductionRefusesABadEndpoint:
    def test_a_malformed_url_is_rejected(self) -> None:
        with pytest.raises(UnreachableEndpointError) as excinfo:
            validate_startup_config(
                _healthy(proxy_endpoint="not-a-url"),
                environ=PRODUCTION,
                endpoint_probe=_PROBE_OK,
            )
        assert excinfo.value.variable == "PROXY_ENDPOINT"
        assert "PROXY_ENDPOINT" in str(excinfo.value)

    def test_an_unreachable_url_is_rejected(self) -> None:
        with pytest.raises(UnreachableEndpointError) as excinfo:
            validate_startup_config(
                _healthy(proxy_endpoint="http://llm.internal:4000/v1/chat/completions"),
                environ=PRODUCTION,
                endpoint_probe=_PROBE_DOWN,
            )
        assert excinfo.value.variable == "PROXY_ENDPOINT"
        assert "did not accept a connection" in str(excinfo.value)


class TestProductionRefusesAMissingAnchor:
    def test_unset_and_underivable_anchor_is_rejected(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            "spotify_ai.config.settings.derived_data_anchor_date",
            lambda dsn: None,
        )
        _derived_anchor_cached.cache_clear()
        with pytest.raises(MissingDataAnchorError) as excinfo:
            validate_startup_config(
                _healthy(data_anchor_date=None),
                environ=PRODUCTION,
                endpoint_probe=_PROBE_OK,
            )
        assert excinfo.value.variable == "DATA_ANCHOR_DATE"
        assert "DATA_ANCHOR_DATE" in str(excinfo.value)

    def test_unset_but_derivable_anchor_passes(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            "spotify_ai.config.settings.derived_data_anchor_date",
            lambda dsn: date(2026, 6, 30),
        )
        _derived_anchor_cached.cache_clear()
        assert _strict_faults(_healthy(data_anchor_date=None)) == []


class TestProductionRefusesUnsupportedStorage:
    def test_an_unsupported_provider_is_rejected(self) -> None:
        with pytest.raises(UnsupportedStorageProviderError) as excinfo:
            validate_startup_config(
                _healthy(cloud_storage_provider="nonesuch"),
                environ=PRODUCTION,
                endpoint_probe=_PROBE_OK,
            )
        assert excinfo.value.variable == "CLOUD_STORAGE_PROVIDER"
        assert "CLOUD_STORAGE_PROVIDER" in str(excinfo.value)


class TestProductionRefusesAnUnusableDatabase:
    def test_an_unsupported_database_provider_is_rejected(self) -> None:
        with pytest.raises(DatabaseConfigError) as excinfo:
            validate_startup_config(
                _healthy(cloud_provider="nonesuch"),
                environ=PRODUCTION,
                endpoint_probe=_PROBE_OK,
            )
        assert excinfo.value.variable == "CLOUD_PROVIDER"

    def test_a_missing_password_is_named(self) -> None:
        with pytest.raises(DatabaseConfigError) as excinfo:
            validate_startup_config(
                _healthy(rds_password=""),
                environ=PRODUCTION,
                endpoint_probe=_PROBE_OK,
            )
        assert excinfo.value.variable == "RDS_PASSWORD"
        assert "RDS_PASSWORD" in str(excinfo.value)


class TestTheFaultIsTypedAndComplete:
    def test_every_fault_is_a_startup_config_error_and_not_a_value_error(self) -> None:
        settings = Settings(
            cloud_provider="nonesuch",
            cloud_storage_provider="nonesuch",
            llm_provider="nonesuch",
            data_anchor_date=None,
        )
        faults = _strict_faults(settings)
        assert faults, "a fully broken production env must report faults"
        for fault in faults:
            assert isinstance(fault, StartupConfigError)
            assert isinstance(fault, ConfigError)
            assert not isinstance(fault, ValueError)
            assert fault.variable, "each fault names its variable"

    def test_the_raised_error_carries_the_remaining_faults(self) -> None:
        settings = Settings(
            cloud_provider="nonesuch",
            cloud_storage_provider="nonesuch",
            llm_provider="nonesuch",
            data_anchor_date=date(2026, 3, 31),
        )
        with pytest.raises(StartupConfigError) as excinfo:
            validate_startup_config(
                settings, environ=PRODUCTION, endpoint_probe=_PROBE_OK
            )
        assert len(excinfo.value.errors) > 1
        assert excinfo.value.errors[0] is excinfo.value


# =====================================================================
# The startup wiring: create_app() refuses in production, boots in dev
# =====================================================================


class TestTheAppFactoryIsWired:
    def test_create_app_calls_the_validator_with_its_settings(self) -> None:
        from spotify_ai.api.main import create_app

        with patch(
            "spotify_ai.config.validation.validate_startup_config",
            return_value=[],
        ) as validate:
            app = create_app()
        assert app is not None
        validate.assert_called_once()
        assert isinstance(validate.call_args.args[0], Settings)

    def test_create_app_propagates_the_refusal(self) -> None:
        """A validator fault must stop the app from being built."""
        from spotify_ai.api.main import create_app

        with patch(
            "spotify_ai.config.validation.validate_startup_config",
            side_effect=StartupConfigError(
                "RDS_PASSWORD is required", variable="RDS_PASSWORD"
            ),
        ):
            with pytest.raises(StartupConfigError) as excinfo:
                create_app()
        assert excinfo.value.variable == "RDS_PASSWORD"

    def test_a_broken_production_env_stops_the_factory(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """End to end, through the real validator, with the probe stubbed."""
        from spotify_ai.api.main import create_app

        monkeypatch.setattr(
            "spotify_ai.config.validation._tcp_probe", lambda url, timeout: True
        )
        monkeypatch.setenv("APP_ENV", "production")
        monkeypatch.setenv("LLM_PROVIDER", "nonexistent")
        monkeypatch.setenv("DATA_ANCHOR_DATE", "2026-03-31")
        monkeypatch.setenv("CLOUD_PROVIDER", "aws")
        monkeypatch.setenv("CLOUD_STORAGE_PROVIDER", "aws")
        monkeypatch.setenv("RDS_HOST", "db.internal")
        monkeypatch.setenv("RDS_DB", "spotify")
        monkeypatch.setenv("RDS_USER", "app")
        monkeypatch.setenv("RDS_PASSWORD", "secret")
        with pytest.raises(MissingLLMRailError) as excinfo:
            create_app()
        assert excinfo.value.variable == "LLM_PROVIDER"

    def test_a_healthy_production_env_boots(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from spotify_ai.api.main import create_app

        monkeypatch.setattr(
            "spotify_ai.config.validation._tcp_probe", lambda url, timeout: True
        )
        monkeypatch.setenv("APP_ENV", "production")
        for key, value in HEALTHY.items():
            monkeypatch.setenv(
                key.upper(),
                value.isoformat() if isinstance(value, date) else str(value),
            )
        app = create_app()
        assert app is not None

    def test_a_development_env_boots_with_nothing_set(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from spotify_ai.api.main import create_app

        monkeypatch.delenv("APP_ENV", raising=False)
        monkeypatch.delenv("ENVIRONMENT", raising=False)
        monkeypatch.delenv("STARTUP_CONFIG_STRICT", raising=False)
        app = create_app()
        assert app is not None
        assert isinstance(app.state.session_settings, Settings)


# =====================================================================
# The chat path never renders the fault as an answer
# =====================================================================


@pytest.fixture
def chat_client() -> "Iterator[TestClient]":
    """A dev app whose chat services are mocked, as in test_sse_streaming."""
    with (
        patch("spotify_ai.ai.routes.LLMClient"),
        patch("spotify_ai.ai.routes.EmbeddingService"),
        patch("spotify_ai.ai.routes.MemoryStore"),
        patch("spotify_ai.ai.routes.MemoryExtractor"),
        patch("spotify_ai.ai.routes.MemoryInjector"),
        patch("spotify_ai.ai.routes.NaturalLanguageQueryEngine"),
        patch("spotify_ai.ai.routes.HybridRecommender"),
        patch("spotify_ai.ai.routes.Router"),
    ):
        from spotify_ai.ai.routes import create_chat_services

        services = create_chat_services()
        services.router = MagicMock()
        services.router.route = AsyncMock()
        services.router.generate_response = AsyncMock(return_value="an answer")
        services.memory_injector = MagicMock()
        services.memory_injector.inject = AsyncMock(return_value=[])
        services.memory_extractor = MagicMock()
        services.memory_extractor.extract = AsyncMock()

        from spotify_ai.api.main import create_app

        app = create_app()
        app.state.chat_services = services
        yield TestClient(app)


def _events(response_text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for line in response_text.strip().split("\n\n"):
        for part in line.split("\n"):
            if part.startswith("data: "):
                events.append(json.loads(part[6:]))
    return events


class TestTheChatPathNeverAnswersWithTheFault:
    def test_a_config_error_escaping_mid_turn_is_an_error_not_an_answer(
        self, chat_client: TestClient
    ) -> None:
        services = getattr(chat_client.app, "state").chat_services
        services.router.route = AsyncMock(
            side_effect=DatabaseConfigError(
                "RDS_PASSWORD is required for CLOUD_PROVIDER='aws'",
                variable="RDS_PASSWORD",
            )
        )
        resp = chat_client.post("/api/chat/query", json={"question": "top tracks"})
        assert resp.status_code == 200

        events = _events(resp.text)
        answers = [e for e in events if e["type"] == "text"]
        errors = [e for e in events if e["type"] == "error"]
        assert answers == [], "a config fault must never be emitted as an answer"
        assert len(errors) == 1
        assert "RDS_PASSWORD" in errors[0]["content"]

    def test_a_config_error_is_not_a_value_error(self) -> None:
        """The recommend endpoint maps ValueError to a message; ours is not one.

        If it were, ``POST /api/chat/recommend`` would return the config fault
        as a 404 detail — i.e. as user-visible text — instead of failing loud.
        """
        assert not issubclass(ConfigError, ValueError)
        assert not issubclass(StartupConfigError, ValueError)
