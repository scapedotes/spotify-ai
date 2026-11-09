"""Static guards for the AWS LiteLLM gateway config.

The gateway config is deployed to a headless EC2 host, so a bad edit only shows
up as a container that will not start or a rail that 401s at request time.
These tests pin the three things that go wrong quietly:

* a credential pasted in as a literal instead of ``os.environ/...``;
* a fallback naming an alias that no longer exists;
* a Vertex or 9Router rail that lost its environment wiring.

No network, no Docker: the file is parsed as data.
"""

from pathlib import Path

import pytest
import yaml

CONFIG_PATH = (
    Path(__file__).resolve().parents[1] / "deploy" / "aws" / "litellm" / "config.yaml"
)


@pytest.fixture(scope="module")
def config() -> dict:
    """The parsed gateway config."""
    return yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))


def _params(config: dict) -> list[dict]:
    return [entry["litellm_params"] for entry in config["model_list"]]


def test_every_credential_comes_from_the_environment(config: dict) -> None:
    """A key in this file would be a key in the repository."""
    for params in _params(config):
        for field in ("api_key", "vertex_credentials"):
            value = params.get(field)
            if value is None:
                continue
            assert str(value).startswith("os.environ/"), (field, value)


def test_every_fallback_target_is_a_defined_alias(config: dict) -> None:
    """A typo here routes to a 404 instead of degrading."""
    aliases = {entry["model_name"] for entry in config["model_list"]}
    for group in config["router_settings"]["fallbacks"]:
        for primary, targets in group.items():
            assert primary in aliases, primary
            for target in targets:
                assert target in aliases, (primary, target)


def test_vertex_rails_use_the_mounted_service_account(config: dict) -> None:
    """Vertex has no API key: project, location and credentials are the wiring."""
    vertex = [p for p in _params(config) if str(p["model"]).startswith("vertex_ai/")]
    assert vertex, "no Vertex rails"
    for params in vertex:
        assert params["vertex_credentials"] == "os.environ/VERTEX_CREDENTIALS"
        assert params["vertex_project"] == "os.environ/VERTEX_PROJECT"
        assert params["vertex_location"] == "os.environ/VERTEX_LOCATION"


def test_strict_rails_proxy_through_the_router(config: dict) -> None:
    """The strict pool is 9Router's; its base URL is not a host literal."""
    strict = [p for p in _params(config) if str(p["model"]).startswith("openai/vx/")]
    assert strict, "no 9Router strict rails"
    for params in strict:
        assert params["api_base"] == "os.environ/NINEROUTER_BASE_URL"
        assert params["api_key"] == "os.environ/NINEROUTER_API_KEY"


def test_the_deployment_default_alias_still_exists(config: dict) -> None:
    """``LLM_MODEL=spotify-chat`` in app.env depends on this name."""
    aliases = {entry["model_name"] for entry in config["model_list"]}
    assert "spotify-chat" in aliases
    assert "spotify-chat-cheap" in aliases
