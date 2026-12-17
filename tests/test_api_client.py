"""The generated API client: checked in, current with the app, and actually used.

Roadmap item **I-9**.  What is under test here:

1. ``src/spotify_ai/api_client/generated.py`` is *generated* from the app's own
   OpenAPI document (``create_app().openapi()``), never hand-written, so the
   path set it carries must equal the set the app documents — a new endpoint
   fails the suite until the client is regenerated.  Both directions are
   asserted: a documented path with no generated method, and a generated path
   the app no longer serves.
2. The checked-in file must equal a fresh generation, and ``--check`` (the
   command a human or CI runs) must agree — including on drift, which is proved
   against a mutated copy rather than asserted.
3. The one converted call path, ``scripts/validate_api.py``, really goes through
   the generated methods: the documented paths it probes are driven by a spy on
   the client, not by reading its source, and the raw transport it uses for the
   paths the document does not describe refuses to carry a documented path.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

from spotify_ai.api_client import API_PATHS, OPERATIONS, Client, generated

ROOT = Path(__file__).resolve().parent.parent
GENERATOR_PATH = ROOT / "scripts" / "generate_api_client.py"
VALIDATE_API_PATH = ROOT / "scripts" / "validate_api.py"
CLIENT_PATH = ROOT / "src" / "spotify_ai" / "api_client" / "generated.py"

HTTP_METHODS = ("delete", "get", "head", "options", "patch", "post", "put")

#: Page routes and ``/health`` are registered outside the API, or with
#: ``include_in_schema=False``, so they are deliberately absent from the
#: document the client is generated from.
UNDOCUMENTED_PATHS = (
    "/",
    "/chat",
    "/insights",
    "/recommend",
    "/memory",
    "/dashboard/top-artists",
    "/dashboard/top-tracks",
    "/dashboard/genres",
    "/dashboard/platforms",
    "/dashboard/stats-bar",
    "/dashboard/daily-trend",
    "/dashboard/hourly-heatmap",
)


def _load_script(path: Path, name: str) -> Any:
    """Import a ``scripts/`` module by path (they are not a package)."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def generator() -> Any:
    return _load_script(GENERATOR_PATH, "generate_api_client_under_test")


@pytest.fixture(scope="module")
def validate_api() -> Any:
    return _load_script(VALIDATE_API_PATH, "validate_api_under_test")


@pytest.fixture(scope="module")
def spec() -> dict[str, Any]:
    """The app's own OpenAPI document, built at runtime."""
    from spotify_ai.api.main import create_app

    return create_app().openapi()


# ── coverage: the client's path set is the app's path set ────────────────────


def test_documented_paths_and_generated_paths_are_the_same_set(
    spec: dict[str, Any],
) -> None:
    documented = set(spec["paths"])
    generated_paths = set(API_PATHS)

    missing = sorted(documented - generated_paths)
    extra = sorted(generated_paths - documented)
    assert not missing and not extra, (
        "the generated client and the app disagree about the API surface — "
        f"documented but not generated: {missing}; "
        f"generated but not documented: {extra}. "
        "Regenerate with scripts/generate_api_client.py."
    )


def test_documented_operations_and_generated_operations_are_the_same_set(
    spec: dict[str, Any],
) -> None:
    documented = {
        (method.upper(), path)
        for path, item in spec["paths"].items()
        for method in item
        if method in HTTP_METHODS
    }
    generated_ops = {(operation.method, operation.path) for operation in OPERATIONS}

    assert generated_ops == documented, (
        f"operations only the app documents: {sorted(documented - generated_ops)}; "
        f"operations only the client has: {sorted(generated_ops - documented)}"
    )

    for path, item in spec["paths"].items():
        expected = tuple(sorted(m for m in item if m in HTTP_METHODS))
        assert API_PATHS[path] == expected, (
            f"{path}: {API_PATHS[path]!r} != {expected!r}"
        )


def test_every_documented_operation_has_a_client_method(spec: dict[str, Any]) -> None:
    for operation in OPERATIONS:
        method = getattr(Client, operation.name, None)
        assert callable(method), (
            f"{operation.method} {operation.path} has no client method "
            f"{operation.name!r} — regenerate the client"
        )


def test_generated_method_names_are_unique() -> None:
    names = [operation.name for operation in OPERATIONS]
    assert len(names) == len(set(names))


def test_client_urls_are_built_from_the_documented_paths() -> None:
    """The client's own URL builder accepts exactly the documented paths."""
    client = Client("http://api.test")
    for operation in OPERATIONS:
        path_params = {
            name: f"<{name}>" for name in re.findall(r"\{([^}]+)\}", operation.path)
        }
        expected = "http://api.test" + operation.path.format(**path_params)
        assert client.url(operation.path, **path_params) == expected


def test_url_refuses_a_path_the_app_does_not_document() -> None:
    with pytest.raises(KeyError, match="not in the app's OpenAPI document"):
        Client("http://api.test").url("/api/i9-not-a-route")


# ── drift: the checked-in file is a fresh generation ─────────────────────────


def _drift_message(checked_in: str, fresh: str) -> str:
    import difflib

    diff = list(
        difflib.unified_diff(
            checked_in.splitlines(),
            fresh.splitlines(),
            fromfile=str(CLIENT_PATH.relative_to(ROOT)),
            tofile="<fresh generation from create_app().openapi()>",
            lineterm="",
        )
    )
    return (
        "the checked-in client has drifted from the app's OpenAPI document; "
        "run `env -u GIT_DIR uv run python scripts/generate_api_client.py`\n"
        + "\n".join(diff[:40])
    )


