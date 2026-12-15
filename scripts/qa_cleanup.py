#!/usr/bin/env python3
"""Remove QA-pollution memories (harness test rows, stale contradictory facts,
exact duplicates) through the public API.  Prints a compact summary."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KEY = ""
for line in (ROOT / ".env").read_text().splitlines():
    if line.startswith("API_KEY="):
        KEY = line.split("=", 1)[1].strip().strip('"').strip("'")
BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8770"


def call(method: str, path: str):
    import time
    import urllib.error

    for attempt in range(8):
        req = urllib.request.Request(
            BASE + path,
            method=method,
            headers={"X-API-Key": KEY, "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8", "replace") or "{}")
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                wait = int(exc.headers.get("Retry-After", "10") or 10)
                time.sleep(min(wait, 30))
                continue
            raise
    raise RuntimeError(f"rate limited too long for {method} {path}")


def main() -> int:
    all_items = []
    offset = 0
    while True:
        batch = call("GET", f"/api/memory?limit=200&offset={offset}")
        items = batch.get("memories") or []
        all_items.extend(items)
        offset += len(items)
        if not items or offset >= int(batch.get("total", 0)):
            break
    print("total memories:", len(all_items))
    seen: dict[str, int] = {}
    to_delete: list[tuple[int, str]] = []
    for item in all_items:
        text = str(item.get("content") or "").strip()
        low = text.lower()
        mid = int(item["id"])
        session = str(item.get("session_id") or "")
        reason = ""
        if "qa harness memory" in low or session.startswith("qa-"):
            reason = "qa-test-row"
        elif "late-night ambient synth" in low:
            reason = "qa-memory-tool-test"
        elif (
            "16 plays recorded" in low
            or "0 plays in the last 30 days" in low
            or "zero plays recorded" in low
            or "inactive recent listening" in low
        ):
            reason = "stale-contradiction"
        key = " ".join(low.split()).strip(".! ")
        if key in seen and not reason:
            reason = "duplicate"
        else:
            seen.setdefault(key, mid)
        if reason:
            to_delete.append((mid, reason))
    for mid, reason in to_delete:
        call("DELETE", f"/api/memory/{mid}")
        print(f"deleted {mid} ({reason})")
    print("deleted:", len(to_delete))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
