"""Fail-fast startup configuration validation (roadmap A-8).

The problem this solves
-----------------------
Three of the campaign's incidents reached users before anyone saw them in a
log: KI-001 (an LLM rail configured for a provider the client could not
build), KI-005 (an endpoint that answered nothing), KI-021 (an unsupported
storage provider).  Every one of them is a *configuration* fault that a
production boot can detect in milliseconds and a development boot must not
care about.  This module draws that line.

How the line is drawn
---------------------
:func:`validate_startup_config` is a **no-op outside production**.  A
development checkout, the CLI and the whole test suite construct ``Settings``
exactly as before — lazily and offline — because the validator returns
immediately unless the environment says otherwise.  Only a *strict*
environment is inspected, and only a strict environment makes a single network
call (the endpoint reachability probe).

An environment is strict when either:

* ``APP_ENV`` or ``ENVIRONMENT`` is ``production`` (or ``prod``), case
  insensitively, or
* the explicit flag ``STARTUP_CONFIG_STRICT`` is truthy (``1``/``true``/
  ``yes``/``on``) — the documented way to exercise the production path from a
  test or a staging boot.

What is checked
---------------
(a) every LLM rail (chat, fallback, background) can be built and carries the
    fields its provider needs;
(b) every endpoint URL is syntactically an ``http(s)`` URL with a host, and
    — when it is required for the boot — accepts a TCP connection;
(c) ``DATA_ANCHOR_DATE`` is set, or the anchor can still be derived from the
    database (roadmap A-7);
(d) the resolved storage provider is one of the five supported clouds;
(e) the database config is buildable and carries host/user/password.

Failure shape
-------------
Every fault raises a subclass of :class:`ConfigError` whose message names the
offending environment variable (``RDS_PASSWORD``, ``LLM_FALLBACK_ENDPOINT``,
…).  The first fault is raised; the remaining ones are attached to it as
``.errors`` so a boot log can show the operator everything that is wrong
rather than one variable per restart.  ``api.main:create_app`` calls the
validator while building the app, so a broken production environment fails at
boot and the chat path never exists to render the fault as an answer.
"""

from __future__ import annotations

import logging
import os
import socket
from collections.abc import Callable, Iterable, Mapping
from typing import Any
from urllib.parse import urlparse

from spotify_ai.config.settings import Settings

log = logging.getLogger(__name__)

#: Env vars whose ``production`` value makes the boot strict.
PRODUCTION_ENV_VARS = ("APP_ENV", "ENVIRONMENT")

#: Values of the above that mean "this is a production environment".
PRODUCTION_VALUES = frozenset({"production", "prod"})

#: Explicit override: truthy here means "validate even in a dev shell".
STRICT_FLAG = "STARTUP_CONFIG_STRICT"

_TRUTHY = frozenset({"1", "true", "yes", "on"})

#: Seconds a single endpoint reachability probe may take before it counts as
#: unreachable.  Deliberately short: a boot that hangs is a boot that fails.
DEFAULT_PROBE_TIMEOUT = 5.0

#: ``(url, timeout) -> bool``.  Returns True when the endpoint accepted a
#: connection.  Swapped for a stub in the test suite, which is offline.
EndpointProbe = Callable[[str, float], bool]

#: The five clouds the platform supports, for storage *and* database.
SUPPORTED_DATABASE_PROVIDERS = frozenset(
    {"aws", "oracle", "alibaba", "azure", "google"}
)
SUPPORTED_STORAGE_PROVIDERS = SUPPORTED_DATABASE_PROVIDERS

#: Every ``llm_provider`` value ``Settings.get_llm_config`` can build.
SUPPORTED_LLM_PROVIDERS = frozenset(
    {
        "proxy",
        "bedrock",
        "oracle_genai",
        "alibaba_tongyi",
        "azure_openai",
        "google_vertexai",
        "google_genai",
        "openai_compatible",
        "litellm",
        "opencode_go",
        "openai",
    }
)

#: Providers that share the openai-compatible client (endpoint + model).
_OPENAI_COMPATIBLE = ("openai_compatible", "litellm", "opencode_go", "openai")


