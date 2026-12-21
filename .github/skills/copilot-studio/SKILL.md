---
name: copilot-studio
description: "Connect to Microsoft Copilot Studio MCP and manage Copilot Studio agents, environments, and connectors."
---

Use the copilot-studio-mcp MCP server.

1. Call `copilot_studio_status` first. Do not ask for tenant IDs.
2. If `signedIn` is false, call `copilot_studio_connect` directly and tell the user a sign-in window is opening.
3. If the environment is null, call `copilot_studio_list_environments`, ask the user to pick one, then call `copilot_studio_select_environment`.
4. For connectors use `copilot_studio_prepare_connection` and only call `copilot_studio_setup_connection` after explicit user approval of the prepared plan.
5. Preview all authoring changes, wait for approval, then verify with read-back. Never print tokens or credentials.

User request: $ARGUMENTS
