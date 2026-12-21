# GitHub Copilot Instructions — Spotify AI

This repository's authoritative rules live in [`AGENTS.md`](../AGENTS.md). Read it
before making changes; this file is a concise pointer plus the must-know gates.

**Active work tracker:** GitHub issues, PRs, and checks are authoritative — see
[tracker #58](https://github.com/phoenixclever69550/spotify-ai/issues/58) and
[`ROADMAP.md`](../ROADMAP.md). Task Master is an optional local mirror only. At claim,
scope change, blockage, review and merge, record owner, UTC timestamp, base/head SHA,
owned paths, blocker, next action, checks and merge evidence in the work issue.

## Non-Negotiable Rules

- **Use `uv run` for every Python command.** Always run `uv run pytest`,
  `uv run python`, `uv run ruff`, etc. Never invoke bare `python` or `pytest`.
- **Python 3.14 native annotations.** Do not add
  `from __future__ import annotations`; write modern type hints directly. Do not
  suppress type errors with `# type: ignore` — fix the underlying issue.
- **Top-level imports only.** No local imports or `TYPE_CHECKING` guards; move
  shared types to a neutral module to break cycles.
- **All database access goes through `src/spotify_ai/db/session.py`.** Never
  manage raw connections manually.
- **Never commit secrets or hardcoded credentials.** Reference environment
  variables or configured secret stores by name only.
- **Tests ship with behavior changes.** Use `AsyncMock` for async, `MagicMock`
  for sync, and `httpx.MockTransport` for HTTP. Follow repo conventions: async
  tests use `asyncio.run()` in sync tests except scraper tests
  (`@pytest.mark.anyio`) and smoke tests (`@pytest.mark.asyncio`); no
  `conftest.py` additions — fixtures live per-file or per-class.

## Required Verification Gate

Before finishing any change, run:

```bash
uv run ruff format --check
uv run ruff check
uv run pytest -v --tb=short
```

Fix failures instead of weakening checks. For iterative edits, run
`uv run ruff format && uv run ruff check --fix` first.

## Custom Agents

Invoke these Copilot custom agents from `.github/agents/`:

- `workflow-orchestrator` — plans multi-step work, delegates slices, tracks state,
  runs validation gates, and hands off with evidence.
- `code-reviewer` — reviews PRs and diffs for correctness, security, edge cases,
  and missing tests.
- `auto-coder` — implements scoped fixes, docs, and small features with minimal
  diffs and verification.
- `repo-analyst` — audits repository architecture, health, tech debt, and CI.
- `codebase-auditor` (`my-agent.agent.md`) — evidence-first audit against
  roadmaps, progress claims, and commits.
- `hermes-bridge` — connects Copilot Chat to Hindsight memory, CodeGraph, and
  local/remote model rails without exposing credentials.
- `multi-repo-ops` — switches across `phoenixclever69550/*` repositories and
  triages PRs, CI, and releases.
- `azure-devops` — read/approved-update workflows for Azure DevOps work items.

## Reusable Prompts

Run these from `.github/prompts/`:

- `/dynamic-workflow` — sweep → plan → parallel execute → verify → report on any
  task or repository.
- `/permanent-task-actor` — pick and complete the next atomic task from GitHub
  issues, open PRs, `ROADMAP.md` (Task Master is an optional local mirror).
- `/repo-switch-audit` — switch cross-repo context and produce a health audit.
- `/model-router-check` — verify LiteLLM, 9Router, OpenCode Go, Hermes, AGY, and
  Copilot model routing safely.
- `/pr-autopilot` — review a PR diff, diagnose failing CI, apply minimal fixes,
  and report merge readiness.

Path-specific Python rules live in
`.github/instructions/spotify-ai.instructions.md` and apply to `src/**/*.py` and
`tests/**/*.py`.
