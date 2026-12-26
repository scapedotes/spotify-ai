# SpotRecap Multi-Mesh Rules (`spotrecap-mesh`)

- **Authoritative rulebook**: Obey root `AGENTS.md` / `GEMINI.md` / `CLAUDE.md` (use `uv run`, no `from __future__ import annotations`, no `# type: ignore`, top-level imports only, DB access via `session.py`, `Co-Authored-By: Claude <noreply@anthropic.com>`).
- **3-VPS Fleet Safety**:
  - `cloudy` (`new-vps`, `164.37.124.45` / TS `100.74.24.115`): primary automation hub, n8n primary, runner `cloudy-vps`.
  - `onecom-vps` (`164.37.124.101` / TS `100.79.12.88`): public edge & warm failover replica, runner `onecom-vps`.
  - `major-vps` (`164.37.120.230` / TS `100.77.6.39`): stable base running protected Nextcloud AIO (`nextcloud-33`, `mariadb`, `redis`, `dokploy`). **Never** stop, restart, or prune Nextcloud/database containers on `major-vps`; apply additive AI/MCP/n8n config syncs only.
- **MCP Source of Truth**: Edit `config/mcp/servers.json` and run `uv run python scripts/sync_mcp_configs.py --write` so `.vscode/mcp.json`, `.mcp.json.example`, and `.agents/plugins/spotrecap-mesh/mcp_config.json` never drift.
- **GitHub Autonomy**: Always work on feature branches (`mesh/<slug>` or `feat/<slug>`), run `uv run ruff format --check && uv run ruff check && uv run pytest`, and open a PR against `master`. Never push directly to `master`.
