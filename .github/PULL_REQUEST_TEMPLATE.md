## Summary

<!-- Briefly describe what changed and why. -->

## Delegated work (if applicable)

- Work issue / [tracker #58](https://github.com/phoenixclever69550/spotify-ai/issues/58) / phase:
- Owner, base and reviewed head, owned paths and overlaps:
- Acceptance evidence, failed or skipped checks and reasons:
- [Roadmap review](https://github.com/phoenixclever69550/spotify-ai/blob/master/ROADMAP.review.md): prerequisite evidence, affected downstream issues and checks to refresh (or none):
- Blocker, next owner/action and latest issue handoff link:
- [ ] Updated the issue and, if scope or order changed, ROADMAP.execution.md. After merge, verify acceptance and update #58.

## Verification

- [ ] `uv run ruff format --check && uv run ruff check`
- [ ] `uv run pytest -v --tb=short --ignore=tests/e2e --ignore=smoke`
- [ ] If `.github/workflows/aw-*.md` or imported `.github/agents/*.agent.md` changed: ran `gh aw compile`

---

<details>
<summary>🤖 Quick AI & Replica VPS Commands (comment on this PR)</summary>

| Comment Command | What It Does | Primary Backend |
|---|---|---|
| `@deepseek <question>` | Fast direct DeepSeek v4.1 answer, code explanation, or diff critique | Replica VPS Bridge + Hindsight |
| `/autoagent <task>` | Full autonomous Plan → Peer Debate → Code → Test → Draft PR | Replica VPS Hub + OpenCode |
| `/automated [scope]` | Hands-free CI/review repair & verification pass | Replica VPS Hub + OpenCode |
| `/swarm review` | 5-phase parallel specialist PR review with inter-agent dialogue | Replica VPS + DeepSeek v4.1 / GLM 5.3 |
| `/debate <topic>` | Architect vs Challenger vs Pragmatist adversarial debate | Replica VPS + DeepSeek v4.1 |
| `/autosolve <fix>` | Iterative Coder ↔ Reviewer ↔ Test auto-solve loop | Replica VPS + OpenCode |
| `/triage-ci` | Diagnose failing CI checks and propose minimal fixes | Replica VPS + DeepSeek v4.1 |

Open directly in **Replica VS Code Web**: https://vscode.domenode.cloud

</details>
