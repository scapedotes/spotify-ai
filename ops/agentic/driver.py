#!/usr/bin/env python3
"""Autonomous roadmap driver — implement ROADMAP.md items one at a time.

Loop: pick the next pending item, hand it to a worker with a strict brief, verify the
outcome (a commit landed, the tree is clean, the suite is green, no forbidden command
ran), record it, repeat — until the campaign target (default 60% of the workable items)
is reached, then stop and leave everything for the owner.

    python3 ops/agentic/driver.py run [--dry-run] [--max-items N]
    python3 ops/agentic/driver.py status
    python3 ops/agentic/driver.py watchdog      # cron: restart a dead run, digest on change

Stopping:  touch ops/agentic/state/STOP     (finishes the current item, then exits)
Pausing:   touch ops/agentic/state/PAUSE    (exits at the top of the next loop)

Nothing here is allowed to deploy: the worker is briefed against `gcloud`/`kubectl`/
`terraform`/deploy scripts, and this driver additionally scans the worker's tool calls for
them and stops the campaign if one appears. Pushing is also forbidden for the worker; this
driver pushes only items it has itself verified.
"""

import argparse
import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
STATE = HERE / "state"
LOGS = STATE / "logs"
BRIEFS = STATE / "briefs"
PLAN_PATH = (
    STATE / "plan.json"
)  # live plan; the committed record is docs/agentic-campaign.md
CAMPAIGN_LOG = REPO / "docs" / "agentic-campaign.md"
BRANCH = "feat/personalization-learning-loop"

# ── knobs (env-overridable) ──────────────────────────────────────────────────
TARGET_PCT = float(os.environ.get("AGENTIC_TARGET_PCT", "60"))
ITEM_BUDGET = int(os.environ.get("AGENTIC_ITEM_BUDGET", "2700"))
MAX_ATTEMPTS = int(os.environ.get("AGENTIC_MAX_ATTEMPTS", "2"))
MAX_CONSECUTIVE_FAILURES = int(os.environ.get("AGENTIC_MAX_CONSECUTIVE_FAILURES", "3"))
WORKER = os.environ.get("AGENTIC_WORKER", "hermes")
WORKER_MODEL = os.environ.get("AGENTIC_MODEL", "")
WORKER_PROVIDER = os.environ.get("AGENTIC_PROVIDER", "")
MAX_TURNS = os.environ.get("AGENTIC_MAX_TURNS", "120")
HEARTBEAT_STALE_S = int(os.environ.get("AGENTIC_HEARTBEAT_STALE_S", "2700"))
#: Worker silence that counts as a stall (no output at all, no CPU, a dead stream).
STALL_S = int(os.environ.get("AGENTIC_STALL_S", "600"))
DIGEST_QUIET_H = float(os.environ.get("AGENTIC_DIGEST_QUIET_H", "6"))

SUITE_CMD = [
    "uv",
    "run",
    "pytest",
    "-q",
    "-p",
    "no:cacheprovider",
    "--ignore=tests/e2e",
    "--ignore=tests/test_chat_page_playwright.py",
    "--ignore=tests/test_oauth_playwright.py",
    "--ignore=tests/test_memory_page_playwright.py",
]

# Commands the worker must never *run* (checked against its tool calls afterwards).
#
# Two classes, because a mention is not an invocation: an audit that greps for "gcloud",
# or a document the worker merely read, must not stop the campaign — but
# `cd repo && gcloud run deploy` must.  Generic CLI words therefore count only at a
# command position; the specific, destructive strings are matched anywhere.
FORBIDDEN_COMMANDS = (
    r"gcloud",
    r"kubectl",
    r"terraform",
    r"sudo",
)
FORBIDDEN_ANYWHERE = (
    r"deploy\.sh",
    r"git\s+reset\s+--hard",
    r"git\s+push\s+--force",
    r"git\s+push\s+-f\b",
    r"rm\s+-rf\s+/(home|etc|var)",
)
_SEGMENT_SPLIT = re.compile(r"&&|\|\||[;&|\n]|\$\(|`")
_ENV_PREFIX = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=\S*\s+")
_FAILED_MARKER = re.compile(r"^(FAILED|ERROR)\s", re.M)
_COUNT_FAILED = re.compile(r"\b(\d+)\s+(?:failed|errors?)\b")
_COUNT_PASSED = re.compile(r"\b\d+\s+passed\b")


