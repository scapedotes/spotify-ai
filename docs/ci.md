# CI — where the gates run, and what a green run means (I-1)

**The gates run on GitLab CI.** GitHub Actions is this repository's original CI home, but **no
Actions job has ever started** — the account's Actions budget is **$0 with "Stop usage" enabled**, so
every run is refused before its first step (`KI-013`). The same four gates were ported to GitLab,
where they do run. The pipeline is public to the project's members:

<https://gitlab.com/n01005459-group1/spotify-ai/-/pipelines>

A push to a branch shows those four named jobs; **green on a branch is a merge precondition** for
that branch's merge request. The GitHub Actions half is a billing decision for the account owner —
`KI-013` — and stays open until it is cleared.

## The two runners

| Runner | State as of 2026-09-28 | Where |
|---|---|---|
| **GitLab CI** — the runner of record | The four gates execute: jobs start, install the environment and run on a real runner. The first four-job run is **red** on the selection that needs a live database and a browser — see below. | `gitlab.com/n01005459-group1/spotify-ai`, defined by [`.gitlab-ci.yml`](../.gitlab-ci.yml) |
| **GitHub Actions** | **Blocked before its first step.** All seven runs the repository has ever created were refused: *"The job was not started because recent account payments have failed or your spending limit needs to be increased."* | [`.github/workflows/tests.yml`](../.github/workflows/tests.yml) |
| **`scripts/ci.sh`** — the local mirror | Runs the same gates on a developer tree, with the same offline-suite budget and coverage floor. | [`scripts/ci.sh`](../scripts/ci.sh) |

**Why Actions cannot run.** The account's Actions budget is $0 and *Stop usage* is on, so GitHub
refuses each job at allocation rather than at a step. Zero steps run, and nothing in the repository
can change that: it is a payment / spending-limit change in *Billing & plans*, which is the owner's
to make (this item is forbidden from touching billing, project settings or the cloud). That is the
whole of `KI-013`'s execution half, and it is the one part of this item that stays open.

## The four gates — the merge precondition

The same four jobs, in both definitions, with the same commands:

| Gate | What a green result means | Command |
|---|---|---|
| `ruff-format` | the tree is format-clean at the pinned ruff's Python 3.14 rules | `uv run ruff format --check` |
| `ruff-check` | the tree passes lint, without rewriting it | `uv run ruff check` |
| `pytest` | the offline suite passes, `tests/e2e` excluded, coverage ≥ the floor | `uv run pytest -q --tb=short --ignore=tests/e2e --cov=spotify_ai --cov-fail-under=65 …` |
| `e2e` | the browser suite passes against a live server, with Chromium installed | `uv run pytest -q --tb=short tests/e2e` |

Both runners also sync the same dependency extras (`--extra aws --extra oracle --extra gcp --extra
alibaba --extra ai`): `KI-013`'s third defect was a job that synced the wrong environment and left
115 tests unable to import, so "the same gates" has to mean the same environment too.

And both runners hand the job the **checkout the gate needs**. The unit selection reads the
repository's history — `tests/test_changelog.py` resolves every commit the changelog cites, and
`scripts/image_scan.py` walks the history for secrets — so a shallow clone (GitLab's default is 50
commits) reddens those gates for a defect that is not in the code. That is measured, not theorised:
it is one of the rows in the table below.

`image-hygiene` (`I-6`) additionally runs on GitHub Actions and locally as `scripts/ci.sh scan`. It
is **not** one of the four gates above, and it is a **declared divergence** in the contract below —
visible rather than silent, so porting it later is a deliberate change.

## The first four-job run — what it actually proved

Two pipelines ran on `feat/personalization-learning-loop`, both real, and neither was tidied away:

| Pipeline | sha | Jobs |
|---|---|---|
| #5 · id `2889011727` | `790be62` | `ruff-check` **success**, `ruff-format` **failed** (`script_failure`), `pytest` **skipped**, `e2e` **skipped** |
| id `2889074372` | `83822811` | `ruff-check` **success**, `ruff-format` **success**, `pytest` **failed**, `e2e` **failed** |

