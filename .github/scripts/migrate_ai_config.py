#!/usr/bin/env python3
"""Migrate the portable Copilot / OpenCode / DeepSeek AI workflow pack.

Copies the reusable GitHub Copilot agents/prompts/OpenCode dynamic workflows
and DeepSeek task runner, then generates repository-tailored instructions,
task registry, VS Code settings/tasks, and Copilot setup workflow based on the
target repository's detected stack.

Usage:
    python3 .github/scripts/migrate_ai_config.py --target /path/to/repo
    python3 .github/scripts/migrate_ai_config.py --workspace repos.code-workspace
    python3 .github/scripts/migrate_ai_config.py --target . --dry-run
"""

import argparse
import json
from pathlib import Path
from typing import Any

PORTABLE_WORKFLOWS: tuple[str, ...] = (
    "deepseek-task.yml",
    "deepseek-dynamic-workflow.yml",
    "deepseek-cr.yml",
    "deepseek-harness.yml",
    "opencode.yml",
    "opencode-variants.yml",
    "validate-ado-mcp-config.yml",
)

PORTABLE_SCRIPTS: tuple[str, ...] = (
    "run_deepseek_task.py",
    "deepseek_dynamic_agent.py",
    "opencode_go_proxy.py",
)

GENERIC_TASKS: tuple[str, ...] = (
    "repo-health-audit",
    "ci-test-triage",
    "docs-consistency",
)


def _slug(name: str) -> str:
    cleaned = "".join(ch.lower() if ch.isalnum() else "-" for ch in name)
    return "-".join(part for part in cleaned.split("-") if part) or "repository"


def detect_stack(root: Path) -> str:
    """Detect the primary stack used for commands, context patterns and instructions."""
    if (root / "pyproject.toml").is_file() or (root / "uv.lock").is_file():
        return "python"
    if (
        (root / "app" / "build.gradle.kts").is_file()
        or (root / "app" / "build.gradle").is_file()
        or (root / "build.gradle.kts").is_file()
        or (root / "build.gradle").is_file()
        or (root / "settings.gradle.kts").is_file()
    ):
        return "android"
    if (root / "package.json").is_file():
        return "node"
    if (root / "index.html").is_file() or any(root.glob("*.html")):
        return "web"
    return "generic"


def detect_commands(root: Path, stack: str) -> dict[str, str]:
    """Return install/format/lint/test commands for the repository's stack."""
    if stack == "python":
        if (root / "uv.lock").is_file() or (root / "pyproject.toml").is_file():
            return {
                "install": "uv sync",
                "format": "uv run ruff format --check",
                "format_fix": "uv run ruff format",
                "lint": "uv run ruff check",
                "lint_fix": "uv run ruff check --fix",
                "test": "uv run pytest -v --tb=short",
            }
        return {
            "install": "python3 -m pip install -e .",
            "format": "python3 -m ruff format --check",
            "format_fix": "python3 -m ruff format",
            "lint": "python3 -m ruff check",
            "lint_fix": "python3 -m ruff check --fix",
            "test": "python3 -m pytest -v --tb=short",
        }
    if stack == "node":
        if (root / "pnpm-lock.yaml").is_file():
            pm, install = "pnpm", "pnpm install --frozen-lockfile"
        elif (root / "yarn.lock").is_file():
            pm, install = "yarn", "yarn install --frozen-lockfile"
        else:
            pm, install = "npm", "npm ci"
        scripts: dict[str, Any] = {}
        json_read_errors = (OSError, ValueError)
        try:
            loaded = json.loads((root / "package.json").read_text(encoding="utf-8"))
            if isinstance(loaded.get("scripts"), dict):
                scripts = loaded["scripts"]
        except json_read_errors:
            scripts = {}
        commands = {
            "install": install,
            "format": f"{pm} run format" if "format" in scripts else f"{pm} run lint",
            "format_fix": f"{pm} run format"
            if "format" in scripts
            else f"{pm} run lint",
            "lint": f"{pm} run lint",
            "lint_fix": f"{pm} run lint",
            "test": f"{pm} test" if "test" in scripts else f"{pm} run test",
        }
        if "typecheck" in scripts:
            commands["typecheck"] = f"{pm} run typecheck"
        if "build" in scripts:
            commands["build"] = f"{pm} run build"
        return commands
    if stack == "android":
        return {
            "install": "./gradlew --no-daemon dependencies",
            "format": "./gradlew spotlessCheck",
            "format_fix": "./gradlew spotlessApply",
            "lint": "./gradlew lintDebug",
            "lint_fix": "./gradlew lintDebug",
            "test": "./gradlew testDebugUnitTest",
            "build": "./gradlew assembleDebug",
        }
    if stack == "web":
        return {
            "install": "No package manager required (static site).",
            "format": "Validate HTML/CSS/JS syntax before commit.",
            "lint": "Check links, assets, and JSON validity.",
            "test": "Smoke-test the pages served locally.",
        }
    return {
        "install": "No automatic install step detected.",
        "format": "Check repository formatting conventions.",
        "lint": "Run repository linters if configured.",
        "test": "Run repository tests if configured.",
    }


