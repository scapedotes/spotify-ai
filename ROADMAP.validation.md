# Validation roadmap for delegated work

[Live work index #58](https://github.com/phoenixclever69550/spotify-ai/issues/58) · [Product priorities](ROADMAP.md) · [Execution and handoffs](ROADMAP.execution.md) · [Open PRs](https://github.com/phoenixclever69550/spotify-ai/pulls)

This is a test selection guide, not a second backlog. Paths checked against `3eb1c1d23aef246ff649a074f30fef55845a0257` on 2026-12-21. Test existence does not establish coverage or success. Inspect assertions at the current revision, then run `uv run pytest -q tests/<filename>` for each relevant module. Add missing cases to the work issue before implementation.

## Queue refresh

At session start, handoff and weekly review, use the [Copilot workflow prompt](.github/prompts/microsoft-copilot-workflow.prompt.md) with `plan-only: #58`, or follow these steps manually. This pass only reads GitHub. It does not schedule work.

1. Read the index and linked work issues, including latest comments and assignments. Resolve master and relevant PR heads; inspect changed files, reviews, checks and merged revisions. Compare actual code and test assertions, not just titles. Record missing access as unknown.
2. Compare each claim with open PR paths and the gates below. An active writer means review only. Missing prerequisites or conflicting claims mean hold. A free scope with accepted dependencies is a candidate, not an assignment. Keep independent work moving.
3. Return one row per issue: `issue | phase | candidate/review/hold | proposed role | base/head | paths and exclusions | evidence URL | acceptance check | stop condition | next action`. List proposed changes since the last handoff separately. Ignore timestamp-only differences; if identical, return `no change` without proposing another comment.
4. Stop. In a separate authorized execution, re-read the issue and heads before claiming. Replan if either changed. Post only material changes, verify the comment permalink, and link it from #58. Never replace another owner's note.

### Dry-run acceptance cases

- Local queue ready, GitHub blocked: return hold with the issue blocker. No writes or dispatch.
- GitHub unavailable: return the missing reads and unsent note. Do not infer availability from local files.
- Interrupted writer with a partial PR: link the diff and hold reassignment until the owner confirms the transfer.
- New head after green checks: request checks for the new head. A bot verdict is not a substitute for an incomplete check.
- Identical second pass: same decisions and no duplicate update.

## First decisions

- Integration reviewer: in [#59](https://github.com/phoenixclever69550/spotify-ai/issues/59), compare [#52](https://github.com/phoenixclever69550/spotify-ai/pull/52) with current master. Record base, head, paths, comparable checks and whether each gap is present, proposed, resolved or unknown. Separate runner failures from product failures. Hold overlapping writers until the decision is recorded.
- Data reviewer, in parallel: in [#60](https://github.com/phoenixclever69550/spotify-ai/issues/60), compare [#72](https://github.com/phoenixclever69550/spotify-ai/pull/72) with `db`, `bulk_sync` and `enrichment` under `src/spotify_ai`. Check synthetic duplicates, date boundaries and unknown artwork against `test_importer.py`, `test_bulk_sync.py` and `test_enrichment_pipeline.py`. Agree denominators and expected counts first. No production writes.
- Coordinator: check [#61](https://github.com/phoenixclever69550/spotify-ai/issues/61) for shared instructions and compare proposals [#66](https://github.com/phoenixclever69550/spotify-ai/pull/66), [#67](https://github.com/phoenixclever69550/spotify-ai/pull/67) and [#68](https://github.com/phoenixclever69550/spotify-ai/pull/68) with merged guidance. Never assume a proposed instruction is installed.

## Regression map

| Phase / priority | Start condition and scope | Candidate modules in `tests/` | Evidence to collect |
| --- | --- | --- | --- |
| P1 / P0 | First; templates, CSS, player and chat controls | `test_accessibility.py`, `test_mobile_hierarchy.py` | Named controls and usable playback fallback at 390×844 and 1440×900 |
| P2 / P1 | P1-3 accepted; chat UI and `ai/routes.py` | `test_sse_streaming.py`, `test_chat_suggestions.py` | Streaming, empty suggestions and recovery after failure |
| P3 / P1 | Both P1-1 and P1-5 accepted; player API and services | `test_player_api.py`, `test_spotify_rate_limit.py` | Mock throttling and recovery without duplicate calls |
| P4 / P2 | Independent; memory page and graph | `test_memory_page.py`, `test_memory_lifecycle.py` | Fixture search, empty state and deletion feedback |
| P5 / P1 | Independent; model client and routing | `test_openai_compat.py`, `test_runtime_llm.py` | Mock success, timeout and fallback without live credentials |
| P6 / all | P1–P5 accepted; integrated revision | `test_chat_memory_smoke.py`, `test_deploy_smoke_assertions.py` | Merged SHAs, CI and browser results; deployment requires separate target and revision evidence |

## Keep the evidence current

At claim, scope change, blockage, review and session end, update the work issue: `UTC | owner | state | phase | base/head | paths | PR | commands and results | blocker | next owner/action`. Link the latest decision in #58. Redact private data. A changed head invalidates prior head checks; re-evaluate affected dependencies when master advances. For example, if P1-3 changes `chat.js`, pause P2 and refresh streaming evidence, not unrelated P5 work.

At handoff and weekly, the coordinator checks for stale claims, test renames and changed dependencies. Confirm ownership before retrying. Update this map in the same PR as a changed test path or gate; keep status in GitHub. Verify acceptance on the merged revision before releasing paths. This review is manual.