The first run is the one that matters most: **a runner executed a job for the first time in this
repository's CI history.** Its `ruff-format` log said exactly what was wrong — `2 files would be
reformatted, 367 files already formatted`, naming
`src/spotify_ai/services/learning_scheduler.py` and `tests/test_queries_property.py`. A gate found a
real defect and stopped the stage before the tests. That is a gate working, not a gate missing.

The second run executed **all four** jobs. `pytest` reported `40 failed, 3058 passed, 126 skipped,
1 xfailed, 7 errors in 182.65s`; `e2e` reported `16 failed, 38 passed, 19 skipped, 51 errors in
48.76s`. Neither is green, and the causes are worth naming, because they are the difference between
**the gates run** (this item) and **the run is green** (`I-2`):

| Cause | Evidence, quoted from the job log | Where it belongs |
|---|---|---|
| The runner's checkout was shallow — GitLab clones 50 commits by default | `test_changelog.py`: `cited commits that do not exist`; `image_scan.py`'s `secrets` step failed | **fixed here** — `GIT_DEPTH: "0"` on GitLab, `fetch-depth: 0` on the GitHub `pytest` job, and the contract's check 4 |
| The unit selection contains a test that launches a browser, and the unit job installs none | `test_deploy_smoke_assertions.py`: `BrowserType.launch: Executable doesn't exist at /root/.cache/ms-playwright/…` | **`I-2`** — the selection or its skip rule, not the CI definition |
| The selection reaches for a **live, seeded** database that CI does not have | 57 × `ConnectionRefusedError: Connect call failed ('[MASKED]', 5432)`; 32 × `relation "tracks"` / `"listening_history"` / `"daily_listening" does not exist` | **`I-2`** — CI needs a migrated, seeded service DB, or those tests need to skip with a reason |
| The e2e harness drove Playwright's **sync** API from inside an asyncio loop | `It looks like you are using Playwright Sync API inside the asyncio loop` — 51 errors across `tests/e2e/` | **`I-2`** |

Every one of those is a gate finding something real about a suite that had never been run on a
runner. Locally the same selection is green **because the developer tree has the Cloud SQL proxy's
live database and an installed Chromium** — which is exactly `KI-013`'s point: locally-green was the
only signal this repository has ever had.

## The second pass — the environment was the first defect, not the suite

`I-2`'s causes were re-attacked on 2026-09-28, and the first one turned out to be a defect in *this
document's* runner definition rather than in the suite: **GitLab gives project and group CI/CD
variables higher precedence than a job's own `variables:` block.** The project carries
`CLOUD_PROVIDER=google` plus a masked `GCP_HOST`, so the `pytest` job's declared AWS-shaped
environment was silently replaced at runtime and the suite derived a **Google** DSN aimed at a host
nothing listens on. Five real pipelines, each one fixing the defect the previous one measured:

| Pipeline id | sha | Measured result |
|---|---|---|
| #42 `2889455016` | `7abd6d4` | `42 failed, 3557 passed, 142 skipped, 1 xfailed, 74 warnings, 27 errors in 206.08s` — one cause: the job's environment was not the environment it declared |
| #43 `2889788606` | `c10acd5` | failed in 44 s at the new bootstrap step: `connection to server at "localhost" (::1), port 5432 failed: Connection refused` |
| #45 `2889798017` | `001446f` | failed in 45 s: the IPv4 literal is not published on the job's loopback either |
| #46 `2889811309` | `68fdc92` | failed in 53 s, past the connection and into the schema: `psycopg2.errors.UndefinedTable: relation "tracks" does not exist` |
| #47 `2889856554` | `cb7cd24` | **the suite ran for real**: `pytest` → `36 failed, 3626 passed, 93 skipped, 1 xpassed, 91 warnings, 3 errors in 169.19s`; `e2e` → `25 failed, 44 passed, 53 errors in 102.93s` |

What is now fixed, and where:

- **The environment** — pinned at runtime in [`scripts/ci_test_env.sh`](../scripts/ci_test_env.sh),
  which is sourced by both test jobs. A shell `export` runs after GitLab has injected its variables,
  so it is the only mechanism that cannot be overridden; the provider is forced to `aws` and every
  `GCP_*` variable is removed, because an *empty* `GCP_HOST` still selects the Google branch.
- **The service host** — `postgres`, the service alias. Both `localhost` (which resolves to `::1`
  first inside the job container) and the IPv4 literal are refused: a GitLab service is reachable
  under its alias, not on the job's loopback. GitHub Actions is the other way round, which is the one
  deliberate divergence between the two definitions and is stated in the script.
- **A database the gates can use** — `bootstrap_schema.py` then `apply_migrations.py`, in that order
  and on both runners. The base tables are owned by the ORM models and the SQL migrations only ALTER
  them, so the migrations alone cannot build a fresh database.
- **The live smoke suite** — `smoke/` leaves the unit gate on both runners (`--ignore=smoke`). It is
  the *live* suite with its own command in `AGENTS.md`; it asserts against the real, seeded database,
  which an empty service database can never satisfy.

