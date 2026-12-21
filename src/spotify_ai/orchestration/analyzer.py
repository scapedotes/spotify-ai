"""Deterministic read-only pull request investigation engine.

This module performs no repository writes and makes no network calls.  It turns
fetched pull request context into evidence-tagged findings and prioritized
implementation tasks suitable for the Codebase Orchestrator.
"""

import re
from typing import Any

SENSITIVE_PATH_PATTERNS: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (
        re.compile(r"(^|/)(security|auth|authn|authz|secrets?|credentials?)(/|\.|$)"),
        "high",
        "authentication, authorization, secret, or credential path changed",
    ),
    (
        re.compile(r"(^|/)\.env(\.|$)"),
        "critical",
        "environment file changed",
    ),
    (
        re.compile(r"(^|/)\.github/workflows/"),
        "high",
        "GitHub Actions workflow changed",
    ),
    (
        re.compile(r"(^|/)(deploy|infra|terraform|docker-compose|Dockerfile)"),
        "medium",
        "deployment or infrastructure configuration changed",
    ),
    (
        re.compile(r"(^|/)(migrations?|alembic)(/|$)"),
        "medium",
        "database migration changed",
    ),
    (
        re.compile(r"(^|/)(pyproject\.toml|requirements[^/]*\.txt|uv\.lock)$"),
        "medium",
        "dependency manifest changed",
    ),
)

RISKY_PATCH_PATTERNS: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (
        re.compile(r"\b(?:eval|exec)\s*\("),
        "high",
        "dynamic code evaluation in changed lines",
    ),
    (
        re.compile(r"shell\s*=\s*True"),
        "high",
        "shell=True subprocess usage in changed lines",
    ),
    (re.compile(r"os\.system\s*\("), "high", "os.system usage in changed lines"),
    (
        re.compile(r"verify\s*=\s*False"),
        "high",
        "TLS verification disabled in changed lines",
    ),
    (
        re.compile(
            r"(?i)(password|secret|token|api[_-]?key)\s*=\s*['\"][^'\"]{4,}['\"]"
        ),
        "critical",
        "hard-coded credential-like literal in changed lines",
    ),
    (
        re.compile(r"AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----"),
        "critical",
        "secret or private key material in changed lines",
    ),
)

PRIORITY_BY_SEVERITY: dict[str, str] = {
    "critical": "critical",
    "high": "high",
    "medium": "medium",
    "low": "low",
}


def _is_test_path(filename: str) -> bool:
    lower = filename.lower()
    return (
        lower.startswith("tests/")
        or "/tests/" in lower
        or "/test_" in lower
        or lower.endswith("_test.py")
        or "/__tests__/" in lower
    )


def _is_source_path(filename: str) -> bool:
    lower = filename.lower()
    return lower.endswith(
        (
            ".py",
            ".ts",
            ".tsx",
            ".js",
            ".jsx",
            ".go",
            ".rs",
            ".java",
            ".kt",
            ".cs",
            ".php",
            ".rb",
            ".swift",
        )
    ) and not _is_test_path(filename)


def _component_for_path(filename: str) -> str:
    parts = [part for part in filename.split("/") if part]
    if not parts:
        return "root"
    if len(parts) >= 3 and parts[0] == "src":
        return f"src/{parts[1]}/{parts[2]}"
    if len(parts) >= 2 and parts[0] == "src":
        return f"src/{parts[1]}"
    if parts[0] == "tests" and len(parts) >= 2:
        return f"tests/{parts[1]}"
    if parts[0] == ".github" and len(parts) >= 2:
        return f".github/{parts[1]}"
    return parts[0]


def classify_complexity(
    files: list[dict[str, Any]], affected_components: list[str]
) -> str:
    total_lines = sum(
        int(item.get("additions") or 0) + int(item.get("deletions") or 0)
        for item in files
    )
    count = len(files)
    if count >= 20 or total_lines >= 800 or len(affected_components) >= 5:
        return "large"
    if count >= 6 or total_lines >= 150 or len(affected_components) >= 2:
        return "medium"
    return "small"


