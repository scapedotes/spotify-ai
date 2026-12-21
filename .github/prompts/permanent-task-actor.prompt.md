---
name: permanent-task-actor
description: "Select one ready GitHub issue, verify ownership and roadmap gates, implement and test the change, then hand off evidence."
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

## 1. Discover the queue

Start with [#58](https://github.com/phoenixclever69550/spotify-ai/issues/58), the work issue and latest comments. Inspect current master, overlapping PR diffs, heads, reviews and checks. GitHub owns assignments and state. Use [the execution roadmap](../../ROADMAP.execution.md) for dependencies and [the validation roadmap](../../ROADMAP.validation.md) for test selection. Task Master, TODO and progress files are optional mirrors, never authority to start or close work.

Honor a source filter or task ID by matching it to a GitHub issue. If none is ready, propose the smallest gap without implementing it. If GitHub is unavailable, return a pending handoff without claiming or writing. Require explicit approval for destructive or production actions.

## 2. Select one atomic task

- Prefer small, independently mergeable work with satisfied prerequisites. Read the issue, acceptance criteria, code, tests and conventions in full.
- Check #59 before overlapping #52. Stop on competing claims or missing dependency evidence. Post owner, UTC, base SHA, paths, goal and acceptance checks in the issue; re-read to confirm no collision before editing. Branch from master. Keep one writer per path, including delegated tasks.

## 3. Implement

- Make the minimal, focused change required. Follow `AGENTS.md` and `.github/instructions/spotify-ai.instructions.md`.
- Write or update tests alongside behavior changes.
- Use `uv run` for Python execution. Avoid local imports, `from __future__ import annotations`, and `# type: ignore`.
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

Use a scoped pytest target only when the task explicitly limits scope; report the exact target. Fix root causes rather than weakening checks. Review the diff for scope. Refresh checks after head changes.

## 5. Update status and report

- At scope change, blockage, review and session end, post the validation roadmap handoff in the issue and link the decision in #58. Include exact commands, sanitized failures, skipped checks and reasons, changed files, follow-ups and the next action. If posting fails, return the unsent note explicitly.
- Update roadmap dependencies or test paths in the same PR when changed. A PR is review, not done. After merge, verify acceptance at the merged SHA, link results in the issue and #58, then release ownership. For analysis only, link the accepted decision and reviewed SHA. Mirror the confirmed state only afterward.
