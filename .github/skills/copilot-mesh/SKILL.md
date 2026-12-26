---
name: copilot-mesh
description: "Run the editable Copilot Mesh multi-agent workflow with planner, architect, explorer, implementer, reviewer and Copilot Studio steps."
disable-model-invocation: true
argument-hint: "<objective for the Copilot Mesh workflow>"
---
Run the Copilot Mesh workflow at `.github/copilot-workflows/copilot-mesh.json` for this objective: ${input:objective:Describe the objective}

- Print resolved steps (id, agent, model) first.
- Execute dependency order, stop at approval gates, and report evidence for each step.
- To change the workflow later, edit only the JSON config and report the diff.
