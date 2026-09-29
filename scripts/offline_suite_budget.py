#!/usr/bin/env python
"""The offline suite's time budget, measured instead of remembered (I-3).

The roadmap's acceptance for I-3 is *"the offline suite stays under 5 minutes"*.
A number like that rots: the suite grew from ~1,200 to ~1,800 tests and the
recorded readings already include one run at **5 m 29 s** (over budget) and one
at **4 m 14 s** (under it).  Nothing in the repository *checked* either.

This is the check.  It runs the same selection ``ops/agentic/driver.py`` runs
after every item and the same one the brief names as the offline suite —
``--ignore=tests/e2e`` plus the three Playwright modules, which the brief writes
as ``tests/<name>.py`` although they live inside ``tests/e2e`` today (that
redundancy is recorded in :data:`RECORDED_NO_OP_IGNORES` and checked by the
module's tests) — measures the wall clock around it (pytest's own
``in 176.00s`` excludes startup, which is part of what a budget has to cover)
and compares it with a budget.

Usage
-----
    uv run python scripts/offline_suite_budget.py                 # 300 s budget
    uv run python scripts/offline_suite_budget.py --budget 240
    uv run python scripts/offline_suite_budget.py --cov-target 65  # + coverage
    uv run python scripts/offline_suite_budget.py --paths tests/test_queries_property.py

Exit codes
----------
    0  the suite was green and inside its budget
    1  the suite failed (pytest's own verdict)
    2  the suite was green but took longer than the budget

``scripts/ci.sh`` calls this for its ``pytest`` step, so the budget is enforced
where the project's gates already run, rather than asserted in a document.
"""

import argparse
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass

#: The offline selection: everything except the browser suites, which need a
#: server and an installed Chromium (``tests/e2e``) or are Playwright modules
#: living outside it.  These are the same four ignores the campaign driver and
#: the I-3 brief name, so this measures the suite that is actually gated.
OFFLINE_IGNORES: tuple[str, ...] = (
    "--ignore=tests/e2e",
    "--ignore=tests/test_chat_page_playwright.py",
    "--ignore=tests/test_oauth_playwright.py",
    "--ignore=tests/test_memory_page_playwright.py",
)

#: The three entries above that name nothing at today's layout.  pytest treats
#: an ``--ignore`` for a path that does not exist as a silent no-op, and those
#: three Playwright modules actually live in ``tests/e2e`` — which the first
#: entry ignores outright — so they exclude nothing that was not already
#: excluded.  They stay in the list because it has to remain *identical* to the
#: selection the campaign driver verifies; ``tests/test_offline_suite_budget.py``
#: proves each one is either real or genuinely redundant, so this cannot rot into
#: an ignore that was meant to matter and silently does not.
RECORDED_NO_OP_IGNORES: frozenset[str] = frozenset(
    {
        "tests/test_chat_page_playwright.py",
        "tests/test_oauth_playwright.py",
        "tests/test_memory_page_playwright.py",
    }
)

#: Five minutes, the roadmap's own number.
DEFAULT_BUDGET_S = 300.0

#: The coverage floor this script hands to pytest-cov when asked for coverage.
#: It lives with the budget because both are properties of *this* run: the two
#: gates that only make sense over the whole offline selection.
DEFAULT_COV_TARGET = 65.0

_SUMMARY = re.compile(r"^(?P<tail>.*?)\s+in\s+(?P<seconds>\d+(?:\.\d+)?)s\s*$")
_COUNTS = re.compile(r"(\d+)\s+(passed|failed|error|errors|skipped|xfailed|xpassed)")


@dataclass(frozen=True)
class Summary:
    """What pytest reported, in numbers rather than in prose."""

    passed: int = 0
    failed: int = 0
    errors: int = 0
    skipped: int = 0
    reported_seconds: float | None = None

    @property
    def green(self) -> bool:
        """No failures, no errors, **and something actually ran**.

        A run that collected nothing is not a green suite: pytest exits 5 for it,
        and a budget check that read an empty collection as green would let the
        measured selection shrink to nothing without anybody noticing.
        """
        return (
            self.failed == 0 and self.errors == 0 and (self.passed + self.skipped) > 0
        )


