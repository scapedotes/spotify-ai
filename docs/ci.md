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
  `I-2` starts from evidence rather than from a red X.
- **The owner half.** Resolving the GitHub Actions billing is a payment decision, not a task; this
  item may not touch billing. Until it is cleared, `KI-013`'s execution half stays open and the
  GitHub workflow remains evidence of intent rather than of a run.
- **The project-level merge check.** Requiring a green pipeline in GitLab's project settings is a
  settings change; the repository half (the template and the contract test) landed instead.
- **`image-hygiene` on GitLab** — declared above; not ported here.