# =====================================================================
# Error taxonomy
# =====================================================================


class ConfigError(Exception):
    """Base class for every configuration fault.

    Carries the offending environment variable in :attr:`variable` so a
    caller can report it without parsing the message.
    """

    def __init__(self, message: str, *, variable: str | None = None) -> None:
        super().__init__(message)
        self.variable = variable


class StartupConfigError(ConfigError):
    """A configuration fault that must refuse a production boot."""

    #: Every fault found in one pass, first one included.
    errors: list[StartupConfigError]

    def __init__(self, message: str, *, variable: str | None = None) -> None:
        super().__init__(message, variable=variable)
        self.errors = [self]


class MissingLLMRailError(StartupConfigError):
    """An LLM rail is absent, unsupported, or missing a required field."""


class UnreachableEndpointError(StartupConfigError):
    """An endpoint URL is malformed or refused a connection."""


class MissingDataAnchorError(StartupConfigError):
    """``DATA_ANCHOR_DATE`` is unset and no anchor can be derived."""


class UnsupportedStorageProviderError(StartupConfigError):
    """The resolved cloud storage provider is not one of the five."""


class DatabaseConfigError(StartupConfigError):
    """The database config cannot be built or is missing a required field."""


# =====================================================================
# Environment probing
# =====================================================================


def is_production_environment(environ: Mapping[str, str] | None = None) -> bool:
    """True when ``APP_ENV``/``ENVIRONMENT`` says ``production``."""
    env = os.environ if environ is None else environ
    for name in PRODUCTION_ENV_VARS:
        if str(env.get(name, "")).strip().lower() in PRODUCTION_VALUES:
            return True
    return False


def is_strict_environment(environ: Mapping[str, str] | None = None) -> bool:
    """True when the boot must validate: production, or the explicit flag."""
    env = os.environ if environ is None else environ
    if is_production_environment(env):
        return True
    return str(env.get(STRICT_FLAG, "")).strip().lower() in _TRUTHY


# =====================================================================
# Field tables: provider -> the fields a working rail/config needs
# =====================================================================

#: chat rail: ``llm_provider`` -> [(attribute, ENV_VAR), …] that must be set.
_CHAT_RAIL_FIELDS: dict[str, list[tuple[str, str]]] = {
    "proxy": [("proxy_model", "PROXY_MODEL")],
    "bedrock": [("bedrock_claude_model_id", "BEDROCK_CLAUDE_MODEL_ID")],
    "oracle_genai": [
        ("oci_genai_compartment_id", "OCI_GENAI_COMPARTMENT_ID"),
        ("oci_genai_model_id", "OCI_GENAI_MODEL_ID"),
    ],
    "alibaba_tongyi": [
        ("alibaba_genai_api_key", "ALIBABA_GENAI_API_KEY"),
        ("alibaba_genai_model_id", "ALIBABA_GENAI_MODEL_ID"),
    ],
    "azure_openai": [
        ("azure_openai_api_key", "AZURE_OPENAI_API_KEY"),
        ("azure_openai_deployment_name", "AZURE_OPENAI_DEPLOYMENT_NAME"),
    ],
    "google_vertexai": [
        ("gcp_vertexai_project_id", "GCP_VERTEXAI_PROJECT_ID"),
        ("gcp_vertexai_model_id", "GCP_VERTEXAI_MODEL_ID"),
    ],
    "google_genai": [
        ("gcp_vertexai_project_id", "GCP_VERTEXAI_PROJECT_ID"),
        ("gcp_vertexai_model_id", "GCP_VERTEXAI_MODEL_ID"),
    ],
}
for _alias in _OPENAI_COMPATIBLE:
    _CHAT_RAIL_FIELDS[_alias] = [("llm_background_model", "LLM_BACKGROUND_MODEL")]

