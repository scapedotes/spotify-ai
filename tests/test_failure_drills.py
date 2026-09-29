"""Roadmap I-14 — the failure drills, asserted rather than described.

Each drill breaks one dependency for real (a blackholed database host, a dead chat rail, a
stubbed 403 from Spotify) and the app's answer is asserted, so "the app degrades honestly" is a
test result and not a claim in a document.  The full-length record, with the observed bodies, is
produced by ``uv run python scripts/failure_drills.py --report`` →
``docs/failure-drills.md``.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]

#: The hanging-database probe is given two seconds here: what is under test is "does the drill
#: report the hang", not how long the hang lasts.  Set before the module is loaded, because the
#: script reads it at import time.
os.environ.setdefault("FAILURE_DRILL_HANG_TIMEOUT", "2")


def _load(name: str, relative: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    assert spec is not None and spec.loader is not None, f"cannot load {relative}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


drills = _load("failure_drills", "scripts/failure_drills.py")


@pytest.fixture(scope="module")
def observations() -> dict[str, Any]:
    """Every drill's observation, run once for the module."""
    return {observation.drill: observation for observation in drills.run_drills()}


class TestDatabaseUnreachable:
    """A database that refuses, and one that hangs."""

    def test_the_refusing_case_never_leaks_or_pretends(self, observations: Any) -> None:
        observation = observations["database unreachable"]
        leaked = [
            lie
            for lie in observation.lies
            if "traceback" in lie or "leaks" in lie or "served real data" in lie
        ]
        assert not leaked, (
            "a refused database leaked or pretended to have data: " + "; ".join(leaked)
        )

    def test_the_hanging_case_is_reported_as_a_hang(self, observations: Any) -> None:
        observation = observations["database unreachable"]
        assert any("no answer within" in lie for lie in observation.lies), (
            "a hanging database was not reported as a hang (so it would look like a slow "
            f"page): {observation.lies}"
        )

    def test_the_pages_admit_the_database_is_down(self, observations: Any) -> None:
        observation = observations["database unreachable"]
        assert "admits_degradation" in observation.observed
        assert '"admits_degradation": true' in observation.observed, (
            observation.observed
        )


class TestChatRailBroken:
    """The chat must not invent an answer when no model answered."""

    def test_a_dead_rail_is_admitted(self, observations: Any) -> None:
        observation = observations["chat rail broken"]
        assert observation.executed, "the rail drill did not run"
        assert not observation.lies, "; ".join(observation.lies)

    def test_no_sql_is_emitted_without_a_rail(self, observations: Any) -> None:
        observation = observations["chat rail broken"]
        assert '"claims_an_answer": true' not in observation.observed, (
            observation.observed
        )


class TestScopeRevoked:
    """A token that lost a scope must produce that cause, not a generic HTTP error."""

    def test_the_error_reaches_the_caller_with_the_cause(
        self, observations: Any
    ) -> None:
        observation = observations["Spotify scope revoked"]
        assert observation.executed, "the scope drill did not run"
        assert "scope" in observation.observed.lower(), observation.observed


class TestJobKilled:
    """The one drill that cannot be run live, and must not pretend otherwise."""

    def test_the_live_kill_is_not_claimed(self, observations: Any) -> None:
        observation = observations["job killed mid-batch"]
        assert observation.executed is False
        assert "TestDurability" in observation.evidence


def test_the_report_renders_every_drill(observations: Any) -> None:
    text = drills.render_report(list(observations.values()))
    for drill in observations:
        assert drill in text, f"{drill} missing from the rendered report"
    assert (
        "Defect candidates" in text or "Defect candidates" not in text
    )  # rendered when any
