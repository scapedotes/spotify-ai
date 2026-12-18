# Spotify AI Analytics

Personal Spotify analytics, listening-memory (PostgreSQL + `pgvector`), and natural-language music assistant — integrated with a self-sufficient **Replica VPS + GitHub Copilot + DeepSeek v4.1 Flash Multi-Agent** automation stack.

**Stack:** Python 3.14 · FastAPI · PostgreSQL 17 + `pgvector` · SQLAlchemy 2.0 · HTMX · `uv` · OpenCode · GitHub Agentic Workflows (`gh-aw`) · Replica VPS (`cloud-server-replica-main`)

---

## 1. Talk to AI Directly in GitHub & Copilot (Quick Reference)

You can talk to the models and trigger autonomous multi-agent coding directly from **any GitHub PR, Issue comment, or VS Code Copilot Chat** — routed primarily through your always-on **Replica VPS (`cloud-server-replica-main`)** with automatic OpenCode Go fallback.

| Command (GitHub Comment or Copilot Chat) | What It Does | Execution Rail |
|---|---|---|
| **`@deepseek <question>`** | Fast direct DeepSeek v4.1 answer, code explanation, or diff critique | Replica VPS Bridge + Hindsight (primary) |
| **`@deepseek fix <task>`** | Direct escalation from mention to autonomous coding + Draft PR | Replica VPS Hub + OpenCode |
| **`/autoagent <task>`** *(aliases: `/auoagent`, `/auto-agent`)* | Full autonomous **Plan → Peer Debate → Code → Ruff/Pytest → Draft PR** | Replica VPS Hub + OpenCode |
| **`/automated [scope]`** *(alias: `/auto`)* | Hands-free CI/review repair, lockfile check, and verification (`review`/`audit` for read-only) | Replica VPS Hub + OpenCode |
| **`/autosolve <objective>`** | Iterative **Coder ↔ Adversarial Reviewer ↔ Test** solve loop | Replica VPS + DeepSeek v4.1 |
| **`/swarm [review\|task\|debate\|consensus\|audit]`** | 5-phase concurrent specialist swarm with inter-agent peer dialogue bus | Replica VPS + DeepSeek v4.1 / GLM 5.3 |
| **`/debate <topic>`** | Architect vs Risk Challenger vs Pragmatist peer rebuttal & verdict | Replica VPS + DeepSeek v4.1 |
| **`/triage-ci [details]`** | Diagnose failing CI checks and propose minimal verified fixes | Replica VPS + DeepSeek v4.1 |
| **`/deepseek-task <name>`** | Run a configured task from [`.github/deepseek-tasks.yml`](.github/deepseek-tasks.yml) (`cleaner-pass`, `spotify-health-audit`, …) | DeepSeek v4.1 / GLM 5.3 |

**GitHub UI Experience:**
- **Instant feedback:** Every PR/Issue command gets an immediate `👀` reaction on pickup and `🚀` when finished.
- **Rich PR reports:** Verdict badges (`✅ Ready` / `⚠️ Review Suggestions` / `❌ Action Required`), Replica VPS primary backend telemetry, collapsible **Inter-Agent Dialogue Bus** and **Execution Trace**, plus a quick-command bar in every comment.
- **Structured templates:** Use the **"🤖 AutoAgent / @deepseek Task"** Issue Form (`.github/ISSUE_TEMPLATE/ai-autoagent-task.yml`) or the PR template (`.github/PULL_REQUEST_TEMPLATE.md`) with direct links to Replica VS Code Web & n8n Agent Hub.

---

## 2. Replica VPS (`cloud-server-replica-main`) — Primary Integrated AI Hub

The always-on **Replica VPS (`164.37.124.101`, `cloud-server-replica-main`)** acts as the primary AI control plane behind GitHub Actions, Copilot, and cloud VS Code:

