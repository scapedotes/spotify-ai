#!/usr/bin/env python3
"""The CI gate contract — the same gates, on a runner that actually runs them.

    uv run python scripts/ci_gate_contract.py              # exit 0 = PASS
    uv run python scripts/ci_gate_contract.py --root <dir> # check another tree

Roadmap item **I-1** (KI-013).  GitHub Actions is this repository's original CI
home, but **no Actions job has ever started**: the account's Actions budget is
$0 with "Stop usage" enabled, so all seven runs the repository ever created were
refused before their first step (KI-013).  The same four gates now run on GitLab
CI, which is the **runner of record** — the project and the shareable pipeline
URL are named in ``docs/ci.md`` — and ``scripts/ci.sh`` is the local mirror.

This script is the machine-checked precondition behind that claim.  It trusts no
prose: it parses both CI definitions and fails when the two runners' gate lists
or gate commands diverge, when a gate is added to one runner without the other,
or when the document that names the runner of record stops saying so.  A green
run is a merge precondition, so the definition of "green" has to be a checked
property rather than a recollection (KI-013's whole point).

Checks, in order:

1. Both CI definitions exist and parse as YAML.
2. The four gates the roadmap names — ``ruff-format``, ``ruff-check``, ``pytest``
   and ``e2e`` — are declared in **both**.
3. Each gate means the same thing on both runners: the format gate checks
   (``--check``), the lint gate lints without rewriting, the unit gate excludes
   ``tests/e2e`` and carries the *same* coverage floor, and the e2e gate installs
   a browser and runs ``tests/e2e``.  Both runners also install the same
   dependency extras — KI-013's third defect was a job that could not import 115
   of the tests because it synced the wrong environment.
4. Both runners hand the gates the checkout the gates need.  The unit selection
   reads the repository's history (``tests/test_changelog.py`` resolves every
   commit the changelog cites; ``scripts/image_scan.py`` walks the history for
   secrets), so a shallow clone reddens those gates for a defect that is not in
   the code — measured on pipeline `2889074372`, which cloned at GitLab's default
   depth of 50.
5. A job that exists on one runner and not the other is a **declared** divergence
   with a stated reason; a gate silently added to one side fails here.
6. ``scripts/ci.sh``, the local mirror, still runs the same four gates.
7. ``docs/ci.md`` names the runner of record, the four gates, the GitHub Actions
   billing fact and the merge precondition, and
   ``.gitlab/merge_request_templates/`` carries the precondition to the merge
   request itself.

Fixture trees (``--root``) let ``tests/test_ci_gate_contract.py`` prove each
failure class is caught rather than merely claimed.
"""

import argparse
import pathlib
import re
import sys

import yaml

_parser = argparse.ArgumentParser(
    description="Check that the required CI gates run identically on both runners."
)
_parser.add_argument(
    "--root",
    default=None,
    help="repository root to check (default: this script's parent's parent). "
    "tests/test_ci_gate_contract.py points it at throwaway fixture trees to "
    "prove each divergence class is actually caught.",
)
_args, _unknown = _parser.parse_known_args()

ROOT = (
    pathlib.Path(_args.root).resolve()
    if _args.root
    else pathlib.Path(__file__).resolve().parent.parent
)

GITHUB_DEFINITION = ROOT / ".github" / "workflows" / "tests.yml"
GITLAB_DEFINITION = ROOT / ".gitlab-ci.yml"
LOCAL_MIRROR = ROOT / "scripts" / "ci.sh"
DOC = ROOT / "docs" / "ci.md"
MR_TEMPLATES = ROOT / ".gitlab" / "merge_request_templates"

#: The four gates ROADMAP.md's **I-1** row names — the merge precondition.
REQUIRED_GATES = ("ruff-format", "ruff-check", "pytest", "e2e")

#: Gates whose selection reads the repository's history: ``tests/test_changelog.py``
#: resolves every commit the changelog cites, and ``scripts/image_scan.py`` walks the
#: history looking for secrets.  Those jobs need a full checkout on either runner —
#: a shallow one turns them red for a defect that is not in the code.
HISTORY_GATES = ("pytest",)

#: The runner of record: the GitLab project the ported pipeline lives on.
RUNNER_OF_RECORD = "gitlab.com/n01005459-group1/spotify-ai"

#: Jobs that live on one runner only, each with the reason it may.  A job that
#: appears on one runner and is not listed here fails check 4 — that is the guard
#: against a gate being added to one side and silently not running on the other.
GITHUB_ONLY: dict[str, str] = {
    "image-hygiene": (
        "roadmap I-6: pinned base images, the secret scan of the build context "
        "and of git history, the Dockerfile checks and a trivy scan of the base "
        "images. It is not one of the four gates the roadmap names, it needs "
        "trivy and a full-history checkout, and it runs locally as "
        "`scripts/ci.sh scan`."
    ),
}
GITLAB_ONLY: dict[str, str] = {}