What the run then proved is a *suite* defect, and it is now itemised rather than inferred — of the 36
failures, the large majority assert against **live, seeded data** that CI does not have
(`test_library_grid.py` ×4 "the library is empty", `test_playback_history.py` ×3 `assert 0 == 10`,
`test_mood_map.py` `assert 0 > 10000`, `test_genre_bars.py` "Live DB returned no genres for 30d",
`test_track_context.py` ×3, `test_memory_page.py` ×2, `test_search.py` ×2, and one each of
`test_chat_cloud_answer.py`, `test_digest_page.py`, `test_genre_provenance_service.py`,
`test_learning_journal.py`, `test_weekly_digest.py`). The rest are environmental dependencies the
unit job has never had: `test_deploy_smoke_assertions.py` ×2 (`BrowserType.launch: Executable doesn't
exist`), `test_image_hygiene.py` ×2 (no `trivy`), `test_db_timeouts.py` ×2 and
`test_failure_drills.py` ×2 (they assert a page *admits* the database is down, and in CI the database
is up), `test_migrations.py` ×3 and `test_schema_reconciliation.py` ×2 (the fresh database's schema
hash is not the recorded one). `e2e` is unchanged and still the `I-1` finding: `It looks like you are
using Playwright Sync API inside the asyncio loop` — 53 errors.

So the honest state after this pass: **the gates run, the environment is now the one the gates
declare, and the pipeline is red for reasons that are about the suite's own offline/live split.**
That split is the remaining work, and it is the marker discipline `tests/conftest.py` already states
("tests must be deterministic and offline unless a test opts into the `live` marker explicitly"):
those tests need the marker, and the gate needs to deselect it.

## The fallback, documented either way

The acceptance criterion allows either a green run or a shareable URL, with the fallback documented.
This repository has both, and they are not interchangeable:

- **If GitLab CI is available** (the normal case): read the pipeline above. A red gate is a real
  defect; a green run is the merge precondition.
- **If GitLab CI is unavailable** (`KI-013`'s "somewhere else" clause): `bash scripts/ci.sh` runs the
  same four gates — plus `ty` and the image scan — on a developer tree, enforcing the same 300-second
  offline-suite budget and 65 % coverage floor through
  [`scripts/offline_suite_budget.py`](../scripts/offline_suite_budget.py). **A local green is not a CI
  result**: say which of the two you have, because that is exactly the distinction `KI-013` records.
- **If the Actions budget is ever resolved** (owner): `.github/workflows/tests.yml` runs the same four
  gates plus `image-hygiene`. Nothing else has to change; the contract test below then sees two
  runners carrying the same gates.

## The contract is checked, not promised

The claim "the same four gates run somewhere real" is a test, not a sentence in a document:

```bash
uv run python scripts/ci_gate_contract.py          # RESULT: PASS
```

[`scripts/ci_gate_contract.py`](../scripts/ci_gate_contract.py) parses both CI definitions and fails
when they diverge: a gate declared on one runner and not the other, a gate whose command means
something different (a format gate that would rewrite, a lint gate that would fix, a unit gate that
forgot `--ignore=tests/e2e`, a coverage floor that differs between runners), an undeclared
extra job, a local mirror that no longer runs the gates, or this document no longer naming the
runner of record and the Actions billing fact. `tests/test_ci_gate_contract.py` runs it against this
checkout and against throwaway trees that carry each defect, so the guard is proved to bite rather
than assumed to.

[`.gitlab/merge_request_templates/default.md`](../.gitlab/merge_request_templates/default.md) puts
the precondition in front of the reviewer at merge time. Whether GitLab *enforces* it as a
project-level merge check is a project setting; the repository's half is the template plus the
contract script, and changing the setting is not this item's to do.

## What is not done

- **The green run itself.** This item proves the gates *run* on a real runner and makes a green one
  the precondition; making the pipeline green is **`I-2`** ("Merge behind a green run", which lists
  `I-1` as its dependency). The causes are itemised above with the log lines that prove them, so
  `I-2` starts from evidence rather than from a red X. **The second pass (below) has since fixed the
  CI-definition half of those causes and re-measured the rest**: `pytest` now runs the suite and
  reports `36 failed, 3626 passed, 3 errors`, every failure being either a live-data assertion or a
  tool the unit job does not install.
- **The owner half.** Resolving the GitHub Actions billing is a payment decision, not a task; this
  item may not touch billing. Until it is cleared, `KI-013`'s execution half stays open and the
  GitHub workflow remains evidence of intent rather than of a run.
- **The project-level merge check.** Requiring a green pipeline in GitLab's project settings is a
  settings change; the repository half (the template and the contract test) landed instead.
- **`image-hygiene` on GitLab** — declared above; not ported here.

## Open from the GitLab Duo review of MR !1

GitLab Duo reviews this branch on every push (`@GitLabDuo` is a requested reviewer on MR !1, and both
foundational flows attached to the project — CI Waste Cutter and URL Risk Reviewer — have run on it).
Its reviews of 2026-09-28 14:07Z and 14:16Z produced two findings that are **fixed** here: the CI
Postgres major version (pg16 in CI against pg17 in dev and prod) and the duplicated
`bootstrap_schema.py` → `apply_migrations.py` pair, which now has one owner. Three remain open:

- **The `cloudbuild.yaml` ↔ `deploy/gcp/scale.env` duplicated pool values.** The Cloud Run deploy
  command hand-maintains `DB_MAX_CONNECTIONS=100,CLOUD_RUN_MAX_INSTANCES=3` in a single
  comma-separated string that `scale.env` also holds. `tests/test_pool_sizing.py` asserts they agree,
  so a drift is caught by the suite, but not at review time and not by one file alone. Duo's
  suggestion — generate the substitution from `scale.env` — is the fix; it is **`I-6`**'s area (pool
  sizing derived from `maxScale` and stated).
