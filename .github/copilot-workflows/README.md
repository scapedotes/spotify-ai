# Copilot Studio Agents, Workflows & Codebase Orchestrator

Quick guide for the Copilot Studio assets created in **lunaclone.me (default)** and the local VS Code / GitHub
MCP setup. Use this file to open the assets, apply workflow changes quickly, and see what is live versus what
still needs GitHub App / Actions / execution-worker infrastructure.

---

## 1. Open the published assets

Environment: **lunaclone.me (default)** (`Default-8efc1cf3-ca05-4504-8673-3ed801322a0f`, tenant `8efc1cf3-ca05-4504-8673-3ed801322a0f`).

| Asset | ID | State | Open in Copilot Studio |
|---|---|---|---|
| **Codebase Orchestrator** agent | `aede5f47-a2c4-42e3-a134-290b583b8d4e` | Published 2026-12-21, **no channel** | https://copilotstudio.microsoft.com/environments/Default-8efc1cf3-ca05-4504-8673-3ed801322a0f/agents/aede5f47-a2c4-42e3-a134-290b583b8d4e/overview |
| **Copilot MCP Dev Assistant** agent | `db95bdc1-b0a2-419d-ad28-49270bb958f0` | Published 2026-12-22, **no channel** | https://copilotstudio.microsoft.com/environments/Default-8efc1cf3-ca05-4504-8673-3ed801322a0f/agents/db95bdc1-b0a2-419d-ad28-49270bb958f0/overview |
| **Human review and Extract** workflow | `17f2a68e-31fd-f111-a2ce-000d3a30a188` | Agent-callable; **0 runs 2026-10-02 → 2026-12-30** | https://copilotstudio.microsoft.com/environments/Default-8efc1cf3-ca05-4504-8673-3ed801322a0f/flows/17f2a68e-31fd-f111-a2ce-000d3a30a188 |

### Verified tenant status (2026-12-30)

Checked with Power Platform admin inventory and usage data (usage window 2026-10-02 → 2026-12-30).
Re-check before relying on these assets from other services; update this table when it changes.

| Asset | Last published | Channels | Activity in window | Last activity |
|---|---|---|---|---|
| Codebase Orchestrator | 2026-12-21 | none | 2 sessions | 2026-12-21 |
| Copilot MCP Dev Assistant | 2026-12-22 | none | 11 sessions | 2026-12-30 |
| Human review and Extract | — (flow) | — | 0 runs | none recorded |

