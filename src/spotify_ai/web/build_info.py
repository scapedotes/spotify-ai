"""Build / roadmap status shown by the shell's "Updated …" button.

The dashboard and every other page carry one small pill in the header: the
date and time this deployment was built, the campaign's completion percentage
and the critic score.  The values are read from ``PROGRESS.json`` at the repo
root (the same ledger the campaign closeout updates), with the file's mtime as
the deployment timestamp — rsync sets it when the tree lands on the host, so a
container can report the deploy time without a git checkout.
"""

import json
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[3]
_PROGRESS_FILE = _REPO_ROOT / "PROGRESS.json"
_ROADMAP_FILE = _REPO_ROOT / "ROADMAP.md"
APP_VERSION = "0.2.0"


def _as_aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _parse_stamp(raw: str) -> datetime | None:
    text = (raw or "").strip()
    if not text:
        return None
    try:
        return _as_aware(datetime.fromisoformat(text.replace("Z", "+00:00")))
    except ValueError:
        return None


@lru_cache(maxsize=1)
def build_info() -> dict[str, Any]:
    """Return the shell's build/roadmap summary (cached for the process)."""
    info: dict[str, Any] = {
        "version": APP_VERSION,
        "campaign": "SpotRecap enterprise overhaul",
        "phase": "Roadmap complete",
        "percent": 0,
        "completed_tasks": 0,
        "total_tasks": 0,
        "remaining_tasks": 0,
        "critic_score": "",
        "updated_at": "",
        "updated_label": "",
        "roadmap_finished": False,
    }
    if not _PROGRESS_FILE.is_file():
        return info
    try:
        raw = json.loads(_PROGRESS_FILE.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return info

    mtime = _as_aware(datetime.fromtimestamp(_PROGRESS_FILE.stat().st_mtime, UTC))
    declared = _parse_stamp(str(raw.get("updated_at") or ""))
    # The newest of the ledger's stamp and the deployed file's mtime is the
    # honest "last updated" for this build; rsync touches the file on deploy.
    stamps = [stamp for stamp in (declared, mtime) if stamp is not None]
    stamp = max(stamps) if stamps else mtime

    percent = int(raw.get("percent_complete") or 0)
    info.update(
        {
            "campaign": str(raw.get("campaign") or info["campaign"]),
            "phase": str(raw.get("phase") or info["phase"]),
            "percent": max(0, min(100, percent)),
            "completed_tasks": int(raw.get("completed_tasks") or 0),
            "total_tasks": int(raw.get("total_tasks") or 0),
            "remaining_tasks": int(raw.get("remaining_tasks") or 0),
            "critic_score": str(raw.get("critic_score") or ""),
            "updated_at": stamp.isoformat(),
            "updated_label": stamp.strftime("%d %b %Y · %H:%M UTC"),
            "roadmap_finished": percent >= 100,
            "roadmap_mtime": _as_aware(
                datetime.fromtimestamp(_ROADMAP_FILE.stat().st_mtime, UTC)
            ).isoformat()
            if _ROADMAP_FILE.is_file()
            else "",
        }
    )
    return info
