---
name: agent-debate
description: "Run a structured multi-agent / multi-model adversarial debate (Architect vs Risk Challenger vs Pragmatist -> Peer Rebuttal -> Verdict) before committing to a complex design."
argument-hint: "<architecture decision, tradeoff question, or refactor proposal>"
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
  - agent
  - dynamic-workflow/*
  - codegraph/*
  - hindsight/*
---

# `/agent-debate` — Multi-Agent Adversarial Debate & Consensus

Use multiple independent agents and model tiers (`deepseek-v4.1-flash` + `glm-5.3-flash`, or Dynamic Workflow MCP `workflow_moa`) to debate a design choice, expose blind spots, and converge on a grounded recommendation.

## 1. Opening Positions (Parallel)

Spawn 3 independent perspectives grounded in the actual codebase:
- **Architect (`deepseek-v4.1-flash`):** Proposes the cleanest modular design and boundaries.
- **Risk Challenger (`deepseek-v4.1-flash`):** Attacks hidden failure modes, security/concurrency hazards, and migration risks.
- **Pragmatist (`glm-5.3-flash`):** Argues for minimal diff size, lowest operational complexity, and simplest tests.

## 2. Peer Rebuttal Round

Feed all three opening positions back across the agents so each perspective directly challenges or refines the others (`agree` / `challenge` / `refine` / `handoff`).

> CLI shortcut against the local bridge:
> ```bash
> DEEPSEEK_TASK_BASE_URL=http://127.0.0.1:4097/opencode/v1 \
>   uv run python .github/scripts/deepseek_dynamic_agent.py \
>   --mode debate --objective "<question>"
> ```

## 3. Verdict & Implementation Handoff

Present:
- **Winning Recommendation & Why**
- **Key Objections Addressed** (from the rebuttal bus)
- **Concrete File-Level Implementation Plan** ready to hand off to `auto-coder` or `/autosolve`.
