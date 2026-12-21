---
applyTo: "ROADMAP*.md,.github/agents/**/*.agent.md,.github/instructions/**/*.instructions.md,.github/PULL_REQUEST_TEMPLATE.md"
---

When changing planning or agent guidance, compare [product dependencies](../../ROADMAP.md), [execution order](../../ROADMAP.execution.md) and [review criteria](../../ROADMAP.review.md). Use [#58](https://github.com/phoenixclever69550/spotify-ai/issues/58) and linked work issues for current ownership; do not copy changing task status into instructions.

Follow the [handoff contract](github-handoff.instructions.md). Identify which downstream issues a change affects, link the decision and reviewed SHA, and flag evidence that needs refreshing. If no dependencies change, say so in the PR. Verify relative links, heading anchors and template rendering. Report skipped checks and reasons. A read-only agent returns a proposed issue update; only a confirmed GitHub write counts as posted.
