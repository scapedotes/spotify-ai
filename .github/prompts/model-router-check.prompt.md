---
name: model-router-check
description: "Verify active model routing across LiteLLM, 9Router, OpenCode Go, Hermes, AGY, and Copilot without exposing credentials."
argument-hint: "[optional rail name or model id]"
agent: hermes-bridge
tools:
  - search
  - fetch
  - runCommands
  - githubRepo
  - problems
  - hindsight/*
  - codegraph/*
---

# `/model-router-check` — Model Routing Verification

Verify which model routing rails are reachable and how they are configured. This
check is read-only unless the user explicitly asks for a configuration fix.

## Safety Rules

- Never print, echo, log, or paste API keys, bearer tokens, secrets, cookies, or
  full environment dumps. Reference credentials only by environment variable
  name or configured secret store.
- Do not widen proxy bind addresses, restart services, or edit configs during
  the check. If a fix is requested, show the exact proposed diff first.
- Bound every probe with a short timeout and collect a small response preview.

## Rails to Check

For each applicable rail, record endpoint/config source, reachability, active
model or default route, and evidence:

1. **LiteLLM** — local OpenAI-compatible proxy configured by `PROXY_ENDPOINT`,
   `PROXY_MODEL`, and local Docker deployment. Check health or `/models` with
   credentials supplied via environment, never printed.
2. **9Router** — local multi-provider gateway (typically
   `http://127.0.0.1:20128`). Verify health and configured fallback tiers.
3. **OpenCode Go** — check the OpenCode CLI/config and whether the primary
   `opencode-go/deepseek-v4.1-flash` route is available for the active agent.
4. **Hermes Agent** — inspect active profile/model configuration and fallback
   chain settings without dumping secrets.
5. **AGY** — check configured local/remote endpoints or CLI availability and
   active model selection.
6. **Copilot** — report the model selected in VS Code/Copilot Chat and confirm
   MCP servers configured in `.vscode/mcp.json` can authenticate.

## Output

Return a compact table:

| Rail | Endpoint / Config | Status | Model / Route | Evidence |
|------|-------------------|--------|---------------|----------|

Then state the active primary route, any configured fallback order you verified,
and any unreachable rail with the exact error (redacted). If configuration files
disagree with live behavior, report the liveness result first and flag the drift.