def context_patterns(stack: str) -> list[str]:
    """Bounded context globs for the generic DeepSeek task registry."""
    common = ["AGENTS.md", "README.md", ".github/copilot-instructions.md"]
    workflows = [".github/workflows/*.yml", ".github/workflows/*.yaml"]
    if stack == "python":
        return (
            common
            + [
                "pyproject.toml",
                "src/**/*.py",
                "tests/**/*.py",
            ]
            + workflows
        )
    if stack == "node":
        return (
            common
            + [
                "package.json",
                "tsconfig.json",
                "src/**/*.ts",
                "src/**/*.tsx",
                "components/**/*.ts",
                "components/**/*.tsx",
                "app/**/*.ts",
                "app/**/*.tsx",
                "tests/**/*.ts",
            ]
            + workflows
        )
    if stack == "android":
        return (
            common
            + [
                "build.gradle",
                "build.gradle.kts",
                "settings.gradle",
                "settings.gradle.kts",
                "app/build.gradle",
                "app/build.gradle.kts",
                "app/src/**/*.kt",
                "app/src/**/*.java",
            ]
            + workflows
        )
    if stack == "web":
        return (
            common
            + ["index.html", "*.html", "assets/**/*.js", "assets/**/*.css"]
            + workflows
        )
    return common + ["*"] + workflows


def render_deepseek_tasks(repo_name: str, repo_slug: str, stack: str) -> str:
    """Render a repository-tailored .github/deepseek-tasks.yml."""
    paths = context_patterns(stack)
    path_lines = "\n".join(f"      - {json.dumps(path)}" for path in paths)
    system_prompt = (
        f"You are a senior staff engineer executing a configured DeepSeek task on "
        f"the {repo_name} repository ({stack} stack). Ground every claim strictly in "
        "the provided repository files. Cite exact file paths, group findings by "
        "severity (Critical, Warning, Suggestion), and end with 3 concrete, minimal "
        "next steps."
    )
    workflow_paths = [
        ".github/workflows/tests.yml",
        ".github/workflows/opencode.yml",
        ".github/workflows/deepseek-cr.yml",
        ".github/workflows/deepseek-harness.yml",
        ".github/workflows/deepseek-task.yml",
        ".github/workflows/copilot-setup-steps.yml",
    ]
    workflow_lines = "\n".join(f"      - {json.dumps(path)}" for path in workflow_paths)
    return f"""# Declarative DeepSeek Task Registry for {repo_name}
# Executed by .github/scripts/run_deepseek_task.py via:
#   - GitHub Actions: .github/workflows/deepseek-task.yml (local proxy 127.0.0.1:4141)
#   - VS Code Tasks:  .vscode/tasks.json (local bridge 127.0.0.1:4097/opencode/v1)
#   - Copilot Chat:   /deepseek-task (.github/prompts/deepseek-task.prompt.md)

version: 1
default_model: deepseek-v4.1-flash
default_base_url: http://127.0.0.1:4141/v1
default_max_tokens: 2400
default_temperature: 0.2
max_context_chars: 24000

system_prompt: >
  {system_prompt}

tasks:
  repo-health-audit:
    description: "Audit repository structure, entrypoints, tests, CI, docs, and configuration."
    model: deepseek-v4.1-flash
    max_tokens: 1800
    paths:
{path_lines}
    prompt: >
      Audit the {repo_name} repository structure, entrypoints, CI workflows, test
      setup, documentation, and configuration. Identify concrete correctness,
      reliability, or maintainability risks and propose minimal fixes grounded
      in the files above.

  ci-test-triage:
    description: "Audit GitHub Actions workflows, security/pins, concurrency guards, and test config."
    model: deepseek-v4.1-flash
    max_tokens: 1800
    paths:
{workflow_lines}
      - {json.dumps("package.json")}
      - {json.dumps("pyproject.toml")}
    prompt: >
      Audit the CI workflows and project test configuration for {repo_name}.
      Check action pins, concurrency groups, secret isolation, least-privilege
      permissions, shell strictness, and likely causes of flaky or failing checks.

  docs-consistency:
    description: "Compare AGENTS.md, README, instructions, and configuration against the repository."
    model: deepseek-v4.1-flash
    max_tokens: 1600
    paths:
      - {json.dumps("AGENTS.md")}
      - {json.dumps("README.md")}
      - {json.dumps(".github/copilot-instructions.md")}
      - {json.dumps(f".github/instructions/{repo_slug}.instructions.md")}
      - {json.dumps(".github/deepseek-tasks.yml")}
    prompt: >
      Compare the documented commands, architecture claims, and agent rules
      against the repository. List drift or outdated references with exact
      line-level fixes.
"""