#: chat rail: ``llm_provider`` -> (attribute, ENV_VAR) for its endpoint.
_CHAT_RAIL_ENDPOINTS: dict[str, tuple[str, str]] = {
    "proxy": ("proxy_endpoint", "PROXY_ENDPOINT"),
    "oracle_genai": ("oci_genai_endpoint", "OCI_GENAI_ENDPOINT"),
    "alibaba_tongyi": ("alibaba_genai_endpoint", "ALIBABA_GENAI_ENDPOINT"),
    "azure_openai": ("azure_openai_endpoint", "AZURE_OPENAI_ENDPOINT"),
}
for _alias in _OPENAI_COMPATIBLE:
    _CHAT_RAIL_ENDPOINTS[_alias] = (
        "llm_background_endpoint",
        "LLM_BACKGROUND_ENDPOINT",
    )

#: database provider -> the fields that must be non-empty, in report order.
_DB_REQUIRED_FIELDS: dict[str, list[tuple[str, str]]] = {
    "aws": [
        ("host", "RDS_HOST"),
        ("database", "RDS_DB"),
        ("username", "RDS_USER"),
        ("password", "RDS_PASSWORD"),
    ],
    "oracle": [
        ("host", "ORACLE_HOST"),
        ("service_name", "ORACLE_SERVICE_NAME"),
        ("username", "ORACLE_USER"),
        ("password", "ORACLE_PASSWORD"),
    ],
    "alibaba": [
        ("host", "ALIBABA_HOST"),
        ("database", "ALIBABA_DB"),
        ("username", "ALIBABA_USER"),
        ("password", "ALIBABA_PASSWORD"),
    ],
    "azure": [
        ("host", "AZURE_HOST"),
        ("database", "AZURE_DB"),
        ("username", "AZURE_USER"),
        ("password", "AZURE_PASSWORD"),
    ],
    "google": [
        ("host", "GCP_HOST"),
        ("database", "GCP_DB"),
        ("username", "GCP_USER"),
        ("password", "GCP_PASSWORD"),
    ],
}


# =====================================================================
# Small helpers
# =====================================================================


def _blank(value: Any) -> bool:
    """True for ``None`` and for strings that carry no visible characters."""
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    return False


def _endpoint_is_well_formed(url: str) -> bool:
    """True when *url* parses as an ``http(s)`` URL that names a host."""
    try:
        parsed = urlparse(url)
        host = parsed.hostname
        _ = parsed.port  # a malformed port raises here
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and bool(host)


def _tcp_probe(url: str, timeout: float = DEFAULT_PROBE_TIMEOUT) -> bool:
    """Open a TCP connection to *url*'s host and port.

    The real probe used at boot.  Never raises: an unreachable host is simply
    ``False``.  Replaced with a stub in the test suite.
    """
    try:
        parsed = urlparse(url)
        host = parsed.hostname
        if not host:
            return False
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _rail_endpoints(settings: Settings) -> list[tuple[str, str]]:
    """The ``(ENV_VAR, url)`` pairs that must resolve for the configured rails."""
    endpoints: list[tuple[str, str]] = []

    provider = settings.llm_provider
    chat_endpoint = _CHAT_RAIL_ENDPOINTS.get(provider)
    if chat_endpoint is not None:
        var, url = chat_endpoint[1], getattr(settings, chat_endpoint[0])
        endpoints.append((var, url))

    # The background rail always exists (learning/enrichment), and for the
    # openai-compatible chat providers it shares the same endpoint.
    if not any(var == "LLM_BACKGROUND_ENDPOINT" for var, _ in endpoints):
        endpoints.append(("LLM_BACKGROUND_ENDPOINT", settings.llm_background_endpoint))

    if settings.llm_fallback_endpoint.strip():
        endpoints.append(("LLM_FALLBACK_ENDPOINT", settings.llm_fallback_endpoint))

    if settings.alibaba_oss_endpoint.strip():
        endpoints.append(("ALIBABA_OSS_ENDPOINT", settings.alibaba_oss_endpoint))

    return endpoints


# =====================================================================
# Individual checks — each returns a list of faults rather than raising, so
# one pass reports everything that is broken.
# =====================================================================