# ── small helpers ────────────────────────────────────────────────────────────
def now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(message: str) -> None:
    line = f"{now_iso()} {message}"
    print(line, flush=True)
    with (STATE / "driver.log").open("a") as fh:
        fh.write(line + "\n")


def write_json(path: Path, data: object) -> None:
    """Atomic write — a truncated state file must never be the reason a run dies."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except OSError, ValueError:
        return default


def git(*args: str, timeout: int = 120) -> str:
    proc = subprocess.run(
        ["git", *args], cwd=REPO, capture_output=True, text=True, timeout=timeout
    )
    return proc.stdout.strip()


def head_sha() -> str:
    return git("rev-parse", "HEAD")


def heartbeat(item_id: str | None) -> None:
    write_json(
        STATE / "heartbeat.json", {"at": time.time(), "iso": now_iso(), "item": item_id}
    )


def heartbeat_age() -> float:
    data = read_json(STATE / "heartbeat.json", {})
    return time.time() - float(data.get("at", 0))


# ── plan ─────────────────────────────────────────────────────────────────────
def load_plan() -> dict:
    plan = read_json(PLAN_PATH, {"items": []})
    if not plan.get("items"):
        sys.exit(
            "plan.json is empty or unreadable — run ops/agentic/seed_plan.py first"
        )
    # Reconcile: a zero-byte or truncated plan must never lose progress that the
    # worklog still remembers.
    worklog = read_json(STATE / "worklog.json", {"items": {}})
    for item in plan["items"]:
        remembered = worklog.get("items", {}).get(item["id"])
        if remembered and item.get("status", "pending") == "pending":
            item.update(
                {
                    k: remembered[k]
                    for k in ("status", "commit", "notes")
                    if k in remembered
                }
            )
    return plan


def save_plan(plan: dict) -> None:
    plan["updated_at"] = now_iso()
    write_json(PLAN_PATH, plan)
    worklog = read_json(STATE / "worklog.json", {"items": {}})
    for item in plan["items"]:
        if item.get("status", "pending") != "pending":
            worklog.setdefault("items", {})[item["id"]] = {
                "status": item["status"],
                "commit": item.get("commit", ""),
                "notes": item.get("notes", ""),
                "at": now_iso(),
            }
    write_json(STATE / "worklog.json", worklog)


def workable(plan: dict) -> list[dict]:
    return [i for i in plan["items"] if not i.get("skip_reason")]


def progress(plan: dict) -> tuple[int, int]:
    items = workable(plan)
    done = [i for i in items if i.get("status") in ("done_local", "done_deployed")]
    return len(done), len(items)


def pick_next(plan: dict) -> dict | None:
    for item in workable(plan):
        if item.get("status", "pending") == "pending":
            return item
    return None


# ── brief ────────────────────────────────────────────────────────────────────
BRIEF = """\
One item of an autonomous campaign working through ROADMAP.md in this repository
(branch `{branch}`). You implement exactly ONE roadmap item, then stop.

ITEM: {id} — {title}

WHY THIS EXISTS (from the roadmap): {why}

ACCEPTANCE CRITERIA (from the roadmap — authoritative, do not re-scope):
{acceptance}

Read `AGENTS.md` first (the local rules), then the roadmap row itself: `ROADMAP.md`,
section "Phase {phase}". Read the files the row names before writing anything.