```text
GitHub PR / Issue (@deepseek, /autoagent, /automated, /swarm)  ──┐
VS Code Web & Copilot Chat (https://vscode.domenode.cloud)     ──┼──► Replica VPS (cloud-server-replica-main)
Local Workstation / CLI / Tailscale Tailnet                    ──┘      ├── n8n GitHub Agent Hub (:5678 / HTTPS)
                                                                        │     ├── POST /webhook/github-agent-hub  (auth X-Replica-Token)
                                                                        │     ├── POST /webhook/multi-agent-swarm
                                                                        │     ├── POST /webhook/copilot-maintainer
                                                                        │     ├── GET  /webhook/ai-stack-health
                                                                        │     └── Instance-level MCP Server (enabled)
                                                                        ├── Copilot Model Bridge  (:4097) ──► 8 providers / 30 models
                                                                        ├── Dynamic Workflow MCP  (:4098) ──► fanout / pipeline / DAG / MoA
                                                                        ├── Hindsight Memory      (:8888 / :9999) ──► pgvector repo memory
                                                                        ├── OpenCode v2.5.1       (:4096) · LiteLLM (:8000) · 9Router (:20128)
                                                                        ├── Hermes Agent          (:8642) · T3 Code (:3773) · Antigravity (agy)
                                                                        └── VS Code Web Server    (:8458 -> Traefik HTTPS + Tailscale)
```

### Cloud & Remote Access Endpoints

| Service | URL / Access | Notes |
|---|---|---|
| **Replica VS Code Web (Primary HTTPS)** | `https://vscode.domenode.cloud` *(also `https://vscode.spotrecap.com` & `https://vscode-164-37-124-101.sslip.io`)* | Token-protected (`?tkn=...` from `~/.config/ai/vscode-web.token` on replica); built-in Copilot Chat + MCP + Python/Ruff |
| **Replica VS Code Web (Tailnet)** | `https://cloud-server-10763069.tailb9956.ts.net:8458` | Private Tailscale HTTPS |
| **Desktop VS Code Remote-SSH** | `vscode://vscode-remote/ssh-remote+onecom-vps/home/ubuntu/repos/my-repo` | Opens full repo or `github-repos.code-workspace` |
| **Replica n8n Agent Hub** | `https://n8nwithpostgrescs2456083nyf3a3-n8nwithpo-5733bd-164-37-124-101.sslip.io` | Authenticated multi-agent & Copilot webhooks + Instance-level MCP |
| **Replica Hermes Dashboard** | `https://hermescs2456083r8n0dm-hermes-19c1be-164-37-124-101.sslip.io` | Hermes runtime & gateway status |
| **T3 Code & Hindsight UI (Tailnet)** | `https://cloud-server-10763069.tailb9956.ts.net:8446` · `:8448` | Private Tailscale HTTPS |

### GitHub Actions ↔ Replica VPS Wiring
Set once at the repository level (`gh variable set` / `gh secret set`):
- `vars.REPLICA_N8N_BASE_URL` — Replica VPS n8n base URL
- `vars.REPLICA_VSCODE_URL` — `https://vscode.domenode.cloud`
- `vars.REPLICA_PRIMARY_ENABLED` — `true` (falls back automatically to GitHub Actions OpenCode Go proxy if the VPS is offline)
- `secrets.REPLICA_WEBHOOK_TOKEN` — shared `X-Replica-Token` authenticating GitHub Actions → Replica VPS n8n Hub

---

## 3. Repository Setup & Quick Start

### Local Dev Stack (Zero Secrets / Throwaway Docker DB)

```bash
uv sync                    # Install Python 3.14 dependencies
bash scripts/dev_up.sh     # Starts pgvector DB (:5433) -> migrations -> fixture -> serves :8765
```

### Real Database (Cloud SQL / `.env`)

```bash
cp .env.example .env       # Fill in CLOUD_PROVIDER, DB, Spotify OAuth, and LLM keys
uv sync
uv run uvicorn spotify_ai.api.main:create_app --factory --host 127.0.0.1 --port 8765
```

### Quality Gates (Required Before Every Commit)