def render_instructions(repo_name: str, stack: str, commands: dict[str, str]) -> str:
    """Render the repo-specific applyTo instructions file."""
    if stack == "python":
        apply_to = "**/*.py"
        body = (
            "- Use the repository's configured Python environment (`uv run` when a "
            "`pyproject.toml`/`uv.lock` is present; never bare `python`/`pytest`).\n"
            "- Keep type hints on functions/methods and follow the repository's "
            "annotation/import conventions.\n"
            "- Ship tests with behavior changes and keep checks green.\n"
            f"- Test: `{commands.get('test', '')}`\n"
            f"- Lint/format: `{commands.get('format', '')}` and `{commands.get('lint', '')}`\n"
        )
    elif stack == "node":
        apply_to = "**/*.{ts,tsx,js,jsx,json}"
        body = (
            "- Use the lockfile's package manager (npm/pnpm/yarn) and existing scripts.\n"
            "- Preserve TypeScript strictness and avoid introducing `any` unless required.\n"
            "- Keep React/Node patterns consistent with surrounding code and add tests for behavior changes.\n"
            "- Typecheck when available, then run the repository test/lint scripts.\n"
        )
    elif stack == "android":
        apply_to = "**/*.{kt,java,kts,gradle,xml}"
        body = (
            "- Use the Gradle wrapper (`./gradlew`) and follow existing module/layer boundaries.\n"
            "- Preserve Kotlin/Java idiomatic style and avoid blocking the main thread.\n"
            "- Add or update unit tests for behavior changes.\n"
        )
    elif stack == "web":
        apply_to = "**/*.{html,css,js}"
        body = (
            "- Keep pages/assets self-contained and maintain accessibility basics "
            "(semantic landmarks, alt text, labels, keyboard access).\n"
            "- Preserve existing visual design tokens and avoid inline scripts unless required.\n"
            "- Validate links, assets, and JSON before committing.\n"
        )
    else:
        apply_to = "**/*"
        body = (
            "- Follow the repository's documented conventions and tooling.\n"
            "- Keep diffs minimal and run the repository checks before finishing.\n"
        )
    return f"""---
description: "{repo_name} coding rules and verification commands for GitHub Copilot"
applyTo: "{apply_to}"
---

# {repo_name} — Copilot Instructions

Scope: files matching `{apply_to}`.

{body}
"""


