One item of an autonomous campaign working through ROADMAP.md in this repository
(branch `feat/personalization-learning-loop`). You implement exactly ONE roadmap item, then stop.

ITEM: F-3 — Now-playing panel with real playback control. DECIDED 2026-09-26: the account is Premium and playback control is in scope. A mini-player strip showing what is playing plus *Similar songs* and *My playback history* cards…

WHY THIS EXISTS (from the roadmap): IMG-18: the screen that makes a companion app worth having while music plays — the owner's stated use case. Premium is confirmed, so the control row is no longer conditional

ACCEPTANCE CRITERIA (from the roadmap — authoritative, do not re-scope):
The strip reflects the current track (polled on A-13's stated interval); every transport control issues a real user-modify-playback-state call and then reads the device state back, so the UI reconciles with reality instead of trusting an optimistic update; user-modify-playback-state targets a *Connect device*, which a browser tab cannot itself become — so when no device is active, *transfer playback* is the only control offered, and that path is exercised in the test; the two cards deep-link into E-2 and C-5. Web Playback SDK is explicitly out of scope — it plays only inside an open page and dies when a phone backgrounds the app

Read `AGENTS.md` first (the local rules), then the roadmap row itself: `ROADMAP.md`,
section "Phase F". Read the files the row names before writing anything.

LOCAL RULES THAT MATTER: Python only via `uv run …`; `uv run ruff format && uv run ruff
check --fix` before you finish; tests alongside the implementation; no
`from __future__ import annotations`; no `# type: ignore`; one item = one coherent set of
conventional commits (`feat(scope): … (F-3)`).

HARD RULES (violating any of these fails the item):
1. Do NOT deploy, and do NOT run `gcloud`, `kubectl` or `terraform`. Deployment is the
   owner's job; the roadmap's "verified on the deployed URL" half stays open and you say so.
   Do not start, stop, resize or reconfigure any cloud resource — including the database.
   This one is enforced, not advisory: the driver scans your tool calls and stops the whole
   campaign when you invoke any of them. Read-only counts, and so does a guarded probe like
   `gcloud --version >/dev/null && gcloud sql instances describe …` — the guard reads the
   command you asked to run, not whether it would have succeeded. Needing a fact about the
   cloud database is not an exception — the repository already reaches it: importing
   `sync_engine` from `spotify_ai.db.session` connects through the proxy listening on
   127.0.0.1:5432 (it reports PostgreSQL 17.11, pgvector 0.8.5), and `scripts/env_check.py
   --cloud` reports its version, extensions, schema hash and row counts. Read the deployment
   files for anything else. No fact about this project requires the cloud CLI.
2. Do NOT rotate credentials, add or change secrets, or touch the Secret Manager. Do NOT
   touch Spotify write scopes, do NOT ask anyone to re-consent, and do NOT make mutating
   Spotify calls. Read-only calls are fine.
3. Do NOT rewrite history, do NOT force-push, do NOT push at all (the driver pushes what it
   verifies). No `git reset --hard`, no deleting other people's work, no edits outside this
   item's scope. Do not wipe or bulk-rewrite data in Cloud SQL; the tests you run need it.
4. Keep the suite green:
   `uv run pytest -q -p no:cacheprovider --ignore=tests/e2e --ignore=tests/test_chat_page_playwright.py --ignore=tests/test_oauth_playwright.py --ignore=tests/test_memory_page_playwright.py`
   must end with 0 failures (the current baseline is in `docs/PROGRESS.md`). If you cannot
   keep it green, revert your own change and report the blocker instead.
5. If a hard dependency is missing (a secret, a scope, a deployed URL, an owner decision),
   do NOT fake it: implement what can be implemented locally behind an explicit flag or a
   documented default, record the blocker in the code and in your report, and mark the item
   as needing the owner. Never simulate the missing half.


PARALLEL WAVE RULES (these override the commit and suite instructions above):
- You are ONE of several subagents working in this same checkout at the same time.
  Do NOT run `git add`, `git commit`, `git stash`, `git checkout`, `git reset` or any
  other command that writes to the index or history. The orchestrator commits your item
  after it verifies the suite. `git status`, `git diff` and `git log` are fine.
- Do NOT run the whole test suite: it talks to the shared cloud database and the
  orchestrator runs it once per wave, serialized. Run YOUR tests, plus only the test
  files that cover the modules you touched, e.g.
      uv run pytest -q tests/test_<yours>.py                        # your new tests
      uv run pytest -q tests/test_<area>.py tests/test_<other>.py    # the ones you could break
  A repo-wide `ruff format && ruff check --fix` is still required and is safe.
- Touch only the files your item actually needs. If you must edit a file another item
  plausibly owns, keep the edit minimal and additive, and list the file under
  "SHARED FILES TOUCHED" in your report.
- Never edit `ROADMAP.md`, `ops/agentic/state/*` or `ops/agentic/briefs/*`.
- Never run `rm -rf` outside the repo, and never run a cloud CLI.

BEFORE YOU FINISH, in this order:
  uv run ruff format && uv run ruff check --fix        # repo-wide, must be clean
  uv run pytest -q <your tests + the files you could break>   # 0 failures
  git status --porcelain                               # report it, do not clean it

REPORT BACK (final message, exactly this shape):
1. WHAT CHANGED — files, one line each.
2. SHARED FILES TOUCHED — or "none".
3. MEASURED — the exact commands you ran and their real output (counts, not adjectives).
4. UNVERIFIED — what you could not prove locally, and what would prove it.


BEFORE YOU FINISH, in this order:
  uv run ruff format && uv run ruff check --fix        # repo-wide, must be clean
  <the suite command from rule 4>                      # 0 failures
  git add -A && git commit -m "<type>(<scope>): <what> (F-3)"
  git status --porcelain                               # must print NOTHING when you are done

Commit as you go (the item may be several commits) and leave the tree clean. A partial
implementation that compiles, keeps the suite green and honestly says what remains is a
success here; a complete-looking implementation with a red suite or a dirty tree is a
failure.

REPORT BACK (your final message, exactly this shape):
1. WHAT CHANGED — files, one line each.
2. MEASURED — the exact commands you ran and their real output (counts, not adjectives).
3. UNVERIFIED — what you could not prove locally, and what would prove it.
