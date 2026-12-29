# Dev Automation, Copilot & Replica VPS Fleet (moved from README)

> Operator notes for the multi-agent automation stack. The product README is [`../README.md`](../README.md). Relative links below may need `../` prefixes.

Personal Spotify analytics, listening-memory (PostgreSQL + `pgvector`), and natural-language music assistant — integrated with a self-sufficient **Replica VPS + GitHub Copilot + DeepSeek v4.1 Flash Multi-Agent** automation stack.

**Stack:** Python 3.14 · FastAPI · PostgreSQL 17 + `pgvector` · SQLAlchemy 2.0 · HTMX · `uv` · OpenCode · GitHub Agentic Workflows (`gh-aw`) · Replica VPS (`cloud-server-replica-main`)

> **Copilot Studio / Codebase Orchestrator:** see [`.github/copilot-workflows/README.md`](../.github/copilot-workflows/README.md) for published Copilot Studio agents, the callable Human Review & Extract workflow, VS Code MCP setup, quick-open Copilot Studio links, and the GitHub App / Actions / MCP roadmap.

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
| **`/deepseek-task <name>`** | Run a configured task from [`.github/deepseek-tasks.yml`](../.github/deepseek-tasks.yml) (`cleaner-pass`, `spotify-health-audit`, …) | DeepSeek v4.1 / GLM 5.3 |

**GitHub UI Experience:**
- **Instant feedback:** Every PR/Issue command gets an immediate `👀` reaction on pickup and `🚀` when finished.
- **Rich PR reports:** Verdict badges (`✅ Ready` / `⚠️ Review Suggestions` / `❌ Action Required`), Replica VPS primary backend telemetry, collapsible **Inter-Agent Dialogue Bus** and **Execution Trace**, plus a quick-command bar in every comment.
- **Structured templates:** Use the **"🤖 AutoAgent / @deepseek Task"** Issue Form (`.github/ISSUE_TEMPLATE/ai-autoagent-task.yml`), the **"🤖 Microsoft Copilot Orchestrator"** Issue Form (`.github/ISSUE_TEMPLATE/microsoft-copilot-orchestrator.yml`), or the PR template (`.github/PULL_REQUEST_TEMPLATE.md`) with direct links to Replica VS Code Web & n8n Agent Hub. Select **Microsoft Copilot Orchestrator** when creating a new issue to run the Copilot Studio Codebase Orchestrator across repository/database files, PRs, issues, checks, and Actions workflows.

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

> Always invoke Python via `uv run` (never bare `python`/`pytest`). Do not use `from __future__ import annotations` or `# type: ignore`. If you edit `.github/workflows/aw-*.md` or any imported `.github/agents/*.agent.md`, recompile lockfiles with `gh aw compile`. See [AGENTS.md](../AGENTS.md) for the full rulebook and [docs/dataset-and-operations.md](dataset-and-operations.md) for dataset counts, migrations, and deployment details.

### GitHub.com Remote Copilot & Remote VS Code Environments

There are three ways to run Copilot and VS Code remotely against `spotrecaps/spotify-ai`, depending on your GitHub Copilot plan and remote-control policy:

#### Option 1 — GitHub Codespaces Custom Environment (`.devcontainer/devcontainer.json`)
The [devcontainer configuration](../.devcontainer/devcontainer.json) installs GitHub's stable Copilot host feature (`ghcr.io/github/copilot-host/copilotd:0`), `uv`, VS Code Copilot/Python/Ruff extensions, and all required Python 3.14 extras (`uv sync --frozen --extra aws --extra oracle --extra gcp --extra alibaba --extra ai`).

1. Create or rebuild a Codespace for `spotrecaps/spotify-ai` on this branch from GitHub's **Code** menu or via:
   ```bash
   gh codespace create -r spotrecaps/spotify-ai -b master
   ```
2. Wait for `postCreateCommand` and `copilotd` to finish starting and registering the host.
3. Validate inside the Codespace: `uv run ruff check && uv run python scripts/sync_mcp_configs.py --check`.
4. On GitHub.com, open **Copilot → Environments → Remote** and select the registered Codespace.

