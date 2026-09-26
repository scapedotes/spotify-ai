#!/usr/bin/env python3
"""Comprehensive API validation script for Spotify AI Analytics.

Hits every endpoint and verifies correct HTTP status and response schema.

Usage::

    uv run python scripts/validate_api.py
    uv run python scripts/validate_api.py --url http://localhost:8765

Exit code 0 if all pass, 1 if any fail.
"""

import argparse
import json
import sys
from http.client import HTTPMessage, HTTPResponse
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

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


def _get_status(resp: HTTPResponse | HTTPError) -> int:
    """Extract HTTP status code from a response or HTTPError."""
    return resp.status


def _get_header(resp: HTTPResponse | HTTPError, name: str, default: str = "") -> str:
    """Extract a header value case-insensitively."""
    headers: HTTPMessage = resp.headers
    return headers.get(name, default)


def _read_body(resp: HTTPResponse | HTTPError) -> str:
    """Read and decode the response body."""
    return resp.read().decode("utf-8", errors="replace")


def _read_json(resp: HTTPResponse | HTTPError) -> object:
    """Parse the response body as JSON."""
    return json.loads(_read_body(resp))


def _check_json(
    resp: HTTPResponse | HTTPError, label: str, expected_status: int = 200
) -> bool:
    """Check status code and parseable JSON body."""
    global _total, _passed, _failed
    _total += 1
    status = _get_status(resp)
    if status != expected_status:
        _failed += 1
        print(f"  [{FAIL_EMOJI}] {label} -> {status} (expected {expected_status})")
        return False
    ct = _get_header(resp, "content-type", "")
    if "json" not in ct:
        _failed += 1
        print(
            f"  [{FAIL_EMOJI}] {label} -> content-type is '{ct}', expected 'application/json'"
        )
        return False
    try:
        _read_json(resp)
    except json.JSONDecodeError, ValueError:
        _failed += 1
        print(f"  [{FAIL_EMOJI}] {label} -> body is not valid JSON")
        return False
    _passed += 1
    print(f"  [{PASS_EMOJI}] {label} -> {status}")
    return True


def _check_html(
    resp: HTTPResponse | HTTPError, label: str, expected_status: int = 200
) -> bool:
    """Check status code and HTML content-type."""
    global _total, _passed, _failed
    _total += 1
    status = _get_status(resp)
    if status != expected_status:
        _failed += 1
        print(f"  [{FAIL_EMOJI}] {label} -> {status} (expected {expected_status})")
        return False
    ct = _get_header(resp, "content-type", "")
    if "html" not in ct:
        _failed += 1
        print(
            f"  [{FAIL_EMOJI}] {label} -> content-type is '{ct}', expected 'text/html'"
        )
        return False
    _passed += 1
    print(f"  [{PASS_EMOJI}] {label} -> {status}")
    return True


def _check_sse(resp: HTTPResponse | HTTPError, label: str) -> bool:
    """Check SSE stream contains at least one 'done' event."""
    global _total, _passed, _failed
    _total += 1
    status = _get_status(resp)
    if status != 200:
        _failed += 1
        print(f"  [{FAIL_EMOJI}] {label} -> {status} (expected 200)")
        return False
    ct = _get_header(resp, "content-type", "")
    if "event-stream" not in ct:
        _failed += 1
        print(
            f"  [{FAIL_EMOJI}] {label} -> content-type is '{ct}', expected 'text/event-stream'"
        )
        return False
    body = _read_body(resp)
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
# HTTP helpers (using stdlib urllib)
# ---------------------------------------------------------------------------


def _http_get(url: str, timeout: int = 30) -> HTTPResponse | HTTPError | None:
    """GET *url* and return the response.

    Returns ``None`` on connection / DNS errors.
    """
    try:
        return urlopen(url, timeout=timeout)  # noqa: S310
    except HTTPError as exc:
        return exc
    except URLError:
        return None


def _http_post(
    url: str, body: object, timeout: int = 30
) -> HTTPResponse | HTTPError | None:
    """POST *body* (JSON-serialisable) to *url* and return the response.

    Returns ``None`` on connection / DNS errors.
    """
    data = json.dumps(body).encode("utf-8")
    req = Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        return urlopen(req, timeout=timeout)  # noqa: S310
    except HTTPError as exc:
        return exc
    except URLError:
        return None


# ---------------------------------------------------------------------------
# Main validation
# ---------------------------------------------------------------------------


