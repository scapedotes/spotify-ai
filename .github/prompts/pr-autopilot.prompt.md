---
name: pr-autopilot
description: "Review a pull request diff, diagnose failing CI checks, apply minimal fixes, and verify merge readiness."
argument-hint: "<PR number or URL>"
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
  - github/*
  - agent
---

# `/pr-autopilot` — Pull Request Review & CI Autopilot

Drive the specified pull request toward merge readiness with minimal, verified
changes. Do not merge, close, force-push, or rewrite history without explicit
user approval; never touch a different PR than the one requested.

## 1. Identify the PR

- Resolve the PR number/URL to an explicit `owner/repo`, title, author, base and
  head branch, and head commit SHA.
- Confirm the local worktree/branch matches the PR head before editing (or check
  out the PR branch only when asked). If the working tree is dirty or the branch
  diverges, stop and report before changing anything.

## 2. Review the Diff

- Fetch and inspect the complete diff, changed files, and existing review
  comments/checks. Delegate deep review to `code-reviewer` when risk warrants.
- Check correctness, security (secrets, injection, unsafe interpolation, overly
  broad permissions), edge cases, repository conventions, and test coverage.
- Cite findings with exact file paths and line numbers; group as Critical,
  Warning, and Suggestion.

## 3. Diagnose Failing CI

- List required and failing checks with run IDs and job/step names.
- Read only the relevant failing log section; identify the precise error line
  and reproduction command.
- Classify each failure as caused by this PR, pre-existing/flaky, or
  infrastructure/access. Do not "fix" unrelated failures without reporting them.

## 4. Apply Minimal Fixes and Verify

- Make focused changes for PR-caused issues, add/update tests where behavior
  changed, and follow `AGENTS.md` (use `uv run`, Python 3.14 native annotations,
  no `from __future__ import annotations`, no `# type: ignore`).
- Run the relevant checks locally:
  `uv run ruff format && uv run ruff check --fix`, then
  `uv run ruff format --check && uv run ruff check && uv run pytest -v --tb=short`.
- Re-run the failing CI-relevant command locally and report exact output. If
  pushing updates is desired, summarize the diff first and respect normal PR
  review/branch-update rules.

## 5. Report Merge Readiness

Provide:

| Dimension | Status | Evidence |
|-----------|--------|----------|
| Diff review | pass / issues / n/a | findings with file:line |
| CI checks | pass / fail / pending | run IDs and failing step |
| Local verification | pass / fail | exact commands + results |
| Tests | pass / gaps | coverage of changed behavior |
| Merge readiness | ready / blocked / needs-approval | reason |

List any remaining blockers and the smallest next action. Do not claim a check
passed unless you observed the passing result.
