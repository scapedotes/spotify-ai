# Microsoft 365 Copilot, Copilot Studio & Agent 365 Integration

Sanitized implementation guide for connecting the Spotify AI stack (`cloudy`, `onecom-vps`, `major-vps`, n8n, GitHub, VS Code Web and local models) to Microsoft Copilot Studio and Microsoft 365 Copilot.

## Current state (2026-12-25)

- **VS Code Web extensions installed** on `cloudy` (`/home/ubuntu/.vscode-server/data/extensions`): `github.copilot@1.388.0`, built-in `github.copilot-chat@0.79.0`, `ms-copilotstudio.vscode-copilotstudio@1.12.1`, `teamsdevapp.ms-teams-vscode-extension@6.23.2026122500`, `ms-vscode.vscode-websearchforcopilot@0.2.2026121701`, `ms-azuretools.vscode-azure-mcp-server@3.0.53`, `m365-copilot-vscode.m365-copilot-vscode@4.1.0`.
- **Authentication is still required by the user** at `https://cloudy.tailb9956.ts.net:8458/`: GitHub Copilot sign-in, Microsoft Entra/M365 account for Agents Toolkit, and the Copilot Studio environment sign-in. Reload the browser after sign-in so serve-web picks up new extensions.
- **Browser automation verified**: Playwright MCP `0.0.88` with Chromium 1259; smoke test against `example.com` and `spotrecap.cloud` passed. Use it to drive the VS Code Web / Copilot Studio sign-in flow once credentials are available.
- **AGY (Antigravity CLI)** updated `1.6.3 -> 1.6.4`; model group already registered in VS Code `chatLanguageModels.json`.
- **Copilot CLI** `1.0.129` installed at `/home/ubuntu/.local/bin/copilot`.
- **Copilot Studio assets already published** in environment `lunaclone.me` (see [.github/copilot-workflows/README.md](../.github/copilot-workflows/README.md)): Codebase Orchestrator agent, Copilot MCP Dev Assistant agent, and the Human Review & Extract workflow.
- **n8n bridge**: sanitized blueprint at [config/n8n/workflows/copilot-studio-bridge.json](../config/n8n/workflows/copilot-studio-bridge.json); deploy this to the primary and failover n8n instances.
- **Agent registry**: sanitized machine-readable inventory at [config/microsoft-copilot/agent-registry.json](../config/microsoft-copilot/agent-registry.json).

## Architecture

```text
Microsoft 365 Copilot / Teams / Copilot Studio agent
        |
        |  custom MCP tool or HTTP action (HTTPS + API key)
        v
VPS reverse proxy (nginx example: deploy/microsoft-copilot/nginx-copilot-mcp.conf.example)
   ├── /mcp/workflow   -> 127.0.0.1:4098/mcp      dynamic-workflow MCP (fanout, pipeline, DAG, MoA, fleet dispatch)
   ├── /mcp/bridge     -> 127.0.0.1:4097          Hermes / local-model smart router
   ├── /hindsight/     -> 127.0.0.1:8888          Hindsight memory service
   └── /n8n/copilot-studio-bridge -> n8n webhook  Copilot Studio bridge
        |
        v
cloudy (control plane) --ssh--> onecom-vps + major-vps
        |
        v
GitHub PR / issue / CI feedback via existing authenticated bridges
```

The cloud side never receives standing VPS shell access directly. All execution stays on the VPS side and is gated by the existing n8n/MCP allowlists and human-review policy.

## Two integration paths

### 1. Copilot Studio custom MCP tool (recommended MVP)

Works with Microsoft 365 Business SKUs and does not require Agent 365.

1. Publish the reverse proxy on a public HTTPS hostname (DNS + TLS; see nginx example).
2. Set `MCP_API_KEY_WORKFLOW`, `MCP_API_KEY_BRIDGE`, `MCP_API_KEY_HINDSIGHT` in the proxy environment.
3. In Copilot Studio, add a custom MCP tool pointing at `https://<domain>/mcp/workflow` with header `X-MCP-API-Key: <MCP_API_KEY_WORKFLOW>`.
4. Keep the default tool surface read-only; require human approval for `workflow_dag` nodes that use `shell` or `remote_ssh`.
5. Attach the tool to the published agents in `lunaclone.me` and validate from Teams/M365 Copilot before enabling write-capable skills.

Known constraints:

- Copilot Studio custom MCP supports Streamable HTTP only; it must be public HTTPS.
- MCP apps are not supported in Teams.
- Copilot Studio bridge auth persistence is currently unavailable on the headless VPS because Secret Service is absent; expect to re-authenticate after a bridge restart until a desktop session or secret service is installed.
- Do not claim a tool call succeeded without reading its actual output.

### 2. Agent 365 / Agent Registry (requires qualifying licence)

Agent 365 is a governance, registry and observability layer; it does not execute tools itself. Since 2026-06-01 it requires a qualifying base licence (for example Microsoft 365 Business Premium, E5, or E3 with Defender/Purview). Plain Business Basic/Standard is not sufficient.

For the external MCP route:

