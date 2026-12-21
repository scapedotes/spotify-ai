# Roadmap review: what can start next?

Use [the product roadmap](ROADMAP.md) for intent and [the execution roadmap](ROADMAP.execution.md) for sequencing and ownership. [Tracker #58](https://github.com/phoenixclever69550/spotify-ai/issues/58) indexes live decisions. This is a review checklist, not another queue. Never infer an assignment from this table.

## Before opening implementation work

- **Integration reviewer:** refresh [#59](https://github.com/phoenixclever69550/spotify-ai/issues/59#issuecomment-7910003044) against current master and [#52](https://github.com/phoenixclever69550/spotify-ai/pull/52). Compare the same tests on both revisions. For each finding, link the paths and classify it as already present, proposed only, reproduced gap or unverified. Route proposals back to the existing PR; open a [work packet](.github/ISSUE_TEMPLATE/agent-work.md) only for a confirmed, unclaimed gap.
- **Data reviewer, in parallel:** review [#60](https://github.com/phoenixclever69550/spotify-ai/issues/60#issuecomment-7910003107) against the importer, models and enrichment mappings. Check empty, partial and duplicate fixtures, artwork, missing features and date gaps. Record the date window, numerator, denominator and unknowns. An empty denominator is not proof of complete coverage. No live writes.
- **Coordinator:** keep [root instruction parity](https://github.com/phoenixclever69550/spotify-ai/issues/61) separate from [workflow validation](https://github.com/phoenixclever69550/spotify-ai/issues/65). For a trial handoff, record the issue, actual run, resulting diff, reviewer response and check conclusions. A failed start or missing review is not approval.

## Phase decisions

| Phase | Review before releasing the next task |
| --- | --- |
| P1 · phone UI | Compare controls and player fallback at 390×844 and 1440×900. Record P1-3 separately from P1-1 and P1-5 so chat and player work need not wait on unrelated edits. |
| P2 · chat | Require accepted P1-3 and a free `chat.js` claim. Exercise streaming, empty suggestions and recovery after failure. |
| P3 · player | Require accepted P1-1 and P1-5. Use mocked rate limits and check that recovery does not repeat requests. |
| P4 · memory | Independent if paths are free. Verify fixture search, no results and deletion feedback. |
| P5 · providers | Independent if paths are free. Exercise mocked success, timeout and fallback without credentials. |
| P6 · integration | Reconcile P1–P5 against merged revisions. Link CI and browser results; record deployment separately, never infer it from merge. |

## Record the decision once

Post on the work issue and link that comment from the PR and #58. Use the [handoff fields](ROADMAP.execution.md#handoff-contract), plus `criterion → evidence at SHA → accepted / needs changes / unverified → downstream issue`. A reviewer without write access returns the proposed comment to the coordinator and reports it as unposted.

When a head or prerequisite changes, compare the delta, mark affected decisions unverified and notify dependent owners before they resume. Keep unaffected evidence with its original SHA. For example, a new `chat.js` change after P1-3 review pauses P2 until the reviewer links fresh results; it does not invalidate an unrelated P5 mock test. At handoff and weekly, reconcile outstanding decisions with current PRs and checks. Update this checklist only when review criteria change.