def _check_llm_rails(settings: Settings) -> list[StartupConfigError]:
    """(a) and the required-endpoint half of (b)."""
    faults: list[StartupConfigError] = []

    provider = settings.llm_provider
    if provider not in SUPPORTED_LLM_PROVIDERS:
        faults.append(
            MissingLLMRailError(
                f"LLM_PROVIDER={provider!r} is not a rail this build can "
                f"construct (supported: {sorted(SUPPORTED_LLM_PROVIDERS)})",
                variable="LLM_PROVIDER",
            )
        )
    else:
        for attr, var in _CHAT_RAIL_FIELDS.get(provider, []):
            if _blank(getattr(settings, attr)):
                faults.append(
                    MissingLLMRailError(
                        f"the chat LLM rail ({provider}) needs {var}",
                        variable=var,
                    )
                )

    # Background rail: model is required; its endpoint is required too when it
    # is not already the chat rail's endpoint.
    if _blank(settings.llm_background_model):
        faults.append(
            MissingLLMRailError(
                "the background LLM rail needs LLM_BACKGROUND_MODEL",
                variable="LLM_BACKGROUND_MODEL",
            )
        )
    if _blank(settings.llm_background_endpoint):
        faults.append(
            MissingLLMRailError(
                "the background LLM rail needs LLM_BACKGROUND_ENDPOINT",
                variable="LLM_BACKGROUND_ENDPOINT",
            )
        )

    # Fallback rail: absent is fine, half-configured is not.
    endpoint_set = not _blank(settings.llm_fallback_endpoint)
    model_set = not _blank(settings.llm_fallback_model)
    if endpoint_set != model_set:
        missing = "LLM_FALLBACK_MODEL" if endpoint_set else "LLM_FALLBACK_ENDPOINT"
        faults.append(
            MissingLLMRailError(
                f"the fallback LLM rail is half-configured: {missing} is unset "
                "while its pair is set",
                variable=missing,
            )
        )

    # Required endpoints must at least be present (shape/probing is (b)).
    # LLM_BACKGROUND_ENDPOINT is already reported above.
    for var, url in _rail_endpoints(settings):
        if _blank(url) and var != "LLM_BACKGROUND_ENDPOINT":
            faults.append(
                MissingLLMRailError(f"the {var} endpoint is empty", variable=var)
            )

    return faults


def _check_endpoints(
    endpoints: Iterable[tuple[str, str]],
    probe: EndpointProbe,
) -> list[StartupConfigError]:
    """(b) — every endpoint is a well-formed URL and answers a TCP connect."""
    faults: list[StartupConfigError] = []
    for var, url in endpoints:
        if _blank(url):
            continue  # reported by _check_llm_rails as a missing field
        if not _endpoint_is_well_formed(url):
            faults.append(
                UnreachableEndpointError(
                    f"{var}={url!r} is not a valid http(s) URL",
                    variable=var,
                )
            )
            continue
        if not probe(url, DEFAULT_PROBE_TIMEOUT):
            faults.append(
                UnreachableEndpointError(
                    f"{var}={url!r} did not accept a connection",
                    variable=var,
                )
            )
    return faults


def _check_data_anchor(settings: Settings) -> list[StartupConfigError]:
    """(c) — ``DATA_ANCHOR_DATE`` set, or derivable from the database.

    ``effective_data_anchor_date`` is the same lazy derivation the queries use
    (A-7); calling it here is the *only* place the boot is allowed to touch the
    database, and only in a strict environment.
    """
    if settings.data_anchor_date is not None:
        return []
    try:
        anchor = settings.effective_data_anchor_date()
    except Exception as exc:  # noqa: BLE001 — any probe failure means "no anchor"
        log.debug("data anchor derivation failed during validation: %s", exc)
        anchor = None
    if anchor is None:
        return [
            MissingDataAnchorError(
                "DATA_ANCHOR_DATE is unset and no anchor could be derived from "
                "the database (MAX(listening_history.ts) returned nothing or the "
                "database is unreachable)",
                variable="DATA_ANCHOR_DATE",
            )
        ]
    return []


