#!/usr/bin/env python3
"""10-minute progress heartbeat for the Spotify UI/UX overhaul.

One report, every ``HEARTBEAT_INTERVAL`` seconds (default 600), posted through
the **OpenCode Telegram bot** (``@opencode_hq_bot``) to the owner's chat, and
mirrored to stdout + ``scripts/heartbeat.log``.

State comes from two plain files, never from this process's memory:

* ``TODO.md``     — the task ledger (``- [x]`` / ``- [ ]`` items);
* ``PROGRESS.json`` — the live narrative: what is finished, what is in flight,
  what is next, and the latest critic score.  This script rewrites the derived
  counters (``percent_complete`` and friends) on every tick but never touches
  the narrative keys.

Credentials are read from ``~/opencode-tg/.env`` (``OC_BOT_TOKEN``) and the chat
id from ``OC_ALLOWED_USERS`` / ``TELEGRAM_HOME_CHANNEL``; they are never logged.

Usage::

    python3 scripts/telegram_heartbeat.py            # loop, 600 s apart
    python3 scripts/telegram_heartbeat.py --once     # one report and exit
    HEARTBEAT_INTERVAL=60 python3 scripts/telegram_heartbeat.py
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TODO = ROOT / "TODO.md"
PROGRESS = ROOT / "PROGRESS.json"
STATE = ROOT / "PROGRESS_STATE.json"
LOG = ROOT / "scripts" / "heartbeat.log"
INTERVAL = int(os.environ.get("HEARTBEAT_INTERVAL", "600"))

ITEM_RE = re.compile(r"^- \[(?P<mark>[ xX])\] (?P<text>.+)$")
TAG_RE = re.compile(r"^\[[A-Z0-9]+\]\s*")
BOT_ENV = Path.home() / "opencode-tg" / ".env"


def log(message: str) -> None:
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    line = f"{stamp} {message}"
    print(line, flush=True)
    try:
        with LOG.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :]
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def credentials() -> tuple[str, str]:
    env = read_env_file(BOT_ENV)
    env.update(read_env_file(Path.home() / ".hermes" / ".env"))
    token = env.get("OC_BOT_TOKEN") or os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat = (
        env.get("OC_ALLOWED_USERS", "").split(",")[0].strip()
        or env.get("TELEGRAM_HOME_CHANNEL", "").strip()
        or os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    )
    return token, chat


def parse_todo() -> list[tuple[str, bool]]:
    if not TODO.is_file():
        return []
    items: list[tuple[str, bool]] = []
    for raw in TODO.read_text(encoding="utf-8").splitlines():
        match = ITEM_RE.match(raw.rstrip())
        if match:
            items.append(
                (
                    TAG_RE.sub("", match.group("text").strip()),
                    match.group("mark").lower() == "x",
                )
            )
    return items


def load_progress() -> dict:
    if PROGRESS.is_file():
        try:
            return json.loads(PROGRESS.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    return {}


def trim(text: str, limit: int = 120) -> str:
    text = text.replace("`", "")
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def write_progress(items: list[tuple[str, bool]], progress: dict) -> dict:
    done = [text for text, is_done in items if is_done]
    todo = [text for text, is_done in items if not is_done]
    total = len(items)
    percent = round(len(done) * 100 / total) if total else 0

    progress.update(
        {
            "updated_at": datetime.now(UTC).isoformat(),
            "total_tasks": total,
            "completed_tasks": len(done),
            "remaining_tasks": len(todo),
            "percent_complete": percent,
            "completed": [trim(t) for t in done[-8:]],
            "active": [trim(t) for t in todo[:3]],
            "next_up": [trim(t) for t in todo[3:6]],
        }
    )
    text = json.dumps(progress, indent=2) + "\n"
    PROGRESS.write_text(text, encoding="utf-8")
    STATE.write_text(text, encoding="utf-8")
    return progress


def compose(progress: dict) -> str:
    def block(rows: list[str], empty: str) -> str:
        return "; ".join(rows) if rows else empty

    score = progress.get("critic_score")
    score_text = f"{float(score):.1f}/10" if isinstance(score, (int, float)) else "n/a"
    percent = progress["percent_complete"]
    return (
        "⏱️ [10-Min Auto-Report] Spotify Full UI/UX Revamp\n"
        f"✅ Progress (Done): {block(progress.get('completed', [])[-4:], 'baseline audit')}\n"
        f"🔨 Currently Working: {block(progress.get('active', []), 'idle')}\n"
        f"⏭️ Next Up: {block(progress.get('next_up', []), 'nothing queued')}\n"
        f"🎯 Latest Critic Score: {score_text} (Target: >= 8.0/10)\n"
        f"📉 Remaining for Full Completion: {100 - percent}% left ({percent}% done)\n"
        f"{{progress: {percent}%}}"
    )


def send(message: str) -> bool:
    token, chat = credentials()
    if not token or not chat:
        log("send: skipped (no bot token or chat id)")
        return False
    payload = urllib.parse.urlencode(
        {"chat_id": chat, "text": message, "disable_web_page_preview": "true"}
    ).encode()
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=payload,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            body = json.loads(response.read().decode("utf-8", "replace"))
    except Exception as exc:  # noqa: BLE001 - a heartbeat must never die on I/O
        log(f"send: failed ({type(exc).__name__})")
        return False
    if not body.get("ok"):
        log(f"send: telegram rejected ({body.get('description', 'unknown')})")
        return False
    log("send: ok")
    return True


def tick(once: bool = False) -> bool:
    """One report.  Returns True when the loop may stop."""
    progress = write_progress(parse_todo(), load_progress())
    log(
        f"tick: {progress['completed_tasks']}/{progress['total_tasks']} "
        f"({progress['percent_complete']}%)"
    )
    send(compose(progress))
    if once:
        return True
    # Stop only when the ledger is finished *and* the critic has cleared the bar.
    score = progress.get("critic_score")
    if (
        progress["remaining_tasks"] == 0
        and isinstance(score, (int, float))
        and float(score) >= 8.0
    ):
        log("done: ledger complete and critic >= 8.0 — exiting")
        return True
    return False


def main() -> int:
    once = "--once" in sys.argv
    log(f"start: interval={INTERVAL}s once={once}")
    while True:
        if tick(once):
            return 0
        time.sleep(INTERVAL)


if __name__ == "__main__":
    raise SystemExit(main())