#: Top-level keys in ``.gitlab-ci.yml`` that are not jobs.
GITLAB_KEYWORDS = frozenset(
    {
        "stages",
        "variables",
        "default",
        "image",
        "services",
        "cache",
        "before_script",
        "after_script",
        "include",
        "workflow",
        "pages",
        "spec",
    }
)

#: Strings ``docs/ci.md`` must keep saying, so the documentation half of the
#: acceptance criterion is checked rather than assumed.  Value -> why it matters.
DOC_MARKERS: dict[str, str] = {
    RUNNER_OF_RECORD: "the runner of record is not named",
    f"https://{RUNNER_OF_RECORD}/-/pipelines": "the shareable pipeline URL is gone",
    "Stop usage": "the GitHub Actions billing fact (the budget is $0, 'Stop usage')",
    "$0": "the $0 Actions budget figure",
    "KI-013": "the known issue this item answers",
    "merge precondition": "the green run is not stated to be a merge precondition",
}
for _gate in REQUIRED_GATES:
    DOC_MARKERS[_gate] = f"the `{_gate}` gate is no longer named"

failures: list[str] = []


# ── loading ──────────────────────────────────────────────────────────────────


def _load(path: pathlib.Path) -> dict | None:
    if not path.exists():
        failures.append(f"{path.relative_to(ROOT).as_posix()} is missing")
        return None
    try:
        loaded = yaml.safe_load(path.read_text())
    except yaml.YAMLError as exc:
        failures.append(f"{path.relative_to(ROOT).as_posix()} is not valid YAML: {exc}")
        return None
    if not isinstance(loaded, dict):
        failures.append(
            f"{path.relative_to(ROOT).as_posix()} does not parse to a mapping"
        )
        return None
    return loaded


# ── job names and their commands ─────────────────────────────────────────────


def _github_jobs(workflow: dict) -> dict:
    jobs = workflow.get("jobs") or {}
    return {name: job for name, job in jobs.items() if not str(name).startswith(".")}


def _gitlab_jobs(ci: dict) -> dict:
    return {
        name: job
        for name, job in ci.items()
        if not str(name).startswith(".")
        and name not in GITLAB_KEYWORDS
        and isinstance(job, dict)
    }


def _github_commands(job: dict) -> list[str]:
    return [
        step["run"]
        for step in job.get("steps", [])
        if isinstance(step, dict) and isinstance(step.get("run"), str)
    ]


def _gitlab_commands(job: dict) -> list[str]:
    script = job.get("script", [])
    if isinstance(script, str):
        script = [script]
    return [
        item if isinstance(item, str) else " ".join(str(part) for part in item)
        for item in script
    ]


def _flat(line: str) -> str:
    return " ".join(line.replace("\\\n", " ").split())


def _tokens(line: str) -> list[str]:
    return _flat(line).split()


def _find(lines: list[str], needle: str) -> str | None:
    """The first command containing ``needle``, flattened. ``None`` if absent."""
    for line in lines:
        if needle in _flat(line):
            return _flat(line)
    return None


# ── 3. each gate means the same thing on both runners ────────────────────────


def _check_ruff_format(commands: dict[str, list[str]]) -> list[str]:
    problems: list[str] = []
    for runner, lines in commands.items():
        command = _find(lines, "ruff format")
        if command is None:
            problems.append(f"{runner}: no `ruff format` command in the gate at all")
        elif "--check" not in command.split():
            problems.append(
                f"{runner}: the format gate would rewrite files instead of "
                f"checking them — `{command}` is missing --check"
            )
    return problems


def _check_ruff_check(commands: dict[str, list[str]]) -> list[str]:
    problems: list[str] = []
    for runner, lines in commands.items():
        command = _find(lines, "ruff check")
        if command is None:
            problems.append(f"{runner}: no `ruff check` command in the gate at all")
            continue
        tokens = set(command.split())
        if "--fix" in tokens or "--diff" in tokens:
            problems.append(
                f"{runner}: the lint gate rewrites or diffs instead of checking — "
                f"`{command}`"
            )
    return problems


def _unit_gate(lines: list[str]) -> str | None:
    """The pytest command that is *not* the browser suite."""
    for line in lines:
        tokens = _tokens(line)
        if "pytest" in tokens and "tests/e2e" not in tokens:
            return _flat(line)
    return None


def _e2e_gate(lines: list[str]) -> str | None:
    for line in lines:
        tokens = _tokens(line)
        if "pytest" in tokens and "tests/e2e" in tokens:
            return _flat(line)
    return None


def _coverage_floor(command: str) -> int | None:
    match = re.search(r"--cov-fail-under[= ](\d+)", command)
    return int(match.group(1)) if match else None