def render_copilot_instructions(
    repo_name: str,
    stack: str,
    commands: dict[str, str],
    has_agents_file: bool,
) -> str:
    """Render .github/copilot-instructions.md for any repository."""
    agent_ref = (
        "This repository's authoritative project rules live in [`AGENTS.md`](../AGENTS.md). "
        "Read it before making changes.\n\n"
        if has_agents_file
        else "Read the repository README and relevant files in `.github/instructions/` before making changes.\n\n"
    )
    cmd_lines = "\n".join(
        f"- **{name.replace('_', ' ').title()}**: `{value}`"
        for name, value in commands.items()
        if value
    )
    return f"""# GitHub Copilot Instructions — {repo_name}

{agent_ref}## Non-Negotiable Rules

- **Follow repository tooling.** Detect the stack first ({stack}); use the
  package manager, lockfile, virtualenv, or Gradle wrapper documented by the repo.
- **Never commit secrets or hardcoded credentials.** Reference environment
  variables or configured secret stores by name only.
- **Ship tests with behavior changes** when the repository has a test suite.
- **Keep diffs minimal** and preserve existing conventions, formatting, and APIs.
- **Never weaken checks** (skipping tests, suppressing type/lint errors, or deleting
  assertions) to get a green result.

## Repository Commands

{cmd_lines}

## Custom Agents

Invoke these Copilot custom agents from `.github/agents/`:

- `workflow-orchestrator` — plans multi-step work, delegates slices, tracks state,
  runs validation gates, and hands off with evidence.
- `code-reviewer` — reviews PRs and diffs for correctness, security, edge cases,
  and missing tests.
- `auto-coder` — implements scoped fixes, docs, and small features with minimal
  diffs and verification.
- `repo-analyst` — audits repository architecture, health, tech debt, and CI.
- `codebase-auditor` (`my-agent.agent.md`) — evidence-first audit against
  roadmaps, progress claims, and commits.
- `hermes-bridge` — connects Copilot Chat to Hindsight memory, CodeGraph, and
  local/remote model rails without exposing credentials.
- `multi-repo-ops` — switches across repositories and triages PRs, CI, and releases.
- `azure-devops` — read/approved-update workflows for Azure DevOps work items.

## Reusable Prompts

Run these from `.github/prompts/`:

- `/dynamic-workflow` — sweep → plan → parallel execute → verify → report on any task.
- `/permanent-task-actor` — pick and complete the next atomic task from Task Master,
  GitHub issues, `ROADMAP.md`, or open PRs.
- `/repo-switch-audit` — switch cross-repo context and produce a health audit.
- `/model-router-check` — verify local/remote model routing safely.
- `/pr-autopilot` — review a PR diff, diagnose failing CI, apply minimal fixes,
  and report merge readiness.
- `/deepseek-task` — run a configured task from `.github/deepseek-tasks.yml`.

## Optional Local Model Bridge

The configured DeepSeek runner uses `DEEPSEEK_TASK_BASE_URL` (default
`http://127.0.0.1:4141/v1`; VS Code tasks use `http://127.0.0.1:4097/opencode/v1`).
Set an API key via `DEEPSEEK_TASK_API_KEY` or `OPENCODE_API_KEY`; never commit keys.
"""


def render_setup_workflow(stack: str, commands: dict[str, str]) -> str:
    """Generate a portable Copilot Coding Agent setup workflow for the stack."""
    if stack == "python":
        setup_steps = """      - name: Install uv
        uses: astral-sh/setup-uv@v3
        with:
          enable-cache: true

      - name: Install Python dependencies
        run: uv sync --all-extras
"""
    elif stack == "node":
        pm = commands.get("install", "npm ci").split()[0]
        cache = pm if pm in {"npm", "pnpm", "yarn"} else "npm"
        setup_steps = f"""      - name: Setup Node.js
        uses: actions/setup-node@v4
        with:
          node-version: "20"
          cache: "{cache}"

      - name: Install dependencies
        run: {commands.get("install", "npm ci")}
"""
    elif stack == "android":
        setup_steps = """      - name: Setup Java
        uses: actions/setup-java@v4
        with:
          distribution: temurin
          java-version: "17"

      - name: Make Gradle wrapper executable
        run: chmod +x gradlew || true
"""
    else:
        setup_steps = """      - name: Repository inspection
        run: |
          set -euo pipefail
          echo "No dependency installation configured for this repository stack."
"""
    return f"""name: Copilot Setup Steps

# Pre-warm the GitHub Copilot Coding Agent environment. GitHub runs the single
# `copilot-setup-steps` job before the agent starts so dependencies are ready.
on:
  workflow_dispatch:
  push:
    paths:
      - .github/workflows/copilot-setup-steps.yml
  pull_request:
    paths:
      - .github/workflows/copilot-setup-steps.yml

permissions:
  contents: read

jobs:
  copilot-setup-steps:
    runs-on: ubuntu-latest
    timeout-minutes: 15
    steps:
      - name: Checkout repository
        uses: actions/checkout@v6

{setup_steps}"""