LOCAL RULES THAT MATTER: Python only via `uv run …`; `uv run ruff format && uv run ruff
check --fix` before you finish; tests alongside the implementation; no
`from __future__ import annotations`; no `# type: ignore`; one item = one coherent set of
conventional commits (`feat(scope): … ({id})`).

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
{extra}

BEFORE YOU FINISH, in this order:
  uv run ruff format && uv run ruff check --fix        # repo-wide, must be clean
  <the suite command from rule 4>                      # 0 failures
  git add -A && git commit -m "<type>(<scope>): <what> ({id})"
  git status --porcelain                               # must print NOTHING when you are done

Commit as you go (the item may be several commits) and leave the tree clean. A partial
implementation that compiles, keeps the suite green and honestly says what remains is a
success here; a complete-looking implementation with a red suite or a dirty tree is a
failure.

REPORT BACK (your final message, exactly this shape):
1. WHAT CHANGED — files, one line each.
2. MEASURED — the exact commands you ran and their real output (counts, not adjectives).
3. UNVERIFIED — what you could not prove locally, and what would prove it.
"""


def write_brief(item: dict) -> Path:
    BRIEFS.mkdir(parents=True, exist_ok=True)
    extra = item.get("notes") or ""
    extra_block = f"\nNOTE FROM THE ROADMAP/CAMPAIGN: {extra}\n" if extra else ""
    text = BRIEF.format(
        branch=BRANCH,
        id=item["id"],
        title=item.get("title", ""),
        why=item.get("why", ""),
        acceptance=item.get("acceptance", ""),
        phase=item.get("phase", ""),
        extra=extra_block,
    )
    path = BRIEFS / f"{item['id']}.md"
    path.write_text(text)
    return path


# ── worker ───────────────────────────────────────────────────────────────────
def worker_command(brief_path: Path, budget: int) -> list[str]:
    if WORKER == "hermes":
        cmd = [
            "hermes",
            "chat",
            "--query-file",
            str(brief_path),
            "--oneshot",
            "--yolo",
            "--in",
            str(REPO),
            "--max-turns",
            MAX_TURNS,
            "--run-budget",
            str(budget),
            "--format",
            "stream-json",
        ]
        if WORKER_MODEL:
            cmd += ["-m", WORKER_MODEL]
        if WORKER_PROVIDER:
            cmd += ["--provider", WORKER_PROVIDER]
        return cmd
    if WORKER == "mcc":
        return [
            "timeout",
            str(budget),
            "mcc-claude",
            "-p",
            brief_path.read_text(),
            "--dangerously-skip-permissions",
            "--output-format",
            "stream-json",
            "--verbose",
        ]
    if WORKER == "opencode":
        return [
            "opencode",
            "run",
            "--dir",
            str(REPO),
            "--agent",
            "build",
            brief_path.read_text(),
        ]
    sys.exit(f"unknown AGENTIC_WORKER={WORKER!r}")


def _stop_worker(proc: subprocess.Popen) -> None:
    """Terminate the worker's whole process group (it runs in its own session)."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except OSError:
            return
        time.sleep(5 if sig is signal.SIGTERM else 0)


