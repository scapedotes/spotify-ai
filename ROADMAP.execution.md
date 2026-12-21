# Phone-first delivery: execution roadmap

[Live tracker #58](https://github.com/phoenixclever69550/spotify-ai/issues/58) · [Product roadmap](ROADMAP.md) · [Open PRs](https://github.com/phoenixclever69550/spotify-ai/pulls)

Planning baseline: 2026-12-21, master `6548aad724230b7679f2ca666d5a97f15a98a84c`. GitHub issues own assignment, dependencies and next action. PR diffs, checks and merged commits establish delivery. Treat local queues and progress reports as snapshots, not assignments.

## Start in parallel

- [Integration review #59](https://github.com/phoenixclever69550/spotify-ai/issues/59): compare [audit PR #52](https://github.com/phoenixclever69550/spotify-ai/pull/52) with master. Publish a path and test matrix before starting overlapping changes. Its tracks A–D and F are proposals until verified; they are not the product roadmap lettered phases.
- [Data review #60](https://github.com/phoenixclever69550/spotify-ai/issues/60): map ingestion → database → enrichment. Define coverage using fixtures before proposing backfills. Record missing versus unknown separately.
- [Agent documentation #61](https://github.com/phoenixclever69550/spotify-ai/issues/61): reconcile the shared rulebooks and link the live tracker. Verify parity before merge.

## Delivery after scope review

Open one linked issue per confirmed gap. Respect the product roadmap dependencies below; the review is a coordination gate, not evidence that a defect remains.

| Phase | Scope and dependency | Evidence required |
| --- | --- | --- |
| P1 | Web templates, CSS, player and chat UI first | Named controls and usable playback fallback at 390×844 and 1440×900 |
| P2 | Chat routes and suggestions after P1-3 | Streaming, empty suggestions and failure recovery tests |
| P3 | Player API, services and cards after P1-1 and P1-5 | Mocked rate-limit backoff and recovery without duplicate requests |
| P4 | Memory browser and graph, independent | Search, empty state and deletion feedback with fixtures |
| P5 | Model client and routing, independent | Mock provider success, timeout and fallback; no live credentials |
| P6 | Integration after all preceding phases | Link merged revisions, CI and browser results; distinguish deployment from merge |

Keep operations revert #51 separate for maintainer review. Triage dependency updates separately from product work. Do not infer completion from automation reports.

## Handoff contract

1. Search issues and PRs, check current master and confirm no competing owner. Claim a bounded task in its issue before editing. Branch from master; serialize shared paths.
2. At claim, scope change, blockage, review and session end, post `UTC | owner | state | base/head SHA | paths | PR | checks/results | blocker | next action`. Use ready, active, blocked, review or done. If GitHub is unavailable, retain a pending note and do not assume a claim.
3. Link the issue in the PR. Record failed or skipped checks and reasons. Change this roadmap in the same PR when priorities, scope or dependencies change; otherwise update only the issue.
4. After merge, verify acceptance on the merged revision, link evidence in the issue, update #58 and release ownership. Reopen for regressions. The coordinator reviews open claims weekly and at handoff; confirm stale ownership before reassigning. Never publish private data in evidence.
