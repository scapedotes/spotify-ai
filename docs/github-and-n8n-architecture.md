# GitHub Layout, 3-VPS Multi-Mesh AI Stack, Antigravity & n8n Architecture

Verified 2026-12-26 across the 3-VPS fleet declared in `config/fleet/vps-fleet.json`: `cloudy` (`new-vps`, primary automation hub), `onecom-vps` (`cloud-server-10763069`, public edge & warm failover replica), and `major-vps` (`cloud-server-10774129`, stable fleet base with protected Nextcloud AIO).

## 1. 3-VPS Fleet Topology (`config/fleet/vps-fleet.json`)

| Capability | `cloudy` (`new-vps`, `164.37.124.45` / TS `100.74.24.115`) | `onecom-vps` (`cloud-server-10763069`, `164.37.124.101` / TS `100.79.12.88`) | `major-vps` (`cloud-server-10774129`, `164.37.120.230` / TS `100.77.6.39`) |
|---|---|---|---|
| **Role** | Primary automation & control-plane hub | Public edge + warm failover replica | Stable fleet base + tertiary failover |
| **Sync Policy** | `full_ai_mesh_sync` | `full_ai_mesh_sync` | `additive_ai_config_only` (Nextcloud AIO, MariaDB, Redis, Dokploy protected) |
| **VS Code / Editor** | `https://cloudy.tailb9956.ts.net:8458/` (`:8444` Tailnet) | `https://vscode.domenode.cloud/` (Public Traefik) + Tailnet `:8458` | `code-server` on Tailnet (`major-vps.tailb9956.ts.net`) |
| **Copilot Mobile PWA** | `https://cloudy.tailb9956.ts.net:8452/` (`127.0.0.1:8099`) | — | — |
| **Copilot Model Bridge** | `0.0.0.0:4097` (`/v1/*` → `/smart/v1/*`) | `0.0.0.0:4097` | Failover peer |
| **Dynamic Workflow MCP** | `0.0.0.0:4098/mcp` (Streamable HTTP) | `0.0.0.0:4098/mcp` | Optional consumer |
| **Antigravity Mesh Bridge** | `127.0.0.1:4099` (`/v1/*` + `/mcp`, `scripts/agy_mesh_bridge.py`) | `127.0.0.1:4099` | Additive sync |
| **LiteLLM / 9Router** | `127.0.0.1:8000` (`MemoryMax=700M`) / `:20128` | Failover via bridge | — |
| **Hindsight Memory** | `127.0.0.1:8888` (`/mcp/hermes/`) | `127.0.0.1:8888` | — |
| **n8n Automation Hub** | Primary n8n + MCP (`CLOUDY_N8N_BASE_URL`) | Replica n8n + MCP (`REPLICA_N8N_BASE_URL`) | Standalone n8n (`MAJOR_N8N_BASE_URL`, tertiary) |
| **GitHub Actions Runner** | `cloudy-vps` (`self-hosted,Linux,X64,vps-runner,cloudy`) | `onecom-vps` (`self-hosted,Linux,X64,vps-runner`) | Protected base host (no destructive runner mutations) |

## 2. Native Google Antigravity + Multi-Agent BYOK Integration

- **`.agents/plugins/spotrecap-mesh/`** — Native Antigravity 2.0 plugin bundle auto-discovered across Antigravity App, CLI (`agy`), IDE, and Mobile:
  - `plugin.json` — plugin manifest (`spotrecap-mesh`).
  - `mcp_config.json` — generated from `config/mcp/servers.json` using Streamable HTTP (`/mcp`) and `stdio` (never legacy HTTP+SSE).
  - `hooks.json` + `hooks/prism_guard.py` — `PreToolUse` guardrail blocking direct pushes to `master`/`main`, hardcoded secrets, and destructive commands against protected `major-vps` Nextcloud AIO / MariaDB / Redis / Dokploy services.
  - `rules/AGENTS.md` + `skills/mesh-autopilot/SKILL.md` — shared PRISM & mesh runbook.