def render_vscode_settings(stack: str) -> dict[str, Any]:
    """Build portable VS Code workspace settings for Copilot + local tooling."""
    data: dict[str, Any] = {
        "chat.useAgentsMdFile": True,
        "chat.agent.enabled": True,
        "chat.mcp.autostart": "newAndOutdated",
        "chat.agentFilesLocations": {".github/agents": True},
        "chat.promptFilesLocations": {".github/prompts": True},
        "chat.instructionsFilesLocations": {".github/instructions": True},
        "chat.promptFiles": True,
        "github.copilot.chat.codeGeneration.useInstructionFiles": True,
    }
    if stack == "python":
        data.update(
            {
                "python.defaultInterpreterPath": "${workspaceFolder}/.venv/bin/python",
                "python.analysis.typeCheckingMode": "basic",
                "[python]": {
                    "editor.defaultFormatter": "charliermarsh.ruff",
                    "editor.formatOnSave": True,
                    "editor.codeActionsOnSave": {
                        "source.fixAll.ruff": "explicit",
                        "source.organizeImports.ruff": "explicit",
                    },
                },
                "ruff.enable": True,
                "ruff.lint.run": "onSave",
            }
        )
    return data


def render_vscode_tasks(stack: str) -> dict[str, Any]:
    """Build generic DeepSeek task entries for .vscode/tasks.json."""
    runner = "uv run python" if stack == "python" else "python3"
    base_env = {"DEEPSEEK_TASK_BASE_URL": "http://127.0.0.1:4097/opencode/v1"}
    tasks: list[dict[str, Any]] = [
        {
            "label": "AI: List Configured Tasks",
            "type": "shell",
            "command": f"{runner} .github/scripts/run_deepseek_task.py --list",
            "presentation": {"reveal": "always", "panel": "shared"},
            "problemMatcher": [],
        }
    ]
    labels = {
        "repo-health-audit": "AI: Repo Health Audit",
        "ci-test-triage": "AI: CI & Test Triage",
        "docs-consistency": "AI: Docs Consistency",
    }
    for task_name in GENERIC_TASKS:
        tasks.append(
            {
                "label": labels[task_name],
                "type": "shell",
                "command": (
                    f"{runner} .github/scripts/run_deepseek_task.py --task {task_name}"
                ),
                "options": {"env": base_env},
                "presentation": {"reveal": "always", "panel": "shared"},
                "problemMatcher": [],
            }
        )
    tasks.extend(
        [
            {
                "label": "AI: Custom Task Prompt",
                "type": "shell",
                "command": (
                    f"{runner} .github/scripts/run_deepseek_task.py --task custom "
                    '--prompt "${input:aiTaskPrompt}"'
                ),
                "options": {"env": base_env},
                "presentation": {"reveal": "always", "panel": "shared"},
                "problemMatcher": [],
            },
            {
                "label": "AI: Dry-Run Validate Config",
                "type": "shell",
                "command": (
                    f"{runner} .github/scripts/run_deepseek_task.py "
                    "--task repo-health-audit --dry-run"
                ),
                "presentation": {"reveal": "always", "panel": "shared"},
                "problemMatcher": [],
            },
        ]
    )
    return {
        "version": "2.0.0",
        "tasks": tasks,
        "inputs": [
            {
                "id": "aiTaskPrompt",
                "type": "promptString",
                "description": "Custom AI task prompt to execute against this repository",
            }
        ],
    }


def _write(
    target_root: Path,
    dest: Path,
    content: str,
    *,
    dry_run: bool,
    overwrite: bool,
    label: str,
) -> str:
    if dest.exists() and not overwrite:
        return f"skip {label} (exists)"
    if not dry_run:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")
    return f"{'would write' if dry_run else 'write'} {label}"


