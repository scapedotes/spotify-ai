---
name: microsoft-copilot-workflow
description: "Run the editable Microsoft Copilot Studio dynamic workflow with model-routed agents and approval gates."
argument-hint: "<objective or plan-only: issue number>"
agent: copilot-workflow-orchestrator
---

Objective: ${input:objective:Describe the goal}

If the objective starts with `plan-only:`, perform only the [queue refresh](../../ROADMAP.validation.md#queue-refresh). Return the proposed work packets and pending updates, then stop. Do not start the workflow, dispatch agents, claim issues, post comments or edit files in this mode.

Otherwise run the dynamic workflow in `.github/copilot-workflows/microsoft-copilot-studio.json` for the objective.

- Print the resolved steps (id, agent, model) before starting. For repository work, read [#58](https://github.com/phoenixclever69550/spotify-ai/issues/58), the work issue, master SHA, relevant PR heads and checks. Use [execution dependencies](../../ROADMAP.execution.md) and [validation guidance](../../ROADMAP.validation.md). GitHub is the live queue; local mirrors cannot authorize work.
- Delegate each step to its configured agent; stop at approval gates. Pass issue link, base, owned paths, exclusions, acceptance test and stop condition. Before writes, confirm the issue claim and check for overlap. If access, approval or ownership is uncertain, remain read-only and report the blocker.
- If a step fails or a model is unavailable, record the sanitized error and check for partial work. Fall back to `microsoft-copilot-auto` only after confirming the prior writer stopped and recording the transfer in the same issue. Preserve approval gates and scope.
- To change the workflow later, edit the JSON config only and report the diff.
- Finish with per-step evidence, the model actually used, and open items. At scope changes, blockers, review and handoff, update the work issue using the validation guidance and link the decision in #58 when authorized; otherwise return the pending note. Refresh checks on head changes. Verify merged acceptance before reporting done.
