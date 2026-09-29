# Agentic roadmap campaign

`driver.py` walks `ROADMAP.md` one item at a time: it briefs a headless worker, verifies
what came back, records it, and moves on. It is the automation behind
`docs/agentic-campaign.md`.

```bash
python3 ops/agentic/seed_plan.py                 # refresh plan.json from ROADMAP.md
python3 ops/agentic/driver.py run --dry-run      # print the next brief, run nothing
python3 ops/agentic/driver.py run                # work through the plan
python3 ops/agentic/driver.py status             # progress, heartbeat, flags
python3 ops/agentic/driver.py watchdog           # cron entry point (restart + digest)
```

## What one item looks like

1. **Preflight** — the tree must be clean and on
   `feat/personalization-learning-loop`; otherwise the loop stops and says why.
2. **Brief** — `state/briefs/<id>.md` is written from the roadmap row (title, why, the
   acceptance criteria verbatim) plus the hard rules. It is the whole contract with the
   worker: one item, no deploying, no pushing, no secrets, suite green, honest report.
3. **Worker** — `hermes chat --query-file <brief> --oneshot --yolo --in <repo>
   --max-turns 120 --run-budget <budget>` (override with `AGENTIC_WORKER=mcc|opencode`).
   Its stream is kept in `state/logs/<id>.attempt<N>.stream.json`.
4. **Verification the driver performs itself** — a commit landed on top of the pre-item
   SHA; the working tree is clean (leftovers are `git stash`ed, never lost); no forbidden
   command (`gcloud`, `kubectl`, `terraform`, `deploy.sh`, `sudo`, force-push, …) appears in
   the worker's tool calls; and the full suite exits 0. Only then does it commit the
   campaign-log line and push.

   > **The suite needs the database up.** Several tests (`tests/test_api_security.py`)
   > exercise the real app and the real engine, so the Cloud SQL Auth Proxy must be
   > listening on `127.0.0.1:5432` before the campaign runs. Without it those tests fail on
   > `Connection refused`, every item looks red, and the driver reverts good commits.
   > Start it the way the app is started locally:
   > `cloud-sql-proxy --address 127.0.0.1 --port 5432 <instance> --gcloud-auth`.

   A forbidden *word* is a violation only at a command position: an audit that greps for
   "gcloud" does not stop the campaign, while `cd repo && gcloud run deploy` does. (A-3 was
   once recorded as a policy violation for exactly that self-audit.)
5. **On failure** — if the item's commit turned the suite red, the driver reverts that one
   commit (`git revert --no-edit`), records the failure with the failing line, and moves on.
   Three consecutive failures stop the campaign.

## What it will never do

- deploy, or run `gcloud` / `kubectl` / `terraform` (the owner deploys);
- rotate credentials, change secrets, or reconfigure cloud resources or the database;
- merge to `master`, rewrite history, or force-push;
- push anything the driver has not itself verified;
- touch Spotify write scopes or ask for a re-consent.

## Stopping, pausing, resuming

| Action | How |
|---|---|
| Pause (exit at the next loop boundary) | `touch ops/agentic/state/PAUSE` |
| Stop (same, and the watchdog will not restart it) | `touch ops/agentic/state/STOP` |
| Resume | remove the flag, then `driver.py run` (or let the watchdog do it) |
| Target reached | the driver writes `state/FINISHED`, stops, and the watchdog reports it |

The watchdog runs from cron (`~/.hermes/scripts/roadmap_watchdog.sh`, every 30 min,
`no_agent`): it restarts the driver if its heartbeat is stale and no flag is set, and prints
a digest **only when the status changed or six hours have passed** — an empty stdout sends
no message.

## Progress accounting

`plan.json` holds every roadmap item. `done_local` means implemented, tested and committed on
this machine; the roadmap's "verified on the deployed URL" half stays open and is listed for
the owner (`verify_on_deploy`). Items in `skip_reason` are owner-only actions (deploy, GCP
alert policies, a measurement on the deployed service) and are excluded from the denominator.
The campaign stops at `AGENTIC_TARGET_PCT` (default **60**) of the workable items.

`state/` is gitignored on purpose: `plan.json` is atomic-written, and every status change is
mirrored into `state/worklog.json`, so a truncated file after an unclean shutdown can never
lose the campaign's memory.

## Knobs (env)

| Variable | Default | Meaning |
|---|---|---|
| `AGENTIC_TARGET_PCT` | `60` | stop when this share of workable items is done |
| `AGENTIC_ITEM_BUDGET` | `2700` | seconds per item (overridden per item by its roadmap effort) |
| `AGENTIC_MAX_ATTEMPTS` | `2` | worker attempts per item before it is marked failed |
| `AGENTIC_MAX_CONSECUTIVE_FAILURES` | `3` | stop the campaign after this many in a row |
| `AGENTIC_WORKER` | `hermes` | `hermes`, `mcc` or `opencode` |
| `AGENTIC_MODEL` / `AGENTIC_PROVIDER` | empty | pin the worker's model |
| `AGENTIC_MAX_TURNS` | `120` | tool turns per item |

## Recovering work

- Leftover edits are in `git stash list` as `agentic:<item>:<timestamp>`.
- A reverted failure is still in `git reflog` (the driver only reverts a commit that is
  exactly `HEAD` and was not there before the item).
- Every item's raw worker stream and suite output is under `state/logs/`.