def _copy_file(
    source: Path,
    target_root: Path,
    rel: Path,
    *,
    dry_run: bool,
    overwrite: bool = True,
) -> str:
    dest = target_root / rel
    if not source.is_file():
        return f"missing-source {rel.as_posix()}"
    data = source.read_text(encoding="utf-8")
    if dest.exists():
        if dest.read_text(encoding="utf-8") == data:
            return f"unchanged {rel.as_posix()}"
        if not overwrite:
            return f"skip {rel.as_posix()} (exists)"
    if not dry_run:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(data, encoding="utf-8")
    return f"{'would update' if dry_run else 'update'} {rel.as_posix()}"


def migrate_repo(
    source: Path,
    target: Path,
    *,
    dry_run: bool = False,
    force: bool = False,
) -> list[str]:
    """Apply the portable AI workflow pack to one target repository."""
    target = target.resolve()
    source = source.resolve()
    if not target.is_dir() or not (target / ".git").exists():
        return [f"skip {target} (not a git repository)"]
    actions: list[str] = []
    repo_name = target.name
    repo_slug = _slug(repo_name)
    stack = detect_stack(target)
    commands = detect_commands(target, stack)

    agents_dir = source / ".github" / "agents"
    if agents_dir.is_dir():
        for src in sorted(agents_dir.glob("*.agent.md")):
            actions.append(
                _copy_file(
                    src,
                    target,
                    Path(".github/agents") / src.name,
                    dry_run=dry_run,
                )
            )
    prompts_dir = source / ".github" / "prompts"
    if prompts_dir.is_dir():
        for src in sorted(prompts_dir.glob("*.prompt.md")):
            actions.append(
                _copy_file(
                    src,
                    target,
                    Path(".github/prompts") / src.name,
                    dry_run=dry_run,
                )
            )
    for script_name in PORTABLE_SCRIPTS + ("migrate_ai_config.py",):
        src = source / ".github" / "scripts" / script_name
        if src.is_file():
            actions.append(
                _copy_file(
                    src,
                    target,
                    Path(".github/scripts") / script_name,
                    dry_run=dry_run,
                )
            )
    for workflow_name in PORTABLE_WORKFLOWS:
        src = source / ".github" / "workflows" / workflow_name
        if src.is_file():
            actions.append(
                _copy_file(
                    src,
                    target,
                    Path(".github/workflows") / workflow_name,
                    dry_run=dry_run,
                )
            )
    opencode_agents = source / ".opencode" / "agent"
    if opencode_agents.is_dir():
        for src in sorted(opencode_agents.glob("*.md")):
            actions.append(
                _copy_file(
                    src,
                    target,
                    Path(".opencode/agent") / src.name,
                    dry_run=dry_run,
                )
            )
    opencode_workflows = source / ".opencode" / "workflows" / "ai-tools"
    if opencode_workflows.is_dir():
        for src in sorted(opencode_workflows.glob("*.ts")):
            actions.append(
                _copy_file(
                    src,
                    target,
                    Path(".opencode/workflows/ai-tools") / src.name,
                    dry_run=dry_run,
                )
            )
    mcp_src = source / ".vscode" / "mcp.json"
    if mcp_src.is_file():
        actions.append(
            _copy_file(
                mcp_src,
                target,
                Path(".vscode/mcp.json"),
                dry_run=dry_run,
                overwrite=force,
            )
        )

    needs_agents_md = not (target / "AGENTS.md").is_file()
    generated: tuple[tuple[Path, str, bool], ...] = (
        (
            Path(".github/deepseek-tasks.yml"),
            render_deepseek_tasks(repo_name, repo_slug, stack),
            force,
        ),
        (
            Path(".github/copilot-instructions.md"),
            render_copilot_instructions(repo_name, stack, commands, True),
            force,
        ),
        (
            Path(".github/instructions") / f"{repo_slug}.instructions.md",
            render_instructions(repo_name, stack, commands),
            force,
        ),
        (
            Path(".github/workflows/copilot-setup-steps.yml"),
            render_setup_workflow(stack, commands),
            force,
        ),
        (
            Path(".vscode/settings.json"),
            json.dumps(render_vscode_settings(stack), indent=2) + "\n",
            force,
        ),
        (
            Path(".vscode/tasks.json"),
            json.dumps(render_vscode_tasks(stack), indent=2) + "\n",
            force,
        ),
    )
    for rel, content, overwrite in generated:
        actions.append(
            _write(
                target,
                target / rel,
                content,
                dry_run=dry_run,
                overwrite=overwrite,
                label=rel.as_posix(),
            )
        )
    if needs_agents_md:
        actions.append(
            _write(
                target,
                target / "AGENTS.md",
                render_copilot_instructions(repo_name, stack, commands, False),
                dry_run=dry_run,
                overwrite=False,
                label="AGENTS.md",
            )
        )
    return actions


