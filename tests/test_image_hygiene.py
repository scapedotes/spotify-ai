"""Image hygiene — the pins, the secrets, and the scan that runs (roadmap I-6).

Three halves:

1. ``scripts/check_image_hygiene.py`` is the repository artefact.  This module
   runs it against the real tree (it must report ``RESULT: PASS``) and against
   throwaway fixture trees to prove it actually *fails* on each defect class the
   item names: an unpinned ``FROM``, an unpinned service image, a root user, a
   credential in a file a Dockerfile copies, and a build context that could carry
   ``.env``.
2. ``scripts/image_scan.py`` is the scan the harness runs.  Its policy functions
   are exercised directly on synthetic trivy reports — the candidates are
   counted, the gate is narrow (a *fixable* CRITICAL in a *shipped* image) — and
   the whole runner is pointed at a fixture tree with a planted credential, which
   is how the gate is proved to fail rather than to always say PASS.  Trivy's own
   secret rules only cover a handful of vendor formats (measured: a GitHub PAT is
   caught, an Appwrite key is not), so the static checker carries the patterns
   this project's credentials actually have.
3. The wiring: ``scripts/ci.sh`` runs the scan as a step, and the workflow runs
   the same script as a job — with the full git history, because the scan's
   ``history`` step is a question about history.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CHECKER = ROOT / "scripts" / "check_image_hygiene.py"
SCANNER = ROOT / "scripts" / "image_scan.py"
CI_SH = ROOT / "scripts" / "ci.sh"
WORKFLOW = ROOT / ".github" / "workflows" / "tests.yml"

#: A syntactically valid digest for fixtures (contents are never pulled).
DIGEST = "a" * 64
PINNED_PY = f"python:3.14-slim-bookworm@sha256:{DIGEST}"
PINNED_PG = f"pgvector/pgvector:pg17@sha256:{DIGEST}"

_CLEAN_DOCKERFILE = f"""\
FROM {PINNED_PY}

COPY src/ ./src/

USER app
"""

_CLEAN_COMPOSE = f"""\
services:
  db:
    image: {PINNED_PG}
"""

_CLEAN_WORKFLOW = f"""\
jobs:
  pytest:
    services:
      postgres:
        image: pgvector/pgvector:pg16@sha256:{DIGEST}