Open items before other services can call these assets:
- Add a channel (Teams / Microsoft 365 Copilot / Direct Line) to both agents.
- Confirm the Human review and Extract flow is turned on and run it once end to end.
- Connections use `authMode Invoker` (each caller's own sign-in); a service caller needs a
  service-account or maker-provided connection instead.

### What the published assets do

**Codebase Orchestrator** (`aede5f47-…`)
- Published GitHub Copilot-harness agent implementing the **Codebase Orchestrator** loop:
  Observe → Understand → Reason → Plan → Delegate → Execute (approved only) → Validate → Learn.
- Tools:
  - **GitHub MCP Server** (`shared_github/InvokeMCPServer`, connection ref `new_sharedgithub_3bffd`, authMode Invoker).
  - **Work IQ MCP Server** (`shared_workiqmcp/InvokeWorkIQMCP`, authMode Invoker) for Microsoft 365 work context.
  - **Human Review and Extract** callable workflow (`17f2a68e-…`).
  - **Adaptive PR Orchestration** inline skill — the reusable procedure (context resolution, complexity/risk
    scoring, independent specialist investigations, prioritized plan tied to PR commit SHA, approval boundary,
    validation, learning).
  - **VS Code MCP Bridge Handoff** inline skill — builds a handoff packet for local VS Code / Copilot Mesh
    workers and clearly labels external execution as not yet active.
- Specialist roles encoded in instructions: Codebase Research, Architecture, Security, Solution Planning,
  Implementation, Testing.
- Tested via draft preview: *“I can investigate GitHub pull requests and repositories: I'll analyze code
  changes, architecture, security risks and tests, plan prioritized fixes, and implement them with your
  approval.”*

**Copilot MCP Dev Assistant** (`db95bdc1-…`)
- Published; tools: **GitHub MCP Server**, **Work IQ MCP Server**, inline skills **VS Code + GitHub Delivery**
  and **Human Review and Extract**.
- Tested: *“I can help you with GitHub work like repos, branches, issues, pull requests, reviews and code
  changes, and with your Microsoft 365 mail, calendar, files and people.”*

**Human review and Extract workflow** (`17f2a68e-…`)
- Originally imported from **willduo** (`88b5c866-…`).
- Converted to **agent-callable**:
  - Trigger: `Request` kind **Skills** (`manual`) with input schema `content` (required) and optional
    `reviewInstructions`.
  - Step 1 `Human_review`: Advanced Approvals `RequestForInformation` — required fields now populated
    (`title`, `message`, `assignedTo: hoffe@lunaclone.me`, `channel: Outlook`).
  - Step 2 `Extract`: inline agent receives `@triggerBody()?['content']` and extracts strictly from that
    content without fabricating values.
  - Step 3 `Return_Extracted`: terminal `Response` kind **Skills**, status 200, schema `{ result: string }`,
    body `@{body('Extract')?['message']}`.
- Connections: `shared_advancedapprovals` (new connection
  `shared-advancedappro-c0f5f8d0-d15e-4fbc-a021-ab645c7f4ea4`, ref `new_sharedadvancedapprovals_20c92`) and
  `shared_agentnode` (existing `shared-agentnode-5abeee37-0737-482d-8083-94178c868222`, ref
  `new_sharedagentnode_03ef16f7`).
- Now listed by `discover_resources(action=callable_workflows)` so it can be attached as a `WorkflowTool`.

---

## 2. How to use it from VS Code

### A. Use Copilot Studio MCP from VS Code Copilot Chat
1. Open the running VS Code serve-web at `http://127.0.0.1:8458` (or your desktop VS Code) on this repo.
2. Trust the workspace once (`Manage → Trust` in the Restricted Mode banner). Trust is stored per browser
   profile/session.
3. Ensure the MCP server config has `copilot-studio-mcp`:
   - Active serve-web user file: `~/.vscode-server/data/data/User/mcp.json`
   - Desktop: `~/.config/Code/User/mcp.json`
   - Workspace: `.vscode/mcp.json`
4. `Ctrl+Shift+P` → **MCP: List Servers** → start/restart `copilot-studio-mcp` (and the local servers
   `dynamic-workflow`, `hindsight`, `codegraph`, `token-optimizer`, etc.).
5. Open Copilot Chat (`Ctrl+Alt+I`), Agent mode, Tools/MCP enabled. If the bridge is new, it opens Microsoft
   sign-in; use Microsoft Authenticator (push number or one-time password). The browser launcher wrapper is at
   `~/.local/bin/xdg-open` for WSL → Windows Chrome.
6. Prompt examples:
   - *“Use Copilot Studio MCP with the `copilot-studio` agent. Select lunaclone.me (default) and list agents.”*
   - *“Use Copilot Studio MCP to test the Codebase Orchestrator agent read-only on PR owner/repo#number.”*
   - *“Use Copilot Studio MCP to run the Human review and Extract workflow on this content: …”*

> VS Code Chat UI currently requires GitHub Copilot sign-in to show Copilot-hosted models, or you can add a
> model from the UI. For local CLI BYOK, `~/.copilot/providers.json` + `smart-router/hermes-*` are configured
> and selected by `copilot config model smart-router/hermes-auto`.

### B. Run local Copilot Mesh agents in the terminal
```bash
# from /home/hoffe/repos/my-repo
copilot --agent planner --allow-all -p "Plan a minimal read-only PR investigation for this repo."
copilot --agent copilot-mesh --allow-all -p "Run the copilot mesh workflow for: <objective>"
# or use the editable workflow runner:
python3 .github/copilot-workflows/run_copilot_mesh.py "Explain how to test a Copilot Studio agent from VS Code"
python3 .github/copilot-workflows/run_copilot_mesh.py "Implement <task>" --approve-implement
```
- Agent definitions: `.github/agents/*.agent.md` and `~/.copilot/agents/*.agent.md`.
- Prompts: `.github/prompts/*.prompt.md` and `~/.copilot/prompts/*.prompt.md`.
- Editable workflow configs: `.github/copilot-workflows/copilot-mesh.json` and
  `.github/copilot-workflows/microsoft-copilot-studio.json` (personal copies in `~/.copilot/workflows/`).
- VS Code's Agent Host automatically discovers and publishes new Copilot CLI sessions; the Agent picker shows
  imported agents (`planner`, `architect`, `code-explorer`, `custom-dev`, `copilot-mesh`, `copilot-studio`,
  `microsoft-gpt5`, `microsoft-sonnet`, `microsoft-copilot-auto`).

### C. Apply workflow / agent changes quickly
- Local mesh/prompt/agent change: edit the JSON or `.agent.md`/`.prompt.md` in the repo, validate JSON, run the
  agent or runner above.
- Copilot Studio cloud change: use `copilot-studio-mcp` tools (through VS Code/Copilot CLI) or open the returned
  `editUrl` in the table above. To publish/update:
  - Agent: `manage_agents(action=validate)` → `create`/`update` (with `expectedRevision`) → `publish` →
    `get_publish_status` until `Finished`.
  - Workflow: `manage_workflows(action=validate)` → `create`/`update` → `publish` → confirm `get_summary` state
    (`Activated`), then `discover_resources(action=callable_workflows)`.
- Use returned `editUrl` links only; do not construct portal URLs by hand.

---

## 3. Codebase Orchestrator architecture (target state)

```text
GitHub Organization
       │  PR events (GitHub App webhook / Actions)
       ▼
GitHub App / Actions
       │
       ▼
Copilot Studio Orchestrator  (Codebase Orchestrator agent — PUBLISHED)
       ├── Codebase Research Agent
       ├── Architecture Agent
       ├── Security Agent
       ├── Solution Planning Agent
       ├── Implementation Agent
       └── Testing Agent
       │
       ▼
VS Code MCP Bridge  (local copilot-studio-mcp — CONFIGURED; cloud bridge NOT YET ACTIVE)
       │
       ▼
Coding Agents / Workspaces (planner, architect, custom-dev, copilot-mesh, code-reviewer)
       │
       ▼
GitHub Branches + Pull Requests   ← requires approved execution
       │
       ▼
CI/CD + Quality Gates
       │
       └── Results feed back into Orchestrator
```

### Implementation plan and current status

| Phase | Component | Status / implementation suggestion |
|---|---|---|
| 1 | **GitHub integration** | **Not yet active.** Create a GitHub App with `pull_request` webhook events (`opened`, `synchronize`, `reopened`, `ready_for_review`), read permissions for metadata/contents/issues/PRs/checks, and `pull_request` / `issue_comment` GitHub Actions workflows. Store App private key + webhook secret in a secret manager, never in the repo. Event receiver can call a Copilot Studio/API orchestration service or trigger GitHub Actions → MCP/HTTPS bridge. |
| 2 | **Codebase intelligence** | **Partial/manual.** Use GitHub MCP Server tree/search/file reads + local `codegraph` / `graphify` maps. Add a scheduled GitHub Action to build and version an architecture/dependency index artifact for repo-wide context. |
| 3 | **Adaptive investigation** | **Live as agent skill.** `Adaptive PR Orchestration` scores complexity/risk, maps components, and produces evidence tied to PR/head SHA. Run first in read-only mode. |
| 4 | **Agent orchestration** | **Live as one published agent with specialist roles.** Keep orchestrator + inline skills for now; split into separate Copilot Studio agents later if you need independent deployment and attach via `ConnectedAgentTool` (must be published + accessible). |
| 5 | **VS Code MCP** | **Local bridge configured.** `copilot-studio-mcp` is in VS Code configs; custom agents run in workspace and VS Code Agent Host publishes CLI sessions. Cloud-side VS Code MCP bridge / external execution worker is **not yet active**; add an authenticated service/tunnel with token auth, never expose unauthenticated MCP. |
| 6 | **Autonomous implementation** | **Approval-gated; not automated.** Use GitHub MCP Server branch/file/PR tools only after explicit approval. Create isolated branches and Draft PRs; require approval for high-risk changes, merges, deployments, permissions, and destructive actions. |
| 7 | **Continuous verification** | **Available via GitHub MCP + agent instructions; CI wiring pending.** GitHub Actions should run lint, tests, security scans and required checks; orchestrator reads check results and attaches evidence to PR/commit. |
| 8 | **Organization-wide scaling** | **Not yet implemented.** Add queues (event bus), concurrency limits, budgets/credit controls, retry/idempotency, structured audit logs, and per-repo rate limits before multi-repo rollout. |

### Recommended first milestone (read-only PR investigation)
- Goal: a fully automated, **read-only** PR investigation for one repository.
- Every new PR triggers context gathering → affected components → independent specialist findings → prioritized
  implementation plan → results attached to the correct PR/commit; no repository modifications without
  authorization.
- Today the Codebase Orchestrator achieves this when asked manually (prompt it with owner/repo + PR number); the
  **event trigger** (GitHub App/Actions) is the remaining Phase 1 piece.
- Sample prompt: *“Investigate PR owner/repo#123 read-only. Identify affected components, architecture/security/
  testing risks, and a prioritized implementation plan tied to the PR head commit.”*

---

## 4. Known limitations and gotchas

- **Copilot Studio bridge auth persistence:** in this WSL setup credentials are not persisted because
  `secret-tool`/Secret Service is missing (`credentialsPersisted: false`). Every new bridge process needs
  Microsoft Authenticator sign-in (push number or 6-digit code). A background daemon currently holds the live
  session; install/configure a secret service (or run on a desktop session) for durable persistence.
- **Auth timeout:** bridge sign-in requests expire after ~10 minutes; prepare Authenticator before starting.
- **VS Code Chat models:** Copilot-hosted models require GitHub sign-in; the local BYOK `chatLanguageModels.json`
  providers are not surfacing in the Copilot model picker. Copilot CLI uses the configured BYOK default
  `smart-router/hermes-auto` from `~/.copilot/providers.json`.
- **Agent model frontmatter:** Copilot CLI ignores `model:` references to BYOK provider/model names and gives
  “No supported model available”; agents run on the session/default model instead.
- **MCP connector catalog:** GitHub MCP Server is available as `shared_github/InvokeMCPServer`; there is no local
  “VS Code” cloud connector in the catalog. VS Code integration is handled by the local `copilot-studio-mcp`
  bridge and the `VS Code MCP Bridge Handoff` skill; external workers are not yet connected.
- **Workflow dynamic required fields:** publish-time validation can reject a saved draft for missing connector
  required fields (e.g., Advanced Approvals `RequestForInformationInput/title`). Keep `Human_review` parameters
  populated and re-validate before publish.
- **Classic agents:** some older agents return `unsupportedArtifact` for MCP definition reads/updates and must be
  edited in the native Copilot Studio experience.
- **Model/route limits:** `smart-router/hermes-*` BYOK routes work; 9Router upstream was down (`:20128`), and
  Azure Foundry `gpt-5.4-mini` rejects >128 tools from Copilot CLI. Use restricted toolsets or working routes.
- **No autonomous writes yet:** GitHub App/Actions automation, external workers, and cloud VS Code bridge remain
  to be deployed. Do not claim actions ran unless tool output confirms them.

---

## 5. Repository files

| File | Purpose |
|---|---|
| `.github/copilot-workflows/copilot-mesh.json` | Editable multi-agent mesh workflow (plan → architect → explore → implement gate → review → studio) |
| `.github/copilot-workflows/microsoft-copilot-studio.json` | Copilot Studio environment/agent/workflow metadata and editable workflow steps |
| `.github/copilot-workflows/run_copilot_mesh.py` | Local runner for the Copilot Mesh workflow |
| `.github/ISSUE_TEMPLATE/microsoft-copilot-orchestrator.yml` | New-issue form option for the Microsoft Copilot Orchestrator (Copilot Studio Codebase Orchestrator) |
| `.github/agents/*.agent.md` | Custom Copilot agents (planner, architect, code-explorer, custom-dev, code-reviewer, copilot-mesh, copilot-studio, microsoft-*) |
| `.github/prompts/*.prompt.md` | Reusable prompts |
| `.github/skills/copilot-studio/SKILL.md` | Copilot Studio MCP usage skill |
| `.vscode/mcp.json` | Workspace MCP servers (dynamic-workflow, hindsight, codegraph, github, copilot-studio-mcp, etc.) |

---

## 6. Codebase Orchestrator services (implemented locally)

New durable orchestration code lives in `src/spotify_ai/orchestration/`:

| Module | Responsibility |
|---|---|
| `store.py` | SQLite persistent store: jobs queue, idempotency keys, lease/attempt/retry handling, per-repo concurrency, cost budget units, findings, implementation tasks, knowledge snapshots, audit events |
| `analyzer.py` | Deterministic **read-only** PR investigation: complexity, affected components, Codebase Research / Architecture / Security / Testing findings, prioritized implementation tasks |
| `github.py` | Stdlib-only read-only GitHub REST client (PR metadata, files/diffs, commits, check runs) |
| `worker.py` | External worker: claims jobs, fetches PR context, runs investigation, saves findings/tasks/knowledge, completes/fails jobs with retries |
| `webhook.py` | FastAPI GitHub webhook receiver with HMAC-SHA256 validation + worker queue / audit / knowledge HTTP APIs |
| `mcp_bridge.py` | Authenticated cloud HTTP → stdio JSON-RPC bridge for `copilot-studio-mcp` (bearer token, session forwarding, audit logging) |
| `scripts/codebase_orchestrator.py` | CLI: `serve-webhook`, `serve-bridge`, `worker`, `investigate`, `stats`, `audit` |
| `scripts/codebase_pr_investigate.py` | Stdlib-only local read-only PR investigation (used by GitHub Actions fallback) |
| `.github/workflows/codebase-orchestrator.yml` | PR event trigger: signed webhook dispatch when configured + always runs read-only local investigation artifact and step summary |
| `.github/codebase-orchestrator-app-manifest.json` | GitHub App manifest template (contents/pull_requests/checks/issues/actions read; PR/review/check/workflow events) |

### Quick start (local)

```bash
cd /home/hoffe/repos/my-repo
export ORCHESTRATOR_DB_PATH=data/orchestrator/orchestrator.db
export GITHUB_WEBHOOK_SECRET='<generate-a-long-random-secret>'
export ORCHESTRATOR_WORKER_TOKEN='<generate-a-long-random-token>'
export VSCODE_MCP_BRIDGE_TOKEN='<generate-a-long-random-token>'

# 1) start webhook receiver + worker API (bind loopback; put behind TLS reverse proxy for GitHub App)
uv run python scripts/codebase_orchestrator.py serve-webhook --host 127.0.0.1 --port 8090

# 2) run external worker (separate terminal; set GITHUB_TOKEN for private repos/checks)
GITHUB_TOKEN="$(gh auth token)" uv run python scripts/codebase_orchestrator.py worker --poll-interval 2

# 3) one-shot read-only PR investigation without queue:
PYTHONPATH=src uv run python scripts/codebase_orchestrator.py investigate \
  --repo spotrecaps/spotify-ai --pr 42 --output /tmp/pr-42.json

# 4) start authenticated VS Code MCP bridge:
uv run python scripts/codebase_orchestrator.py serve-bridge --host 127.0.0.1 --port 8091
# POST /v1/mcp with Authorization: Bearer $VSCODE_MCP_BRIDGE_TOKEN and JSON-RPC body

# 5) inspect durable state / audit:
uv run python scripts/codebase_orchestrator.py stats
uv run python scripts/codebase_orchestrator.py audit --limit 20
```

### Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `ORCHESTRATOR_DB_PATH` | `data/orchestrator/orchestrator.db` | SQLite file for queue, knowledge, audit |
| `GITHUB_TOKEN` / `GH_TOKEN` | empty | Read-only GitHub API access for worker / local investigation |
| `GITHUB_WEBHOOK_SECRET` | empty | HMAC secret for `POST /webhooks/github` (`X-Hub-Signature-256`) |
| `ORCHESTRATOR_WORKER_TOKEN` | empty | Bearer token for `/api/*` worker/queue/audit/knowledge endpoints |
| `VSCODE_MCP_BRIDGE_TOKEN` | empty | Bearer token for `POST /v1/mcp` MCP bridge |
| `VSCODE_MCP_COMMAND` | `npx -y @microsoft/copilot-studio-mcp@latest` | Stdio MCP child command forwarded by the bridge |
| `ORCHESTRATOR_REPO_CONCURRENCY` | `1` | Max concurrent jobs per repo |
| `ORCHESTRATOR_MAX_CONCURRENT_JOBS` | `2` | Max concurrent jobs across all repos |
| `ORCHESTRATOR_LEASE_SECONDS` | `300` | Worker lease duration before stale jobs are requeued |
| `ORCHESTRATOR_RETRY_BACKOFF_SECONDS` | `60` | Retry backoff for failed jobs |
| `ORCHESTRATOR_COST_BUDGET_UNITS` | `50` | Per-repo cost budget for claiming jobs |

### HTTP API summary

- `GET /healthz` — public liveness + queue/knowledge/audit stats.
- `POST /webhooks/github` — GitHub webhook (requires valid `X-Hub-Signature-256`; enqueues `pull_request` opened/synchronize/reopened/ready_for_review events idempotently by delivery/commit).
- `GET /api/jobs`, `GET /api/jobs/{id}`, `GET /api/audit`, `GET /api/knowledge/{owner}/{repo}` — bearer-protected read APIs.
- `POST /api/worker/claim`, `POST /api/worker/jobs/{id}/complete`, `POST /api/worker/jobs/{id}/fail` — remote external worker queue protocol.
- `POST /v1/mcp` — authenticated JSON-RPC proxy to the configured Copilot Studio MCP stdio server (`initialize`, `tools/list`, `tools/call`, notifications); no params/secrets are written to audit.

### GitHub App / Actions activation (needs your GitHub auth)

1. **Actions trigger is already defined** in `.github/workflows/codebase-orchestrator.yml`. It runs on PR events and creates a read-only report artifact + step summary immediately, even without secrets. To push events to an external webhook receiver, add repo secrets `ORCHESTRATOR_WEBHOOK_URL` and `ORCHESTRATOR_WEBHOOK_SECRET`.
2. **For org-wide GitHub App webhooks:** create a GitHub App from `.github/codebase-orchestrator-app-manifest.json` (replace `hook_attributes.url` with your public HTTPS receiver URL, e.g. a TLS reverse proxy in front of `serve-webhook`), or in GitHub Settings → Developer settings → GitHub Apps → New GitHub App with the manifest permissions/events. Install it on the target repo/org and store `GITHUB_APP_ID`, `GITHUB_PRIVATE_KEY`, and the webhook secret in your secret manager; add the App's webhook URL and events (`pull_request`, `pull_request_review`, `check_run`, `workflow_run`).
3. The workflow changes and local commits must be pushed to GitHub before Actions runs them; this session has not pushed/committed the branch yet.
4. **Microsoft auth:** the Copilot Studio bridge still needs one Microsoft Authenticator approval per new bridge process until you complete a fresh sign-in after the keyring setup. We installed `libsecret-tools` + `gnome-keyring` and confirmed `secret-tool` store/lookup works with an unlocked login keyring, so the next successful sign-in should persist credentials (`credentialsPersisted: true`). If the keyring daemon is stopped after WSL reboot, restart it with `printf '\n' | gnome-keyring-daemon --unlock --components=secrets --daemonize` (the same empty-password keyring used now).
5. **VS Code Chat GitHub models:** sign in to GitHub Copilot in VS Code Chat (or use the agent/CLI flows) if you want Copilot-hosted chat models in the web UI; CLI BYOK is already configured with `smart-router/hermes-auto`.

---

## 8. Enable / disable the GitHub PR trigger (GitHub + VS Code)

The GitHub PR webhook trigger has a persistent `enabled` state stored in the SQLite `trigger_state`
table (defaults to **enabled** when no row exists). Disabling it keeps the HTTP endpoint alive but
returns `200 {"ignored": true, "reason": "github trigger disabled"}` and records a
`webhook_ignored_disabled` audit event; no job is enqueued. Enabling resumes job creation immediately.

### API (bearer token = `ORCHESTRATOR_WORKER_TOKEN`)

```bash
# inspect state (includes secret_configured boolean)
curl -H "Authorization: Bearer $ORCHESTRATOR_WORKER_TOKEN" \
  http://127.0.0.1:8090/api/triggers/github

# disable
curl -X POST -H "Authorization: Bearer $ORCHESTRATOR_WORKER_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"enabled":false,"actor":"manual"}' \
  http://127.0.0.1:8090/api/triggers/github/state

# enable
curl -X POST -H "Authorization: Bearer $ORCHESTRATOR_WORKER_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"enabled":true,"actor":"manual"}' \
  http://127.0.0.1:8090/api/triggers/github/state
```

### Local CLI

```bash
uv run python scripts/codebase_orchestrator.py trigger status
uv run python scripts/codebase_orchestrator.py trigger disable
uv run python scripts/codebase_orchestrator.py trigger enable
# remote API mode (if the webhook service runs elsewhere):
uv run python scripts/codebase_orchestrator.py trigger disable \
  --api-url https://orchestrator.example.com --token "$ORCHESTRATOR_WORKER_TOKEN"
```

When using `--api-url`/`--token` or `ORCHESTRATOR_API_URL`, the CLI calls the HTTP API; otherwise it
updates the local SQLite store directly, which the running local webhook service reads on every request.

### VS Code tasks (Ctrl+Shift+P → Tasks: Run Task)

- **Orchestrator: Enable GitHub Trigger**
- **Orchestrator: Disable GitHub Trigger**
- **Orchestrator: GitHub Trigger Status**
- **Orchestrator: Start Webhook Receiver (background)**
- **Orchestrator: Start External Worker**
- **Orchestrator: Start VS Code MCP Bridge**
- **Orchestrator: Investigate PR (read-only)**

### GitHub Actions control

Run the manual workflow **Codebase Orchestrator Trigger Control**
(`.github/workflows/codebase-orchestrator-trigger.yml`) with `action = enable | disable | status`.
It calls the authenticated API using repo secrets `ORCHESTRATOR_API_URL` and `ORCHESTRATOR_WORKER_TOKEN`.