1. Install/authenticate the Agent 365 CLI (`a365`) with an admin-approved identity.
2. Register the public HTTPS external MCP endpoints with `a365 develop-mcp register-external-mcp-server` (BYO MCP is preview; admin approval is required).
3. Record the Entra Agent ID for each agent in the registry.
4. Keep the same human-approval gates as the Copilot Studio path.

Do not fabricate an Agent 365 registration state; verify it with the authenticated CLI and paste the returned identity into the registry only after confirmation.

## Required environment variables

See [config/microsoft-copilot/env.example](../config/microsoft-copilot/env.example) for the full list. Names only:

- `M365_TENANT_ID`, `AZURE_APP_CLIENT_ID`, `AZURE_APP_CLIENT_SECRET`
- `COPILOT_MCP_DOMAIN`, `MCP_API_KEY_WORKFLOW`, `MCP_API_KEY_BRIDGE`, `MCP_API_KEY_HINDSIGHT`
- `REPLICA_WEBHOOK_TOKEN`
- Optional: `ENTRA_OAUTH_AUTHORITY`, `ENTRA_OAUTH_AUDIENCE`, `TEAMS_APP_ID`

Store real values in the secret manager, n8n credentials or local shell only. Never commit them, paste them into workflows, or print them in logs.

## n8n Copilot Studio bridge

Blueprint: [config/n8n/workflows/copilot-studio-bridge.json](../config/n8n/workflows/copilot-studio-bridge.json)

- **Webhook**: `POST /webhook/copilot-studio-bridge`
- **Auth**: `X-Replica-Token` (deployed value replaces the blueprint placeholder).
- **Actions**:
  - `ask` (default) — route a prompt through the Hermes smart router at `http://host.docker.internal:4097/smart/v1/chat/completions`.
  - `plan` / `vscode` / `code` — produce a VS Code-ready plan and return the workspace URL.
  - `workflow` / `dag` / `fanout` / `moa` / `pipeline` — call the VPS dynamic-workflow MCP at `http://host.docker.internal:4098/mcp`; `tool` and `arguments` may be supplied explicitly.
- **Model allowlist**: `hermes-auto`, `hermes-fast`, `hermes-deep`, `hermes-review`, `deepseek-v4.1-flash`, `glm-5.3-flash`.
- **Deployment**: substitute `__REPLICA_WEBHOOK_TOKEN__` and `__N8N_HOST_LABEL__` when loading the blueprint, activate the workflow, then test the webhook with the auth header.

Example request once deployed:

```bash
curl -sS -X POST "$CLOUDY_N8N_BASE_URL/webhook/copilot-studio-bridge" \
  -H "Content-Type: application/json" \
  -H "X-Replica-Token: $REPLICA_WEBHOOK_TOKEN" \
  -d '{"action":"ask","repo":"devtailer/effective-disco","prompt":"List the three highest-risk gaps in the Copilot Studio integration."}'
```

For workflow fan-out:

```bash
curl -sS -X POST "$CLOUDY_N8N_BASE_URL/webhook/copilot-studio-bridge" \
  -H "Content-Type: application/json" \
  -H "X-Replica-Token: $REPLICA_WEBHOOK_TOKEN" \
  -d '{"action":"fanout","prompt":"Audit the Spotify AI repo for MCP, n8n and Copilot integration gaps","concurrency":2}'
```

## GitHub and VS Code integration

- **VS Code Web**: `https://cloudy.tailb9956.ts.net:8458/` (Tailnet only). Workspace `.vscode/mcp.json` wires GitHub, Copilot Studio MCP, dynamic-workflow, Hindsight and codegraph; root `.mcp.json` (copied from `.mcp.json.example`) covers Claude Code/Codex clients.
- **GitHub Copilot coding agent**: `.github/workflows/copilot-setup-steps.yml` has the required `copilot-setup-steps` job. MCP settings for GitHub Copilot are configured in GitHub Settings -> Copilot -> MCP servers; `.github/copilot-mcp.json` is intentionally not used. The repo Actions variables/secrets are currently empty and must be populated by the user.
- **Custom agents**: `.github/agents/*.agent.md` (for example `copilot-studio.agent.md`, `n8n-orchestrator.agent.md`, `microsoft-copilot-auto.agent.md`) are auto-discovered by VS Code and Copilot CLI.
- **Human review**: `Human Review and Extract` uses Outlook advanced approvals and must remain in the loop for any write action.

## Verification checklist

```bash
cd /home/ubuntu/spotify-ai
~/.local/bin/uv run ruff check --quiet
~/.local/bin/uv run ruff format --check
~/.local/bin/uv run pytest -q tests/test_changelog.py
~/.local/bin/uv run python scripts/check_doc_refs.py
jq empty .mcp.json.example config/microsoft-copilot/agent-registry.json config/n8n/workflows/copilot-studio-bridge.json
```

Live checks after the user authenticates:

1. Reload VS Code Web and confirm GitHub Copilot and Copilot Studio sign-in.
2. Confirm `copilot-studio-mcp` starts in VS Code `MCP: List Servers`.
3. Test `/mcp/workflow` from Copilot Studio after publishing the reverse proxy.
4. Test the n8n bridge webhook with both an authorized and unauthorized token.
5. Confirm agent registry IDs and environment against the live Copilot Studio environment before enabling write actions.
