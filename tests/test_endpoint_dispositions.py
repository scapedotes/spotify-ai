"""Endpoint dispositions — every key-only path has a written verdict (roadmap E-11).

KI-017 found fifteen paths (17 method-paths) that answered 401 to a browser-like
request and were called by no page: a surface that looks like a product API but is
invisible to the product.  E-11 decides each one — *documented admin API*, *wired
into the UI* or *deleted* — and this module is the half of that decision that can
fail when it stops being true.

What is asserted, and why each assertion is the one that matters:

1. **The record covers the sweep.**  ``scripts/endpoint_verdicts.json`` carries the
   same fifteen paths and seventeen method-paths the sweep listed, transcribed here
   from KI-017's evidence line — so a path cannot quietly leave the record.
2. **Every verdict is one of the three,** and states its evidence.
3. **Each verdict is checked against the live app,** not just against itself:
   * a *documented admin API* path is in the app's own OpenAPI document, is still
     key-protected (not a page surface), and is named in the document the verdict
     points at;
   * a *wired into the UI* path is a page surface and the page-call scan finds the
     caller — the same scan ``tests/test_api_security.py`` uses to keep the next
     page from shipping a 401;
   * a *deleted* path is absent from the app and from the generated client, so the
     verdict cannot be recorded without being carried out.
4. **The next dead endpoint cannot arrive unnoticed** — the test KI-017 asked for.
   Every ``/api/`` method-path the middleware still protects must be either in the
   record or in the documented *key-protected after the sweep* list; a new one
   fails here with the path in the message.

The dispositions themselves live next to the issue (``docs/known-issues.md``,
KI-017) and in [`docs/api.md`](../docs/api.md) — the file that makes the
*documented admin API* verdict true.  ``scripts/check_doc_refs.py`` check 7 asserts
the register table and the record agree; this module asserts the record and the code
agree.
"""

import json
from pathlib import Path

import pytest

from spotify_ai.api.main import create_app
from spotify_ai.api.security import (
    EXCLUDED_PATHS,
    PUBLIC_API_PATHS,
    UNKEYED_API_PATHS,
    is_page_surface,
)
from spotify_ai.api_client import API_PATHS

from tests.test_api_security import _page_api_calls

ROOT = Path(__file__).resolve().parents[1]
RECORD_PATH = ROOT / "scripts" / "endpoint_verdicts.json"
API_DOC_PATH = ROOT / "docs" / "api.md"

RECORD = json.loads(RECORD_PATH.read_text())
ENTRIES: list[dict] = RECORD["verdicts"]

#: The three verdicts E-11 allows.  A fourth would be an undecided endpoint.
VERDICTS = ("documented-admin-api", "wired-into-ui", "deleted")

#: The sweep's own list, transcribed from KI-017's evidence line (route sweep,
#: 2026-09-26): fifteen paths, seventeen method-paths — the two extra methods being
#: ``/api/spotify/refresh`` (GET and POST) and ``/api/gdpr/data`` (GET and DELETE).
SWEEP: dict[str, set[str]] = {
    "/api/genres": {"GET"},
    "/api/search": {"GET"},
    "/api/platforms": {"GET"},
    "/api/patterns/hourly": {"GET"},
    "/api/summary": {"GET"},
    "/api/top-artists": {"GET"},
    "/api/top-tracks": {"GET"},
    "/api/trends/daily": {"GET"},
    "/api/stats": {"GET"},
    "/api/gdpr/data": {"GET", "DELETE"},
    "/api/spotify/me": {"GET"},
    "/api/spotify/connect": {"GET"},
    "/api/spotify/refresh": {"GET", "POST"},
    "/api/spotify/sync-status": {"GET"},
    "/api/spotify/broker-status": {"GET"},
}

#: The entries grouped by verdict, so each group's assertions parametrise over the
#: paths they can actually fail on instead of skipping the rest.
DOCUMENTED = [e for e in ENTRIES if e["verdict"] == "documented-admin-api"]
WIRED = [e for e in ENTRIES if e["verdict"] == "wired-into-ui"]
DELETED = [e for e in ENTRIES if e["verdict"] == "deleted"]
_DOC_IDS = [f"{e['path']}-{'+'.join(e['methods'])}" for e in DOCUMENTED]
_WIRED_IDS = [f"{e['path']}-{'+'.join(e['methods'])}" for e in WIRED]
_DELETED_IDS = [f"{e['path']}-{'+'.join(e['methods'])}" for e in DELETED]


