---
name: ci-autofix
description: "Diagnose failing GitHub Actions checks or local pytest/ruff failures across parallel specialist agents, apply minimal fixes + regression tests, and verify green locally."
argument-hint: "[PR number, workflow run ID, or failing test path]"
agent: swarm-coordinator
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
  - github/*
  - agent
  - dynamic-workflow/*
  - codegraph/*
---

# `/ci-autofix` — Multi-Agent CI Failure Triage & Auto-Fix

Diagnose failing CI checks, separate PR-caused regressions from pre-existing/environment failures, fix PR-caused failures cleanly, and prove the fix locally.

## 1. Gather Failure Evidence

- Inspect the PR's check runs and failing job logs (or run the failing `uv run ruff` / `uv run pytest` command locally).
- Group failures by root cause (e.g., OpenAPI client drift, lint/formatting, test assertion regression, workflow YAML/Python 3.12 syntax, live-DB-only CI env failure).

## 2. Parallel Root-Cause Triage & Fix

- Assign independent failure groups to parallel specialist lanes (`auto-coder` for code/tests, `cleaner` for lint/formatting/docs, `code-reviewer` for verification).
- Apply only minimal, targeted fixes — never weaken assertions or suppress lint/type checks (`# type: ignore`, `# noqa` without justification).

## 3. Verify & Report

Run:
```bash
uv run ruff format --check && uv run ruff check
uv run pytest -v --tb=short <reproduced failing tests>
```
Report a clear table: `Check / Test | Root Cause | Classification (PR / Pre-existing / Infra) | Fix Applied | Local Verification`.
