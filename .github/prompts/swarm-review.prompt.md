---
name: swarm-review
description: "Run a 5-phase parallel multi-agent PR or branch review (Correctness + Security + Tests + Cleaner -> Peer Dialogue -> Adversarial Verifier) with optional auto-fix handoff."
argument-hint: "[optional: base ref like origin/master or PR number]"
agent: swarm-coordinator
tools:
  - search
  - codebase
  - runCommands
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

# `/swarm-review` — 5-Phase Multi-Agent PR Review

Execute a thorough, zero-noise multi-agent review of the current branch or specified pull request.

## 1. Run the 5-Phase DeepSeek v4.1 Swarm

```bash
DEEPSEEK_TASK_BASE_URL=http://127.0.0.1:4097/opencode/v1 \
  uv run python .github/scripts/deepseek_dynamic_agent.py \
  --mode pr-review --base origin/master
```

Or fan out parallel `code-reviewer`, `codebase-auditor`, and `cleaner` subagents over disjoint file groups (application code, workflows/security, tests/docs), followed by a peer cross-check round.

## 2. Verify Every Candidate Finding

- Confirm every finding directly against the source files and diff lines.
- Drop speculative noise; separate **Verified** vs **Unverified** findings transparently.
- Group verified findings into **Critical**, **Warning**, and **Suggestion** with exact `file:line` references and minimal fixes.

## 3. Optional Auto-Fix Handoff

If Critical or Warning findings exist, offer or trigger a clean handoff to `auto-coder` (or `/autosolve`) to patch them and add regression tests.