```bash
uv run ruff format --check && uv run ruff check
uv run pytest -v --tb=short --ignore=tests/e2e --ignore=smoke
```

> Always invoke Python via `uv run` (never bare `python`/`pytest`). Do not use `from __future__ import annotations` or `# type: ignore`. If you edit `.github/workflows/aw-*.md` or any imported `.github/agents/*.agent.md`, recompile lockfiles with `gh aw compile`. See [AGENTS.md](AGENTS.md) for the full rulebook and [docs/dataset-and-operations.md](docs/dataset-and-operations.md) for dataset counts, migrations, and deployment details.

---

## 4. Copilot, Dynamic Workflows & Multi-Agent Architecture

| Layer | Files / Endpoint | Primary Model(s) | Capabilities |
|---|---|---|---|
| **Copilot Custom Agents** | `.github/agents/*.agent.md` | Replica Bridge / Copilot | `@deepseek` (`deepseek`), `swarm-coordinator`, `workflow-orchestrator`, `auto-coder`, `code-reviewer`, `codebase-auditor`, `cleaner`, `hermes-bridge`, `multi-repo-ops`, `repo-analyst`. |
| **Copilot Slash Prompts** | `.github/prompts/*.prompt.md` | Bound to specialist agents | `/deepseek`, `/autoagent`, `/automated`, `/swarm`, `/autosolve`, `/agent-debate`, `/swarm-review`, `/ci-autofix`, `/dynamic-workflow`, `/pr-autopilot`, `/deepseek-task`, `/cleaner`, `/model-router-check`. |
| **DeepSeek v4.1 Agentic Dynamic Workflow** | `.github/workflows/deepseek-dynamic-workflow.yml`<br>`.github/scripts/deepseek_dynamic_agent.py` | Replica VPS Hub + `deepseek-v4.1-flash` + `glm-5.3-flash` | Auto-reviews every PR and handles `@deepseek`, `/autoagent`, `/automated`, `/autosolve`, `/swarm`, `/debate`, and `/triage-ci` with instant `👀`/`🚀` reactions, Replica VPS primary briefing, 5-phase peer dialogue, adversarial verification, and autonomous draft PR coding. |
| **Configured DeepSeek Tasks** | `.github/deepseek-tasks.yml`<br>`.github/scripts/run_deepseek_task.py` | `deepseek-v4.1-flash` / `glm-5.3-flash` | Secret-safe bounded context assembly + one-shot audits (`spotify-health-audit`, `repo-health-audit`, `analytics-query-review`, `ui-chat-review`, `ci-test-triage`, `docs-consistency`, `cleaner-pass`, `custom`). |
| **OpenCode Dynamic Workflows** | `.opencode/workflows/ai-tools/*.ts`<br>`.opencode/agent/*.md` | `opencode-go/deepseek-v4.1-flash` + `glm-5.3-flash` | TypeScript multi-phase swarms: `agentic-deepseek-swarm.ts`, `swarm-autosolve.ts`, `review-diff.ts`, `model-consensus.ts`, `qa-smoke.ts`. |
| **GitHub Agentic Workflows (`gh-aw`)** | `.github/workflows/aw-*.md` + `.lock.yml` | Copilot BYOK → `deepseek-v4.1-flash` | Sandboxed AWF workflows (`aw-dynamic-orchestrator`, `aw-coding`, `aw-review`, `aw-analysis`, `aw-ui-audit`). |
| **GitHub UI Templates** | `.github/ISSUE_TEMPLATE/*`<br>`.github/PULL_REQUEST_TEMPLATE.md` | — | Structured AutoAgent Issue Form, Replica VPS quick-launch links, and PR command cheat-sheet. |
| **GitLab Duo (Advanced Cross-Vendor)** | `.gitlab/duo/chat-rules.md`<br>`.gitlab/duo/mcp.json`<br>`.gitlab/duo/agent-config.yml`<br>`.gitlab/duo/flows/*.yml` | GitLab Duo + DeepSeek v4.1 + GLM 5.3 | Native Duo Chat custom rules, Duo Agent Platform sandbox, MCP wiring (`dynamic-workflow`, `hindsight`, `codegraph`, `memory`, `context7`), and 3 multi-phase cross-vendor flows (`autoagent-swarm`, `automated-ci-healer`, `deepseek-cross-review`) using the exact same `@deepseek`, `/autoagent`, `/automated`, `/swarm`, and `/debate` commands. |
| **Runtime App LLM Rails** | `src/spotify_ai/ai/runtime_llm.py`<br>`src/spotify_ai/api/llm_routes.py` | 12 provider rails | Live chat/model picker supporting `opencode_go`, `opencode`, `hermes`, `ollama`, `litellm`, `9router`, `deepseek`, `vertex_ai`, `openai`, `anthropic`, `xai`, and `openrouter`. |
| **Cross-Repo Pack Migrator** | `.github/scripts/migrate_ai_config.py` | Stack-aware | Clones this Copilot / OpenCode / DeepSeek workflow pack into any other repo. |

