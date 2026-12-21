---
name: copilot-studio
description: "Connect VS Code or Copilot CLI to Microsoft Copilot Studio MCP and perform the requested Copilot Studio work."
argument-hint: "<Copilot Studio request, environment, or agent/workflow change>"
agent: copilot-studio
---

Use the `copilot-studio-mcp` MCP server to handle this request: ${input:task:Describe the Copilot Studio work or change}

1. Call `copilot_studio_status` first.
2. If signed in is false, call `copilot_studio_connect` and tell me a Microsoft sign-in window is opening.
3. If no environment is selected, list environments and ask me to choose before selecting one.
4. Preview any agent/workflow change and wait for my approval before applying it.
5. Read back the final state and report concrete evidence, including tool names and results.
