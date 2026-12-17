---
name: repo-switch-audit
description: "Instant GitHub repository context switch and health audit for phoenixclever69550 repositories."
argument-hint: "<owner/repo or repository name>"
agent: multi-repo-ops
tools:
  - search
  - fetch
  - runCommands
  - github/*
  - githubRepo
  - problems
  - changes
---

# `/repo-switch-audit` — Repository Context Switch & Health Audit

Switch context to the requested repository and produce a concise, evidence-based
health audit. If no repository was supplied, list accessible candidate
repositories and ask which one to audit; do not guess.

## 1. Resolve the Target

- Normalize the target to an explicit `owner/repo` (default owner
  `phoenixclever69550` when only a repository name is given).
- Confirm repository metadata (default branch, visibility/archived state, URL)
  with read-only GitHub queries.
- If a local checkout is requested, verify its remotes and current branch before
  running commands; do not switch local branches or remotes without saying so.

## 2. Health Check

Collect the smallest useful set of facts:

- Recent commits on the default branch and branch protection/merge policy if
  visible.
- Open pull requests with head SHA, review state, mergeability, and check status.
- Open issues and labels indicating blockers or ready work.
- Recent workflow runs, especially failures on the default branch or open PRs.
- Release/tag state and any environment or secret configuration that is missing
  (report names only, never values).

## 3. Triage

Summarize:

1. **Repository card** — repo, default branch, latest commit, remote URL.
2. **CI and PRs** — failing PR/run IDs, failing job/step, and the exact error
   line when available.
3. **Issues and backlog** — blockers and the next smallest actionable task.
4. **Release/environment readiness** — gaps, missing workflow preconditions, or
   "no issues observed" with what was checked.
5. **Recommended next action** — one concrete step, with a handoff to
   `workflow-orchestrator` when implementation is needed.

Keep mutations out of this workflow. Never print secrets or huge logs, and cite
run IDs, PR numbers, URLs, or file paths for every finding.
