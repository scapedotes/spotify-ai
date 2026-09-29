#!/usr/bin/env python3
"""Generate the typed API client from the app's own OpenAPI document.

The document is read at **runtime** from ``create_app()`` — never from a
hand-written file — so the client can only describe endpoints the application
actually serves.  The generated module is checked in; ``--check`` compares it
with a fresh generation and exits non-zero on drift, and ``tests/test_api_client.py``
does the same comparison in-process.

Usage::

    env -u GIT_DIR uv run python scripts/generate_api_client.py           # write
    env -u GIT_DIR uv run python scripts/generate_api_client.py --check   # verify

Exit codes: 0 = written / current, 1 = drift or unwritable.
"""

from __future__ import annotations

import argparse
import difflib
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = REPO_ROOT / "src" / "spotify_ai" / "api_client" / "generated.py"

HTTP_METHODS = ("delete", "get", "head", "options", "patch", "post", "put")

#: Names the client reserves for itself; a path parameter may not shadow them.
RESERVED = {"self", "params", "body", "headers", "timeout", "path_params"}


# ---------------------------------------------------------------------------
# OpenAPI document
# ---------------------------------------------------------------------------


def load_openapi() -> dict[str, Any]:
    """Return the OpenAPI document ``create_app()`` serves, at runtime."""
    from spotify_ai.api.main import create_app  # imported late: keeps --help cheap

    return create_app().openapi()


# ---------------------------------------------------------------------------
# Naming and type mapping
# ---------------------------------------------------------------------------


def _slug(text: str) -> str:
    """``/api/enrich/status/{job_id}`` -> ``api_enrich_status_job_id``."""
    out = []
    for char in text:
        if char.isalnum():
            out.append(char.lower())
        else:
            out.append("_")
    slug = "".join(out).strip("_")
    while "__" in slug:
        slug = slug.replace("__", "_")
    return slug or "root"


def method_name(method: str, path: str) -> str:
    """The generated client method for one operation, from method + path."""
    return f"{method.lower()}_{_slug(path)}"


def query_model_name(method: str, path: str) -> str:
    """The TypedDict holding one operation's query parameters."""
    parts = _slug(f"{method} {path}").split("_")
    return "".join(part.capitalize() for part in parts) + "Query"


def _ref_name(ref: str) -> str:
    """The component name a ``$ref`` points at, quoted.

    Quoted because the models are emitted alphabetically, so a model may name
    one defined further down the file; the generated module deliberately does
    **not** use ``from __future__ import annotations`` (see :func:`_union`).
    """
    return f'"{ref.rsplit("/", 1)[-1]}"'


def _union(parts: list[str]) -> str:
    """A union annotation for *parts*.

    ``Union[...]`` is used as soon as a member is a forward reference: without
    ``from __future__ import annotations`` the generated module evaluates its
    annotations at runtime, and ``"SomeModel" | None`` is a ``TypeError`` on a
    str.  (The future import is not an option: it stringises every annotation,
    and ``TypedDict`` then reports *no* ``__required_keys__`` at runtime, which
    would make the generated models lie to introspection.)
    """
    if not parts:
        return "Any"
    if len(parts) == 1:
        return parts[0]
    if any(part.startswith('"') for part in parts):
        return "Union[" + ", ".join(parts) + "]"
    return " | ".join(parts)


def py_type(schema: dict[str, Any] | None) -> str:
    """Best-effort Python annotation for a JSON-schema fragment.

    Anything that cannot be expressed plainly becomes ``Any`` rather than a
    wrong annotation: the client is generated, so it must never guess.
    """
    if not schema:
        return "Any"

    if "$ref" in schema:
        return _ref_name(schema["$ref"])

    for key in ("anyOf", "oneOf"):
        if key in schema:
            parts: list[str] = []
            for variant in schema[key]:
                annotation = py_type(variant)
                if annotation not in parts:
                    parts.append(annotation)
            return _union(parts)

    if "allOf" in schema and len(schema["allOf"]) == 1:
        return py_type(schema["allOf"][0])

    declared = schema.get("type")
    if isinstance(declared, list):
        parts = [py_type({**schema, "type": item}) for item in declared]
        return _union(list(dict.fromkeys(parts)))
    if declared == "string":
        enum = schema.get("enum")
        if enum and all(isinstance(value, str) for value in enum):
            return "Literal[" + ", ".join(repr(value) for value in enum) + "]"
        return "str"
    if declared == "integer":
        return "int"
    if declared == "number":
        return "float"
    if declared == "boolean":
        return "bool"
    if declared == "null":
        return "None"
    if declared == "array":
        return f"list[{py_type(schema.get('items'))}]"
    if declared == "object":
        return "dict[str, Any]"
    return "Any"