def _check_pytest(commands: dict[str, list[str]]) -> list[str]:
    problems: list[str] = []
    floors: dict[str, int | None] = {}
    for runner, lines in commands.items():
        command = _unit_gate(lines)
        if command is None:
            problems.append(f"{runner}: the unit gate runs no pytest command")
            continue
        tokens = set(command.split())
        if "--ignore=tests/e2e" not in tokens:
            problems.append(
                f"{runner}: the unit gate does not exclude the browser suite — "
                f"`{command}` (KI-013: 44 e2e tests collected in the unit job)"
            )
        if not any(token.startswith("--cov=") for token in tokens):
            problems.append(
                f"{runner}: the unit gate measures no coverage — `{command}`"
            )
        floors[runner] = _coverage_floor(command)
        if floors[runner] is None:
            problems.append(
                f"{runner}: the unit gate carries no --cov-fail-under floor"
            )
    if len({floor for floor in floors.values() if floor is not None}) > 1:
        problems.append(
            "the coverage floor differs between the runners: "
            + ", ".join(f"{runner}={floor}" for runner, floor in floors.items())
        )
    return problems


def _check_e2e(commands: dict[str, list[str]]) -> list[str]:
    problems: list[str] = []
    for runner, lines in commands.items():
        command = _e2e_gate(lines)
        if command is None:
            problems.append(f"{runner}: the e2e gate never runs `tests/e2e`")
        install = _find(lines, "playwright")
        if install is None or "chromium" not in install.split():
            problems.append(
                f"{runner}: the e2e gate does not install chromium, so its "
                "browser tests would skip instead of run"
            )
    return problems


def _uv_sync_extras(lines: list[str]) -> tuple[set[str], bool]:
    extras: set[str] = set()
    all_extras = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        tokens = _tokens(stripped)
        if "uv" not in tokens or "sync" not in tokens:
            continue
        if "--all-extras" in tokens:
            all_extras = True
        for index, token in enumerate(tokens):
            if token == "--extra" and index + 1 < len(tokens):
                extras.add(tokens[index + 1])
            elif token.startswith("--extra="):
                extras.add(token.split("=", 1)[1])
    return extras, all_extras


def _check_extras(texts: dict[str, str]) -> list[str]:
    problems: list[str] = []
    extras: dict[str, set[str]] = {}
    for runner, text in texts.items():
        found, all_extras = _uv_sync_extras(text.splitlines())
        extras[runner] = found
        if all_extras:
            problems.append(
                f"{runner}: `uv sync --all-extras` drags the sentence-transformers "
                "extra and its CUDA torch stack into every job (KI-013)"
            )
        if not found:
            problems.append(f"{runner}: no `uv sync --extra …` call found at all")
    if len(set(map(frozenset, extras.values()))) > 1:
        problems.append(
            "the runners install different extras — "
            + ", ".join(
                f"{runner}={sorted(sorted_)}" for runner, sorted_ in extras.items()
            )
        )
    return problems


# ── 4b. the checkout the gates need ──────────────────────────────────────────


def _check_history_checkout(
    gitlab: dict, github_jobs: dict, gitlab_jobs: dict
) -> list[str]:
    """The unit gate reads the repository's history, on both runners.

    ``tests/test_changelog.py`` resolves every commit the changelog cites and
    ``scripts/image_scan.py`` walks the history for secrets, so a shallow clone
    turns those suites red for a defect that is not in the code.  Measured on
    GitLab pipeline `2889074372`, which cloned at the GitLab default depth of 50:
    ``cited commits that do not exist`` and the scan's ``secrets`` step failed for
    exactly that reason.  A gate whose checkout cannot answer its question is not
    a gate, so the depth is part of the contract.
    """
    problems: list[str] = []
    gitlab_depth = str((gitlab.get("variables") or {}).get("GIT_DEPTH", ""))
    for gate in HISTORY_GATES:
        job_variables = (gitlab_jobs.get(gate) or {}).get("variables") or {}
        depth = str(job_variables.get("GIT_DEPTH", "")) or gitlab_depth
        if depth != "0":
            problems.append(
                f"GitLab CI: the `{gate}` job checks out shallow "
                f"(GIT_DEPTH={depth or 'unset — GitLab clones 50 commits by default'}) "
                "but the suite reads the repository's history"
            )
        steps = (github_jobs.get(gate) or {}).get("steps") or []
        full = any(
            isinstance(step, dict)
            and isinstance(step.get("with"), dict)
            and str(step["with"].get("fetch-depth", "")) == "0"
            for step in steps
        )
        if not full:
            problems.append(
                f"GitHub Actions: the `{gate}` job checks out shallow (no "
                "`fetch-depth: 0`) but the suite reads the repository's history"
            )
    return problems


# ── 5. the local mirror ──────────────────────────────────────────────────────


