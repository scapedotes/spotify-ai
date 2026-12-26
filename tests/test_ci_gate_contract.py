"""The CI gate contract — the four gates run on both runners, or this fails.

Roadmap item **I-1** (`KI-013`). GitHub Actions is this repository's original CI
home, but the account's Actions budget is $0 with *Stop usage* enabled, so every
run is refused before its first step. The same four gates now run on GitLab CI,
which is the runner of record, and ``scripts/ci.sh`` mirrors them locally.

Two halves, in the shape the repository uses for its other artefacts:

1. ``scripts/ci_gate_contract.py`` is the repository artefact. This module runs it
   against the real tree (it must report ``RESULT: PASS``) and against throwaway
   fixture trees to prove it actually *fails* on each divergence class the item
   names: a gate declared on one runner and not the other, a gate whose command
   means something different on the two runners, an extra job that is not a
   declared divergence, a local mirror that drifted, or a fallback document that
   stopped naming the runner of record.

2. :data:`REQUIRED_GATES` is restated here so the test fails loudly if the item's
   four gates are renamed in the contract script without this test noticing.
"""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "ci_gate_contract.py"

#: The four gates ROADMAP.md's **I-1** row names.
REQUIRED_GATES = ("ruff-format", "ruff-check", "pytest", "e2e")

#: The shareable URL the acceptance criterion allows in place of a green run.
RUNNER_OF_RECORD = "gitlab.com/spotrecaps-group/spotify-ai"


# ── clean fixtures: the shape a correct tree has ─────────────────────────────

_CLEAN_GITHUB = """\
name: tests
on: [push]
jobs:
  ruff-format:
    steps:
      - run: uv sync --extra aws --extra ai
      - run: uv run ruff format --check
  ruff-check:
    steps:
      - run: uv sync --extra aws --extra ai
      - run: uv run ruff check
  pytest:
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
      - run: uv sync --extra aws --extra ai
      - run: uv run pytest -q --tb=short --ignore=tests/e2e --cov=spotify_ai --cov-fail-under=65
  e2e:
    steps:
      - run: uv sync --extra aws --extra ai
      - run: uv run playwright install --with-deps chromium
      - run: uv run pytest -q --tb=short tests/e2e
  image-hygiene:
    steps:
      - run: python3 scripts/image_scan.py
"""

_CLEAN_GITLAB = """\
stages: [lint, test]
variables:
  CI: "true"
  GIT_DEPTH: "0"
.setup:
  before_script:
    - uv sync --extra aws --extra ai
ruff-format:
  script:
    - uv run ruff format --check
ruff-check:
  script:
    - uv run ruff check
pytest:
  script:
    - uv run pytest -q --tb=short --ignore=tests/e2e --cov=spotify_ai --cov-fail-under=65
e2e:
  script:
    - uv run playwright install --with-deps chromium
    - uv run pytest -q --tb=short tests/e2e
"""

_CLEAN_CI_SH = """\
#!/usr/bin/env bash
set -euo pipefail
run uv run ruff format --check
run uv run ruff check
run uv run python scripts/offline_suite_budget.py --budget 300 --cov-target 65
run uv run pytest -q --tb=short tests/e2e
"""

_CLEAN_DOC = f"""\
# CI

The runner of record is {RUNNER_OF_RECORD}.
Pipelines: https://{RUNNER_OF_RECORD}/-/pipelines
The account's Actions budget is $0 with "Stop usage" enabled (KI-013).
A green run is a merge precondition.
The gates are ruff-format, ruff-check, pytest and e2e.
"""

_CLEAN_TEMPLATE = "# Merge request\n\n- [ ] green pipeline\n"