#### Option 2 — Direct Remote VPS Host (`code agent host --github-environment`)
To expose your existing VPS (`cloudy` or `onecom-vps`, with all local MCP servers, BYOK bridges, and DB access) directly inside GitHub.com Copilot **Environments** without Codespaces:

```bash
# One-off test from the repo directory on your VPS:
code agent host --github-environment

# Or run persistently as a systemd user service:
cp config/systemd/vscode-agent-host.service ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now vscode-agent-host.service
```

In VS Code Copilot Chat, `"github.copilot.chat.cli.remote.enabled": true` is enabled in `.vscode/settings.json` — run `/remote on` in any Copilot CLI session and click **Open on GitHub** to steer it from GitHub.com or GitHub Mobile.

> **Account / Policy Requirement:** Options 1 and 2 require a paid Copilot plan with remote-control / environment-hosting enabled. If Copilot reports `Request host.start failed: GitHub environment hosting is disabled by remote-control policy` (common on Copilot Free or restricted org policies), repository files cannot override that account policy — use Option 3 below.

#### Option 3 — Working Alternatives (Bypass `host.start` Policy Restrictions)
- **VS Code Remote Tunnel (`vscode.dev`):** Run [config/systemd/vscode-tunnel.service](../config/systemd/vscode-tunnel.service) (`code tunnel --accept-server-license-terms --name spotrecap-vps`) on `cloudy` or `onecom-vps`, then open `https://vscode.dev/tunnel/spotrecap-vps` in any browser with full VS Code + Copilot + MCP + terminal access.
- **Hosted VPS VS Code Web:** Open your existing `https://vscode.domenode.cloud/` (`onecom-vps`) or `https://cloudy.tailb9956.ts.net:8458/` (`cloudy`).
- **GitHub.com Cloud Agents & PR Commands:** Assign any issue to `@copilot` (pre-warmed by [.github/workflows/copilot-setup-steps.yml](../.github/workflows/copilot-setup-steps.yml)) or comment `@mesh <task>` / `@deepseek <task>` on any issue or PR to dispatch directly to your 3-VPS n8n + Antigravity + DeepSeek mesh.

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

1. **Add a configured DeepSeek / GLM task:** Append an entry under `tasks:` in [`.github/deepseek-tasks.yml`](../.github/deepseek-tasks.yml) and verify with `uv run python .github/scripts/run_deepseek_task.py --task <your-task> --dry-run`.
2. **Add a Copilot custom agent or slash prompt:** Create `.github/agents/<name>.agent.md` or `.github/prompts/<name>.prompt.md` with YAML frontmatter (`name`, `description`, `tools`, optional `agent`/`handoffs`), then run:
   ```bash
   uv run pytest -q tests/test_github_agents_workflows.py tests/test_deepseek_task.py tests/test_deepseek_dynamic_agent.py
   ```
3. **Modify a `gh-aw` workflow or imported `.agent.md`:** Always run `gh aw compile` so `.github/workflows/aw-*.lock.yml` hashes stay in sync.

---

## 6. Further Documentation

- [docs/dataset-and-operations.md](dataset-and-operations.md) — Full dataset inventory, migration commands, deployment topology, and coverage details
- [docs/running-locally.md](running-locally.md) — Local environment setup and migration flags
- [docs/architecture.md](architecture.md) — Backend architecture, data flow, and Cloud Run Jobs
- [docs/deployment-status.md](deployment-status.md) — Live deployment notes and Spotify broker wiring
- [docs/vscode-copilot-byok.md](vscode-copilot-byok.md) — Fresh VS Code + Native Copilot BYOK + Mobile Hub setup
- [docs/github-and-n8n-architecture.md](github-and-n8n-architecture.md) — GitHub layout, self-hosted VPS runners, and dual-VPS n8n integration
- [AGENTS.md](../AGENTS.md) — Enforced coding conventions, testing patterns, and workflows

---