def _check_local_mirror() -> list[str]:
    if not LOCAL_MIRROR.exists():
        return ["scripts/ci.sh (the local mirror) is missing"]
    text = LOCAL_MIRROR.read_text()
    problems: list[str] = []
    for needle, why in (
        ("ruff format --check", "the format gate (check, not rewrite)"),
        ("ruff check", "the lint gate"),
        ("scripts/offline_suite_budget.py", "the unit gate (the suite-budget harness)"),
        ("tests/e2e", "the e2e gate"),
    ):
        if needle not in text:
            problems.append(f"scripts/ci.sh no longer runs {why} — `{needle}` is gone")
    for line in text.splitlines():
        if _flat(line).startswith("run uv run ruff") and "--fix" in line:
            problems.append(
                f"scripts/ci.sh's lint step rewrites instead of checking — `{_flat(line)}`"
            )
    return problems


# ── 6. the documented fallback ───────────────────────────────────────────────


def _check_documentation() -> list[str]:
    if not DOC.exists():
        return ["docs/ci.md (the documented fallback) is missing"]
    text = DOC.read_text()
    problems = [
        f"docs/ci.md no longer states {why}"
        for marker, why in DOC_MARKERS.items()
        if marker not in text
    ]
    if not MR_TEMPLATES.is_dir() or not list(MR_TEMPLATES.glob("*.md")):
        problems.append(
            ".gitlab/merge_request_templates/ carries no template, so the green-run "
            "precondition is not put in front of a reviewer at merge time"
        )
    return problems


# ── run ──────────────────────────────────────────────────────────────────────

workflow = _load(GITHUB_DEFINITION)
gitlab = _load(GITLAB_DEFINITION)

github_jobs = _github_jobs(workflow) if workflow else {}
gitlab_jobs = _gitlab_jobs(gitlab) if gitlab else {}

print(f"CI gate contract — runner of record: {RUNNER_OF_RECORD}")
print(
    f"  jobs declared: GitHub Actions {len(github_jobs)}, GitLab CI {len(gitlab_jobs)}"
)

# 2. the four named gates exist on both runners
for gate in REQUIRED_GATES:
    for label, jobs in (("GitHub Actions", github_jobs), ("GitLab CI", gitlab_jobs)):
        if gate not in jobs:
            failures.append(f"{label} does not declare the `{gate}` gate")

# 4. one-runner jobs must be declared
for name in sorted(set(github_jobs) - set(gitlab_jobs)):
    if name not in GITHUB_ONLY:
        failures.append(
            f"`{name}` runs on GitHub Actions but not on GitLab CI and is not a "
            "declared divergence — either port it or declare it in GITHUB_ONLY"
        )
for name in sorted(set(gitlab_jobs) - set(github_jobs)):
    if name not in GITLAB_ONLY:
        failures.append(
            f"`{name}` runs on GitLab CI but not on GitHub Actions and is not a "
            "declared divergence — either port it or declare it in GITLAB_ONLY"
        )

# 3. the gate commands, gate by gate
gate_commands: dict[str, dict[str, list[str]]] = {
    gate: {
        "GitHub Actions": _github_commands(github_jobs.get(gate, {})),
        "GitLab CI": _gitlab_commands(gitlab_jobs.get(gate, {})),
    }
    for gate in REQUIRED_GATES
}
for gate, check in (
    ("ruff-format", _check_ruff_format),
    ("ruff-check", _check_ruff_check),
    ("pytest", _check_pytest),
    ("e2e", _check_e2e),
):
    problems = check(gate_commands[gate])
    failures.extend(problems)
    if problems:
        print(f"  {gate}: FAILED ({len(problems)} problem(s) — see RESULT below)")
        continue
    summary = []
    for runner, lines in gate_commands[gate].items():
        command = _unit_gate(lines) or _e2e_gate(lines) or lines[-1] if lines else "—"
        summary.append(f"{runner}: `{command}`")
    print(f"  {gate}: " + " | ".join(summary))

if workflow is not None and gitlab is not None:
    failures.extend(
        _check_extras(
            {
                "GitHub Actions": GITHUB_DEFINITION.read_text(),
                "GitLab CI": GITLAB_DEFINITION.read_text(),
            }
        )
    )
    failures.extend(_check_history_checkout(gitlab, github_jobs, gitlab_jobs))

failures.extend(_check_local_mirror())
failures.extend(_check_documentation())

if GITHUB_ONLY or GITLAB_ONLY:
    declared = ", ".join(sorted(set(GITHUB_ONLY) | set(GITLAB_ONLY)) or [])
    print(f"  declared divergences: {declared}")

print()
if failures:
    print(f"RESULT: FAIL — {len(failures)} problem(s)")
    for problem in failures:
        print(f"  - {problem}")
    sys.exit(1)
print("RESULT: PASS")
sys.exit(0)
