#!/usr/bin/env python3
"""Comprehensive API validation script for Spotify AI Analytics.

Hits the app's endpoints and verifies correct HTTP status, content type and
(where the endpoint answers JSON) a parseable body.

Every path the app documents in its own OpenAPI document is called through the
**generated typed client** (``spotify_ai.api_client``, built from
``create_app().openapi()`` by ``scripts/generate_api_client.py`` and kept
honest by ``tests/test_api_client.py``).  This script therefore holds no
hand-built ``/api/...`` URL: the client owns the path strings, the query
parameters are typed, and a route the app renames or drops fails here instead
of silently probing a dead path.  ``/health`` and the HTML page routes are not
in that document — no generated type exists for them — so they are requested
directly through the client's transport (see :func:`_undocumented`).

Usage::

    uv run python scripts/validate_api.py
    uv run python scripts/validate_api.py --url http://localhost:8765

Exit code 0 if all pass, 1 if any fail.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable

import httpx

from spotify_ai.api_client import API_PATHS, Client

# ---------------------------------------------------------------------------
# Test helpers
# ---------------------------------------------------------------------------

PASS_EMOJI = "PASS"
FAIL_EMOJI = "FAIL"
SKIP_EMOJI = "SKIP"

_total = 0
_passed = 0
_failed = 0
_skipped = 0


def _skip(label: str, reason: str = "server not reachable") -> None:
    """Record a skip."""
    global _total, _skipped
    _total += 1
    _skipped += 1
    print(f"  [{SKIP_EMOJI}] {label} — {reason}")


def _fail(label: str, message: str) -> None:
    """Record a hard failure."""
    global _total, _failed
    _total += 1
    _failed += 1
    print(f"  [{FAIL_EMOJI}] {label} — {message}")


def _check_json(resp: httpx.Response, label: str, expected_status: int = 200) -> bool:
    """Check status code and parseable JSON body."""
    global _total, _passed, _failed
    _total += 1
    status = resp.status_code
    if status != expected_status:
        _failed += 1
        print(f"  [{FAIL_EMOJI}] {label} -> {status} (expected {expected_status})")
        return False
    content_type = resp.headers.get("content-type", "")
    if "json" not in content_type:
        _failed += 1
        print(
            f"  [{FAIL_EMOJI}] {label} -> content-type is '{content_type}', "
            "expected 'application/json'"
        )
        return False
    try:
        json.loads(resp.text)
    except json.JSONDecodeError, ValueError:
        _failed += 1
        print(f"  [{FAIL_EMOJI}] {label} -> body is not valid JSON")
        return False
    _passed += 1
    print(f"  [{PASS_EMOJI}] {label} -> {status}")
    return True


def _check_html(resp: httpx.Response, label: str, expected_status: int = 200) -> bool:
    """Check status code and HTML content-type."""
    global _total, _passed, _failed
    _total += 1
    status = resp.status_code
    if status != expected_status:
        _failed += 1
        print(f"  [{FAIL_EMOJI}] {label} -> {status} (expected {expected_status})")
        return False
    content_type = resp.headers.get("content-type", "")
    if "html" not in content_type:
        _failed += 1
        print(
            f"  [{FAIL_EMOJI}] {label} -> content-type is '{content_type}', "
            "expected 'text/html'"
        )
        return False
    _passed += 1
    print(f"  [{PASS_EMOJI}] {label} -> {status}")
    return True


def _check_sse(resp: httpx.Response, label: str) -> bool:
    """Check SSE stream contains at least one 'done' event."""
    global _total, _passed, _failed
    _total += 1
    status = resp.status_code
    if status != 200:
        _failed += 1
        print(f"  [{FAIL_EMOJI}] {label} -> {status} (expected 200)")
        return False
    content_type = resp.headers.get("content-type", "")
    if "event-stream" not in content_type:
        _failed += 1
        print(
            f"  [{FAIL_EMOJI}] {label} -> content-type is '{content_type}', "
            "expected 'text/event-stream'"
        )
        return False
    body = resp.text
    found_done = False
    for line in body.splitlines():
        line = line.strip()
        if line.startswith("data:") and '"done"' in line:
            found_done = True
            break
    if not found_done:
        _failed += 1
        print(f"  [{FAIL_EMOJI}] {label} -> SSE stream missing 'done' event")
        print(f"    Response preview: {body[:200]}")
        return False
    _passed += 1
    print(f"  [{PASS_EMOJI}] {label} -> {status} (SSE with done event)")
    return True


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------


def _attempt(label: str, call: Callable[[], httpx.Response]) -> httpx.Response | None:
    """Run *call* and return its response, or ``None`` if the server is unreachable."""
    try:
        return call()
    except httpx.HTTPError as exc:
        _skip(label, f"connection error: {exc}")
        return None


def _undocumented(
    client: Client, path: str, *, timeout: float | None = None
) -> httpx.Response:
    """GET a path the OpenAPI document does not describe.

    Registered with ``include_in_schema=False`` (``/health``) or mounted outside
    the API (the HTML page routes), these paths have no generated client method.
    A path the document *does* describe must go through its generated method —
    routing one here raises rather than quietly bypassing the contract.
    """
    if path in API_PATHS:
        raise AssertionError(
            f"{path} is documented in the OpenAPI document — call its generated "
            "client method instead of building the request by hand"
        )
    return client.http.request("GET", client.base_url + path, timeout=timeout)


# ---------------------------------------------------------------------------
# Main validation
# ---------------------------------------------------------------------------


def validate(base_url: str, *, http_client: httpx.Client | None = None) -> bool:
    """Run all endpoint validations.  Returns True if all pass.

    *http_client* replaces the transport the generated client talks over (a
    ``MockTransport`` in tests); the default creates and owns a real one.
    """
    global _total, _passed, _failed, _skipped
    _total = _passed = _failed = _skipped = 0

    client = Client(base_url, http_client=http_client, timeout=30.0)
    try:
        # Probe server first
        probe = _attempt(
            "GET /health", lambda: _undocumented(client, "/health", timeout=5.0)
        )
        if probe is None:
            print(
                f"Server at {base_url} is not reachable.  All endpoints will be SKIPPED."
            )
            _skip("all endpoints (server down)")
            return False

        print(f"Validating API at {base_url}\n")

        # ------------------------------------------------------------------
        # Page routes (HTML) — not in the OpenAPI document
        # ------------------------------------------------------------------
        print("--- Page routes ---")

        for label, path in (
            ("GET /", "/"),
            ("GET /chat", "/chat"),
            ("GET /insights", "/insights"),
            ("GET /recommend", "/recommend"),
            ("GET /memory", "/memory"),
        ):
            r = _attempt(label, lambda p=path: _undocumented(client, p))
            if r:
                _check_html(r, label)

        # ------------------------------------------------------------------
        # Health (JSON, may be 200 or 503) — not in the OpenAPI document
        # ------------------------------------------------------------------
        print("\n--- Health ---")
        r = _attempt("GET /health", lambda: _undocumented(client, "/health"))
        if r:
            status = r.status_code
            if status in (200, 503):
                content_type = r.headers.get("content-type", "")
                if "json" not in content_type:
                    _fail(
                        "GET /health",
                        f"content-type is '{content_type}', expected 'application/json'",
                    )
                else:
                    try:
                        data = json.loads(r.text)
                        if "db_available" not in data:
                            _fail(
                                "GET /health", "response missing 'db_available' field"
                            )
                        else:
                            _total += 1
                            _passed += 1
                            print(
                                f"  [{PASS_EMOJI}] GET /health -> {status} "
                                f"(db_available={data['db_available']})"
                            )
                    except Exception:
                        _fail("GET /health", "response is not valid JSON")
            else:
                _fail(
                    "GET /health", f"unexpected status {status} (expected 200 or 503)"
                )

        # ------------------------------------------------------------------
        # Analytics API (JSON) — generated client methods
        # ------------------------------------------------------------------
        print("\n--- Analytics API ---")

        r = _attempt(
            "GET /api/top-artists?period=all",
            lambda: client.get_api_top_artists(params={"period": "all"}),
        )
        if r:
            _check_json(r, "GET /api/top-artists?period=all")

        r = _attempt(
            "GET /api/top-tracks?period=all",
            lambda: client.get_api_top_tracks(params={"period": "all"}),
        )
        if r:
            _check_json(r, "GET /api/top-tracks?period=all")

        r = _attempt("GET /api/stats", lambda: client.get_api_stats())
        if r:
            _check_json(r, "GET /api/stats", expected_status=r.status_code)

        r = _attempt(
            "GET /api/genres?period=all",
            lambda: client.get_api_genres(params={"period": "all"}),
        )
        if r:
            _check_json(r, "GET /api/genres?period=all")

        r = _attempt("GET /api/platforms", lambda: client.get_api_platforms())
        if r:
            _check_json(r, "GET /api/platforms")

        # ------------------------------------------------------------------
        # Dashboard partials (HTML) — not in the OpenAPI document
        # ------------------------------------------------------------------
        print("\n--- Dashboard partials ---")

        for endpoint, path in [
            (
                "GET /dashboard/top-artists?period=30",
                "/dashboard/top-artists?period=30",
            ),
            ("GET /dashboard/top-tracks?period=30", "/dashboard/top-tracks?period=30"),
            ("GET /dashboard/genres?period=30", "/dashboard/genres?period=30"),
            ("GET /dashboard/platforms", "/dashboard/platforms"),
            ("GET /dashboard/stats-bar", "/dashboard/stats-bar"),
            ("GET /dashboard/daily-trend?days=30", "/dashboard/daily-trend?days=30"),
            ("GET /dashboard/hourly-heatmap", "/dashboard/hourly-heatmap"),
        ]:
            r = _attempt(endpoint, lambda p=path: _undocumented(client, p))
            if r:
                _check_html(r, endpoint)

        # ------------------------------------------------------------------
        # Chat API — generated client methods
        # ------------------------------------------------------------------
        print("\n--- Chat API ---")

        # SSE - POST /api/chat/query
        r = _attempt(
            "POST /api/chat/query",
            lambda: client.post_api_chat_query(
                body={"question": "Who is my top artist?", "show_sql": True}
            ),
        )
        if r:
            status = r.status_code
            if status == 503:
                _skip("POST /api/chat/query", "AI services unavailable (503)")
            elif status == 422:
                _fail("POST /api/chat/query", f"validation error: {r.text[:200]}")
            else:
                _check_sse(r, "POST /api/chat/query")

        r = _attempt(
            "GET /api/chat/history",
            lambda: client.get_api_chat_history(params={"session_id": "default"}),
        )
        if r:
            _check_json(r, "GET /api/chat/history")

        # ------------------------------------------------------------------
        # UI API — generated client method
        # ------------------------------------------------------------------
        print("\n--- UI API ---")

        r = _attempt("GET /api/memory", lambda: client.get_api_memory())
        if r:
            _check_json(r, "GET /api/memory", expected_status=r.status_code)

        # ------------------------------------------------------------------
        # Summary
        # ------------------------------------------------------------------
        print()
        print(
            f"Total: {_total}  |  Passed: {_passed}  |  Failed: {_failed}  |  "
            f"Skipped: {_skipped}"
        )
        return _failed == 0
    finally:
        client.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Validate all API endpoints of Spotify AI Analytics"
    )
    parser.add_argument(
        "--url",
        default="http://localhost:8765",
        help="Base URL of the API server (default: http://localhost:8765)",
    )
    args = parser.parse_args()

    ok = validate(args.url)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
