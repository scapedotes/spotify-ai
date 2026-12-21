---
applyTo: "**/*.py,**/*.md,**/*.yml,**/*.yaml,**/*.json"
---

Use [tracker #58](https://github.com/phoenixclever69550/spotify-ai/issues/58) and [the execution roadmap](../../ROADMAP.execution.md) for delegated work. Read the current issue, competing PRs and master before claiming paths. GitHub is authoritative; Task Master and local reports are mirrors. Follow the repository's coding and testing rules.

At claim, scope change, blockage, review and session end, post `UTC | owner | state | base/head SHA | paths | PR | checks/results | blocker | next action` in the work issue. Link the PR or analysis comment. Update the roadmap when priorities, scope or sequencing change. If unable to write, report the pending handoff explicitly.

Use the [work packet](../ISSUE_TEMPLATE/agent-work.md) for new gaps. For [transfers](../../ROADMAP.execution.md#transferring-work), stop edits and name the recipient, paths and outstanding checks. The recipient must acknowledge the handoff on the issue after checking current ownership and revisions. Pause on conflicting claims. Link changed dependencies to affected issues and refresh checks when the diff changes.

An assignment or bot reply does not prove a session ran. Link failures, check for partial work and confirm ownership before retry or manual takeover. Follow [failed-run recovery](../../ROADMAP.execution.md#failed-runs-and-weekly-review). Mark implementation done only after merge and verified acceptance; for read-only reviews require accepted evidence at the reviewed revision. Update #58 and release the claim.