## 7. Replica VPS Fleet (`cloudy` + `cloud-server-10763069`) — verified 2026-12-18

Two one.com Cloud Server M instances share the workload:

- **`cloud-server-10763069`** (`164.37.124.101`, Tailscale `100.79.12.88`) — **public edge**. Traefik owns `:80/:443` and proxies `spotrecap.com`, `spotrecap.cloud`, `domenode.cloud` and `vscode.domenode.cloud` to the enabled systemd user unit `spotify-ai.service` on `0.0.0.0:8770`. The WSL reverse-SSH relay (`spotrecap-cloud-relay.service`) is stopped and disabled, so production no longer depends on the local WSL machine.
- **`cloudy`** (`164.37.124.45`, Tailscale `100.74.24.115`, order `10764095`) — **automation replica** for n8n, Hindsight, Hermes, VS Code Web, T3 Code, OpenCode, Copilot Mobile and the Copilot model bridge.
- **AWS `spotrecap-origin`** (`52.23.169.220`, Amazon Linux 2023) — **warm mirror**; nginx proxies to `https://spotrecap.com`. Legacy broken `:8081` configs are archived under `/etc/nginx/conf.d/backup-origin/`.

`tailscale serve` on `cloudy` binds only `:8446`, `:8447`, `:8452`, `:8458`; port `:443` stays
free for Dokploy Traefik (binding Tailscale Serve on `:443` makes Traefik exit with
`address already in use` on reboot).

### Tailnet endpoints (phone-friendly, no public exposure)

| Surface | URL |
|---|---|
| **Copilot Mobile PWA** (local LLM chat) | `https://cloudy.tailb9956.ts.net:8452/` |
| **OpenCode 2.5.1** | `https://cloudy.tailb9956.ts.net:8447/` |
| **VS Code Web** (local/BYOK models) | `https://cloudy.tailb9956.ts.net:8458/` |
| **T3 Code** | `https://cloudy.tailb9956.ts.net:8446/` |
| **n8n Agent Hub** | `https://n8nwithpostgrescs2459327jvkc4a-n8nwithpo-045ed2-164-37-124-45.sslip.io` |
| Legacy onecom Tailscale proxies for new-vps | `https://cloud-server-10763069.tailb9956.ts.net:8449` (OpenCode), `:8450` (VS Code), `:8451` (T3) |

### Local model stack & defaults

- **Default model:** Hermes Auto / DeepSeek v4.1 Flash (`hermes-auto`, `deepseek-v4.1-flash`) through the local bridge at `http://127.0.0.1:4097` (also on both VPSes; `POST /opencode/v1/chat/completions` verified on local, onecom and cloudy).
- **Bridge routes:** `/smart/v1` (Hermes auto/fast/deep/review), `/opencode/v1` (DeepSeek v4.1 Flash, GLM 5.3, MiMo 2.6), `/hermes/v1`, `/litellm/v1`, `/9router/v1`, `/azure/v1`.
- **Copilot Mobile PWA:** `scripts/copilot_mobile/` (stdlib Python proxy + mobile-first single-file UI, voice input via Web Speech, PWA manifest/service worker, model picker for Auto/DeepSeek/Hermes/Fast/Deep/Review). Runs as user systemd service `copilot-mobile.service` on `127.0.0.1:8099`, exposed only via Tailscale Serve.
- **VS Code:** `~/.vscode-server/data/User/chatLanguageModels.json` registers local BYOK providers (Hermes Smart Router, OpenCode Go, LiteLLM Proxy, 9Router, Azure Foundry Direct, Hermes Agent, Antigravity, Ollama); ACP agents for Hermes, OpenCode, Antigravity and Copilot CLI are configured in `settings.json`; n8n MCP is added to both OpenCode and Copilot MCP configs. VS Code Web serves `~/repos/my-repo` on `127.0.0.1:8444` (Tailscale 8458), without connection token; local workbench loads with 0 console errors.
- **n8n:** 28 credentials and 10 active workflows on each node, including `[H] GitHub Repo Inspector`, `[H] Phone Notify (Telegram)`, the Universal Self-Hosted LLM API, multi-model smart router, Copilot PR Maintainer, Hermes Agent Chat, Multi-Agent Swarm, GitHub Agent Hub and Replica Health Monitor. Local model credentials use `hermes-auto` / `deepseek-v4.1-flash`. Both public `/healthz` URLs return 200.
- **Spotify domain config:** `~/repos/my-repo/.env` on cloudy has the same 84-key schema as the onecom production host, including `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET`, `SPOTIFY_REDIRECT_URI=https://spotrecap.com/api/spotify/callback` and Appwrite settings. DNS and public Traefik for `spotrecap.com` / `spotrecap.cloud` remain on `164.37.124.101`; cloudy is ready for cutover after DNS is moved.

