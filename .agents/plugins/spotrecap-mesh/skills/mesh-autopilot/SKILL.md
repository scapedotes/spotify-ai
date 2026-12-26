---
name: mesh-autopilot
description: Coordinate multi-agent coding, review, CI autofix, and 3-VPS fleet deployment across Google Antigravity, VS Code Copilot BYOK, OpenCode, DeepSeek v4.1, MCP, and n8n.
---

# Mesh Autopilot Runbook

1. **Inspect fleet & MCP state**: Read `config/fleet/vps-fleet.json` and `config/mcp/servers.json`. Verify MCP parity with `uv run python scripts/sync_mcp_configs.py --check`.
2. **Plan with Antigravity Pro (Gemini 4 Neon / Carbon)**: Partition work into disjoint file tracks before spawning parallel workers (`Gemini Helium`, `DeepSeek v4.1`, `OpenCode`, or `Copilot BYOK`).
3. **Execute on a feature branch**: Branch from `master` (`mesh/<slug>`). Write implementation + tests together.
4. **Verify PRISM gates**:
   - `uv run ruff format && uv run ruff check --fix`
   - `uv run ruff format --check && uv run ruff check`
   - `uv run python scripts/check_doc_refs.py`
   - `uv run python scripts/sync_mcp_configs.py --check`
   - `uv run pytest -v --tb=short <targeted tests>`
5. **Open PR & notify n8n**: Push branch, open PR via `gh pr create --base master`, and rely on `.github/workflows/n8n-event-bridge.yml` (failover: `cloudy` → `onecom-vps` → `major-vps`) + `.github/workflows/fleet-deploy-mesh.yml` on merge.