"""

_CLEAN_DOCKERIGNORE = ".env\n.git\n"

#: The shape of a real credential, in a file the Dockerfile copies into the image.
_PLANTED_APPWRITE_KEY = "standard_" + "2f8a9c1b4d7e6f3a0b5c8d9e2f4a6b7c"


def _load_scanner():
    """Import ``scripts/image_scan.py`` by path (it is not a package module)."""
    spec = importlib.util.spec_from_file_location("image_scan", SCANNER)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_fixture(
    root: Path,
    *,
    dockerfile: str = _CLEAN_DOCKERFILE,
    compose: str | None = _CLEAN_COMPOSE,
    workflow: str | None = _CLEAN_WORKFLOW,
    dockerignore: str | None = _CLEAN_DOCKERIGNORE,
    build_local: str | None = None,
    src_files: dict[str, str] | None = None,
) -> None:
    """A minimal but complete tree: a Dockerfile, its COPY sources, and a context."""
    (root / "src").mkdir(parents=True, exist_ok=True)
    (root / "Dockerfile").write_text(dockerfile)
    for name, text in (src_files or {"app.py": "print('ok')\n"}).items():
        (root / "src" / name).write_text(text)
    if compose is not None:
        (root / "docker-compose.yml").write_text(compose)
    if workflow is not None:
        (root / ".github" / "workflows").mkdir(parents=True, exist_ok=True)
        (root / ".github" / "workflows" / "tests.yml").write_text(workflow)
    if dockerignore is not None:
        (root / ".dockerignore").write_text(dockerignore)
    if build_local is not None:
        (root / "deploy" / "gcp").mkdir(parents=True, exist_ok=True)
        (root / "deploy" / "gcp" / "build-local.sh").write_text(build_local)


def _run_checker(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CHECKER), "--root", str(root), *args],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        check=False,
    )


def _run_scanner(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCANNER), *args],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        check=False,
    )


class TestCheckerArtifact:
    def test_it_reports_pass_from_this_checkout(self) -> None:
        done = _run_checker(ROOT)
        assert done.returncode == 0, done.stdout + done.stderr
        assert "RESULT: PASS" in done.stdout

    def test_the_real_tree_pins_both_base_images_by_digest(self) -> None:
        done = _run_checker(ROOT, "--print-image-refs")
        assert done.returncode == 0, done.stderr
        refs = [line.split("\t", 1) for line in done.stdout.strip().splitlines()]
        assert refs, "no FROM references were reported"
        for role, ref in refs:
            assert role in {"final", "builder"}, role
            assert "@sha256:" in ref, f"{ref} is not pinned"
        assert any(role == "final" for role, _ in refs), refs
        assert any(role == "builder" for role, _ in refs), refs

    def test_it_passes_on_a_clean_fixture_tree(self, tmp_path: Path) -> None:
        _write_fixture(tmp_path)
        done = _run_checker(tmp_path)
        assert done.returncode == 0, done.stdout
        assert "RESULT: PASS" in done.stdout

    def test_it_fails_on_an_unpinned_base_image(self, tmp_path: Path) -> None:
        _write_fixture(
            tmp_path,
            dockerfile=_CLEAN_DOCKERFILE.replace(
                f"FROM {PINNED_PY}", "FROM python:3.14-slim-bookworm"
            ),
        )
        done = _run_checker(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "RESULT: FAIL" in done.stdout
        assert "not digest-pinned" in done.stdout
        assert "python:3.14-slim-bookworm" in done.stdout

    def test_it_fails_when_the_image_runs_as_root(self, tmp_path: Path) -> None:
        _write_fixture(tmp_path, dockerfile=_CLEAN_DOCKERFILE.replace("USER app\n", ""))
        done = _run_checker(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "no USER line" in done.stdout
        assert "DS-0002" in done.stdout

    def test_it_fails_on_a_credential_in_a_copied_file(self, tmp_path: Path) -> None:
        _write_fixture(
            tmp_path,
            src_files={"leak.py": f'KEY = "{_PLANTED_APPWRITE_KEY}"\n'},
        )
        done = _run_checker(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "appwrite-api-key" in done.stdout
        assert "copied into the image" in done.stdout
        # The finding names the credential's shape, never the credential.
        assert _PLANTED_APPWRITE_KEY not in done.stdout

    def test_it_fails_on_a_credential_in_an_env_line(self, tmp_path: Path) -> None:
        _write_fixture(
            tmp_path,
            dockerfile=_CLEAN_DOCKERFILE.replace(
                "USER app",
                f'ENV APPWRITE_API_KEY="{_PLANTED_APPWRITE_KEY}"\n\nUSER app',
            ),
        )
        done = _run_checker(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "ENV/ARG line" in done.stdout

    def test_it_fails_when_dockerignore_does_not_exclude_env(
        self, tmp_path: Path
    ) -> None:
        _write_fixture(tmp_path, dockerignore=".git\n")
        done = _run_checker(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "does not exclude .env" in done.stdout

    def test_it_fails_when_dockerignore_is_missing(self, tmp_path: Path) -> None:
        _write_fixture(tmp_path, dockerignore=None)
        done = _run_checker(tmp_path)
        assert done.returncode == 1, done.stdout
        assert ".dockerignore is missing" in done.stdout

    def test_it_fails_when_the_streamed_context_could_carry_env(
        self, tmp_path: Path
    ) -> None:
        _write_fixture(
            tmp_path,
            build_local="tar -C . --exclude=./.git -cf - . | docker build -\n",
        )
        done = _run_checker(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "bypasses .dockerignore" in done.stdout

    def test_it_accepts_a_streamed_context_that_excludes_env(
        self, tmp_path: Path
    ) -> None:
        _write_fixture(
            tmp_path,
            build_local="tar -C . --exclude=./.env -cf - . | docker build -\n",
        )
        done = _run_checker(tmp_path)
        assert done.returncode == 0, done.stdout

    def test_it_fails_on_an_unpinned_compose_image(self, tmp_path: Path) -> None:
        _write_fixture(
            tmp_path,
            compose="services:\n  db:\n    image: pgvector/pgvector:pg17\n",
        )
        done = _run_checker(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "service image is not digest-pinned" in done.stdout
        assert "docker-compose.yml" in done.stdout

    def test_it_fails_on_an_unpinned_workflow_service_image(
        self, tmp_path: Path
    ) -> None:
        _write_fixture(
            tmp_path,
            workflow="jobs:\n  t:\n    services:\n      p:\n        image: postgres:16\n",
        )
        done = _run_checker(tmp_path)
        assert done.returncode == 1, done.stdout
        assert "tests.yml" in done.stdout
        assert "postgres:16" in done.stdout

    def test_a_run_block_cannot_masquerade_as_a_from(self, tmp_path: Path) -> None:
        """The checker reads logical lines: a python import inside RUN is not a FROM."""
        _write_fixture(
            tmp_path,
            dockerfile=_CLEAN_DOCKERFILE.replace(
                "COPY src/ ./src/",
                'RUN python -c "\\\nfrom fastembed import TextEmbedding; \\\n'
                'print(TextEmbedding)"',
            ),
        )
        done = _run_checker(tmp_path)
        assert done.returncode == 0, done.stdout
        assert "fastembed" not in done.stdout


class TestScanPolicy:
    """The gate itself, on synthetic trivy reports."""

    def _image_report(self, *vulns: dict) -> dict:
        return {
            "Results": [{"Target": "img (debian 12)", "Vulnerabilities": list(vulns)}]
        }

    def test_a_fixable_critical_gates(self) -> None:
        scanner = _load_scanner()
        counts, fixable = scanner.summarise_vulnerabilities(
            self._image_report(
                {
                    "VulnerabilityID": "CVE-2026-1",
                    "PkgName": "openssl",
                    "InstalledVersion": "3.0.1",
                    "FixedVersion": "3.0.2",
                    "Severity": "CRITICAL",
                }
            )
        )
        assert counts == {"CRITICAL": 1}
        assert len(fixable) == 1 and "CVE-2026-1" in fixable[0]

    def test_an_unfixed_critical_is_reported_but_does_not_gate(self) -> None:
        scanner = _load_scanner()
        counts, fixable = scanner.summarise_vulnerabilities(
            self._image_report(
                {
                    "VulnerabilityID": "CVE-2026-2",
                    "PkgName": "zlib1g",
                    "InstalledVersion": "1.2.13",
                    "FixedVersion": "",
                    "Severity": "CRITICAL",
                }
            )
        )
        assert counts == {"CRITICAL": 1}
        assert fixable == []

    def test_a_fixable_high_does_not_gate(self) -> None:
        scanner = _load_scanner()
        counts, fixable = scanner.summarise_vulnerabilities(
            self._image_report(
                {
                    "VulnerabilityID": "CVE-2026-3",
                    "PkgName": "perl-base",
                    "InstalledVersion": "5.36",
                    "FixedVersion": "5.37",
                    "Severity": "HIGH",
                }
            )
        )
        assert counts == {"HIGH": 1}
        assert fixable == []

    def test_a_clean_report_yields_nothing(self) -> None:
        scanner = _load_scanner()
        counts, fixable = scanner.summarise_vulnerabilities({"Results": []})
        assert (counts, fixable) == ({}, [])

    def test_only_shipped_stages_gate(self) -> None:
        scanner = _load_scanner()
        assert scanner.GATED_ROLES == {"final"}

    def test_config_findings_at_high_or_critical_are_kept(self) -> None:
        scanner = _load_scanner()
        report = {
            "Results": [
                {
                    "Target": "Dockerfile",
                    "Misconfigurations": [
                        {"ID": "DS-0002", "Title": "root user", "Severity": "HIGH"},
                        {"ID": "DS-0001", "Title": "no tag", "Severity": "LOW"},
                    ],
                }
            ]
        }
        findings = scanner.summarise_config(report)
        assert len(findings) == 1 and "DS-0002" in findings[0]

    def test_secret_findings_name_the_rule_but_not_the_secret(self) -> None:
        scanner = _load_scanner()
        report = {
            "Results": [
                {
                    "Target": "leak.py",
                    "Secrets": [
                        {
                            "RuleID": "github-pat",
                            "Title": "GitHub Personal Access Token",
                            "StartLine": 1,
                        }
                    ],
                }
            ]
        }
        findings = scanner.summarise_secrets(report)
        assert len(findings) == 1
        assert "github-pat" in findings[0] and "leak.py:1" in findings[0]


class TestScanRunner:
    def _trivy(self) -> str | None:
        return shutil.which("trivy")

    def test_it_passes_on_the_real_tree(self, tmp_path: Path) -> None:
        """The scan as the harness runs it, minus the minutes an image scan costs."""
        done = _run_scanner(
            "--only",
            "static,secrets,config",
            "--report-dir",
            str(tmp_path / "report"),
        )
        assert done.returncode == 0, done.stdout + done.stderr
        assert "RESULT: PASS" in done.stdout
        assert "0 secret finding(s)" in done.stdout, done.stdout
        assert (tmp_path / "report" / "summary.json").is_file()

    def test_it_fails_the_static_step_on_an_unpinned_fixture(
        self, tmp_path: Path
    ) -> None:
        _write_fixture(
            tmp_path,
            dockerfile=_CLEAN_DOCKERFILE.replace(
                f"FROM {PINNED_PY}", "FROM python:3.14-slim-bookworm"
            ),
        )
        done = _run_scanner(
            "--only", "static", "--root", str(tmp_path), "--report-dir", str(tmp_path)
        )
        assert done.returncode == 1, done.stdout
        assert "RESULT: FAIL" in done.stdout

    def test_a_planted_credential_fails_the_secrets_step(self, tmp_path: Path) -> None:
        """The gate is not vacuous: a real-shaped secret in a fixture fails the scan."""
        if not self._trivy():
            pytest.skip("trivy is not installed on this machine")
        _write_fixture(tmp_path)
        (tmp_path / "src" / "leak.py").write_text(
            "TOKEN = 'ghp_" + "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789'\n"
        )
        done = _run_scanner(
            "--only",
            "secrets",
            "--root",
            str(tmp_path),
            "--report-dir",
            str(tmp_path / "report"),
        )
        if "skip" in done.stdout and "secrets" in done.stdout and done.returncode == 0:
            pytest.skip(f"the secrets step could not run here: {done.stdout.strip()}")
        assert done.returncode == 1, done.stdout
        assert "secret finding(s)" in done.stdout
        assert "leak.py" in done.stdout
        # The report names the rule and the line, never the token itself.
        assert "ghp_" not in (tmp_path / "report" / "summary.json").read_text()

    def test_a_missing_trivy_skips_by_default_and_fails_under_strict(
        self, tmp_path: Path
    ) -> None:
        lenient = _run_scanner(
            "--only",
            "secrets",
            "--root",
            str(tmp_path),
            "--report-dir",
            str(tmp_path),
            "--trivy",
            "/nonexistent/trivy",
        )
        assert lenient.returncode == 0, lenient.stdout
        assert "[skip] secrets:" in lenient.stdout
        assert "is not an executable file" in lenient.stdout
        assert "RESULT: PASS" in lenient.stdout

        strict = _run_scanner(
            "--only",
            "secrets",
            "--root",
            str(tmp_path),
            "--report-dir",
            str(tmp_path),
            "--trivy",
            "/nonexistent/trivy",
            "--strict",
        )
        assert strict.returncode == 1, strict.stdout
        assert "could not run" in strict.stdout

    def test_the_report_records_the_policy_that_was_applied(
        self, tmp_path: Path
    ) -> None:
        done = _run_scanner(
            "--only", "static", "--report-dir", str(tmp_path / "report")
        )
        assert done.returncode == 0, done.stdout
        report = json.loads((tmp_path / "report" / "summary.json").read_text())
        assert "CRITICAL with a fixed version" in report["policy"]["vulnerabilities"]
        assert report["steps"]["static"]["exit_code"] == 0


class TestDockerfileBuildOrder:
    """The ordering that made the root `Dockerfile` unbuildable."""

    @pytest.mark.parametrize("dockerfile", ["Dockerfile", "deploy/gcp/Dockerfile"])
    def test_src_is_copied_before_uv_sync(self, dockerfile: str) -> None:
        # Instruction lines only: two comments in these files mention `uv sync`,
        # and the first of them sits above the COPY it is explaining.
        instructions = [
            line.strip()
            for line in (ROOT / dockerfile).read_text().splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        copy_at = next(
            (i for i, line in enumerate(instructions) if line.startswith("COPY src/")),
            None,
        )
        sync_at = next(
            (
                i
                for i, line in enumerate(instructions)
                if line.startswith("RUN uv sync")
            ),
            None,
        )
        assert copy_at is not None, f"{dockerfile}: no `COPY src/` instruction"
        assert sync_at is not None, f"{dockerfile}: no `RUN uv sync` instruction"
        assert copy_at < sync_at, (
            f"{dockerfile}: `uv sync` runs before `src/` is copied — pyproject "
            "installs this project editable with egg_base=src, so the build dies "
            "with 'src' does not exist or is not a directory"
        )


class TestHarnessWiring:
    """A scan nobody runs is what this item exists to stop."""

    def test_ci_sh_lists_and_runs_the_scan_step(self) -> None:
        text = CI_SH.read_text()
        assert "STEPS=(format check ty pytest e2e scan)" in text
        assert "scripts/image_scan.py" in text
        assert "should_run scan" in text

    def test_the_workflow_runs_the_same_script(self) -> None:
        text = WORKFLOW.read_text()
        assert "image-hygiene:" in text
        assert "scripts/image_scan.py" in text

    def test_the_workflow_fetches_the_history_the_scan_asks_about(self) -> None:
        text = WORKFLOW.read_text()
        job = text.split("image-hygiene:", 1)[1]
        assert "fetch-depth: 0" in job
        assert 'CI: "true"' in job

    def test_the_workflow_pins_the_scanner_it_installs(self) -> None:
        job = WORKFLOW.read_text().split("image-hygiene:", 1)[1]
        assert "aquasecurity/trivy/main/contrib/install.sh" in job
        assert "v0.73.0" in job

    def test_every_service_image_in_the_workflow_is_pinned(self) -> None:
        refs = [
            line.split("image:", 1)[1].strip()
            for line in WORKFLOW.read_text().splitlines()
            if line.strip().startswith("image:")
        ]
        assert refs, "the workflow declares no service images"
        for ref in refs:
            assert "@sha256:" in ref, ref

    def test_the_scan_report_directory_is_gitignored(self) -> None:
        assert ".image-scan/" in (ROOT / ".gitignore").read_text()