def _write_tree(
    root: Path,
    *,
    github: str | None = _CLEAN_GITHUB,
    gitlab: str | None = _CLEAN_GITLAB,
    ci_sh: str | None = _CLEAN_CI_SH,
    doc: str | None = _CLEAN_DOC,
    template: bool = True,
) -> None:
    """Write a fixture tree, every piece clean unless overridden."""
    if github is not None:
        (root / ".github" / "workflows").mkdir(parents=True, exist_ok=True)
        (root / ".github" / "workflows" / "tests.yml").write_text(github)
    if gitlab is not None:
        (root / ".gitlab-ci.yml").write_text(gitlab)
    if ci_sh is not None:
        (root / "scripts").mkdir(parents=True, exist_ok=True)
        (root / "scripts" / "ci.sh").write_text(ci_sh)
    if doc is not None:
        (root / "docs").mkdir(parents=True, exist_ok=True)
        (root / "docs" / "ci.md").write_text(doc)
    if template:
        (root / ".gitlab" / "merge_request_templates").mkdir(
            parents=True, exist_ok=True
        )
        (root / ".gitlab" / "merge_request_templates" / "default.md").write_text(
            _CLEAN_TEMPLATE
        )


def _run(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(root)],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        check=False,
    )


def _replace(text: str, old: str, new: str) -> str:
    assert old in text, f"fixture no longer contains {old!r}"
    return text.replace(old, new, 1)


# ── 1. the artefact, run against the real tree and proved to bite ────────────


