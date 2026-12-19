# Fresh VS Code + Native Copilot BYOK + Mobile Hub

Verified 2026-12-18 across local WSL, `onecom-vps`, and `cloudy` (new-vps).

## What was created

Each VS Code host now carries a fresh canonical profile generated from
`config/vscode/settings.json` by `scripts/configure_vscode_stack.py`:

- **User configs** in both `~/.vscode-server/data/User/` and
  `~/.vscode-server/data/data/User/` (plus `~/.config/Code/User/` and the
  matching Machine settings directories):
  - `settings.json` — full layout, chat/Copilot, MCP, terminal, language, and
    BYOK settings (`workbench.activityBar.location: top`,
    `workbench.secondarySideBar.defaultVisibility: visibleInWorkspace`,
    `chat.editor.*`, `chat.agentHost.byokModels.enabled`,
    `chat.agentHost.byokModels.directEndpoints.enabled`,
    `github.copilot.clientByokEnabled`, `github.copilot.chat.byok.ollamaEndpoint`,
    and host-specific `acp.agents`).
  - `chatLanguageModels.json` — 16 provider groups / 47 models: the existing
    bridge-backed providers (Hermes Smart Router, OpenCode Go, LiteLLM, 9Router,
    Azure Foundry, Hermes Agent, Antigravity, Ollama) plus direct BYOK groups
    with provider-level keys for OpenCode Go, LiteLLM, 9Router, Azure Foundry,
    and DeepSeek.
  - `mcp.json` — 9–10 local/self-hosted MCP servers (`dynamic-workflow`,
    `hindsight`, `n8n` when `N8N_MCP_URL` is configured via `~/.config/ai/cloudy-n8n.env`,
    `codegraph`, `token-optimizer`, `scrapling`, `playwright`, `memory`,
    `sequential-thinking`, `context7`) with host-local binary paths.
  - **VPS Ollama hygiene (`--no-ollama` / auto-detect):** on CPU VPS hosts where
    Ollama (`127.0.0.1:11434`) is not running, `configure_vscode_stack.py` omits
    the `Ollama (100% Local Offline)` group so Copilot Chat never auto-selects an
    unreachable model; `cloudy` instead runs a memory-capped `litellm.service`
    (`127.0.0.1:8000`, `MemoryMax=700M`) alongside `copilot-model-bridge`
    (`/v1/*` → `/smart/v1/*`), Azure Foundry UE2, and 9Router.
  - `vscode.env` (mode 600) — merged env/secrets/tokens from
    `~/.config/ai/unified.env`, `~/.hermes/.env`, and `~/.secrets/*.env`
    (383 keys). A systemd drop-in
    `~/.config/systemd/user/vscode-web.service.d/10-vscode-env.conf` loads it
    into the `vscode-web` service so the extension host, Copilot Chat, ACP
    agents, MCP servers, and integrated terminals inherit all variables.
- **Fresh extensions policy:** zero user-installed extensions in both
  `~/.vscode-server/data/extensions/` and `~/.vscode-server/extensions/`
  (`extensions.json` is `[]`). The bundled VS Code 1.151 build already contains
  GitHub Copilot Chat 0.79.0 and the built-in language basics. The previous
  21-extension bloat on onecom (Azure/Java/ADO/duplicate gcmp/third-party
  Copilot providers) and the two third-party provider extensions on cloudy were
  healthy-but-unnecessary; their IDs and configs are preserved in the backups.
- **Backups (outside git, mode 600):**
  - local: `~/vscode-backups/vscode-fresh-<timestamp>/config-backup.tar.gz` + `manifest.json`
  - onecom: `/home/ubuntu/vscode-backups/vscode-fresh-20261218T222240Z/config-backup.tar.gz`
  - cloudy: `/home/ubuntu/vscode-backups/vscode-fresh-20261218T222257Z/config-backup.tar.gz`

## Live topology

| Host | VS Code Web | Public/Tailnet path |
|---|---|---|
| local WSL | `http://127.0.0.1:8458/` (`vscode-web.service`) | local Tailscale `:8458` |
| onecom | `0.0.0.0:8459` (`vscode-web.service`) | Traefik `https://vscode.domenode.cloud/` → `172.17.0.1:8459`; Tailscale `:8458` → `127.0.0.1:8459` |
| cloudy | `127.0.0.1:8444` (`vscode-web.service`) | Tailscale `https://cloudy.tailb9956.ts.net:8458/` → `127.0.0.1:8444` |

Onecom now serves VS Code on `:8459` internally so Tailscale Serve can own
`:8458` without the wildcard bind conflict that caused the prior crash loop.

## Host smoothness & service tuning (applied 2026-12-18)