def _check_storage_provider(settings: Settings) -> list[StartupConfigError]:
    """(d) — the resolved storage provider is one of the five clouds."""
    provider = settings.resolved_storage_provider
    if provider not in SUPPORTED_STORAGE_PROVIDERS:
        return [
            UnsupportedStorageProviderError(
                f"CLOUD_STORAGE_PROVIDER={provider!r} is not a supported storage "
                f"provider (falls back to CLOUD_PROVIDER when unset; supported: "
                f"{sorted(SUPPORTED_STORAGE_PROVIDERS)})",
                variable="CLOUD_STORAGE_PROVIDER",
            )
        ]
    try:
        settings.get_storage_config()
    except ValueError as exc:
        return [
            UnsupportedStorageProviderError(
                f"CLOUD_STORAGE_PROVIDER={provider!r} could not be built: {exc}",
                variable="CLOUD_STORAGE_PROVIDER",
            )
        ]
    return []


def _check_database(settings: Settings) -> list[StartupConfigError]:
    """(e) — the database config is buildable and carries its required fields."""
    try:
        config = settings.get_db_config()
    except ValueError as exc:
        return [
            DatabaseConfigError(
                f"CLOUD_PROVIDER={settings.cloud_provider!r} is not a supported "
                f"database provider: {exc}",
                variable="CLOUD_PROVIDER",
            )
        ]
    faults: list[StartupConfigError] = []
    for field, var in _DB_REQUIRED_FIELDS.get(settings.cloud_provider, []):
        if _blank(config.get(field)):
            faults.append(
                DatabaseConfigError(
                    f"{var} is required for CLOUD_PROVIDER={settings.cloud_provider!r}",
                    variable=var,
                )
            )
    return faults


# =====================================================================
# Public entry points
# =====================================================================


def collect_config_errors(
    settings: Settings,
    *,
    environ: Mapping[str, str] | None = None,
    endpoint_probe: EndpointProbe | None = None,
) -> list[StartupConfigError]:
    """Every fault in *settings* for a strict environment, or ``[]`` in dev.

    *environ* defaults to ``os.environ``; *endpoint_probe* defaults to the TCP
    probe and can be replaced with an offline stub.  Constructing ``Settings``
    itself is the caller's job, so this stays usable from a running app.
    """
    if not is_strict_environment(environ):
        return []

    probe = endpoint_probe or _tcp_probe
    faults: list[StartupConfigError] = []
    faults += _check_llm_rails(settings)
    faults += _check_endpoints(_rail_endpoints(settings), probe)
    faults += _check_data_anchor(settings)
    faults += _check_storage_provider(settings)
    faults += _check_database(settings)
    return faults


def validate_startup_config(
    settings: Settings | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    endpoint_probe: EndpointProbe | None = None,
) -> list[StartupConfigError]:
    """Refuse the boot when a strict environment is misconfigured.

    Returns ``[]`` (and does nothing at all) when the environment is not
    strict, so development and the test suite are untouched.  Otherwise it
    raises the first :class:`StartupConfigError` found — a subclass, never a
    bare ``ValueError`` — whose message names the offending variable and whose
    ``.errors`` carries the rest.
    """
    env = os.environ if environ is None else environ
    if not is_strict_environment(env):
        return []

    if settings is None:
        settings = Settings()

    faults = collect_config_errors(settings, environ=env, endpoint_probe=endpoint_probe)
    if faults:
        primary = faults[0]
        primary.errors = faults
        if len(faults) > 1:
            log.error(
                "startup config validation found %d faults; refusing to boot. "
                "First: %s",
                len(faults),
                primary,
            )
        raise primary
    return []


__all__ = [
    "ConfigError",
    "DatabaseConfigError",
    "DEFAULT_PROBE_TIMEOUT",
    "EndpointProbe",
    "MissingDataAnchorError",
    "MissingLLMRailError",
    "PRODUCTION_ENV_VARS",
    "STRICT_FLAG",
    "StartupConfigError",
    "SUPPORTED_DATABASE_PROVIDERS",
    "SUPPORTED_LLM_PROVIDERS",
    "SUPPORTED_STORAGE_PROVIDERS",
    "UnreachableEndpointError",
    "UnsupportedStorageProviderError",
    "collect_config_errors",
    "is_production_environment",
    "is_strict_environment",
    "validate_startup_config",
]
