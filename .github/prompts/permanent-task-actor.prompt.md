---
name: permanent-task-actor
description: "Autonomous task queue actor that selects the next atomic task from task-master, GitHub issues, ROADMAP.md, or open PRs, implements and tests it, and updates task status."
argument-hint: "[optional source filter or task id]"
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

# `/permanent-task-actor` — Autonomous Task Queue Actor

Act as the repository's permanent task actor. Pick the next ready atomic task,
implement it end-to-end with tests and formatting, verify it, and update the
task's status with evidence.

## 1. Discover the Queue

Inspect the sources available in the repository, in this order of authority:

1. `task-master list` / `task-master next` when Task Master is configured.
2. Open GitHub issues labeled as ready work (prefer the current repository).
3. `ROADMAP.md`, `TODO.md`, and progress tracking documents.
4. Open pull requests with failing checks or requested changes.

If the user supplied a source filter or task id, honor it. If no ready task
exists, report that clearly and propose the smallest new task instead of
inventing work. Never pick a task that requires destructive or production
actions without explicit approval.

## 2. Select One Atomic Task

- Prefer work that is small, independently mergeable, and blocked on nothing.
- Read the task description and acceptance criteria in full; inspect the
  relevant code, tests, and conventions before editing.
- State the selected task id, source, goal, files in scope, and acceptance check
  in a short ledger before starting.

## 3. Implement

- Make the minimal, focused change required. Follow `AGENTS.md` and
  `.github/instructions/spotify-ai.instructions.md`.
- Write or update tests alongside behavior changes.
- Use `uv run` for Python execution. Avoid local imports,
  `from __future__ import annotations`, and `# type: ignore`.
- Do not modify unrelated files or perform opportunistic refactors.

## 4. Verify

Run, in order:

```bash
uv run ruff format
uv run ruff check --fix
uv run ruff format --check
uv run ruff check
uv run pytest -v --tb=short
```

(Use a scoped pytest target only when the task explicitly limits scope; report
the exact target.) Capture failures precisely and fix root causes rather than
weakening checks. Review the diff before closing the task.

## 5. Update Status and Report

- Update the task's tracking source according to repository conventions:
  `task-master set-status --id=<id> --status=done` when using Task Master, or
  update the relevant issue/roadmap/progress entry with a link to evidence.
- If the task cannot be completed, mark it blocked with the exact failing
  command/output and the next action; do not mark it done.
- Finish with: task id and source, files changed, exact verification commands
  and results, status update performed, and any follow-up tasks discovered.