def _added_lines(patch: str) -> list[tuple[int, str]]:
    lines: list[tuple[int, str]] = []
    new_line_number: int | None = None
    for raw in patch.splitlines():
        if raw.startswith("@@"):
            match = re.search(r"\+(\d+)", raw)
            new_line_number = int(match.group(1)) if match else None
            continue
        if raw.startswith("+++"):
            continue
        if raw.startswith("+"):
            if new_line_number is not None:
                lines.append((new_line_number, raw[1:]))
                new_line_number += 1
        elif raw.startswith(" "):
            if new_line_number is not None:
                new_line_number += 1
    return lines


def investigate_pull_request(context: dict[str, Any]) -> dict[str, Any]:
    """Return a deterministic read-only investigation report for a PR context."""
    files = [item for item in (context.get("files") or []) if isinstance(item, dict)]
    components = sorted(
        {
            _component_for_path(str(item.get("filename") or ""))
            for item in files
            if item.get("filename")
        }
    )
    source_files = [
        str(item.get("filename"))
        for item in files
        if item.get("filename") and _is_source_path(str(item.get("filename")))
    ]
    test_files = [
        str(item.get("filename"))
        for item in files
        if item.get("filename") and _is_test_path(str(item.get("filename")))
    ]
    complexity = classify_complexity(files, components)

    findings: list[dict[str, Any]] = []
    tasks: list[dict[str, Any]] = []

    def add_finding(
        category: str,
        severity: str,
        title: str,
        description: str,
        *,
        file_path: str | None = None,
        line: int | None = None,
        evidence: str = "",
        confidence: str = "medium",
    ) -> None:
        findings.append(
            {
                "category": category,
                "severity": severity,
                "confidence": confidence,
                "title": title,
                "description": description,
                "file_path": file_path,
                "line": line,
                "evidence": evidence,
            }
        )

    # Codebase research: affected components and untested changes.
    if components:
        add_finding(
            "codebase_research",
            "low" if complexity == "small" else "medium",
            "Affected components identified",
            f"PR touches {len(files)} file(s) across {len(components)} component(s): "
            + ", ".join(components[:12]),
            evidence=f"pr={context.get('repo')}#{context.get('number')} head={context.get('head_sha')}",
            confidence="high",
        )
    untested_sources: list[str] = []
    for source in source_files:
        stem = source.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        if not any(stem in test for test in test_files):
            untested_sources.append(source)
    if untested_sources:
        add_finding(
            "testing",
            "high" if complexity == "large" else "medium",
            "Source files changed without matching test changes",
            "These source files changed but no changed test file references their module name: "
            + ", ".join(untested_sources[:10]),
            file_path=untested_sources[0],
            evidence="changed files list",
            confidence="high",
        )

    # Architecture: cross-cutting or infrastructure changes.
    if len(components) >= 3 or complexity == "large":
        add_finding(
            "architecture",
            "medium",
            "Cross-cutting change requires architecture review",
            f"Change spans {len(components)} component(s) with complexity={complexity}; verify boundaries, coupling, and rollback.",
            evidence=f"components={', '.join(components[:10])}",
            confidence="medium",
        )

    # Security: sensitive paths and risky added lines.
    seen_security: set[tuple[str, str]] = set()
    for item in files:
        filename = str(item.get("filename") or "")
        for pattern, severity, reason in SENSITIVE_PATH_PATTERNS:
            if filename and pattern.search(filename):
                key = (filename, reason)
                if key in seen_security:
                    continue
                seen_security.add(key)
                add_finding(
                    "security",
                    severity,
                    "Sensitive path changed",
                    f"{filename}: {reason}.",
                    file_path=filename,
                    evidence=f"status={item.get('status')} +{item.get('additions')}/-{item.get('deletions')}",
                    confidence="high",
                )
    for item in files:
        filename = str(item.get("filename") or "")
        patch = str(item.get("patch") or "")
        for line_number, added in _added_lines(patch):
            for pattern, severity, reason in RISKY_PATCH_PATTERNS:
                if pattern.search(added):
                    add_finding(
                        "security",
                        severity,
                        "Potentially risky code pattern",
                        f"{filename}:{line_number}: {reason}.",
                        file_path=filename,
                        line=line_number,
                        evidence=added.strip()[:200],
                        confidence="medium",
                    )
                    break

    # Solution planning: prioritized implementation tasks from evidence.
    task_counter = 0

    def add_task(
        title: str,
        description: str,
        priority: str,
        severity: str,
        *,
        depends_on: list[str] | None = None,
        files: list[str] | None = None,
        acceptance_criteria: list[str] | None = None,
    ) -> None:
        nonlocal task_counter
        task_counter += 1
        tasks.append(
            {
                "title": title,
                "description": description,
                "priority": priority,
                "severity": severity,
                "depends_on": depends_on or [],
                "files": files or [],
                "acceptance_criteria": acceptance_criteria or [],
                "status": "proposed",
            }
        )

    first_title = "Review affected components and callers"
    add_task(
        first_title,
        "Inspect changed files and callers in VS Code, confirm the change is scoped as intended, and identify regressions.",
        PRIORITY_BY_SEVERITY["high" if complexity != "small" else "medium"],
        "high" if complexity != "small" else "medium",
        files=source_files
        or [str(item.get("filename")) for item in files[:10] if item.get("filename")],
        acceptance_criteria=[
            "Changed modules and direct callers reviewed",
            "No unrelated behavior changed",
        ],
    )

    if any(finding["category"] == "security" for finding in findings):
        security_evidence = next(
            (f for f in findings if f["category"] == "security"), None
        )
        add_task(
            "Resolve security findings",
            "Address the sensitive path or risky pattern findings before merge; document accepted risks explicitly.",
            "high",
            "high",
            depends_on=[first_title],
            files=[security_evidence.get("file_path")]
            if security_evidence and security_evidence.get("file_path")
            else [],
            acceptance_criteria=[
                "Each security finding is fixed or explicitly accepted",
                "No secrets or credentials are introduced",
            ],
        )

    if untested_sources:
        add_task(
            "Add or update tests for changed behavior",
            "Add focused tests covering the changed source behavior and edge cases in the existing test layout.",
            "high" if complexity != "small" else "medium",
            "medium",
            depends_on=[first_title],
            files=source_files,
            acceptance_criteria=[
                "New or updated tests fail before the fix and pass after it",
                "Tests run with uv run pytest -q",
            ],
        )

    if len(components) >= 3 or complexity == "large":
        add_task(
            "Complete architecture and rollback review",
            "Verify module boundaries, dependency direction, configuration/migration coupling, and rollback steps.",
            "medium",
            "medium",
            depends_on=[first_title],
            files=[
                str(item.get("filename")) for item in files[:15] if item.get("filename")
            ],
            acceptance_criteria=[
                "Architecture impact documented in PR",
                "Rollback or feature-flag path identified",
            ],
        )

    add_task(
        "Verify CI checks and attach evidence to PR",
        "Confirm lint, tests, and security checks from GitHub MCP/CI results; attach exact file paths and commit SHA.",
        "low",
        "low",
        depends_on=[first_title],
        acceptance_criteria=[
            "Required checks are green or failures are explained",
            "Evidence references the PR head commit SHA",
        ],
    )

    architecture = {
        "components": components,
        "source_files": source_files,
        "test_files": test_files,
        "file_count": len(files),
        "additions": sum(int(item.get("additions") or 0) for item in files),
        "deletions": sum(int(item.get("deletions") or 0) for item in files),
        "complexity": complexity,
    }
    return {
        "read_only": True,
        "repo": context.get("repo"),
        "number": context.get("number"),
        "title": context.get("title"),
        "head_sha": context.get("head_sha"),
        "base_sha": context.get("base_sha"),
        "complexity": complexity,
        "affected_components": components,
        "summary": (
            f"Read-only PR investigation for {context.get('repo')}#{context.get('number')} "
            f"({len(files)} files, complexity={complexity}, {len(findings)} findings, {len(tasks)} tasks)."
        ),
        "architecture": architecture,
        "findings": findings,
        "tasks": tasks,
    }
