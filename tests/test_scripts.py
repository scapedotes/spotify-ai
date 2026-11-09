"""Automated static validation for repository shell scripts (pytest harness).

Scans all `.sh` scripts in `scripts/`, `deploy/`, and across the repository,
validating their static syntax with `bash -n` and ensuring standard shebang
declarations. Includes regression assertions against malformed heredocs.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

# When located in tests/test_scripts.py, parents[1] is the repository root
_DEFAULT_ROOT = Path(__file__).resolve().parents[1]
if not (_DEFAULT_ROOT / "scripts").is_dir():
    _DEFAULT_ROOT = Path("/home/hoffe/repos/my-repo")

REPO_ROOT = Path(os.environ.get("REPO_ROOT", _DEFAULT_ROOT))

EXCLUDE_DIRS = frozenset(
    {
        ".git",
        ".venv",
        ".venv-bak",
        "node_modules",
        ".pytest_cache",
        ".ruff_cache",
        "__pycache__",
    }
)


def find_shell_scripts() -> list[Path]:
    """Discover all tracked and local shell scripts across the repository."""
    scripts: list[Path] = []
    for path in REPO_ROOT.rglob("*.sh"):
        if any(part in path.parts for part in EXCLUDE_DIRS):
            continue
        scripts.append(path)
    return sorted(scripts, key=lambda p: str(p.relative_to(REPO_ROOT)))


ALL_SCRIPTS = find_shell_scripts()


@pytest.fixture(scope="session")
def bash_executable() -> str:
    """Ensure bash is installed and executable on the host system."""
    bash = shutil.which("bash")
    if not bash:
        pytest.fail("bash executable not found on PATH")
    return bash


def test_discovered_scripts_not_empty() -> None:
    """Ensure that repository shell script discovery locates expected core scripts."""
    assert len(ALL_SCRIPTS) >= 12, (
        f"Expected at least 12 shell scripts in repo, found {len(ALL_SCRIPTS)}"
    )
    rel_names = {str(p.relative_to(REPO_ROOT)) for p in ALL_SCRIPTS}
    expected_core = {
        "scripts/dev_bootstrap_db.sh",
        "scripts/ci.sh",
        "scripts/dev_up.sh",
        "deploy/aws/deploy.sh",
        "deploy/gcp/verify_deploy.sh",
    }
    missing = expected_core - rel_names
    assert not missing, f"Expected core scripts missing from discovery: {missing}"


@pytest.mark.parametrize(
    "script_path", ALL_SCRIPTS, ids=lambda p: str(p.relative_to(REPO_ROOT))
)
def test_shell_script_syntax(script_path: Path, bash_executable: str) -> None:
    """Run `bash -n` to perform static syntax validation on each shell script."""
    rel_path = script_path.relative_to(REPO_ROOT)
    res = subprocess.run(
        [bash_executable, "-n", str(script_path)],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, (
        f"Syntax validation failed for {rel_path} (exit code {res.returncode}):\n"
        f"Stderr:\n{res.stderr.strip()}\n"
        f"Stdout:\n{res.stdout.strip()}"
    )


@pytest.mark.parametrize(
    "script_path", ALL_SCRIPTS, ids=lambda p: str(p.relative_to(REPO_ROOT))
)
def test_shell_script_shebang(script_path: Path) -> None:
    """Verify that every shell script starts with a valid bash or sh shebang."""
    rel_path = script_path.relative_to(REPO_ROOT)
    content = script_path.read_text(encoding="utf-8", errors="replace")
    lines = content.splitlines()
    assert lines, f"Script {rel_path} is empty"
    first_line = lines[0].strip()
    assert first_line.startswith("#!"), f"Missing shebang in {rel_path}: {first_line!r}"
    assert "bash" in first_line or "sh" in first_line, (
        f"Unexpected interpreter in shebang for {rel_path}: {first_line!r}"
    )


def test_dev_bootstrap_db_no_chained_heredocs() -> None:
    """Regression test: guard against consecutive chained heredocs without delimiters."""
    script = REPO_ROOT / "scripts" / "dev_bootstrap_db.sh"
    content = script.read_text(encoding="utf-8")
    assert not re.search(r"<<'?EOF'?\s*\|\|\s*\\?\s*\n\s*.*<<'?EOF'?", content), (
        "scripts/dev_bootstrap_db.sh contains invalid consecutive heredoc chaining (<<'EOF' || \\)"
    )
