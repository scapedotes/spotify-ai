"""I-5: one place where an error becomes an answer.

These tests drive the three typed answers directly through a tiny FastAPI app
that carries only the error-handler layer and the correlation-id middleware, so
each assertion is about the layer rather than about a route.  A final group
checks that ``create_app`` actually installs the layer.

Everything is offline: no database, no LLM, no network.
"""

import io
import logging

import pytest
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient
from pydantic import BaseModel, ValidationError

from spotify_ai.api.errors import (
    CORRELATION_ID_HEADER,
    CorrelationIdFilter,
    CorrelationIdFormatter,
    add_correlation_middleware,
    correlation_id_var,
    install_correlation_logging,
    new_correlation_id,
    redact_secrets,
    register_error_handlers,
)
from spotify_ai.config.validation import (
    ConfigError,
    DatabaseConfigError,
    MissingLLMRailError,
    UnreachableEndpointError,
    UnsupportedStorageProviderError,
)

#: A real-looking DSN whose credentials must never reach a body.
DSN = "postgresql://app:supersecret@10.0.0.5:5432/spotify"
SECRET = "supersecret"


class Item(BaseModel):
    name: str


def _build_app() -> FastAPI:
    app = FastAPI()
    register_error_handlers(app)
    add_correlation_middleware(app)

    @app.get("/config-error")
    def _config_error() -> None:
        raise DatabaseConfigError(
            f"could not build the database config: {DSN} did not answer",
            variable="RDS_PASSWORD",
        )

    @app.get("/unreachable")
    def _unreachable() -> None:
        raise UnreachableEndpointError(
            "LLM_FALLBACK_ENDPOINT='http://llm.internal:4000' did not accept a "
            "connection",
            variable="LLM_FALLBACK_ENDPOINT",
        )

    @app.get("/boom")
    def _boom() -> None:
        raise RuntimeError(f"raw SDK failure: boto3 is not installed ({DSN})")

    @app.post("/items")
    def _items(item: Item) -> dict[str, str]:
        return {"name": item.name}

    @app.get("/model-validation")
    def _model_validation() -> None:
        Item.model_validate({})

    @app.get("/ok")
    def _ok() -> dict[str, str]:
        return {"status": "ok"}

    return app


@pytest.fixture
def client() -> TestClient:
    # raise_server_exceptions=False so the 500 handler's response is returned
    # rather than re-raised by the test client.
    return TestClient(_build_app(), raise_server_exceptions=False)


# =====================================================================
# 1. ConfigError -> typed response, variable named, no DSN
# =====================================================================


def test_config_error_is_typed_and_names_the_variable(client: TestClient) -> None:
    resp = client.get("/config-error")
    assert resp.status_code == 500
    error = resp.json()["error"]
    assert error["type"] == "config_error"
    assert error["variable"] == "RDS_PASSWORD"
    assert error["correlation_id"]


def test_config_error_message_never_carries_the_dsn(client: TestClient) -> None:
    body = client.get("/config-error").text
    assert DSN not in body
    assert SECRET not in body


def test_unreachable_endpoint_keeps_its_own_name(client: TestClient) -> None:
    error = client.get("/unreachable").json()["error"]
    assert error["variable"] == "LLM_FALLBACK_ENDPOINT"


# =====================================================================
# 2. ValidationError -> 422, field named, no internals
# =====================================================================


def test_request_validation_names_the_field(client: TestClient) -> None:
    rejected = 987654321
    resp = client.post("/items", json={"name": rejected})
    assert resp.status_code == 422
    error = resp.json()["error"]
    assert error["type"] == "validation_error"
    assert error["field"] == "body.name"
    # The rejected value and pydantic's internals must not appear.
    assert str(rejected) not in resp.text
    assert "Input should be a valid string" not in resp.text
    assert "pydantic" not in resp.text.lower()


def test_pydantic_validation_error_maps_to_422_with_the_field(
    client: TestClient,
) -> None:
    resp = client.get("/model-validation")
    assert resp.status_code == 422
    error = resp.json()["error"]
    assert error["type"] == "validation_error"
    assert error["field"] == "name"


# =====================================================================
# 3. Unexpected exception -> 500, correlation id and nothing else
# =====================================================================