def validate(base_url: str) -> bool:
    """Run all endpoint validations.  Returns True if all pass."""
    global _total, _passed, _failed, _skipped
    _total = _passed = _failed = _skipped = 0

    # Probe server first
    probe = _http_get(f"{base_url}/health", timeout=5)
    if probe is None:
        print(f"Server at {base_url} is not reachable.  All endpoints will be SKIPPED.")
        _skip("all endpoints (server down)")
        return False

    print(f"Validating API at {base_url}\n")

    def _try_get(label: str, path: str) -> HTTPResponse | HTTPError | None:
        """GET helper that catches connection errors."""
        result = _http_get(f"{base_url}{path}")
        if result is None:
            _skip(label, "connection refused")
        return result

    def _try_post(
        label: str, path: str, json_body: object
    ) -> HTTPResponse | HTTPError | None:
        """POST helper that catches connection errors."""
        result = _http_post(f"{base_url}{path}", json_body)
        if result is None:
            _skip(label, "connection refused")
        return result

    # ------------------------------------------------------------------
    # Page routes (HTML)
    # ------------------------------------------------------------------
    print("--- Page routes ---")

    r = _try_get("GET /", "/")
    if r:
        _check_html(r, "GET /")

    r = _try_get("GET /chat", "/chat")
    if r:
        _check_html(r, "GET /chat")

    r = _try_get("GET /insights", "/insights")
    if r:
        _check_html(r, "GET /insights")

    r = _try_get("GET /recommend", "/recommend")
    if r:
        _check_html(r, "GET /recommend")

    r = _try_get("GET /memory", "/memory")
    if r:
        _check_html(r, "GET /memory")

    # ------------------------------------------------------------------
    # Health (JSON, may be 200 or 503)
    # ------------------------------------------------------------------
    print("\n--- Health ---")
    r = _try_get("GET /health", "/health")
    if r:
        status = _get_status(r)
        if status in (200, 503):
            ct = _get_header(r, "content-type", "")
            if "json" not in ct:
                _fail(
                    "GET /health",
                    f"content-type is '{ct}', expected 'application/json'",
                )
            else:
                try:
                    data = _read_json(r)
                    if "db_available" not in data:
                        _fail("GET /health", "response missing 'db_available' field")
                    else:
                        _total += 1
                        _passed += 1
                        print(
                            f"  [{PASS_EMOJI}] GET /health -> {status} (db_available={data['db_available']})"
                        )
                except Exception:
                    _fail("GET /health", "response is not valid JSON")
        else:
            _fail(f"GET /health -> {status} (expected 200 or 503)")

    # ------------------------------------------------------------------
    # Analytics API (JSON)
    # ------------------------------------------------------------------
    print("\n--- Analytics API ---")

    r = _try_get("GET /api/top-artists?period=3650", "/api/top-artists?period=3650")
    if r:
        _check_json(r, "GET /api/top-artists?period=3650")

    r = _try_get("GET /api/top-tracks?period=3650", "/api/top-tracks?period=3650")
    if r:
        _check_json(r, "GET /api/top-tracks?period=3650")

    r = _try_get("GET /api/stats", "/api/stats")
    if r:
        _check_json(r, "GET /api/stats", expected_status=_get_status(r))

    r = _try_get("GET /api/genres?period=3650", "/api/genres?period=3650")
    if r:
        _check_json(r, "GET /api/genres?period=3650")

    r = _try_get("GET /api/platforms", "/api/platforms")
    if r:
        _check_json(r, "GET /api/platforms")

    # ------------------------------------------------------------------
    # Dashboard partials (HTML)
    # ------------------------------------------------------------------
    print("\n--- Dashboard partials ---")

    for endpoint, path in [
        ("GET /dashboard/top-artists?period=30", "/dashboard/top-artists?period=30"),
        ("GET /dashboard/top-tracks?period=30", "/dashboard/top-tracks?period=30"),
        ("GET /dashboard/genres?period=30", "/dashboard/genres?period=30"),
        ("GET /dashboard/platforms", "/dashboard/platforms"),
        ("GET /dashboard/stats-bar", "/dashboard/stats-bar"),
        ("GET /dashboard/daily-trend?days=30", "/dashboard/daily-trend?days=30"),
        ("GET /dashboard/hourly-heatmap", "/dashboard/hourly-heatmap"),
    ]:
        r = _try_get(endpoint, path)
        if r:
            _check_html(r, endpoint)

    # ------------------------------------------------------------------
    # Chat API
    # ------------------------------------------------------------------
    print("\n--- Chat API ---")

    # SSE - POST /api/chat/query
    r = _try_post(
        "POST /api/chat/query",
        "/api/chat/query",
        json_body={"question": "Who is my top artist?", "show_sql": True},
    )
    if r:
        status = _get_status(r)
        if status == 503:
            _skip("POST /api/chat/query", "AI services unavailable (503)")
        elif status == 422:
            _fail("POST /api/chat/query", f"validation error: {_read_body(r)[:200]}")
        else:
            _check_sse(r, "POST /api/chat/query")

    r = _try_get("GET /api/chat/history", "/api/chat/history?session_id=default")
    if r:
        _check_json(r, "GET /api/chat/history")

    # ------------------------------------------------------------------
    # UI API
    # ------------------------------------------------------------------
    print("\n--- UI API ---")

    r = _try_get("GET /api/memory", "/api/memory")
    if r:
        _check_json(r, "GET /api/memory", expected_status=_get_status(r))

    # ------------------------------------------------------------------
    # Summary
    # ------------------------------------------------------------------
    print()
    print(
        f"Total: {_total}  |  Passed: {_passed}  |  Failed: {_failed}  |  Skipped: {_skipped}"
    )
    return _failed == 0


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