def needs_the_key(path: str, method: str) -> bool:
    """The middleware's own rule: does this method-path require the API key?

    Mirrors ``api/security.py``'s dispatch — public and unkeyed paths carry no key
    requirement, a UI surface is exempted only for a proven same-origin request, and
    nothing outside ``/api/`` is keyed at all.
    """
    if not path.startswith("/api/") or path in EXCLUDED_PATHS:
        return False
    if path in PUBLIC_API_PATHS or path in UNKEYED_API_PATHS:
        return False
    return not is_page_surface(path, method)


@pytest.fixture(scope="module")
def documented_method_paths() -> set[tuple[str, str]]:
    """(METHOD, path) for every operation the app documents in its OpenAPI document."""
    document = create_app().openapi()
    return {
        (method.upper(), path)
        for path, operations in document["paths"].items()
        for method in operations
        if method.upper() in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"}
    }


# =========================================================================
# The record itself
# =========================================================================


class TestTheRecordCoversTheSweep:
    def test_every_swept_path_is_decided(self) -> None:
        assert len(ENTRIES) == 15, [e["path"] for e in ENTRIES]
        assert sum(len(e["methods"]) for e in ENTRIES) == 17

    def test_the_decided_set_is_the_swept_set(self) -> None:
        sweep = {
            (path, method) for path, methods in SWEEP.items() for method in methods
        }
        decided = {(e["path"], method) for e in ENTRIES for method in e["methods"]}
        assert decided == sweep, (
            f"undecided: {sorted(sweep - decided)}; not in the sweep: "
            f"{sorted(decided - sweep)}"
        )

    def test_no_method_path_is_decided_twice(self) -> None:
        pairs = [(e["path"], method) for e in ENTRIES for method in e["methods"]]
        assert len(pairs) == len(set(pairs))

    def test_the_sweep_header_agrees_with_the_entries(self) -> None:
        assert RECORD["sweep"]["paths"] == 15
        assert RECORD["sweep"]["method_paths"] == 17

    def test_every_verdict_is_one_of_the_three(self) -> None:
        unknown = [
            (e["path"], e["verdict"]) for e in ENTRIES if e["verdict"] not in VERDICTS
        ]
        assert not unknown, f"not a disposition: {unknown}"

    def test_every_verdict_states_its_evidence(self) -> None:
        empty = [e["path"] for e in ENTRIES if not e.get("evidence", "").strip()]
        assert not empty, f"verdict without evidence: {empty}"

    def test_the_api_document_names_every_decided_path(self) -> None:
        """*Documented admin API* is only true while the document says so.

        ``docs/api.md`` is what makes the verdict more than a restatement, so every
        path in the record — and every key-protected path that arrived after the
        sweep — has to be in it.  The longer report per path is prose; this is the
        mechanical half, and ``scripts/check_doc_refs.py`` check 7 asserts the same
        two things from the document side.
        """
        assert API_DOC_PATH.exists(), "docs/api.md is missing"
        text = API_DOC_PATH.read_text()
        missing = [e["path"] for e in ENTRIES if e["path"] not in text]
        missing += [
            later["path"]
            for later in RECORD["key_protected_out_of_sweep"]
            if later["path"] not in text
        ]
        assert not missing, f"docs/api.md never names: {sorted(set(missing))}"


# =========================================================================
# Each verdict, against the live app
# =========================================================================