def body_type(schema: dict[str, Any] | None) -> str:
    """The annotation for a request body (``anyOf[ref, null]`` -> optional)."""
    return py_type(schema)


# ---------------------------------------------------------------------------
# Emission helpers
# ---------------------------------------------------------------------------


def _doc_line(text: str | None) -> str:
    """A one-line docstring-safe rendering of an OpenAPI summary."""
    if not text:
        return ""
    return " ".join(text.split())


def _typed_dict(
    name: str,
    properties: dict[str, Any],
    required: list[str],
    description: str | None = None,
) -> list[str]:
    """Emit one TypedDict class for an object schema."""
    lines = [f"class {name}(TypedDict):"]
    lines.append(f'    """{_doc_line(description) or name}"""')
    for prop in sorted(properties):
        prop_schema = properties[prop]
        annotation = py_type(prop_schema)
        wrapper = "Required" if prop in required else "NotRequired"
        lines.append(f"    {prop}: {wrapper}[{annotation}]")
    if not properties:
        lines.append("    pass")
    lines.append("")
    return lines


def _query_params(operation: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        parameter
        for parameter in operation.get("parameters") or []
        if parameter.get("in") == "query"
    ]


def _path_params(operation: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        parameter
        for parameter in operation.get("parameters") or []
        if parameter.get("in") == "path"
    ]


def _body_arg(operation: dict[str, Any]) -> tuple[str, str | None] | None:
    """Return ``(annotation, default)`` for the body keyword, or None."""
    request_body = operation.get("requestBody")
    if not request_body:
        return None
    schema = request_body.get("content", {}).get("application/json", {}).get("schema")
    annotation = body_type(schema)
    if request_body.get("required"):
        return annotation, None
    if annotation.endswith(" | None"):
        return annotation, "None"
    return f"{annotation} | None", "None"


# ---------------------------------------------------------------------------
# Generation
# ---------------------------------------------------------------------------