def _targets_from_workspace(path: Path) -> list[Path]:
    data = json.loads(path.read_text(encoding="utf-8"))
    targets: list[Path] = []
    base = path.parent
    for entry in data.get("folders") or []:
        if isinstance(entry, dict) and isinstance(entry.get("path"), str):
            candidate = Path(entry["path"])
            if not candidate.is_absolute():
                candidate = base / candidate
            targets.append(candidate)
    return targets


def ensure_workspace_settings(path: Path, *, dry_run: bool = False) -> str:
    """Ensure a .code-workspace enables Copilot agents, prompts, and instructions."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return "skip workspace settings (not a JSON object)"
    settings = data.setdefault("settings", {})
    if not isinstance(settings, dict):
        return "skip workspace settings (settings is not an object)"
    before = json.dumps(data, sort_keys=True)
    settings.setdefault("chat.agent.enabled", True)
    settings.setdefault("chat.useAgentsMdFile", True)
    settings.setdefault("chat.mcp.autostart", "newAndOutdated")
    agent_locations = settings.setdefault("chat.agentFilesLocations", {})
    if isinstance(agent_locations, dict):
        agent_locations.setdefault("~/.copilot/agents", True)
        agent_locations.setdefault(".github/agents", True)
    prompt_locations = settings.setdefault("chat.promptFilesLocations", {})
    if isinstance(prompt_locations, dict):
        prompt_locations.setdefault("~/.vscode-server/data/User/prompts", True)
        prompt_locations.setdefault("~/.copilot/prompts", True)
        prompt_locations.setdefault(".github/prompts", True)
    instruction_locations = settings.setdefault("chat.instructionsFilesLocations", {})
    if isinstance(instruction_locations, dict):
        instruction_locations.setdefault("~/.copilot/instructions", True)
        instruction_locations.setdefault(".github/instructions", True)
    after = json.dumps(data, sort_keys=True)
    if before == after:
        return "unchanged workspace settings"
    if not dry_run:
        path.write_text(json.dumps(data, indent=4) + "\n", encoding="utf-8")
    return f"{'would update' if dry_run else 'update'} workspace settings"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Migrate portable Copilot/OpenCode/DeepSeek AI config into repos."
    )
    parser.add_argument(
        "--target",
        action="append",
        default=[],
        help="Target repository path (repeatable).",
    )
    parser.add_argument(
        "--workspace",
        default="",
        help="VS Code .code-workspace file whose folders should be targeted.",
    )
    parser.add_argument(
        "--source",
        default="",
        help="Source repository root (default: the repository containing this script).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Report actions without writing files.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite existing generated/VS Code config files.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    source = (
        Path(args.source).resolve()
        if args.source
        else Path(__file__).resolve().parents[2]
    )
    targets = [Path(item) for item in args.target]
    workspace_path: Path | None = None
    if args.workspace:
        workspace_path = Path(args.workspace)
        if not workspace_path.is_absolute():
            workspace_path = Path.cwd() / workspace_path
        targets.extend(_targets_from_workspace(workspace_path))
    if not targets:
        print("No targets given. Use --target PATH or --workspace FILE.")
        return 2
    if workspace_path is not None and workspace_path.is_file():
        print(f"== workspace {workspace_path} ==")
        print(f"  {ensure_workspace_settings(workspace_path, dry_run=args.dry_run)}")

    seen: set[Path] = set()
    exit_code = 0
    for target in targets:
        resolved = target.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        print(f"== {resolved} ==")
        actions = migrate_repo(source, resolved, dry_run=args.dry_run, force=args.force)
        if len(actions) == 1 and actions[0].startswith("skip "):
            print(f"  {actions[0]}")
            exit_code = 1
            continue
        for action in actions:
            if not action.startswith("unchanged "):
                print(f"  {action}")
            elif args.dry_run:
                print(f"  {action}")
        print(f"  {len(actions)} files inspected")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