def test_checked_in_client_is_a_fresh_generation(
    generator: Any, spec: dict[str, Any]
) -> None:
    checked_in = CLIENT_PATH.read_text()
    fresh = generator.generate(spec)
    assert checked_in == fresh, _drift_message(checked_in, fresh)


def test_check_command_passes_on_the_checked_in_file(generator: Any) -> None:
    assert generator.main(["--check"]) == 0


def test_check_command_fails_on_a_hand_edited_copy(
    generator: Any, tmp_path: Path
) -> None:
    drifted = tmp_path / "generated.py"
    drifted.write_text(CLIENT_PATH.read_text() + "\n# a hand edit nobody regenerated\n")

    assert generator.main(["--check", "--output", str(drifted)]) == 1
    # …and the same command on the real file still passes, so the failure above
    # is the drift and not the invocation.
    assert generator.main(["--check", "--output", str(CLIENT_PATH)]) == 0


def test_a_new_endpoint_changes_the_generated_client(
    generator: Any, spec: dict[str, Any]
) -> None:
    """A route added to the app fails the coverage test until the client is rebuilt."""
    extended = json.loads(json.dumps(spec))
    extended["paths"]["/api/i9-drift-probe"] = {
        "get": {
            "summary": "Drift probe",
            "operationId": "drift_probe_api_i9_drift_probe_get",
            "tags": ["probe"],
            "responses": {"200": {"description": "Successful Response"}},
        }
    }

    fresh = generator.generate(extended)
    assert fresh != CLIENT_PATH.read_text()
    assert '"/api/i9-drift-probe": ("get",)' in fresh
    # the set comparison the coverage test makes would name it:
    assert set(extended["paths"]) - set(API_PATHS) == {"/api/i9-drift-probe"}


# ── the generated types themselves ───────────────────────────────────────────


def test_generated_module_says_it_is_generated() -> None:
    assert generated.__doc__ is not None
    assert "GENERATED FILE" in generated.__doc__


def test_request_models_carry_required_and_optional_fields() -> None:
    """Pydantic's required set survives as a TypedDict's Required/NotRequired.

    ``context`` is F-2's surface chip: the sheet sends the entity the owner is
    looking at when one is set, so the field is optional and the chat keeps
    working with it absent.
    """
    assert generated.ChatQueryRequest.__required_keys__ == frozenset({"question"})
    assert generated.ChatQueryRequest.__optional_keys__ == frozenset(
        {
            "session_id",
            "show_sql",
            "context",
            "provider",
            "model",
            "reasoning_effort",
            "temperature",
            "max_tokens",
            "persona",
            "progress",
            "fallback_provider",
            "fallback_model",
            "preferences",
        }
    )


def test_typed_query_parameters_are_serialised_and_nulls_dropped() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={}, request=request)

    client = Client(
        "http://api.test",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    response = client.get_api_top_artists(params={"period": 3650, "limit": None})

    assert response.status_code == 200
    assert str(seen[0].url) == "http://api.test/api/top-artists?period=3650"


# ── the converted call path ──────────────────────────────────────────────────


def _drive_validate_api(
    validate_api: Any, base_url: str = "http://api.test"
) -> tuple[bool, list[httpx.Request]]:
    """Run the converted script against an in-process fake server."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        path = request.url.path
        if path == "/health":
            return httpx.Response(
                200, json={"status": "ok", "db_available": True}, request=request
            )
        if path == "/api/chat/query":
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                text='data: {"type": "done"}\n\n',
                request=request,
            )
        if path in UNDOCUMENTED_PATHS:
            return httpx.Response(
                200,
                headers={"content-type": "text/html; charset=utf-8"},
                text="<html><body>ok</body></html>",
                request=request,
            )
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            text="{}",
            request=request,
        )

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    ok = validate_api.validate(base_url, http_client=http_client)
    return ok, requests


def test_converted_call_path_passes_and_hits_the_documented_paths(
    validate_api: Any,
) -> None:
    ok, requests = _drive_validate_api(validate_api)

    assert ok is True, f"validate_api reported failures: {validate_api._failed}"
    assert validate_api._failed == 0

    probed = {request.url.path for request in requests}
    assert {
        "/api/top-artists",
        "/api/top-tracks",
        "/api/stats",
        "/api/genres",
        "/api/platforms",
        "/api/chat/query",
        "/api/chat/history",
        "/api/memory",
    } <= probed
    # every API call the script makes is a path the app documents:
    api_calls = {
        request.url.path for request in requests if request.url.path.startswith("/api/")
    }
    assert api_calls <= set(API_PATHS)


def test_converted_call_path_calls_the_generated_methods(
    validate_api: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The analytics probe goes *through* the generated method, params and all."""
    calls: list[dict[str, Any]] = []
    original = Client.get_api_top_artists

    def spy(self: Client, **kwargs: Any) -> httpx.Response:
        calls.append(kwargs)
        return original(self, **kwargs)

    monkeypatch.setattr(Client, "get_api_top_artists", spy)
    ok, requests = _drive_validate_api(validate_api)

    assert ok is True
    assert calls == [{"params": {"period": "all"}}]
    assert "top-artists?period=all" in str(
        next(r.url for r in requests if r.url.path == "/api/top-artists")
    )


def test_validate_api_holds_no_hand_built_api_url() -> None:
    """The converted path carries no URL string of its own."""
    source = VALIDATE_API_PATH.read_text()
    assert "urlopen(" not in source
    assert 'f"{base_url}' not in source
    assert "urllib" not in source


def test_raw_transport_refuses_a_documented_path(validate_api: Any) -> None:
    """The escape hatch for undocumented paths cannot smuggle a documented one."""
    client = Client("http://api.test")
    with pytest.raises(AssertionError, match="documented in the OpenAPI document"):
        validate_api._undocumented(client, "/api/top-artists")