- `/etc/sysctl.d/99-vscode-smooth.conf` on all three hosts:
  `fs.inotify.max_user_watches=524288`, `max_user_instances=1024`,
  `max_queued_events=32768`, `vm.swappiness=10`,
  `vm.vfs_cache_pressure=50`; `loginctl enable-linger ubuntu` is set on both
  VPSes so user services survive logout.
- `vscode-web.service` on both VPSes uses `MemoryHigh=2048M`,
  `MemoryMax=2800M`, `CPUWeight=200`, `IOWeight=200` for responsive editor and
  chat handling alongside the rest of the replica stack; exited Docker
  containers were pruned.
- Onecom's `vscode-web.service` listens on `0.0.0.0:8459`, Traefik routes
  `https://vscode.domenode.cloud/` → `172.17.0.1:8459`, and Tailscale Serve maps
  `https://cloud-server-10763069.tailb9956.ts.net:8458` → `127.0.0.1:8459`.
  Cloudy remains loopback `127.0.0.1:8444` → Tailscale `:8458`.

## Native Copilot + BYOK usage

1. Open VS Code Web and click **Trust Folder & Continue** once per browser
   origin if Restricted Mode is shown (VS Code Web stores workspace trust in the
   client; it is required for full agent/tool features).
2. Open the Chat view (**Ctrl+Alt+I**). The chat welcome offers **Sign In** (GitHub
   Copilot models) or **Add Models** (BYOK providers). With the fresh profile the
   model picker already lists the configured customendpoint models (verified:
   `qwen2.5-coder:7b` selected automatically from the local Ollama bridge group,
   and all 16 provider groups are loaded from `chatLanguageModels.json`).
3. Direct BYOK providers authenticate with per-provider keys from the merged
   env files; the bridge provider groups require no browser-side key because
   `copilot-model-bridge` injects the upstream token from `~/.hermes/.env`.
4. **Do not commit** `vscode.env`, `chatLanguageModels.json`, or backup
   archives — they contain live secrets. They are mode 600 and outside the repo.
   Rotate provider tokens before sharing hosts.

## Mobile optimized version

The existing `scripts/copilot_mobile/` PWA (Tailscale `:8452` on cloudy) is now
a **VS Code + Copilot mobile hub**:

- Bottom touch tab bar (≥44 px targets) with **Chat** and **VS Code** tabs.
- **VS Code launchpad** cards: Cloudy VS Code Web (`:8458`), Open Workspace
  (`?folder=/home/ubuntu/repos/my-repo`), Public edge
  (`https://vscode.domenode.cloud/`), T3 Code (`:8446`), OpenCode (`:8447`).
  Links come from `GET /api/links` with safe static fallbacks and env overrides
  (`COPILOT_MOBILE_LINK_*`).
- **Native BYOK panel**: `GET /api/byok` returns a redacted provider/model
  summary read from the host's `chatLanguageModels.json` (never keys, headers,
  or URLs) with a fallback list when unreadable; the UI shows a guide
  `VS Code Web → Copilot Chat → model picker → Manage Models`.
- PWA manifest shortcuts (VS Code Web, New Chat, Open Workspace), service
  worker cache `copilot-mobile-v2`, safe-area insets, and 380×844 layout
  verified with zero horizontal overflow (scrollWidth == clientWidth == 380).

## Reproduce / operate

```bash
# On each host (local, onecom-vps, cloudy) after placing env sources:
uv run python scripts/configure_vscode_stack.py \
  --env-file ~/.config/ai/unified.env \
  --env-file ~/.hermes/.env \
  --backup-root ~/vscode-backups
# --skip-backup, --no-restart, --no-prune-extensions, --keep-extension ID,
# --dry-run are supported. The script never prints secret values.
```

Remote hosts are configured by copying the script, template, and canonical env
files to a mode-700 `/tmp/vscode-setup` directory, running the same command with
`python3`, then removing the temp directory; backups remain under
`/home/ubuntu/vscode-backups/`.

Restore a backup with `tar -xzf <config-backup.tar.gz> -C ~` (stop
`vscode-web.service` first, restore, restart).

## Verification

- all three workbench URLs return 200; service processes have 383+ env keys
  loaded (402 local / 400 remote including system env).
- JSON configs valid; 16 providers / 47 models / 5 direct BYOK groups; ACP agent
  binary paths exist on each host.
- Playwright local workbench: title/workbench rendered, Copilot Chat model
  picker shows the configured BYOK model, no Restricted Mode after one-time
  trust.
- Mobile PWA: `/api/status`, `/api/links`, `/api/byok` return 200 on cloudy;
  380×844 viewport has 5 launchpad cards, 16 BYOK providers, 44 px tab target,
  and no horizontal overflow.
