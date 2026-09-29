#!/usr/bin/env python3
"""Seed (or refresh) ops/agentic/plan.json from ROADMAP.md.

Re-runnable: statuses already recorded in plan.json are preserved by item id, so a
refresh after a roadmap edit never loses campaign progress.

    python3 ops/agentic/seed_plan.py [--dry-run]
"""

import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
ROADMAP = REPO / "ROADMAP.md"
PLAN = HERE / "state" / "plan.json"  # gitignored: derived from ROADMAP.md

#: Items whose entire deliverable is an action only the owner can take (a GCP change,
#: a measurement on the deployed service, a decision).  They are excluded from the
#: campaign's denominator and listed for the owner instead.
OWNER_ONLY = {
    "A-5": "needs `gcloud run deploy` — the owner deploys and verifies.",
    "A-9": "needs GCP alert policies + a notification channel — owner's account.",
    "A-13": "needs a real scale-to-zero cold start measured on the deployed service.",
    "I-2": "needs the owner to merge to `master` and deploy from it.",
}

PHASE_RE = re.compile(r"^## Phase ([A-Z0-9]+) — (.+)$")
ITEM_RE = re.compile(r"^\|\s*\*\*([A-Z0-9]+-\d+)\*\*\s*\|")
DEPLOY_RE = re.compile(
    r"deployed|the phone|real phone|380 px|Cloud Run|production|Secret Manager",
    re.IGNORECASE,
)


def clean(text: str, limit: int = 0) -> str:
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)  # markdown links
    text = text.replace("**", "").replace("`", "").strip()
    text = re.sub(r"\s+", " ", text)
    if limit and len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def budget_for(effort: str) -> int:
    low = effort.lower()
    if "session" in low:
        return 3600 if ("–" in low or "-" in low) else 2700
    return 1800


def parse(roadmap: str) -> list[dict]:
    items: list[dict] = []
    phase = ""
    for line in roadmap.splitlines():
        heading = PHASE_RE.match(line)
        if heading:
            phase = heading.group(1)
            continue
        item_match = ITEM_RE.match(line)
        if not item_match:
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 5:  # Phase I's table has no Risk column
            continue
        item_id = item_match.group(1)
        effort = clean(cells[4])
        row_text = " ".join(cells)
        items.append(
            {
                "id": item_id,
                "phase": phase,
                "title": clean(cells[1], 220),
                "why": clean(cells[2], 900),
                "acceptance": clean(cells[3], 1600),
                "effort": effort,
                "budget_s": budget_for(effort),
                "verify_on_deploy": bool(DEPLOY_RE.search(row_text)),
                "skip_reason": OWNER_ONLY.get(item_id),
                "status": "pending",
                "commit": "",
                "notes": "",
            }
        )
    return items


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    items = parse(ROADMAP.read_text())
    if not items:
        sys.exit("no roadmap items parsed — did ROADMAP.md change shape?")

    existing = {}
    if PLAN.exists():
        try:
            existing = {i["id"]: i for i in json.loads(PLAN.read_text())["items"]}
        except OSError, ValueError, KeyError:
            existing = {}

    for item in items:
        # Migrate the two items already implemented in the A-1/A-2 slice.
        if item["id"] in {"A-1", "A-2"}:
            item["status"] = "done_local"
            item["commit"] = "68dd8e6/56655e3"
            item["notes"] = (
                "Implemented in Hermes 2026-09-27: /signin, signed cookie with rolling "
                "90-day TTL, login rate-limit category; deployed-URL half still open."
            )
        previous = existing.get(item["id"])
        if previous and previous.get("status", "pending") != "pending":
            for key in ("status", "commit", "notes"):
                item[key] = previous.get(key, item[key])

    phases: dict[str, int] = {}
    for item in items:
        phases[item["phase"]] = phases.get(item["phase"], 0) + 1

    payload = {
        "generated_from": "ROADMAP.md",
        "items": items,
    }
    if args.dry_run:
        print(json.dumps(payload, indent=2)[:4000])
        return 0
    PLAN.parent.mkdir(parents=True, exist_ok=True)
    PLAN.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
    owner = [i["id"] for i in items if i["skip_reason"]]
    print(f"plan.json: {len(items)} items across phases {sorted(phases)}")
    print(f"owner-only (excluded from the target): {owner}")
    print(f"verify-on-deploy flagged: {sum(1 for i in items if i['verify_on_deploy'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
