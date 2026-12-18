---
name: autosolve
description: "Autonomous multi-agent Plan -> Code -> Adversarial Review -> Auto-Fix -> Verify loop that iterates until formatting, lint, tests, and code review pass."
argument-hint: "<bug, feature, or PR/issue objective>"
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
  - agent
  - dynamic-workflow/*
  - codegraph/*
  - hindsight/*
---

# `/autosolve` — Autonomous Multi-Agent Coder ↔ Reviewer Solve Loop

Solve the requested engineering objective end-to-end using a closed **Planner → Auto-Coder ↔ Code-Reviewer ↔ Verification Gate** feedback loop.

## 1. Sweep & Plan

- Read `AGENTS.md`, git status, and the exact files in scope (use `codegraph/*` and `hindsight/*` first for structural impact and prior decisions).
- Define the smallest atomic edit plan plus the exact pytest/ruff verification command.

## 2. Iterative Coder ↔ Reviewer ↔ Test Loop (up to 3 rounds)

For each round:
1. **Code (`auto-coder`):** Apply minimal, convention-matching edits + regression tests. Never use bare `python`/`pytest`, `from __future__ import annotations`, or `# type: ignore`.
2. **Verify (local gates):** Run:
   ```bash
   uv run ruff format && uv run ruff check --fix
   uv run ruff format --check && uv run ruff check
   uv run pytest -v --tb=short <scoped tests>
   ```
3. **Adversarial Review (`code-reviewer`):** Review the resulting `git diff` for correctness, security, edge cases, and missing tests.
4. **Feedback Handoff:** If any check fails or `code-reviewer` raises a Critical/Warning finding, pass the exact error output and critique back to `auto-coder` and iterate.

> You can also run the standalone DeepSeek v4.1 auto-solve loop directly via CLI:
> ```bash
> DEEPSEEK_TASK_BASE_URL=http://127.0.0.1:4097/opencode/v1 \
>   uv run python .github/scripts/deepseek_dynamic_agent.py \
>   --mode auto-solve --apply --paths "<files>" \
>   --verify-cmd "uv run ruff check && uv run pytest -q <tests>" \
>   --objective "<objective>"
> ```

## 3. Report

Summarize: rounds executed, Coder ↔ Reviewer handoff resolutions, exact files changed, exact verification commands/results, and any remaining risks.
