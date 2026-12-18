# Merge request — <title>

## Precondition: a green CI run

The four required gates (`ruff-format`, `ruff-check`, `pytest`, `e2e`) must be **green on this
branch's pipeline** before this merge request lands on `master`. They run on GitLab CI — GitHub
Actions is blocked by the account's $0 budget (`KI-013`, [`docs/ci.md`](../../docs/ci.md)).

- [ ] `ruff-format` — green
- [ ] `ruff-check` — green
- [ ] `pytest` — green, coverage ≥ the floor
- [ ] `e2e` — green

A local `bash scripts/ci.sh` run is **not** a substitute: say which of the two you have, because a
local green is a developer-tree reading, not a CI result.

## What changed

<!-- one line per file, the same shape as the item's report -->

## Measured

<!-- the commands that were run and their real output -->

## Unverified

<!-- what could not be proved locally, and what would prove it -->

---

<details>
<summary>🤖 GitLab Duo + Replica VPS Quick Commands</summary>

| Duo Chat / MR Command | What It Does | Primary Backend |
|---|---|---|
| `@deepseek <question>` | Fast direct DeepSeek v4.1 answer, code explanation, or MR critique | Replica VPS Bridge + Hindsight |
| `/autoagent <task>` | 5-phase Plan → Cross-Vendor Debate → Code → Ruff/Pytest → MR | GitLab Duo + Replica VPS MCP |
| `/automated [scope]` | Hands-free CI/pipeline/MR diagnosis, repair & verification | GitLab Duo + Replica VPS MCP |
| `/swarm review` | Parallel cross-vendor Duo + DeepSeek v4.1 + GLM 5.3 MR review | Replica VPS MCP (`:4098`) |
| `/debate <topic>` | Duo Architect vs DeepSeek Challenger vs GLM Pragmatist debate | Cross-vendor MoA |
| `/autosolve <fix>` | Iterative Coder ↔ Adversarial Reviewer ↔ Pytest loop | Duo + DeepSeek v4.1 |

- **Open in Replica VS Code Web:** https://vscode.domenode.cloud
- **Replica n8n Agent Hub:** https://n8nwithpostgrescs2456083nyf3a3-n8nwithpo-5733bd-164-37-124-101.sslip.io

</details>