def generate(spec: dict[str, Any]) -> str:
    """Render the client module for *spec* (the app's OpenAPI document).

    The rendered source is passed through ``ruff format`` when ruff is on
    ``PATH`` — the generated file is checked in, so it must satisfy the repo's
    formatter, which ``scripts/ci.sh`` enforces with ``ruff format --check``.
    The formatter is pointed at the canonical output path, not the working
    directory or ``--output``, so the bytes do not depend on where it runs.
    """
    paths: dict[str, Any] = spec["paths"]
    schemas: dict[str, Any] = spec.get("components", {}).get("schemas", {})

    operations: list[tuple[str, str, dict[str, Any]]] = []
    for path in sorted(paths):
        item = paths[path]
        if not isinstance(item, dict):
            continue
        for method in sorted(m for m in item if m in HTTP_METHODS):
            operations.append((method, path, item[method]))

    names = {
        method_name(method, path): (method, path) for method, path, _ in operations
    }
    if len(names) != len(operations):  # pragma: no cover — defensive
        raise RuntimeError("generated method names collide; widen the slug rule")

    # FastAPI's ``operationId`` is not stable when two routes share a function
    # name: spotify_routes registers GET and POST on /api/spotify/refresh from
    # two functions both called ``spotify_refresh``, the schema builder warns
    # "Duplicate Operation ID", and every operation in the document comes out
    # carrying whichever of the two ids won — which one wins differs between
    # processes.  An id that is not unique in the document is left empty rather
    # than baked into the checked-in file; the generated method name is the
    # stable identifier.
    id_counts: dict[str, int] = {}
    for _method, _path, operation in operations:
        operation_id = operation.get("operationId", "")
        id_counts[operation_id] = id_counts.get(operation_id, 0) + 1

    models: list[str] = []
    query_models: list[str] = []
    for name in sorted(schemas):
        schema = schemas[name]
        models += _typed_dict(
            name,
            schema.get("properties") or {},
            schema.get("required") or [],
            schema.get("description"),
        )

    for method, path, operation in operations:
        params = _query_params(operation)
        if not params:
            continue
        properties = {
            parameter["name"]: parameter.get("schema") or {} for parameter in params
        }
        required = [
            parameter["name"] for parameter in params if parameter.get("required")
        ]
        query_models += _typed_dict(
            query_model_name(method, path),
            properties,
            required,
            f"Query parameters for ``{method.upper()} {path}``.",
        )

    body = [
        '"""Typed client for the Spotify AI Analytics API — GENERATED FILE.',
        "",
        "Regenerate from the app's own OpenAPI document with::",
        "",
        "    env -u GIT_DIR uv run python scripts/generate_api_client.py",
        "",
        "The document is read at runtime from ``spotify_ai.api.main:create_app()``,",
        "never from a hand-written file.  ``scripts/generate_api_client.py --check``",
        "and ``tests/test_api_client.py`` fail while this module has drifted from the",
        "app: edit the generator (or regenerate), never this file.",
        "",
        f"OpenAPI {spec.get('openapi', '?')} · app version {spec.get('info', {}).get('version', '?')} · "
        f"{len(paths)} paths · {len(operations)} operations",
        '"""',
        "",
        "from dataclasses import dataclass",
        "from typing import Any, Literal, NotRequired, Required, TypedDict, Union",
        "",
        "import httpx",
        "",
        "# ── request / response models (components.schemas) ────────────────────────",
        "",
    ]
    body += models
    body += [
        "# ── query parameter models ───────────────────────────────────────────────",
        "",
    ]
    body += query_models
    body += [
        "# ── documented operations ────────────────────────────────────────────────",
        "",
        "",
        "@dataclass(frozen=True, slots=True)",
        "class ApiOperation:",
        '    """One documented operation: what the app says it serves."""',
        "",
        "    method: str",
        "    path: str",
        "    name: str",
        "    tag: str",
        "    summary: str",
        "    operation_id: str",
        "",
        "",
        "OPERATIONS: tuple[ApiOperation, ...] = (",
    ]
    for method, path, operation in operations:
        tags = operation.get("tags") or []
        summary = _doc_line(operation.get("summary")) or _doc_line(
            operation.get("description")
        )
        operation_id = operation.get("operationId", "")
        if id_counts[operation_id] > 1:
            operation_id = ""
        body.append(
            "    ApiOperation("
            f"{method.upper()!r}, {path!r}, {method_name(method, path)!r}, "
            f"{(tags[0] if tags else '')!r}, {summary!r}, "
            f"{operation_id!r}),"
        )
    body += [")", ""]
    body += [
        "# Every documented path, mapped to the HTTP methods the app serves.",
        "API_PATHS: dict[str, tuple[str, ...]] = {",
    ]
    for path in sorted(paths):
        methods = tuple(sorted(m for m in paths[path] if m in HTTP_METHODS))
        if not methods:
            continue
        body.append(f"    {path!r}: {methods!r},")
    body += ["}", ""]
    body += [
        'DEFAULT_BASE_URL = "http://localhost:8765"',
        "",
        "",
        "class Client:",
        '    """A client for exactly the paths in :data:`API_PATHS`.',
        "",
        "    ``base_url`` is joined with the documented paths; ``http_client`` injects an",
        "    existing ``httpx.Client`` whose transport is used as-is (a ``MockTransport``",
        "    in tests, a ``TestClient`` in-process) — an injected client is the caller's",
        "    to close.",
        '    """',
        "",
        "    def __init__(",
        "        self,",
        "        base_url: str = DEFAULT_BASE_URL,",
        "        *,",
        "        http_client: httpx.Client | None = None,",
        "        headers: dict[str, str] | None = None,",
        "        timeout: float = 30.0,",
        "        follow_redirects: bool = True,",
        "    ) -> None:",
        '        self.base_url = base_url.rstrip("/")',
        "        self.headers = dict(headers or {})",
        "        self._owns_http = http_client is None",
        "        self.http = (",
        "            http_client",
        "            if http_client is not None",
        "            else httpx.Client(",
        "                headers=self.headers or None,",
        "                timeout=timeout,",
        "                follow_redirects=follow_redirects,",
        "            )",
        "        )",
        "",
        "    def close(self) -> None:",
        '        """Close the underlying client when this object created it."""',
        "        if self._owns_http:",
        "            self.http.close()",
        "",
        "    def __enter__(self) -> Client:",
        "        return self",
        "",
        "    def __exit__(self, *exc: object) -> None:",
        "        self.close()",
        "",
        "    def url(self, path: str, **path_params: object) -> str:",
        '        """The absolute URL for a *documented* path (undocumented raises)."""',
        "        if path not in API_PATHS:",
        "            raise KeyError(",
        '                f"{path!r} is not in the app\'s OpenAPI document; regenerate "',
        '                "the client (scripts/generate_api_client.py) if the route is new"',
        "            )",
        "        return self.base_url + path.format(**path_params)",
        "",
        "    def request(",
        "        self,",
        "        method: str,",
        "        path: str,",
        "        *,",
        "        params: dict[str, Any] | None = None,",
        "        body: Any = None,",
        "        path_params: dict[str, object] | None = None,",
        "        headers: dict[str, str] | None = None,",
        "        timeout: float | None = None,",
        "    ) -> httpx.Response:",
        '        """Send one request to a documented path (``None`` values are dropped)."""',
        "        query = {key: value for key, value in (params or {}).items() if value is not None}",
        "        merged = {**self.headers, **(headers or {})}",
        "        return self.http.request(",
        "            method.upper(),",
        "            self.url(path, **(path_params or {})),",
        "            params=query or None,",
        "            json=body,",
        "            headers=merged or None,",
        "            timeout=timeout,",
        "        )",
        "",
    ]

    for method, path, operation in operations:
        name = method_name(method, path)
        query_params = _query_params(operation)
        path_params = _path_params(operation)
        body_arg = _body_arg(operation)

        arguments = ["self"]
        for parameter in path_params:
            if parameter["name"] in RESERVED:  # pragma: no cover — defensive
                raise RuntimeError(
                    f"path parameter {parameter['name']!r} shadows a reserved name"
                )
            arguments.append(f"{parameter['name']}: {py_type(parameter.get('schema'))}")
        keyword: list[str] = []
        if body_arg is not None:
            annotation, default = body_arg
            keyword.append(
                f"body: {annotation}"
                if default is None
                else f"body: {annotation} = {default}"
            )
        if query_params:
            model = query_model_name(method, path)
            needs = any(parameter.get("required") for parameter in query_params)
            keyword.append(
                f"params: {model}" if needs else f"params: {model} | None = None"
            )
        if keyword:
            arguments.append("*")
            arguments += keyword

        signature = f"    def {name}({', '.join(arguments)}) -> httpx.Response:"
        summary = _doc_line(operation.get("summary")) or name
        body.append(signature)
        body.append(f'        """``{method.upper()} {path}`` — {summary}"""')
        call_args = [f'"{method.upper()}"', f'"{path}"']
        if path_params:
            pairs = ", ".join(f"{p['name']!r}: {p['name']}" for p in path_params)
            call_args.append(f"path_params={{{pairs}}}")
        if body_arg is not None:
            call_args.append("body=body")
        if query_params:
            call_args.append("params=params")
        body.append(f"        return self.request({', '.join(call_args)})")
        body.append("")

    body += [
        "",
        "__all__ = [",
        '    "API_PATHS",',
        '    "DEFAULT_BASE_URL",',
        '    "OPERATIONS",',
        '    "ApiOperation",',
        '    "Client",',
    ]
    for name in sorted(schemas):
        body.append(f"    {name!r},")
    for method, path, operation in operations:
        if _query_params(operation):
            body.append(f"    {query_model_name(method, path)!r},")
    body += ["]", ""]

    source = "\n".join(body)
    # Typing names the document does not need are trimmed from the import line so
    # the generated module stays lint-clean.
    sentinel = (
        "from typing import Any, Literal, NotRequired, Required, TypedDict, Union"
    )
    stripped = source.replace(sentinel, "")
    used = sorted(
        token
        for token in (
            "Any",
            "Literal",
            "NotRequired",
            "Required",
            "TypedDict",
            "Union",
        )
        if re.search(rf"\b{token}\b", stripped)
    )
    source = source.replace(sentinel, "from typing import " + ", ".join(used))
    return format_source(source.rstrip("\n") + "\n")