def parse_summary(output: str) -> Summary:
    """Read pytest's last summary line out of *output*.

    ``-q`` prints one line — ``1785 passed, 10 skipped in 254.31s`` — but a run
    that collected nothing prints ``no tests ran in 0.01s``, and a run with
    failures prints the counts plus a ``short test summary info`` block.  The
    *last* line carrying counts is the verdict, so that is the one read.
    """
    counts: dict[str, int] = {}
    seconds: float | None = None
    for raw in output.splitlines():
        line = raw.strip()
        if " in " not in line and not line.startswith("no tests ran"):
            continue
        match = _SUMMARY.match(line)
        if match:
            seconds = float(match.group("seconds"))
            tail = match.group("tail")
        elif line.startswith("no tests ran"):
            tail = ""
        else:
            continue
        counts = {kind: 0 for kind in ("passed", "failed", "errors", "skipped")}
        for number, kind in _COUNTS.findall(tail):
            counts[_bucket(kind)] = counts.get(_bucket(kind), 0) + int(number)
    if not counts and seconds is None:
        return Summary()
    return Summary(
        passed=counts.get("passed", 0),
        failed=counts.get("failed", 0),
        errors=counts.get("errors", 0),
        skipped=counts.get("skipped", 0),
        reported_seconds=seconds,
    )


def _bucket(kind: str) -> str:
    """pytest's own words, mapped onto this module's four buckets."""
    if kind == "error":
        return "errors"
    if kind in ("xfailed", "xpassed"):
        # Both are *reported* counts, not pass/fail: folded into skipped so a
        # green run cannot be mis-read as red by the budget check.
        return "skipped"
    return kind


def build_command(
    paths: tuple[str, ...] = (),
    cov_target: float | None = None,
    extra: tuple[str, ...] = (),
) -> list[str]:
    """The pytest command to run: the offline selection, or *paths* instead."""
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
    if paths:
        command.extend(paths)
    else:
        command.extend(OFFLINE_IGNORES)
    if cov_target is not None:
        command.extend(
            [
                "--cov=spotify_ai",
                "--cov-report=term-missing:skip-covered",
                f"--cov-fail-under={cov_target:g}",
            ]
        )
    command.extend(extra)
    return command


def within_budget(elapsed: float, budget: float) -> bool:
    """Is *elapsed* inside *budget*?  At the budget exactly, it is."""
    return elapsed <= budget


def main(argv: list[str] | None = None, runner=subprocess.run) -> int:
    """Run the offline suite, print one verdict line, and return the exit code."""
    parser = argparse.ArgumentParser(description="The offline suite's time budget.")
    parser.add_argument(
        "--budget",
        type=float,
        default=float(os.environ.get("OFFLINE_SUITE_BUDGET_S", DEFAULT_BUDGET_S)),
        help="seconds the offline suite may take (default %(default)s)",
    )
    parser.add_argument(
        "--paths",
        nargs="*",
        default=(),
        help="run these test paths instead of the whole offline selection",
    )
    parser.add_argument(
        "--cov-target",
        type=float,
        default=None,
        help=f"also measure coverage with this floor (e.g. {DEFAULT_COV_TARGET:g})",
    )
    parser.add_argument(
        "--extra",
        nargs="*",
        default=(),
        help="extra arguments passed straight to pytest",
    )
    args = parser.parse_args(argv)

    command = build_command(
        paths=tuple(args.paths), cov_target=args.cov_target, extra=tuple(args.extra)
    )
    print("▶ " + " ".join(command), flush=True)
    started = time.monotonic()
    completed = runner(command, capture_output=True, text=True)
    elapsed = time.monotonic() - started
    output = (completed.stdout or "") + (completed.stderr or "")
    print(output.rstrip()[-4000:], flush=True)

    summary = parse_summary(output)
    counts = (
        f"{summary.passed} passed, {summary.skipped} skipped, "
        f"{summary.failed} failed, {summary.errors} errors"
    )
    verdict = f"offline suite: {counts} in {elapsed:.1f}s (budget {args.budget:.0f}s)"
    if not summary.green or completed.returncode != 0:
        print(f"{verdict} — FAILED", flush=True)
        return 1
    if not within_budget(elapsed, args.budget):
        print(
            f"{verdict} — OVER BUDGET by {elapsed - args.budget:.1f}s: "
            "put the time back or raise the budget deliberately, in the open",
            flush=True,
        )
        return 2
    print(
        f"{verdict} — within budget ({args.budget - elapsed:.1f}s to spare)", flush=True
    )
    return 0


if __name__ == "__main__":  # pragma: no cover - the tests call main()
    raise SystemExit(main())
