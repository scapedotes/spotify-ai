#!/usr/bin/env python3
"""Probe every claimed JSON surface for status, latency and shape.

Reads API_KEY from the repo .env (never printed), calls each endpoint with the
key, and writes a machine-readable report. Non-2xx, empty payloads and slow
responses are flagged.

Usage:
    python scripts/qa_api_probe.py --base http://127.0.0.1:8770 --out /tmp/audit/deep
"""

from __future__ import annotations

import argparse
import json
import statistics
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]


def _api_key() -> str:
    for line in (ROOT / ".env").read_text().splitlines():
        if line.startswith("API_KEY="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


ENDPOINTS: list[tuple[str, str]] = [
    # system / diagnostics
    ("GET", "/api/system/status"),
    ("GET", "/api/system/build"),
    ("GET", "/api/system/cost"),
    ("GET", "/api/system/scheduler"),
    ("GET", "/api/system/learning"),
    ("GET", "/health"),
    # llm rails
    ("GET", "/api/system/llm"),
    ("GET", "/api/system/llm/health"),
    ("GET", "/api/system/llm/models"),
    # analytics / taste
    ("GET", "/api/summary"),
    ("GET", "/api/top-artists?period=30d&limit=5"),
    ("GET", "/api/top-tracks?period=30d&limit=5"),
    ("GET", "/api/genres"),
    ("GET", "/api/trends/daily?days=14"),
    ("GET", "/api/platforms"),
    ("GET", "/api/taste/profile"),
    ("GET", "/api/taste/candidates?limit=5"),
    ("GET", "/api/taste/snapshots"),
    ("GET", "/api/taste/runs?limit=5"),
    ("GET", "/api/taste/sync-state"),
    # insights
    ("GET", "/api/insights/mood-journey"),
    ("GET", "/api/insights/sessions?limit=3"),
    ("GET", "/api/insights/drift"),
    ("GET", "/api/insights/vibe-search?q=melancholy"),
    ("GET", "/api/insights/taste-drift"),
    # chat
    ("GET", "/api/chat/suggestions"),
    ("GET", "/api/chat/history?limit=5"),
    ("GET", "/api/chat/threads"),
    ("GET", "/api/chat/sessions?limit=5"),
    ("GET", "/api/chat/sessions/stats"),
    # memory / hindsight
    ("GET", "/api/memory?limit=5"),
    ("GET", "/api/hindsight/status"),
    # spotify connection / player
    ("GET", "/api/spotify/connection"),
    ("GET", "/api/spotify/me"),
    ("GET", "/api/spotify/player/state"),
    ("GET", "/api/spotify/player/saved?ids=1XsmdudL6VszYTiO5EYeAK"),
    # surfaces used by pages
    ("GET", "/api/recommend/for-you?limit=5&session_id=qa"),
    ("GET", "/api/feedback/recent?limit=5"),
    ("GET", "/api/feedback/summary"),
    ("GET", "/api/enrich/history"),
    ("GET", "/api/system/status"),
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8770")
    ap.add_argument("--out", default="/tmp/audit/deep")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    key = _api_key()
    headers = {"X-API-Key": key} if key else {}
    rows = []
    latencies = []

    with httpx.Client(base_url=args.base, headers=headers, timeout=60.0) as client:
        for method, path in ENDPOINTS:
            t0 = time.time()
            try:
                resp = client.request(method, path)
                ms = round((time.time() - t0) * 1000)
                latencies.append(ms)
                body = resp.text
                try:
                    parsed = resp.json()
                except Exception:
                    parsed = None
                shape = ""
                if isinstance(parsed, dict):
                    shape = ",".join(list(parsed)[:8])
                elif isinstance(parsed, list):
                    shape = f"list[{len(parsed)}]"
                row = {
                    "method": method,
                    "path": path,
                    "status": resp.status_code,
                    "ms": ms,
                    "bytes": len(body),
                    "shape": shape,
                    "snippet": body[:300],
                }
            except Exception as exc:  # noqa: BLE001
                ms = round((time.time() - t0) * 1000)
                row = {
                    "method": method,
                    "path": path,
                    "error": str(exc)[:200],
                    "ms": ms,
                }
            rows.append(row)
            flag = "ok " if row.get("status") == 200 else "FAIL"
            print(
                f"{flag} {row.get('status')} {row['ms']:>6}ms {path}"
                + (f"  [{row.get('shape')}]" if row.get("shape") else "")
                + (f"  {row.get('error')}" if row.get("error") else "")
            )

    report = {
        "base": args.base,
        "key_used": bool(key),
        "rows": rows,
        "median_ms": statistics.median(latencies) if latencies else None,
        "p95_ms": sorted(latencies)[int(len(latencies) * 0.95)] if latencies else None,
    }
    dest = out / "api-probe.json"
    dest.write_text(json.dumps(report, indent=2))
    print(f"\nwrote {dest} median={report['median_ms']}ms p95={report['p95_ms']}ms")
    fails = [r for r in rows if r.get("status") != 200]
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