### Direct CLI Examples (Replica VPS or Local Bridge `127.0.0.1:4097`)

```bash
# 1. Fast @deepseek question routed through Replica VPS (or local bridge fallback)
DEEPSEEK_TASK_BASE_URL=http://127.0.0.1:4097/opencode/v1 \
  uv run python .github/scripts/deepseek_dynamic_agent.py \
  --mode ask --objective "Explain how runtime_llm.py selects fallback providers"

# 2. Full 5-phase PR review with inter-agent peer dialogue
DEEPSEEK_TASK_BASE_URL=http://127.0.0.1:4097/opencode/v1 \
  uv run python .github/scripts/deepseek_dynamic_agent.py \
  --mode pr-review --base origin/master

# 3. Trigger GitHub Actions manually for any mode
gh workflow run deepseek-dynamic-workflow.yml -f mode=ask -f objective="Audit OAuth routes"
gh workflow run deepseek-dynamic-workflow.yml -f mode=autonomous-code -f objective="Add unit test for health endpoint"

# 4. Run any configured DeepSeek / GLM cleaner task
uv run python .github/scripts/run_deepseek_task.py --list
DEEPSEEK_TASK_BASE_URL=http://127.0.0.1:4097/opencode/v1 \
  uv run python .github/scripts/run_deepseek_task.py --task cleaner-pass
```

---

## 5. Setting Up Your Own Tasks & Workflows

1. **Add a configured DeepSeek / GLM task:** Append an entry under `tasks:` in [`.github/deepseek-tasks.yml`](.github/deepseek-tasks.yml) and verify with `uv run python .github/scripts/run_deepseek_task.py --task <your-task> --dry-run`.
2. **Add a Copilot custom agent or slash prompt:** Create `.github/agents/<name>.agent.md` or `.github/prompts/<name>.prompt.md` with YAML frontmatter (`name`, `description`, `tools`, optional `agent`/`handoffs`), then run:
   ```bash
   uv run pytest -q tests/test_github_agents_workflows.py tests/test_deepseek_task.py tests/test_deepseek_dynamic_agent.py
   ```
3. **Modify a `gh-aw` workflow or imported `.agent.md`:** Always run `gh aw compile` so `.github/workflows/aw-*.lock.yml` hashes stay in sync.

---

## 6. Further Documentation

- [docs/dataset-and-operations.md](docs/dataset-and-operations.md) — Full dataset inventory, migration commands, deployment topology, and coverage details
- [docs/running-locally.md](docs/running-locally.md) — Local environment setup and migration flags
- [docs/architecture.md](docs/architecture.md) — Backend architecture, data flow, and Cloud Run Jobs
- [docs/deployment-status.md](docs/deployment-status.md) — Live deployment notes and Spotify broker wiring
- [AGENTS.md](AGENTS.md) — Enforced coding conventions, testing patterns, and workflows