def format_source(source: str, *, filename: Path | str = DEFAULT_OUTPUT) -> str:
    """``ruff format`` *source* when ruff is available, else return it as-is.

    ``--stdin-filename`` is the real output path so config discovery (line
    length, target version) does not depend on the working directory.
    """
    ruff = shutil.which("ruff")
    if ruff is None:
        print(
            "warning: ruff not on PATH — the client is written unformatted",
            file=sys.stderr,
        )
        return source
    result = subprocess.run(
        [ruff, "format", "--stdin-filename", str(filename), "-"],
        input=source,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:  # pragma: no cover — ruff on valid input
        raise RuntimeError(f"ruff format failed: {result.stderr.strip()}")
    return result.stdout


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify the checked-in module matches a fresh generation (exit 1 on drift)",
    )
    parser.add_argument(
        "--output",
        default=str(DEFAULT_OUTPUT),
        help=f"file to write or check (default: {DEFAULT_OUTPUT.relative_to(REPO_ROOT)})",
    )
    args = parser.parse_args(argv)

    output = Path(args.output)
    source = generate(load_openapi())
    current = output.read_text() if output.exists() else None

    if args.check:
        if current == source:
            print(
                f"OK  {output} is current ({source.count('    ApiOperation(')} operations)"
            )
            return 0
        diff = difflib.unified_diff(
            (current or "").splitlines(),
            source.splitlines(),
            fromfile=str(output),
            tofile="<fresh generation>",
            lineterm="",
        )
        print("DRIFT  the checked-in client is not what the app documents:")
        for index, line in enumerate(diff):
            if index > 40:
                print("  … (diff truncated)")
                break
            print("  " + line)
        return 1

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(source)
    print(f"wrote {output} ({source.count('    ApiOperation(')} operations)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