### Fleet reliability & limits (applied 2026-12-18)

- **Swap:** both one.com VPSes have 12 GB total (`/swapfile` 4 GB + `/swapfile2` 8 GB, persisted in `/etc/fstab`). This prevents the memory-pressure SSH freezes seen before the fix.
- **Memory limits:** systemd user services are capped (`vscode-web` 1.5G, `opencode-serve` 1.5G, `t3code` 1.2G, `hermes-gateway` 700M, `litellm` 700M, `9router` 400M, `copilot-model-bridge` 768M, `hermes-workflow-mcp` 512M, `copilot-host` 512M, `copilot-mobile` 256M, `tunnel-onecom` 128M). Docker limits are persisted in Dokploy compose and enforced with `docker update`: n8n 1536M / 2560M swap, postgres 512M / 1024M, Hermes 1G / 1.5G, Hindsight 2G–2.5G, Dokploy 512M / 1G.
- **SSH hardening:** fail2ban sshd jail active, UFW `22/tcp` ALLOW (do not add UFW `limit 22/tcp` — legitimate automation hits the 6-connections/30s rate and gets refused), sshd drop-in `/etc/ssh/sshd_config.d/00-vps-hardening.conf` (`PasswordAuthentication no`, `MaxAuthTries 3`, `LoginGraceTime 20`, `MaxStartups 10:30:60`), and `ssh.service.d/99-oom.conf` (`OOMScoreAdjust=-1000`).
- **Self-hosted Actions runner:** both one.com VPSes host runners (`cloudy-vps` with labels `vps-runner,cloudy`, `onecom-vps` with `vps-runner`); repo variable `RUNNER_LABEL=vps-runner` routes `deepseek-dynamic-workflow.yml` to either, and `TESTS_RUNNER_LABEL=cloudy` pins `tests.yml` to cloudy where Docker service port `5432` is free (onecom runs a local postgres on `127.0.0.1:5432`). Unset the variables to fall back to `ubuntu-latest`.
- **Secrets hygiene:** Hindsight compose files on the VPSes contain inline API keys and n8n encryption keys live in Dokploy `.env`; keep them mode-600 and rotate before sharing the hosts.

Mobile-friendly Android usage:
1. Install Tailscale on Android, join the tailnet and open any `cloudy.tailb9956.ts.net` URL above.
2. Open the Copilot Mobile URL in Chrome → menu → **Add to Home screen** for a standalone PWA chat with DeepSeek/Hermes models; microphone button uses Android speech recognition.
3. In VS Code Web choose a local BYOK model in Chat, or use an ACP agent (Hermes / OpenCode / Copilot CLI) from the agent picker. No GitHub Copilot subscription is needed for local models.
4. Approve T3 Connect once from a device link; then the `cloudy` environment appears in the T3 Code Android app.
5. n8n webhooks for phone automation: `POST /webhook/ai-chat` (`{"prompt":"...","provider":"auto"}`), `POST /webhook/phone-notify` (`{"message":"..."}`), `POST /webhook/github-repo-lookup` (`{"repo":"owner/name"}`), `GET /webhook/ai-stack-health`.
6. Avoid recursive `code --extensions-dir ... ext list` CLI commands (VS Code CLI bug observed on 1.151); swap and memory limits above keep the stack responsive.
