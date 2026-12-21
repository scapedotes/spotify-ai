---
name: microsoft-copilot-workflow
description: "Run the editable Microsoft Copilot Studio dynamic workflow with model-routed agents and approval gates."
argument-hint: "<objective for the Microsoft Copilot dynamic workflow>"
agent: copilot-workflow-orchestrator
---

Run the dynamic workflow in `.github/copilot-workflows/microsoft-copilot-studio.json` for this objective: ${input:objective:Describe the goal}

- Print the resolved steps (id, agent, model) before starting.
- Delegate each step to its configured agent; stop at approval gates.
- If a step fails or a model is unavailable (for example quota exceeded), record the exact error and fall back to `microsoft-copilot-auto`.
- To change the workflow later, edit the JSON config only and report the diff.
- Finish with per-step evidence, the model actually used, and any open items.
