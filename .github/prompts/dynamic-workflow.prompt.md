---
name: dynamic-workflow
description: "Dynamic multi-slice workflow runner for any task or repository: sweep, plan, parallel execute, verify, and report."
argument-hint: "<objective> [repository or path]"
agent: workflow-orchestrator
tools:
  - search
  - codebase
  - edit
  - runCommands
  - runTasks
  - problems
  - usages
  - changes
  - fetch
  - githubRepo
  - agent
---

# `/dynamic-workflow` — Dynamic Multi-Slice Workflow

Run this workflow for the objective supplied in the prompt. If no objective was
supplied, inspect the current repository's task sources and propose the next
candidate before executing.

## 1. Sweep

- Identify the target repository/path and read `AGENTS.md` plus relevant
  configuration, source, tests, and workflow files.
- Check `git status --short`, current branch, and recent commits.
- Record constraints, likely owners, and existing conventions. Do not edit yet.

## 2. Plan

- Decompose the objective into atomic, independently verifiable slices.
- For each slice, state: id, owner specialist (`auto-coder`, `repo-analyst`,
  `code-reviewer`, `codebase-auditor`, or self), files/areas, dependencies, and
  the exact verification check.
- Separate slices that can run in parallel from those that must wait. Keep the
  plan small enough to verify every item.

## 3. Execute

- Run independent slices in parallel when the tooling allows, respecting file
  ownership to avoid conflicting edits.
- Implement minimal, convention-matching diffs; write tests alongside behavior
  changes.
- Update the task ledger as each slice completes, fails, or becomes blocked.
- Use `uv run` for all repository Python tooling. Never use bare `python` or
  `pytest`, `from __future__ import annotations`, or `# type: ignore`.

## 4. Verify

- Run `uv run ruff format && uv run ruff check --fix` during development.
- Run `uv run ruff format --check && uv run ruff check && uv run pytest -v --tb=short`
  (or the scoped test target when explicitly requested) and capture exact output.
- Review the final diff for unrelated changes, secrets, and missing tests. Route
  high-risk changes through `code-reviewer`.
- A slice is not complete until its acceptance check has passed.

## 5. Report

Return a concise report containing:

| Slice | Status | Files | Verification |
|-------|--------|-------|--------------|

Then list the exact commands and results, unresolved blockers, and recommended
next steps. Do not claim any check passed unless you observed it pass.