- **`.agents/agents/*.md`** — Custom agents (`mesh-coordinator`, `pr-autopilot`, `ci-autofixer`, `fleet-deployer`) runnable directly via `agy --agent <name>` or as parallel subagents.
- **`scripts/agy_mesh_runner.py`** — Headless worker executing **Antigravity Pro** (`agy --agent`) first with automatic multi-agent BYOK failover (`copilot-model-bridge :4097` → `opencode-deepseek` → `litellm :8000` → `9router :20128`).
- **`scripts/agy_mesh_bridge.py`** — Unified loopback peer (`127.0.0.1:4099`) exposing OpenAI `/v1/models` + `/v1/chat/completions` AND Streamable HTTP MCP `/mcp` (`mesh_fleet_status`, `mesh_list_agents`, `mesh_check_mcp_parity`, `mesh_dispatch_task`).

## 3. Unified MCP Registry (`config/mcp/servers.json`)

Edit `config/mcp/servers.json` and run `uv run python scripts/sync_mcp_configs.py --write` (verified in CI with `--check`) to keep all three client configs synchronized:

- `.vscode/mcp.json` (VS Code + Copilot Chat)
- `.mcp.json.example` (OpenCode / Claude Code / Codex)
- `.agents/plugins/spotrecap-mesh/mcp_config.json` (Google Antigravity)

## 4. GitHub Workflows & n8n Blueprints

- **`.github/workflows/antigravity-mesh-autopilot.yml`** — Autonomous branch creation, Antigravity Pro + BYOK execution, PRISM verification (`ruff`, MCP parity, `check_doc_refs.py`, `pytest`), and PR creation on `/mesh`, `/agy`, `/autofix`, `mesh-autopilot` issues, `mesh-review` PRs, and failed `tests` runs (with `[mesh-bot]` loop prevention and opt-in `vars.MESH_AUTO_MERGE`).
- **`.github/workflows/fleet-deploy-mesh.yml`** — Validates MCP parity, fleet manifest, `.agents/` bundle, and tests on `master` pushes, syncs the Antigravity plugin, idempotently upserts `config/n8n/workflows/*.json` across `cloudy`, `onecom-vps`, and `major-vps` (additive only on `major-vps`), and runs fleet health probes.
- **`.github/workflows/n8n-event-bridge.yml`** — 3-VPS event bridge (`cloudy` → `onecom-vps` → `major-vps`) forwarding PRs, issues, CI failures, and slash-command comments (`/mesh`, `/agy`, `/swarm`, `/autoagent`, `/oc`).
- **`config/n8n/workflows/`** (sanitized, secret-free):
  1. `github-event-router.json` (`POST /webhook/github-events`)
  2. `mesh-autopilot-orchestrator.json` (`POST /webhook/mesh-autopilot` → Antigravity Mesh Bridge `:4099` with Copilot Smart Router `:4097` failover)
  3. `vps-fleet-watchdog.json` (`GET /webhook/fleet-status` + 30-min schedule probing `cloudy`, `onecom-vps`, `major-vps`, and `:4099`)
  4. `vscode-task-dispatcher.json` (`POST /webhook/vscode-dispatch`)
  5. `copilot-studio-bridge.json`

### Required Repository Variables & Secrets

- **Variables:** `RUNNER_LABEL=vps-runner`, `TESTS_RUNNER_LABEL=cloudy`, `CLOUDY_N8N_BASE_URL`, `REPLICA_N8N_BASE_URL`, `MAJOR_N8N_BASE_URL`, `MESH_AUTO_MERGE=false`, `COPILOT_BRIDGE_URL=http://127.0.0.1:4097/smart/v1`.
- **Secrets:** `REPLICA_WEBHOOK_TOKEN`, `CLOUDY_N8N_API_KEY`, `ONECOM_N8N_API_KEY`, `MAJOR_N8N_API_KEY`, `GEMINI_API_KEY`, `OPENCODE_API_KEY`, `OPENAI_API_KEY`.
