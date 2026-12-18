---
name: swarm
description: "Launch a concurrent multi-agent swarm with inter-agent peer dialogue, adversarial verification, and synthesis across DeepSeek v4.1 Flash, GLM 5.3 Flash, and Copilot specialists."
argument-hint: "<objective> [optional: --mode review|task|debate|audit|auto-solve]"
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

# `/swarm` — Concurrent Multi-Agent Swarm with Inter-Agent Dialogue

Run a parallel multi-agent swarm for the requested objective so specialist agents inspect independently, **talk to each other** on a shared message bus, challenge weak assumptions, and synthesize a verified plan or fix.

## 1. Choose the Right Execution Rail

1. **Dynamic Workflow MCP (`dynamic-workflow/*` on `127.0.0.1:4098/mcp`):** Use `workflow_fanout` or `workflow_dag` for fast multi-model parallel exploration when local MCP is healthy.
2. **DeepSeek v4.1 5-Phase Swarm CLI:** Run directly against the local bridge (`127.0.0.1:4097/opencode/v1`):
   ```bash
   DEEPSEEK_TASK_BASE_URL=http://127.0.0.1:4097/opencode/v1 \
     uv run python .github/scripts/deepseek_dynamic_agent.py \
     --mode multi-agent-task --objective "<objective>"
   ```
3. **Copilot Subagent Fan-Out (`agent` tool):** Delegate disjoint slices to `repo-analyst`, `codebase-auditor`, `auto-coder`, `code-reviewer`, and `cleaner`.

## 2. Enforce Inter-Agent Cross-Talk

- After initial specialist passes, share every lane's findings and open questions with peer lanes so agents explicitly `agree`, `challenge`, `refine`, or `handoff` across domains.
- Pass all candidate findings through adversarial verification (`code-reviewer` or Phase 4 verifier) against actual repository files. Never mark unverified items as verified.

## 3. Report

Deliver:
- **Executive Synthesis & Prioritized Next Actions**
- **Verified Findings** (`Severity | File:Line | Evidence | Fix`)
- **Inter-Agent Dialogue Highlights** (`From -> To | Stance | Resolution`)
- **Exact Commands & Telemetry Observed**