class TestEachVerdictIsTrue:
    @pytest.mark.parametrize("entry", DOCUMENTED, ids=_DOC_IDS)
    def test_documented_paths_are_live_key_only_and_documented(
        self, entry: dict, documented_method_paths: set[tuple[str, str]]
    ) -> None:
        for method in entry["methods"]:
            assert (method, entry["path"]) in documented_method_paths, (
                f"{method} {entry['path']} is not in the app's OpenAPI document"
            )
            assert not is_page_surface(entry["path"], method), (
                f"{method} {entry['path']} is a page surface, so it is not an admin path"
            )
        document = ROOT / entry["document"]
        assert document.exists(), entry["document"]
        assert entry["path"] in document.read_text(), (
            f"{entry['path']} is recorded as documented but {entry['document']} "
            "never names it"
        )

    @pytest.mark.parametrize("entry", WIRED, ids=_WIRED_IDS)
    def test_wired_paths_are_page_surfaces_a_page_calls(self, entry: dict) -> None:
        for method in entry["methods"]:
            assert is_page_surface(entry["path"], method), (
                f"{method} {entry['path']} is recorded as wired into the UI but the "
                "middleware still 401s it"
            )
        called = {url for url, _, _ in _page_api_calls()}
        assert entry["path"] in called, (
            f"{entry['path']} is recorded as wired into the UI but no template or "
            "script calls it"
        )
        source = ROOT / entry["called_from"]
        assert source.exists(), entry["called_from"]
        assert entry["path"] in source.read_text()

    @pytest.mark.parametrize("entry", DELETED, ids=_DELETED_IDS)
    def test_deleted_paths_are_gone_from_the_app_and_the_client(
        self, entry: dict, documented_method_paths: set[tuple[str, str]]
    ) -> None:
        for method in entry["methods"]:
            assert (method, entry["path"]) not in documented_method_paths, (
                f"{method} {entry['path']} is recorded as deleted but the app still serves it"
            )
        assert entry["path"] not in API_PATHS, (
            f"{entry['path']} is recorded as deleted but the generated client still "
            "carries it — regenerate it with scripts/generate_api_client.py"
        )

    def test_the_deleted_verdict_is_reachable(self) -> None:
        """The *deleted* assertions must not be dead code.

        They only run when a verdict says *deleted*, so the class records how many
        were exercised: today none of the fifteen was deleted (no working read path
        was removed to satisfy the count), and the machinery above is what proves it
        if one ever is.
        """
        assert {e["verdict"] for e in ENTRIES} <= set(VERDICTS)
        if not DELETED:
            pytest.skip("no path was deleted, so there is nothing to be absent")


# =========================================================================
# The guard KI-017 asked for: no new key-only path without a verdict
# =========================================================================


def test_every_key_protected_api_path_has_a_disposition(
    documented_method_paths: set[tuple[str, str]],
) -> None:
    decided = {(e["path"], method) for e in ENTRIES for method in e["methods"]}
    after_the_sweep = {
        (later["path"], method)
        for later in RECORD["key_protected_out_of_sweep"]
        for method in later["methods"]
    }
    undecided = sorted(
        (path, method)
        for method, path in documented_method_paths
        if needs_the_key(path, method)
        and (path, method) not in decided
        and (path, method) not in after_the_sweep
    )
    assert not undecided, (
        "these method-paths need the API key and no page calls them, and they carry "
        "no verdict — give each one a row in docs/api.md and an entry in "
        "scripts/endpoint_verdicts.json (the verdicts recorded next to KI-017):\n  "
        + "\n  ".join(f"{method} {path}" for path, method in undecided)
    )


def test_a_swept_path_a_page_calls_is_recorded_as_wired() -> None:
    """The reverse direction: the record cannot call wired a path no page calls.

    And a swept path that a page *does* call must be the one with the *wired into the
    UI* verdict — otherwise its *documented admin API* row is wrong, because the
    middleware now lets a browser reach it without a key.
    """
    wired = {
        (e["path"], method)
        for e in ENTRIES
        if e["verdict"] == "wired-into-ui"
        for method in e["methods"]
    }
    swept = {(path, method) for path, methods in SWEEP.items() for method in methods}
    called = {(url, method) for url, method, _ in _page_api_calls()}

    called_from_the_sweep = swept & called
    assert called_from_the_sweep, "no swept path is called by any page"
    assert called_from_the_sweep <= wired, (
        "a page calls these swept paths, so their verdict cannot be admin-only: "
        f"{sorted(called_from_the_sweep - wired)}"
    )
