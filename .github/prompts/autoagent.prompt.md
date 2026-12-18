---
name: autoagent
description: "Fully autonomous multi-agent workflow (Replica VPS primary) that plans, debates across specialists, implements minimal code + tests, runs ruff/pytest gates, and prepares a ready PR."
argument-hint: "<feature, bugfix, issue, or PR objective>"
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

# `/autoagent` — Autonomous Multi-Agent Engineering Loop (Replica VPS Primary)

Execute the user's objective end-to-end with minimal friction, routing parallel specialist reasoning through the **Replica VPS (`cloud-server-replica-main`)** Dynamic Workflow MCP (`:4098/mcp`), Model Bridge (`:4097`), and Hindsight Memory (`:8888`) first.

## 1. Grounding & Memory Recall

- Query `hindsight/*` and `codegraph/*` for existing design decisions, affected callers, and blast radius.
- Read `AGENTS.md` and inspect `git status` + the exact files in scope.

## 2. Parallel Specialist Plan & Inter-Agent Peer Dialogue

- Fan out 2–4 non-overlapping specialist perspectives via `dynamic-workflow/*` (`workflow_fanout` / `workflow_moa`) or parallel Copilot subagents (`repo-analyst`, `auto-coder`, `code-reviewer`, `cleaner`).
- Run one peer cross-check round so specialists challenge risks, missing edge cases, and test gaps before touching code.

## 3. Implement & Self-Verify (Closed Loop)

1. Implement minimal, clean edits plus targeted regression tests (`auto-coder`).
2. Run repository quality gates:
   ```bash
   uv run ruff format && uv run ruff check --fix
   uv run ruff format --check && uv run ruff check
   uv run pytest -v --tb=short <relevant tests>
   ```
3. Run an adversarial `code-reviewer` pass on `git diff` and resolve every Critical/Warning issue before finishing.
4. If `.github/workflows/aw-*.md` or any imported `.github/agents/*.agent.md` changed, recompile `gh-aw` lockfiles (`gh aw compile`).

## 4. Deliverable

Report: execution rail used (Replica VPS / local), inter-agent peer dialogue highlights, exact files changed, exact verification commands & pass counts, and PR/merge readiness.