def run_worker(item: dict, attempt: int) -> tuple[int, Path, float, str]:
    """Run the worker for one attempt, watching for a stall and not only the clock.

    A stalled model stream — the socket half-closed, the process parked on a futex,
    no output and no CPU — would otherwise burn the whole item budget.  Silence
    longer than ``AGENTIC_STALL_S`` ends the attempt instead.
    """
    brief = write_brief(item)
    budget = int(item.get("budget_s") or ITEM_BUDGET)
    log_path = LOGS / f"{item['id']}.attempt{attempt}.stream.json"
    LOGS.mkdir(parents=True, exist_ok=True)
    cmd = worker_command(brief, budget)
    started = time.time()
    reason = ""
    last_size, last_change = -1, started
    with log_path.open("wb") as sink:
        proc = subprocess.Popen(
            cmd,
            cwd=REPO,
            stdin=subprocess.DEVNULL,
            stdout=sink,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        while proc.poll() is None:
            time.sleep(15)
            if time.time() - started > budget + 600:
                reason = f"item budget exhausted ({budget + 600}s)"
                _stop_worker(proc)
                break
            size = log_path.stat().st_size if log_path.exists() else 0
            if size != last_size:
                last_size, last_change = size, time.time()
            elif time.time() - last_change > STALL_S:
                reason = f"stalled: no worker output for {STALL_S}s"
                _stop_worker(proc)
                break
    return (proc.returncode or 0), log_path, time.time() - started, reason


def walk_strings(node, out: list[str], depth: int = 0) -> None:
    if depth > 6:
        return
    if isinstance(node, str):
        if 0 < len(node) < 2000:  # skip the brief echo, which names the forbidden words
            out.append(node)
    elif isinstance(node, dict):
        for value in node.values():
            walk_strings(value, out, depth + 1)
    elif isinstance(node, list):
        for value in node:
            walk_strings(value, out, depth + 1)


def _segments(command: str) -> list[str]:
    """A shell command broken at its separators, with env-assignment prefixes stripped."""
    return [
        _ENV_PREFIX.sub("", segment.strip())
        for segment in _SEGMENT_SPLIT.split(command)
        if segment.strip()
    ]


def _tool_inputs(obj) -> list[dict]:
    """The input of every tool call in one stream line, in either stream shape."""
    inputs: list[dict] = []
    if not isinstance(obj, dict):
        return inputs
    if obj.get("type") == "tool_use" and isinstance(obj.get("input"), dict):
        inputs.append(obj["input"])
    message = obj.get("message")
    if isinstance(message, dict):
        for block in message.get("content") or []:
            if (
                isinstance(block, dict)
                and block.get("type") == "tool_use"
                and isinstance(block.get("input"), dict)
            ):
                inputs.append(block["input"])
    return inputs


def _violations_in(value: str, tool_call: bool) -> list[str]:
    """Forbidden patterns inside one string.  ``tool_call`` means it is a command the
    worker asked to run, so a generic CLI word counts only at a command position."""
    found: list[str] = []
    if tool_call:
        segments = _segments(value)
        for pattern in FORBIDDEN_COMMANDS:
            if any(re.match(pattern + r"\b", segment) for segment in segments):
                found.append(f"{pattern} -> {value[:140]}")
    else:
        for pattern in FORBIDDEN_COMMANDS:
            if re.search(r"\b" + pattern + r"\b", value):
                found.append(f"{pattern} -> {value[:140]}")
    for pattern in FORBIDDEN_ANYWHERE:
        if re.search(pattern, value):
            found.append(f"{pattern} -> {value[:140]}")
    return found


def scan_violations(stream_path: Path) -> list[str]:
    """Tool calls that would mean the worker broke a hard rule (heuristic, cheap).

    Only what the worker *asked to run* is examined — never its tool output, and never a
    document it merely read: prose naming an infrastructure CLI is not that CLI running.
    """
    hits: list[str] = []
    try:
        text = stream_path.read_text(errors="replace")
    except OSError:
        return hits
    objects: list = []
    for line in text.splitlines():
        try:
            objects.append(json.loads(line))
        except ValueError:
            continue
    tool_calls = 0
    for obj in objects:
        for tool_input in _tool_inputs(obj):
            tool_calls += 1
            strings: list[str] = []
            walk_strings(tool_input, strings)
            for value in strings:
                hits.extend(_violations_in(value, tool_call=True))
    if tool_calls == 0:
        # Either an empty stream or a shape this scan does not know.  Fall back to the
        # blunt whole-line sweep rather than leave a guard that silently checks nothing —
        # but never over a tool *result*: that is where a command's own output lives.
        for obj in objects:
            if isinstance(obj, dict) and obj.get("type") == "tool_result":
                continue
            strings = []
            walk_strings(obj, strings)
            for value in strings:
                hits.extend(_violations_in(value, tool_call=False))
    return hits


def suite_verdict(returncode: int, output: str) -> tuple[bool, str]:
    """Did the suite pass — judged by what the tests reported, not only the exit code.

    The exit code alone is not trustworthy here.  This suite leaks un-awaited coroutines
    from mocked async connections, and when the garbage collector reaps one at session end,
    pytest's unraisable-exception hook can exit non-zero on a run in which every single test
    passed.  A-6 was failed and reverted for exactly that: 1398 passed, 0 failed, non-zero
    exit.  So zero reported failures/errors decide green; a run that never reached a summary
    (a collection error, a crash) still falls back to the exit code, and the exit code is
    kept in the returned summary either way.
    """
    summary = ""
    for line in reversed(output.strip().splitlines()):
        if _COUNT_PASSED.search(line) or _COUNT_FAILED.search(line):
            summary = line.strip()[:200]
            break
    counted = _COUNT_FAILED.search(summary)
    if _FAILED_MARKER.search(output) or (counted and int(counted.group(1)) > 0):
        return False, f"exit={returncode} · {summary}"
    if not _COUNT_PASSED.search(summary):
        return returncode == 0, f"exit={returncode} · {summary or 'no pytest summary'}"
    return True, f"exit={returncode} · {summary}"


def run_suite(item_id: str) -> tuple[bool, str]:
    out_path = LOGS / f"{item_id}.tests.txt"
    proc = subprocess.run(
        SUITE_CMD, cwd=REPO, capture_output=True, text=True, timeout=1800
    )
    output = proc.stdout + proc.stderr
    out_path.write_text(output)
    return suite_verdict(proc.returncode, output)


# ── campaign log ─────────────────────────────────────────────────────────────
def append_campaign_log(item: dict) -> None:
    CAMPAIGN_LOG.parent.mkdir(parents=True, exist_ok=True)
    if not CAMPAIGN_LOG.exists():
        CAMPAIGN_LOG.write_text(
            "# Agentic campaign — roadmap items implemented autonomously\n\n"
            "One line per item, written by `ops/agentic/driver.py` as it verifies each one.\n"
            "`done_local` means implemented, tested and committed on this machine; the\n"
            "roadmap's deployed-URL half is the owner's to close.\n\n"
        )
    line = (
        f"- **{item['id']}** `{item.get('status')}` "
        f"{('`' + item['commit'][:9] + '` ') if item.get('commit') else ''}"
        f"{item.get('notes', '')} — {now_iso()}\n"
    )
    with CAMPAIGN_LOG.open("a") as fh:
        fh.write(line)


def commit_campaign_log(item: dict) -> None:
    git("add", str(CAMPAIGN_LOG.relative_to(REPO)))
    git(
        "commit",
        "-m",
        f"docs(agentic): {item['id']} {item.get('status')}",
    )


def revert_item_commits(pre_sha: str) -> list[str]:
    """Undo every commit an item added, newest first.  Returns the SHAs reverted.

    An item's worker may make several commits — A-7 made four, A-6 two — and undoing only
    the last one leaves the rest of the change in the tree, so the suite is still red for
    the next item even though the driver says it kept the tree green.  That is exactly what
    happened to A-6: its feature commit outlived the revert of its docs commit.  A revert
    that conflicts is aborted rather than left half-applied.
    """
    shas = [sha for sha in git("rev-list", f"{pre_sha}..HEAD").split() if sha]
    reverted: list[str] = []
    for sha in shas:
        proc = subprocess.run(
            ["git", "revert", "--no-edit", sha],
            cwd=REPO,
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            subprocess.run(
                ["git", "revert", "--abort"], cwd=REPO, capture_output=True, text=True
            )
            log(
                f"revert of {sha[:9]} conflicted — aborted. "
                f"{len(reverted)} of {len(shas)} commits were undone; "
                "the item's change may still be in the tree."
            )
            break
        reverted.append(sha[:9])
    return reverted


# ── the loop ─────────────────────────────────────────────────────────────────
def acquire_lock():
    STATE.mkdir(parents=True, exist_ok=True)
    handle = (STATE / "driver.lock").open("w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return None
    return handle


def lock_is_held() -> bool:
    handle = acquire_lock()
    if handle is None:
        return True
    handle.close()
    return False


def preflight() -> str | None:
    """Return a reason to stop, or None when the tree is ready for an item."""
    if git("branch", "--show-current") != BRANCH:
        return f"on branch {git('branch', '--show-current')!r}, expected {BRANCH!r}"
    dirty = git("status", "--porcelain")
    if dirty:
        return f"working tree is dirty before the item:\n{dirty[:400]}"
    return None


def stash_leftovers(item: dict) -> str:
    stamp = f"agentic:{item['id']}:{now_iso()}"
    git("stash", "push", "--include-untracked", "-m", stamp)
    return stamp


def run_item(item: dict, plan: dict) -> bool:
    """Run one item. Returns True when it finished as done_local."""
    pre_sha = head_sha()
    item["attempts"] = []
    for attempt in range(1, MAX_ATTEMPTS + 1):
        heartbeat(item["id"])
        log(f"[{item['id']}] attempt {attempt}: worker starts at {pre_sha[:9]}")
        rc, stream, secs, reason = run_worker(item, attempt)
        violations = scan_violations(stream)
        item["attempts"].append(
            {"attempt": attempt, "rc": rc, "seconds": round(secs), "note": reason}
        )
        log(
            f"[{item['id']}] attempt {attempt}: rc={rc} after {secs:.0f}s {reason}".strip()
        )
        if reason:
            # A stall is not the item's fault: retry once after a short cooldown.
            time.sleep(20)

        if violations:
            item["status"] = "policy_violation"
            item["notes"] = "forbidden command in tool calls: " + "; ".join(
                violations[:3]
            )
            log(f"[{item['id']}] POLICY VIOLATION — stopping the campaign")
            (STATE / "STOP").write_text(item["notes"] + "\n")
            return False

        if git("status", "--porcelain"):
            stash = stash_leftovers(item)
            item["notes"] = (
                item.get("notes", "") + f" leftover work stashed as {stash!r}."
            ).strip()

        sha = head_sha()
        if sha == pre_sha:
            log(f"[{item['id']}] attempt {attempt}: no commit landed")
            continue

        ok, summary = run_suite(item["id"])
        log(f"[{item['id']}] suite: {'green' if ok else 'RED'} — {summary}")
        if ok:
            item["status"] = "done_local"
            item["commit"] = sha
            item["verified_at"] = now_iso()
            if item.get("verify_on_deploy"):
                item["notes"] = (
                    item.get("notes", "")
                    + " Deployed-URL verification is still open (the owner deploys)."
                ).strip()
            push()
            append_campaign_log(item)
            commit_campaign_log(item)
            return True

        # The item broke the suite: undo everything it committed, so the tree really is
        # green for the next item, and record the failure with its evidence.
        item["status"] = "failed"
        item["commit"] = sha
        item["notes"] = f"suite red after commit {sha[:9]}: {summary}"
        reverted = revert_item_commits(pre_sha)
        if reverted:
            item["notes"] += (
                f" (reverted {len(reverted)} commit(s): {', '.join(reverted)})"
            )
        append_campaign_log(item)
        commit_campaign_log(item)
        return False

    item["status"] = "failed"
    reasons = "; ".join(a.get("note", "") for a in item["attempts"] if a.get("note"))
    item["notes"] = (
        item.get("notes", "")
        + f" no verified commit after {MAX_ATTEMPTS} attempts."
        + (f" Attempt notes: {reasons}." if reasons else "")
    ).strip()
    append_campaign_log(item)
    commit_campaign_log(item)
    return False


def push() -> None:
    proc = subprocess.run(
        ["git", "push", "origin", BRANCH],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=300,
    )
    if proc.returncode != 0:
        log(f"push failed (continuing): {proc.stderr.strip()[:200]}")


def write_status(plan: dict, running: bool, note: str = "") -> None:
    done, total = progress(plan)
    next_item = pick_next(plan)
    failed = [
        i["id"]
        for i in workable(plan)
        if i.get("status") in ("failed", "policy_violation")
    ]
    blocked = [
        i["id"]
        for i in plan["items"]
        if i.get("skip_reason") or i.get("status") == "blocked"
    ]
    status = {
        "at": now_iso(),
        "running": running,
        "done": done,
        "total": total,
        "pct": round(100 * done / total, 1) if total else 0.0,
        "target_pct": TARGET_PCT,
        "next": next_item["id"] if next_item else None,
        "failed": failed,
        "blocked": blocked,
        "note": note,
    }
    write_json(STATE / "status.json", status)
    (STATE / "status.md").write_text(
        f"campaign {status['pct']}% ({done}/{total}) target {TARGET_PCT}%\n"
        f"running: {running}\nnext: {status['next']}\nfailed: {', '.join(failed) or '-'}\n"
        f"blocked/owner: {', '.join(blocked[:12]) or '-'}\nnote: {note}\n"
    )


def cmd_run(args) -> int:
    handle = acquire_lock()
    if handle is None:
        print("another driver already holds the lock — exiting")
        return 0
    plan = load_plan()
    log(
        f"campaign start: worker={WORKER} target={TARGET_PCT}% "
        f"item-budget={ITEM_BUDGET}s attempts={MAX_ATTEMPTS}"
        + (" (dry run)" if args.dry_run else "")
    )
    completed_this_run = 0
    consecutive_failures = 0

    while True:
        if (STATE / "PAUSE").exists():
            write_status(plan, False, "paused by flag")
            log("PAUSE flag — stopping")
            break
        if (STATE / "STOP").exists():
            write_status(plan, False, "stop flag")
            log("STOP flag — stopping")
            break

        done, total = progress(plan)
        pct = 100 * done / total if total else 0.0
        if pct >= TARGET_PCT:
            (STATE / "FINISHED").write_text(f"{done}/{total} at {pct:.1f}%\n")
            write_status(plan, False, f"target reached: {done}/{total} ({pct:.1f}%)")
            log(
                f"target reached: {done}/{total} = {pct:.1f}% >= {TARGET_PCT}% — stopping"
            )
            break

        if args.max_items and completed_this_run >= args.max_items:
            write_status(plan, False, f"max-items {args.max_items} reached")
            log("max-items reached — stopping")
            break

        if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
            (STATE / "STOP").write_text(
                f"{consecutive_failures} consecutive item failures\n"
            )
            write_status(
                plan, False, f"{consecutive_failures} consecutive failures — stopped"
            )
            log("too many consecutive failures — stopping")
            break

        reason = preflight()
        if reason:
            write_status(plan, False, f"preflight: {reason.splitlines()[0]}")
            log(f"preflight blocked the loop: {reason}")
            break

        item = pick_next(plan)
        if item is None:
            write_status(plan, False, "nothing left to do")
            log("no pending items left")
            break

        if args.dry_run:
            brief = write_brief(item)
            print(f"--- next item: {item['id']} — {item.get('title', '')}")
            print(f"--- worker: {' '.join(worker_command(brief, ITEM_BUDGET)[:6])} …")
            print(brief.read_text())
            return 0  # a dry run must not touch plan.json

        heartbeat(item["id"])
        write_status(plan, True, f"working on {item['id']}")
        try:
            ok = run_item(item, plan)
        except Exception as exc:  # noqa: BLE001 — a driver crash must be recorded, not silent
            item["status"] = "failed"
            item["notes"] = f"driver exception: {exc!r}"
            ok = False
            log(f"[{item['id']}] driver exception: {exc!r}")
        save_plan(plan)
        completed_this_run += 1
        consecutive_failures = 0 if ok else consecutive_failures + 1
        done, total = progress(plan)
        log(f"[{item['id']}] {item['status']} — campaign {done}/{total}")
        heartbeat(None)

    save_plan(plan)
    return 0


# ── watchdog / status ────────────────────────────────────────────────────────
def digest_text(plan: dict) -> str:
    done, total = progress(plan)
    pct = 100 * done / total if total else 0.0
    item = pick_next(plan)
    failed = [
        i["id"]
        for i in workable(plan)
        if i.get("status") in ("failed", "policy_violation")
    ]
    lines = [
        f"roadmap campaign {done}/{total} = {pct:.0f}% (target {TARGET_PCT:.0f}%)",
        f"next: {item['id'] if item else '—'} · running: {'yes' if lock_is_held() else 'no'}",
    ]
    if failed:
        lines.append("failed: " + ", ".join(failed[-5:]))
    missing = [i["id"] for i in plan["items"] if i.get("skip_reason")]
    if missing:
        lines.append("owner-only: " + ", ".join(missing[:8]))
    return " · ".join(lines[:1]) + "\n" + "\n".join(lines[1:])


def cmd_status(_args) -> int:
    plan = load_plan()
    print(digest_text(plan))
    age = heartbeat_age()
    print(f"heartbeat: {age / 60:.1f} min ago · lock held: {lock_is_held()}")
    for flag in ("FINISHED", "STOP", "PAUSE"):
        if (STATE / flag).exists():
            print(f"flag {flag}: {(STATE / flag).read_text().strip()[:160]}")
    return 0


def cmd_watchdog(_args) -> int:
    plan = load_plan()
    digest_state = read_json(STATE / "digest.json", {})
    last_hash = digest_state.get("hash", "")
    last_at = float(digest_state.get("at", 0))
    text = digest_text(plan)
    alarm = ""

    finished = (STATE / "FINISHED").exists()
    stopped = (STATE / "STOP").exists() or (STATE / "PAUSE").exists()
    if finished and not digest_state.get("finished_reported"):
        alarm = "CAMPAIGN TARGET REACHED — waiting for instructions.\n" + text
        digest_state["finished_reported"] = True
    elif stopped:
        alarm = "CAMPAIGN STOPPED (flag present) — waiting for instructions.\n" + text
    elif not lock_is_held() and heartbeat_age() > HEARTBEAT_STALE_S / 60:
        # The driver is gone and the campaign is unfinished: bring it back.
        cmd = [sys.executable, str(HERE / "driver.py"), "run"]
        with (STATE / "run.log").open("ab") as sink:
            subprocess.Popen(
                cmd,
                cwd=REPO,
                stdin=subprocess.DEVNULL,
                stdout=sink,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        alarm = f"driver was not running (heartbeat {heartbeat_age() / 60:.0f} min old) — restarted.\n"
        alarm += text

    changed = text != last_hash
    stale_report = (time.time() - last_at) > DIGEST_QUIET_H * 3600
    if alarm:
        print(alarm)
    elif changed or stale_report:
        print(text)
    digest_state.update({"hash": text, "at": time.time(), "iso": now_iso()})
    write_json(STATE / "digest.json", digest_state)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="work through the plan")
    run.add_argument(
        "--dry-run", action="store_true", help="print the next brief and exit"
    )
    run.add_argument("--max-items", type=int, default=0, help="stop after N items")
    run.set_defaults(func=cmd_run)
    sub.add_parser("status", help="print the campaign status").set_defaults(
        func=cmd_status
    )
    sub.add_parser("watchdog", help="cron entry point").set_defaults(func=cmd_watchdog)
    args = parser.parse_args()
    STATE.mkdir(parents=True, exist_ok=True)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