def test_unexpected_error_is_a_500_with_only_a_correlation_id(
    client: TestClient,
) -> None:
    resp = client.get("/boom")
    assert resp.status_code == 500
    error = resp.json()["error"]
    assert error["correlation_id"]
    assert error["message"] == "an internal error occurred"
    # No exception type, message, DSN or traceback in the body.
    assert "boto3" not in resp.text
    assert "RuntimeError" not in resp.text
    assert "Traceback" not in resp.text
    assert DSN not in resp.text
    assert SECRET not in resp.text


# =====================================================================
# 4. The same id in the log record and the response
# =====================================================================


def test_correlation_id_links_log_record_and_response() -> None:
    logger = logging.getLogger("spotify_ai.api.errors")
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(CorrelationIdFilter())
    handler.setFormatter(CorrelationIdFormatter("%(correlation_id)s|%(message)s"))
    logger.addHandler(handler)
    old_level = logger.level
    logger.setLevel(logging.DEBUG)
    try:
        client = TestClient(_build_app(), raise_server_exceptions=False)
        resp = client.get("/boom")
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)

    body_id = resp.json()["error"]["correlation_id"]
    header_id = resp.headers[CORRELATION_ID_HEADER]
    assert body_id == header_id

    logged = stream.getvalue()
    assert body_id in logged
    # The traceback is in the log next to the id, not in the response.
    assert "Traceback (most recent call last)" in logged
    assert "RuntimeError" in logged


def test_inbound_request_id_is_honoured(client: TestClient) -> None:
    resp = client.get("/ok", headers={"X-Request-ID": "caller-supplied-id"})
    assert resp.status_code == 200
    assert resp.headers[CORRELATION_ID_HEADER] == "caller-supplied-id"


def test_successful_response_still_carries_a_correlation_id(
    client: TestClient,
) -> None:
    resp = client.get("/ok")
    assert resp.status_code == 200
    assert resp.headers[CORRELATION_ID_HEADER]


# =====================================================================
# 5. Redaction and the contextvar
# =====================================================================


def test_redact_secrets_removes_dsns_and_tracebacks() -> None:
    assert SECRET not in redact_secrets(f"boom {DSN}")
    assert "postgresql://" not in redact_secrets(f"boom {DSN}")
    assert "Traceback (most recent call last)" not in redact_secrets(
        'Traceback (most recent call last):\n  File "x.py", line 1\n    boom'
    )


def test_correlation_id_var_is_set_from_the_header(client: TestClient) -> None:
    seen: dict[str, str | None] = {}

    app = _build_app()

    @app.get("/peek")
    def _peek() -> dict[str, str | None]:
        seen["cid"] = correlation_id_var.get()
        return {"cid": correlation_id_var.get()}

    TestClient(app, raise_server_exceptions=False).get(
        "/peek", headers={"X-Correlation-ID": "abc123"}
    )
    assert seen["cid"] == "abc123"


def test_new_correlation_ids_are_unique() -> None:
    assert new_correlation_id() != new_correlation_id()


def test_install_correlation_logging_is_idempotent() -> None:
    logger = logging.getLogger("spotify_ai.api.errors.test_install")
    handler = logging.StreamHandler(io.StringIO())
    logger.addHandler(handler)
    try:
        install_correlation_logging(logger)
        install_correlation_logging(logger)
        assert sum(isinstance(f, CorrelationIdFilter) for f in handler.filters) == 1
    finally:
        logger.removeHandler(handler)


# =====================================================================
# 6. create_app installs the layer
# =====================================================================


def test_create_app_registers_the_error_layer() -> None:
    from spotify_ai.api.main import create_app

    app = create_app()
    handlers = app.exception_handlers
    for exc_type in (ConfigError, RequestValidationError, ValidationError, Exception):
        assert exc_type in handlers, f"{exc_type!r} has no handler"


def test_the_five_config_error_types_keep_their_names() -> None:
    # The taxonomy I-5 builds on must not drift.
    for exc_type in (
        DatabaseConfigError,
        MissingLLMRailError,
        UnreachableEndpointError,
        UnsupportedStorageProviderError,
    ):
        assert issubclass(exc_type, ConfigError)
        assert exc_type.__name__.endswith("Error")
