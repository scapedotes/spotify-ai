# Merge request — <title>

## Precondition: a green CI run

The four required gates (`ruff-format`, `ruff-check`, `pytest`, `e2e`) must be **green on this
branch's pipeline** before this merge request lands on `master`. They run on GitLab CI — GitHub
Actions is blocked by the account's $0 budget (`KI-013`, [`docs/ci.md`](../../docs/ci.md)).

- [ ] `ruff-format` — green
- [ ] `ruff-check` — green
- [ ] `pytest` — green, coverage ≥ the floor
- [ ] `e2e` — green

A local `bash scripts/ci.sh` run is **not** a substitute: say which of the two you have, because a
local green is a developer-tree reading, not a CI result.

## What changed

<!-- one line per file, the same shape as the item's report -->

## Measured

<!-- the commands that were run and their real output -->

## Unverified

<!-- what could not be proved locally, and what would prove it -->
