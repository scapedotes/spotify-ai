---
name: automated
description: "Hands-free automated repo & CI maintainer (Replica VPS primary): inspects open PRs, failing checks, stale gh-aw lockfiles, and issues, then auto-fixes and verifies."
argument-hint: "[optional scope: pr, ci, issues, lockfiles, or specific target]"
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
  - dynamic-workflow/*
  - codegraph/*
  - hindsight/*
---

# `/automated` — Hands-Free Repository & CI Maintainer (Replica VPS Primary)

Run an automated maintenance and repair pass across the requested scope (or the full repository if no scope is given), using the **Replica VPS (`cloud-server-replica-main`)** AI rails (`:4097` Model Bridge, `:4098` Dynamic Workflow MCP, `:8888` Hindsight) as the primary orchestration layer.

## Automated Checklist

1. **Health & Drift Sweep:**
   - Check `git status`, open PRs, failing GitHub Actions runs, and open `[aw]` failure issues.
   - Verify `gh-aw` lockfiles match their `.github/workflows/aw-*.md` sources (and imported `.github/agents/*.agent.md` frontmatters).
   - Probe Replica VPS AI rails (`/health` on `:4097`, `:4098`, `:8888`, and n8n `/webhook/ai-stack-health`).
2. **Triage & Auto-Repair:**
   - Delegate mechanical lint/formatting/doc drift to `cleaner` (`glm-5.3-flash`).
   - Delegate code/CI/workflow fixes to `auto-coder` (`deepseek-v4.1-flash`) with regression tests.
   - Have `code-reviewer` adversarially verify the diff before concluding.
3. **Full Verification Gate:**
   ```bash
   uv run ruff format --check && uv run ruff check
   uv run pytest -v --tb=short --ignore=tests/e2e --ignore=smoke
   ```
4. **Concise Action Report:** Summarize every issue found, what was fixed automatically, verification outputs, and any items needing maintainer approval.
