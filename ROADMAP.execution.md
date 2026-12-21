# Phone-first delivery: execution roadmap

[Live tracker #58](https://github.com/phoenixclever69550/spotify-ai/issues/58) · [Product roadmap](ROADMAP.md) · [Open PRs](https://github.com/phoenixclever69550/spotify-ai/pulls)

Planning baseline: 2026-12-21, master `00ee5d5a492f5f724fef7985fd987d00cb09cf56`. GitHub issues own assignment, dependencies and next action. PR diffs, checks and merged commits establish delivery. Treat local queues and progress reports as snapshots, not assignments.

## Parallel reviews before implementation

- [Integration matrix #59](https://github.com/phoenixclever69550/spotify-ai/issues/59#issuecomment-7910003044): compare current master and [audit PR #52](https://github.com/phoenixclever69550/spotify-ai/pull/52) with the recorded revisions. Refresh changed rows before claiming paths. A (API), C (routes/assets) and D (chat) have proposals; coordinate with #52 rather than duplicating edits. B (accessibility) needs browser evidence. F (runner) needs job evidence. These tracks are not product phases.
- [Fixture plan #60](https://github.com/phoenixclever69550/spotify-ai/issues/60#issuecomment-7910003107): confirm the history importer key, artwork mapping and date completeness across `src/spotify_ai/{db,bulk_sync,enrichment}`. Distinguish unknown from missing. Approve expected fixture results before assigning tests; no production writes.
- [Agent documentation #61](https://github.com/phoenixclever69550/spotify-ai/issues/61): reconcile the shared rulebooks and link the live tracker. Verify parity before merge. Check for an actual session or PR before relying on an assignment.
- [Workflow validation #65](https://github.com/phoenixclever69550/spotify-ai/issues/65): inventory existing agent roles before adding any. Demonstrate a bounded task passing from author to reviewer with issue, run, PR and check links. Record any failed start separately from review authentication reports #63 and #64. Do not count a bot response as a completed test.

For #59 record each finding as present on master, proposed only, reproduced gap or unverified. Attach both SHAs and comparable checks. For #60 trace `ListeningHistory` in `src/spotify_ai/db/models/__init__.py` to the importer and document expected counts for duplicate, missing and unknown fixture cases. These reviews can proceed independently.

## Delivery after scope review

Open one linked [work packet](.github/ISSUE_TEMPLATE/agent-work.md) per confirmed gap. Respect the product roadmap dependencies below; the review is a coordination gate, not evidence that a defect remains.

| Phase | Priority | Starting points and dependency | Evidence required |
| --- | --- | --- | --- |
| P1 | P0 | Web templates, CSS, `player.js` and `chat.js` first | Named controls and usable playback fallback at 390×844 and 1440×900 |
| P2 | P1 | `ai/routes.py`, `chat.js`, `chat.html` after P1-3 | Streaming, empty suggestions and failure recovery tests |
| P3 | P1 | `player_api.py`, `spotify_service.py`, handlers and cards after P1-1 and P1-5 | Mocked rate-limit backoff and recovery without duplicate requests |
| P4 | P2 | `memory.html`, `memory.css`, `ui_routes.py` and graph JS, independent | Search, empty state and deletion feedback with fixtures |
| P5 | P1 | `ai/client.py`, `openai_compat.py`, `llm_routes.py`, independent | Mock provider success, timeout and fallback; no live credentials |
| P6 | all | Deploy and QA scripts after all preceding phases | Link merged revisions, CI and browser results; distinguish deployment from merge |

Keep operations revert #51 separate for maintainer review. Triage dependency updates separately from product work. Do not infer completion from automation reports.

## Handoff contract

1. Search issues and PRs, check current master and confirm no competing owner. Claim a bounded task in its issue before editing. Branch from master; serialize shared paths.
2. At claim, scope change, blockage, review and session end, post `UTC | owner | state | base/head SHA | paths | PR | checks/results | blocker | next action`. Use ready, active, blocked, review or done. If GitHub is unavailable, retain a pending note and do not assume a claim.
3. Link the issue in the PR. Record failed or skipped checks and reasons. Change this roadmap in the same PR when priorities, scope or dependencies change; otherwise update only the issue.
4. After merge, verify acceptance on the merged revision, link evidence in the issue, update #58 and release ownership. For analysis-only work, link the accepted issue comment and reviewed SHA instead of inventing a merge. Reopen for regressions. Never publish private data in evidence.

## Transferring work

- Sender: stop editing the named paths, link the last verified head and remaining acceptance checks, and name the proposed recipient. Link the handoff in any dependent issue. Keep one writer per path; a review request alone does not transfer ownership.
- Recipient: reread the latest claim, master, PR head and competing diffs. Reply on the same issue with the handoff permalink, accepted paths, current SHA and next check before editing. If ownership conflicts, pause for the coordinator. If revisions changed, record the delta and rerun affected checks before relying on prior evidence.
- Example: P1 hands `chat.js` to P2 only after linking accepted P1-3 evidence. P2 acknowledges the head and checks #52 for competing changes. If P1-3 is unverified, record blocked and name the missing check instead of starting another branch.

## Failed runs and weekly review

At each handoff and weekly, the coordinator compares #58 with the latest issue comments, open PR heads and checks. A bot acknowledgement is not a claim. If a session fails, link the failure, record the last verified revision and remaining work, and check for partial PRs. Confirm ownership before retrying or assigning a manual reviewer. Reuse the same issue; do not start a parallel writer. Record the replacement claim and next check in #58. This is a coordinator duty, not a scheduled job.