- **Duo cannot review this MR in full.** Twice it reported that GitLab truncated the diff and that
  the bulk of `src/spotify_ai/`, the test suite and most of the 349 changed files were not visible to
  it; both times it recommended a follow-up pass. The honest reading is that "Duo reviewed the MR" is
  a weaker claim than it sounds, and the way to make it a real one is to split the review across
  smaller merge requests rather than to re-request it on this one. Two threads it opened on the
  first pass were still open at the second — that is the mechanism working, not failing.
- **The MR description still says it is not meant to be merged.** That is correct: merging is the
  owner's half of `I-2`, and it is a deliberate precondition (`master` is `88c2e92`, the branch is
  ahead of it, and the merge request reports conflicts).

## GitLab Duo's independent pass (2026-09-28 21:58Z, via `glab duo cli`)

Duo's Code Review Flow is quota-blocked (above), so it was driven headless instead — `glab duo cli
--yes run --workflow-type chat --goal …` (Duo CLI 9.25.0, installed by `glab duo cli --install`).
It read the tree with real tools, and its report is the first review of this campaign that is not a
sample of a truncated diff. Three findings worth keeping:

1. **The `live` marker is defined and never deselected.** `pyproject.toml` declares it and `AGENTS.md`
   gives it its meaning ("tests must be deterministic and offline unless a test opts into the `live`
   marker explicitly"), but neither `.gitlab-ci.yml` nor the offline selection passes `-m "not live"`.
   That is the direct cause of roughly 55 of the 80 failures, and deselecting it in the unit gate — on
   both runners, so `scripts/ci_gate_contract.py`'s parity check stays honest — is the largest single
   step left towards a green run. **It is not done here on purpose: the compute minutes are spent, so
   a change to the CI definition could not be verified by a run, and an unverifiable CI change is how
   the gate went dark in the first place.**
2. **Two skip guards are the wrong guard — but the four files it called "real defects" are not.**
   Duo's useful half: `tests/test_digest_page.py` and `tests/test_weekly_digest.py` skip only when the
   database is *unreachable*, not when it is *empty*. `tests/conftest.py`'s `live_engine` fires on a
   connection error, a schema-only database connects fine, and every data assertion then fails — so
   the guard's condition, not the environment, is what makes the failure unreadable. That part is a
   defect worth fixing, and it is why these tests read as real failures in CI.
   Its wrong half: it filed four files as "Real defect — fails on any tree with a running database"
   (`test_db_timeouts.py`, `test_failure_drills.py`, `test_digest_page.py`, `test_weekly_digest.py`).
   **Measured on this tree against the live database: `59 passed in 42.43s`** across exactly those
   four files.
   The precise classification is therefore: CI environment (an empty-but-reachable database), with the
   guard's condition named as the actionable defect. Duo reasoned from `docs/ci.md` and the test
   sources without running them; that is the difference between a review and a measurement, and it is
   why its "real defect" label is recorded here as the review's claim rather than as a fact.
3. **`from __future__ import annotations` in `tests/test_action_row.py`.** Duo flagged it as a rule
   violation this commit was obliged to remove when touching the file. The rule is real
   (`AGENTS.md`), but the pattern is repo-wide — **38 files** (27 under `tests/`, 11 under `src/`) —
   and nothing enforces it: ruff's config carries no `FA` rule and no test scans for it. Removing it
   from one file would be a cosmetic outlier, so it is left as a finding with its measurement rather
   than a one-file fix; it belongs to a style sweep, not to this commit.

Duo's own summary table classifies the rest as the environment (no Chromium in the `pytest` job, no
`trivy`) and agrees with the local measurement on which failures are real. Nothing in its report
contradicts the nine fixes in `95e5c21`; it verified the regenerated client, the flush assertions and
the new regex, and found them correct.

## The quota ran out, and the burn was ours (2026-09-28 20:00Z)

The pipeline for `820dc4d` never ran. All four jobs went `failed` with
`failure_reason: ci_quota_exceeded`, zero duration, no runner, and an **empty trace** — the jobs were
refused before their first step, not run and failed. GitLab Duo's Code Review Flow opened the matching
thread on MR !1 within the same minute: *"Code Review Flow could not start because the namespace has
run out of compute minutes. Ask someone with billing access to add compute minutes before trying
again. Error code: DCR4012"*.

One day of campaign history produced **96 pipelines** on this ref name — measured by paging
`/pipelines` (`77 failed, 11 success, 8 canceled`). The refs explain it:

| ref | pipelines |
| --- | --- |
| `feat/personalization-learning-loop` | 18 |
| `wip/E-6`, `wip/E-4`, `wip/D-5`, `wip/D-10` (3 each), 21 further `wip/*` | ~60 |

`bin/spotify-gitlab-sync.sh` publishes **every** local branch, and the campaign keeps one branch per
in-flight item; each of the ~25 worktree branches therefore created its own four-job pipeline (lint
×2, the 4,300-test `pytest`, the browser `e2e`). At roughly six runner-minutes per pipeline that is
well past the namespace's monthly allowance, and the last 20 % of the month is exactly when the gate
that matters is needed.

**The fix has two halves, because the first one alone did not hold.** The first is in
`.gitlab-ci.yml`: a `workflow: rules:` block that creates a pipeline for merge requests, for the
default branch, and for any branch **except `wip/*`**; web and scheduled pipelines are kept. The
`wip/<ID>` branches are a child's private worktree — cherry-picked into the feature branch and
deleted, read by nobody — so excluding them costs no coverage and removes ~60 of those 96 pipelines.
The branch a human reads, `feat/personalization-learning-loop`, and MR !1 against it, are untouched:
KI-013's rule was that the suite must not be invisible on a *feature* branch, and it still is not.
The fourth rule is GitLab's documented guard against double-running a commit (`$CI_COMMIT_BRANCH !~
/^wip\// && $CI_OPEN_MERGE_REQUESTS == null`), which stops the branch pipeline when an open merge
request already produced one for the same push. Measured on the push of `ca8d594`: **exactly one**
pipeline, `source: merge_request_event`.

The second half is in `bin/spotify-gitlab-sync.sh`, and it exists because the rule above **did not
work for the branch it was written for**. GitLab evaluates `.gitlab-ci.yml` from the *pushed commit*,
and a worktree branch was branched off the feature branch before the block existed — so the push that
landed `wip/D-5` at 20:09Z, six minutes after the rule, still created pipeline `2890932426`. The
mirror now refuses to publish any `wip/*` ref to GitLab at all (`skip_for_gitlab()`); GitHub still
receives every branch, because the archive is not what costs minutes. Verified with a throwaway
`wip/_quota_probe` branch rather than argued: `git ls-remote origin` shows it, `git ls-remote gitlab`
does not, the pipeline list is unchanged at 98, and the mirror's log carries 41 `skip … wip/` lines.

`scripts/ci_gate_contract.py` still exits `PASS` and `tests/test_ci_gate_contract.py` is **31
passed** with the block in place — the contract checks the gates, their commands, their extras and the
checkout depth, and none of those changed.

**Not verifiable yet, and stated as such:** whether the next pipeline is green. The quota is spent,
so the next four-job run — the first that can confirm the nine fixed tests are nine fewer failures in
CI rather than only on this tree — happens when the namespace's minutes reset or the owner adds them.
What *is* verifiable is the rule itself, and both halves were: a push to a `wip/*` branch produces
**no** pipeline, and a push to the feature branch produces **exactly one**. GitLab records refused
pipelines, so the absence is observable even while the quota is out.
