# GitHub Layout, Dual-VPS AI Stack & n8n Integration Architecture

Verified 2026-12-19 across `cloudy` (`new-vps`, primary automation VPS) and `cloud-server-10763069` (`onecom-vps`, public edge & failover replica).

## 1. Dual-VPS Topology (`cloudy` + `onecom-vps`)

| Capability | `cloudy` (`new-vps`, `164.37.124.45` / `100.74.24.115`) | `onecom-vps` (`164.37.124.101` / `100.79.12.88`) |
|---|---|---|
| **VS Code Web** | `https://cloudy.tailb9956.ts.net:8458/` (`127.0.0.1:8444`, Tailnet) | `https://vscode.domenode.cloud/` (Public Traefik) + Tailnet `:8458` |
| **Copilot Mobile PWA** | `https://cloudy.tailb9956.ts.net:8452/` (`127.0.0.1:8099`, Chat + VS Code + n8n) | — |
| **Copilot Model Bridge** | `0.0.0.0:4097` (`/v1/*` → `/smart/v1/*`, Azure Foundry, LiteLLM, 9Router, Hermes, AGY, OpenCode) | `0.0.0.0:4097` |
| **LiteLLM Proxy** | `127.0.0.1:8000` (`litellm.service`, `MemoryMax=700M`, Azure UE2 + Gemini + OpenCode fallbacks) | Failover via bridge |
| **Dynamic Workflow MCP** | `0.0.0.0:4098/mcp` (9 orchestration tools) | `0.0.0.0:4098/mcp` |
| **Hindsight Memory** | `127.0.0.1:8888` (`hindsight` container + MCP `/mcp/hermes/`) | `127.0.0.1:8888` |
| **n8n Automation Hub** | `https://n8nwithpostgrescs2459327jvkc4a-n8nwithpo-045ed2-164-37-124-45.sslip.io` (13 active workflows + MCP) | `https://n8nwithpostgrescs2456083nyf3a3-n8nwithpo-5733bd-164-37-124-101.sslip.io` (13 active workflows + MCP) |
| **GitHub Actions Runner** | `cloudy-vps` (`self-hosted,Linux,X64,vps-runner,cloudy`) | `onecom-vps` (`self-hosted,Linux,X64,vps-runner`) |

## 2. VS Code + Native Copilot BYOK + n8n MCP (`cloudy`)

Generated canonically via `scripts/configure_vscode_stack.py`:

- **Zero dead local models on VPS:** `--no-ollama` (or auto-detection on `:11434`) prevents VS Code from selecting an unreachable Ollama model on CPU VPSes.
- **10 MCP servers wired in `mcp.json`:** `dynamic-workflow`, `hindsight`, **`n8n`** (`N8N_MCP_URL` + `N8N_MCP_API_KEY` from `~/.config/ai/cloudy-n8n.env`), `codegraph`, `token-optimizer`, `scrapling`, `playwright`, `memory`, `sequential-thinking`, `context7`.
- **14 provider groups / 44 models** in `chatLanguageModels.json`, with `Hermes Smart Router` (`hermes-auto`, `hermes-fast`, `hermes-deep`, `hermes-review`) backed by Azure Foundry UE2 (`deepseek-v4.1-flash`, `gpt-5.4-mini`), LiteLLM (`:8000`), 9Router (`:20128`), and OpenCode Go.

## 3. GitHub Repository Layout (`.github/`)

```text
.github/
├── CODEOWNERS                         # Default & automation ownership
├── PULL_REQUEST_TEMPLATE.md           # Standard PR checklist
├── copilot-instructions.md            # Repo-wide Copilot conventions
├── deepseek-tasks.yml                 # Scheduled/on-demand DeepSeek tasks
├── dependabot.yml                     # Python (uv) & Actions updates
├── ISSUE_TEMPLATE/
│   ├── config.yml                     # Quick links to Cloudy + One.com VS Code, Mobile PWA, n8n, Hermes
│   ├── ai-autoagent-task.yml          # Autonomous coding task form
│   ├── bug-report.yml                 # Structured bug report across all surfaces
│   └── n8n-automation-task.yml        # n8n workflow & webhook request form
├── agents/                            # 13 custom Copilot/VS Code agents (incl. n8n-orchestrator.agent.md)
├── prompts/                           # 18 reusable prompts (incl. n8n-workflow.prompt.md)
├── instructions/                      # Scoped spotify-ai.instructions.md
├── scripts/                           # deepseek_dynamic_agent.py (with dual-VPS n8n failover), opencode_go_proxy.py
└── workflows/
    ├── tests.yml                      # Ruff format/check + pytest + e2e + image-hygiene on TESTS_RUNNER_LABEL (cloudy)
    ├── n8n-event-bridge.yml           # Forwards PR, Issue, CI failure & push events to cloudy -> onecom n8n
    ├── deepseek-dynamic-workflow.yml  # 5-phase multi-agent PR review & /swarm /autoagent on RUNNER_LABEL
    ├── deepseek-{cr,harness,task}.yml # Routed to self-hosted RUNNER_LABEL (vps-runner)
    ├── gemini-*.yml                   # Routed to self-hosted RUNNER_LABEL (vps-runner)
    ├── opencode-variants.yml          # Routed to self-hosted RUNNER_LABEL (vps-runner)
    ├── copilot-setup-steps.yml        # Pre-warm uv environment on RUNNER_LABEL
    ├── validate-ado-mcp-config.yml    # Validates .vscode/mcp.json on RUNNER_LABEL
    └── opencode.yml                   # Guarded behind vars.ENABLE_HOSTED_OPENCODE == 'true'
```

### Required Repository Variables & Secrets

- **Variables:** `RUNNER_LABEL=vps-runner`, `TESTS_RUNNER_LABEL=cloudy`, `CLOUDY_N8N_BASE_URL` (primary), `REPLICA_N8N_BASE_URL` (failover), `REPLICA_PRIMARY_ENABLED=true`, `REPLICA_VSCODE_URL=https://vscode.domenode.cloud`.
- **Secrets:** `REPLICA_WEBHOOK_TOKEN` (authenticates `X-Replica-Token` on write-capable n8n webhooks), `OPENCODE_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`.

## 4. n8n Workflow Blueprints (`config/n8n/workflows/`)

All new workflows are stored as sanitized, secret-free JSON templates in `config/n8n/workflows/` and deployed active to both `cloudy` and `onecom-vps`:

1. **`github-event-router.json`** (`POST /webhook/github-events`, `X-Replica-Token`) — Receives events from `.github/workflows/n8n-event-bridge.yml`, summarizes PRs/Issues/CI failures via `hermes-auto` (`/smart/v1/chat/completions`), and returns structured triage JSON.
2. **`vps-fleet-watchdog.json`** (`GET /webhook/fleet-status` + 30-min schedule) — Probes Copilot Bridge, LiteLLM, 9Router, Azure Foundry, Hermes, Workflow MCP, Hindsight, and the peer VPS n8n instance; returns a unified health matrix.
3. **`vscode-task-dispatcher.json`** (`POST /webhook/vscode-dispatch`, `X-Replica-Token`) — Plans remote coding tasks via the Copilot Smart Router and returns an actionable execution plan plus the direct `cloudy` VS Code workspace URL.

All existing n8n Copilot/GitHub workflows (`Copilot PR & Code Maintainer`, `GitHub & Copilot Agent Hub`) were also upgraded from `/opencode/v1/chat/completions` to `/smart/v1/chat/completions` so upstream provider rate limits automatically fail over without breaking automations.