class TestCIGateContractArtifact:
    def test_it_reports_pass_from_this_checkout(self) -> None:
        done = _run(ROOT)
        assert done.returncode == 0, done.stdout + done.stderr
        assert "RESULT: PASS" in done.stdout
        assert RUNNER_OF_RECORD in done.stdout

    def test_it_passes_on_a_clean_fixture_tree(self, tmp_path: Path) -> None:
        """The positive control: a tree that agrees with itself passes."""
        _write_tree(tmp_path)
        done = _run(tmp_path)
        assert done.returncode == 0, done.stdout + done.stderr
        assert "RESULT: PASS" in done.stdout

    def test_the_real_tree_declares_the_four_named_gates_on_both_runners(self) -> None:
        """Read the real definitions: the item's four gates, both sides."""
        import yaml

        github = yaml.safe_load(
            (ROOT / ".github" / "workflows" / "tests.yml").read_text()
        )["jobs"]
        gitlab = yaml.safe_load((ROOT / ".gitlab-ci.yml").read_text())
        for gate in REQUIRED_GATES:
            assert gate in github, f"GitHub Actions is missing the {gate} gate"
            assert gate in gitlab, f"GitLab CI is missing the {gate} gate"

    def test_it_fails_when_gitlab_does_not_declare_a_gate(self, tmp_path: Path) -> None:
        _write_tree(
            tmp_path,
            gitlab=_replace(
                _CLEAN_GITLAB,
                "pytest:\n  script:\n    - uv run pytest -q --tb=short "
                "--ignore=tests/e2e --cov=spotify_ai --cov-fail-under=65\n",
                "",
            ),
        )
        done = _run(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "GitLab CI does not declare the `pytest` gate" in done.stdout

    def test_it_fails_when_github_does_not_declare_a_gate(self, tmp_path: Path) -> None:
        _write_tree(
            tmp_path,
            github=_replace(
                _CLEAN_GITHUB,
                "  e2e:\n    steps:\n      - run: uv sync --extra aws --extra ai\n"
                "      - run: uv run playwright install --with-deps chromium\n"
                "      - run: uv run pytest -q --tb=short tests/e2e\n",
                "",
            ),
        )
        done = _run(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "GitHub Actions does not declare the `e2e` gate" in done.stdout

    # ── a gate whose command means something different ───────────────────────

    def test_it_fails_when_the_format_gate_would_rewrite(self, tmp_path: Path) -> None:
        """`ruff format` without --check edits the tree; the gate must check."""
        _write_tree(
            tmp_path,
            gitlab=_replace(
                _CLEAN_GITLAB,
                "    - uv run ruff format --check",
                "    - uv run ruff format",
            ),
        )
        done = _run(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "missing --check" in done.stdout

    def test_it_fails_when_the_lint_gate_would_fix(self, tmp_path: Path) -> None:
        _write_tree(
            tmp_path,
            github=_replace(
                _CLEAN_GITHUB,
                "      - run: uv run ruff check\n",
                "      - run: uv run ruff check --fix\n",
            ),
        )
        done = _run(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "rewrites or diffs instead of checking" in done.stdout

    def test_it_fails_when_the_unit_gate_collects_the_browser_suite(
        self, tmp_path: Path
    ) -> None:
        """KI-013: 44 e2e tests in the unit job is the defect this catches."""
        _write_tree(
            tmp_path,
            gitlab=_replace(
                _CLEAN_GITLAB,
                "--ignore=tests/e2e ",
                "",
            ),
        )
        done = _run(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "does not exclude the browser suite" in done.stdout

    def test_it_fails_when_the_coverage_floor_differs(self, tmp_path: Path) -> None:
        """Publishing coverage is not gating on it: the floors must match."""
        _write_tree(
            tmp_path,
            gitlab=_replace(
                _CLEAN_GITLAB, "--cov-fail-under=65", "--cov-fail-under=60"
            ),
        )
        done = _run(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "coverage floor differs" in done.stdout

    def test_it_fails_when_the_unit_gate_has_no_floor(self, tmp_path: Path) -> None:
        _write_tree(
            tmp_path,
            gitlab=_replace(_CLEAN_GITLAB, " --cov-fail-under=65", ""),
        )
        done = _run(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "carries no --cov-fail-under floor" in done.stdout

    def test_it_fails_when_the_e2e_gate_installs_no_browser(
        self, tmp_path: Path
    ) -> None:
        """Without Chromium the browser suite skips instead of running."""
        _write_tree(
            tmp_path,
            gitlab=_replace(
                _CLEAN_GITLAB,
                "    - uv run playwright install --with-deps chromium\n",
                "",
            ),
        )
        done = _run(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "does not install chromium" in done.stdout

    def test_it_fails_when_the_runners_install_different_extras(
        self, tmp_path: Path
    ) -> None:
        """KI-013's third defect: a job that synced the wrong environment."""
        _write_tree(
            tmp_path,
            gitlab=_replace(
                _CLEAN_GITLAB,
                "- uv sync --extra aws --extra ai",
                "- uv sync --extra aws",
            ),
        )
        done = _run(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "install different extras" in done.stdout

    # ── 4b. the checkout the gates need ──────────────────────────────────────

    def test_it_fails_when_the_gitlab_checkout_is_shallow(self, tmp_path: Path) -> None:
        """Measured on pipeline 2889074372: a shallow clone reddened test_changelog.

        GitLab clones 50 commits by default; ``tests/test_changelog.py`` resolves
        commits the changelog cites from months ago, so the gate answered a
        question about the code with a fact about the clone.
        """
        _write_tree(tmp_path, gitlab=_replace(_CLEAN_GITLAB, '  GIT_DEPTH: "0"\n', ""))
        done = _run(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "checks out shallow" in done.stdout

    def test_it_fails_when_the_github_checkout_is_shallow(self, tmp_path: Path) -> None:
        _write_tree(
            tmp_path,
            github=_replace(
                _CLEAN_GITHUB,
                "      - uses: actions/checkout@v4\n        with:\n          fetch-depth: 0\n",
                "      - uses: actions/checkout@v4\n",
            ),
        )
        done = _run(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "checks out shallow" in done.stdout

    # ── 4. an undeclared extra job ───────────────────────────────────────────

    def test_it_fails_on_an_undeclared_github_only_gate(self, tmp_path: Path) -> None:
        _write_tree(
            tmp_path,
            github=_CLEAN_GITHUB
            + "  security:\n    steps:\n      - run: uv run bandit -r src\n",
        )
        done = _run(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "not a declared divergence" in done.stdout
        assert "security" in done.stdout

    def test_it_fails_on_an_undeclared_gitlab_only_gate(self, tmp_path: Path) -> None:
        _write_tree(
            tmp_path,
            gitlab=_CLEAN_GITLAB + "docs:\n  script:\n    - uv run mkdocs build\n",
        )
        done = _run(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "not a declared divergence" in done.stdout

    def test_the_declared_github_only_job_is_accepted(self, tmp_path: Path) -> None:
        """image-hygiene is GitHub-only on purpose; it must not fail the contract."""
        _write_tree(tmp_path)
        done = _run(tmp_path)
        assert done.returncode == 0, done.stdout
        assert "declared divergences: image-hygiene" in done.stdout

    # ── 5. the local mirror ──────────────────────────────────────────────────

    def test_it_fails_when_the_local_mirror_drops_a_gate(self, tmp_path: Path) -> None:
        _write_tree(
            tmp_path,
            ci_sh=_replace(_CLEAN_CI_SH, "run uv run ruff format --check\n", ""),
        )
        done = _run(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "scripts/ci.sh no longer runs" in done.stdout

    def test_it_fails_when_the_local_mirror_would_fix(self, tmp_path: Path) -> None:
        _write_tree(
            tmp_path,
            ci_sh=_replace(
                _CLEAN_CI_SH, "run uv run ruff check", "run uv run ruff check --fix"
            ),
        )
        done = _run(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "rewrites instead of checking" in done.stdout

    # ── 6. the documented fallback ───────────────────────────────────────────

    def test_it_fails_when_the_fallback_document_is_missing(
        self, tmp_path: Path
    ) -> None:
        _write_tree(tmp_path, doc=None)
        done = _run(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "docs/ci.md (the documented fallback) is missing" in done.stdout

    def test_it_fails_when_the_document_stops_naming_the_runner(
        self, tmp_path: Path
    ) -> None:
        _write_tree(
            tmp_path,
            doc=_CLEAN_DOC.replace(RUNNER_OF_RECORD, "some-other-host"),
        )
        done = _run(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "the runner of record is not named" in done.stdout

    def test_it_fails_when_the_document_drops_the_billing_fact(
        self, tmp_path: Path
    ) -> None:
        _write_tree(tmp_path, doc=_CLEAN_DOC.replace("Stop usage", "something else"))
        done = _run(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "the GitHub Actions billing fact" in done.stdout

    def test_it_fails_when_the_merge_precondition_is_not_stated(
        self, tmp_path: Path
    ) -> None:
        _write_tree(
            tmp_path,
            doc=_CLEAN_DOC.replace("merge precondition", "a nice idea"),
        )
        done = _run(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "merge precondition" in done.stdout

    def test_it_fails_when_the_merge_request_template_is_gone(
        self, tmp_path: Path
    ) -> None:
        _write_tree(tmp_path, template=False)
        done = _run(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "merge_request_templates" in done.stdout

    # ── the artefact's own boundaries ────────────────────────────────────────

    def test_a_missing_definition_is_a_failure_not_a_crash(
        self, tmp_path: Path
    ) -> None:
        _write_tree(tmp_path, gitlab=None)
        done = _run(tmp_path)
        assert done.returncode == 1, done.stdout
        assert ".gitlab-ci.yml is missing" in done.stdout

    def test_unparseable_yaml_is_a_failure_not_a_traceback(
        self, tmp_path: Path
    ) -> None:
        _write_tree(tmp_path, gitlab="ruff-format: [unclosed\n")
        done = _run(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "is not valid YAML" in done.stdout


class TestTheContractScriptIsWiredIn:
    """The artefact must be reachable the way the repository runs its others."""

    def test_the_script_exists_and_is_named_by_the_fallback_document(self) -> None:
        assert SCRIPT.exists()
        assert "scripts/ci_gate_contract.py" in (ROOT / "docs" / "ci.md").read_text()

    @pytest.mark.parametrize("gate", REQUIRED_GATES)
    def test_the_document_names_every_gate(self, gate: str) -> None:
        assert gate in (ROOT / "docs" / "ci.md").read_text()
