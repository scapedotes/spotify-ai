#!/usr/bin/env python3
"""Compare the two public SpotRecap origins side by side (code/data/config)."""

from __future__ import annotations

import json
import re
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KEY = ""
for line in (ROOT / ".env").read_text().splitlines():
    if line.startswith("API_KEY="):
        KEY = line.split("=", 1)[1].strip().strip('"').strip("'")

ORIGINS = ["https://spotrecap.com", "https://spotrecap.cloud"]


def get(base: str, path: str, timeout: int = 30):
    req = urllib.request.Request(
        base + path,
        headers={
            "X-API-Key": KEY,
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0 (compatible; SpotRecapQA/1.0)",
        },
    )
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
        return resp.status, raw, time.time() - t0


def get_html(base: str, path: str):
    req = urllib.request.Request(
        base + path, headers={"User-Agent": "Mozilla/5.0 (compatible; SpotRecapQA/1.0)"}
    )
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read().decode("utf-8", "replace")
        return raw, time.time() - t0, dict(resp.headers)


def compact_json(base: str, path: str):
    try:
        st, raw, dt = get(base, path)
        return json.loads(raw), round(dt, 2)
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {str(exc)[:120]}"}, 0.0


def main() -> int:
    for base in ORIGINS:
        print("=" * 70)
        print(base)
        root, dt, headers = get_html(base, "/")
        print(
            "HTML /: %.2fs bytes=%d theme=%s title=%s"
            % (
                dt,
                len(root),
                (re.search(r'<html[^>]*data-theme="([^"]+)"', root) or [None, "?"])[1],
                (re.search(r"<title>([^<]+)", root) or [None, "?"])[1],
            )
        )
        print(
            "server headers:",
            {
                k: headers.get(k)
                for k in ("server", "x-correlation-id", "cache-control")
            },
        )
        for path in ("/chat", "/library", "/memory", "/discover"):
            html, d, _ = get_html(base, path)
            marks = {
                "verbose": "verbose-toggle" in html,
                "followups_refresh": "followups-refresh" in html,
                "pager": "library-pager" in html,
                "liked_rail": "discover-liked" in html,
            }
            print(f"HTML {path}: {d:.2f}s bytes={len(html)} {marks}")
        build, _ = compact_json(base, "/api/system/build")
        print(
            "build:",
            {
                k: build.get(k)
                for k in (
                    "version",
                    "campaign",
                    "phase",
                    "percent",
                    "completed_tasks",
                    "total_tasks",
                    "critic_score",
                )
            },
        )
        status, _ = compact_json(base, "/api/system/status")
        print(
            "status:",
            {
                k: status.get(k)
                for k in (
                    "status",
                    "llm_provider",
                    "llm_model",
                    "db_connected",
                    "cache",
                )
            }
            if isinstance(status, dict)
            else status,
        )
        health, _ = compact_json(base, "/api/system/llm/health")
        sel = health.get("selection") if isinstance(health, dict) else None
        rails = (
            [
                (
                    r.get("provider"),
                    r.get("status"),
                    r.get("latency_ms"),
                    r.get("detail"),
                )
                for r in (health.get("rails") or [])
            ]
            if isinstance(health, dict)
            else []
        )
        print("llm:", sel, "rails:", rails)
        summary, _ = compact_json(base, "/api/summary")
        stats = summary.get("total_stats") if isinstance(summary, dict) else None
        print(
            "summary stats keys:",
            list(stats.keys()) if isinstance(stats, dict) else stats,
        )
        print("summary stats:", stats if isinstance(stats, dict) else None)
        ta, _ = compact_json(base, "/api/top-artists?period=30d&limit=3")
        print(
            "top artists 30d:",
            [(r.get("name"), r.get("plays")) for r in ta]
            if isinstance(ta, list)
            else ta,
        )
        tt, _ = compact_json(base, "/api/top-tracks?period=30d&limit=3")
        print(
            "top tracks 30d:",
            [(r.get("name"), r.get("artist"), r.get("plays")) for r in tt]
            if isinstance(tt, list)
            else tt,
        )
        mem, _ = compact_json(base, "/api/memory?limit=1")
        print(
            "memory:",
            {k: mem.get(k) for k in ("total", "retired")}
            if isinstance(mem, dict)
            else mem,
        )
        hs, _ = compact_json(base, "/api/hindsight/status")
        print(
            "hindsight:",
            {
                k: hs.get(k)
                for k in (
                    "enabled",
                    "reachable",
                    "bank",
                    "bank_memories",
                    "total_documents",
                    "total_observations",
                    "error",
                )
            }
            if isinstance(hs, dict)
            else hs,
        )
        conn, _ = compact_json(base, "/api/spotify/connection")
        print(
            "spotify:",
            {
                k: conn.get(k)
                for k in ("connected", "account", "needs_reauth", "verified_at")
            }
            if isinstance(conn, dict)
            else conn,
            "scopes=",
            len(conn.get("scopes") or []) if isinstance(conn, dict) else None,
        )
        ps, _ = compact_json(base, "/api/spotify/player/state")
        print(
            "player:",
            {k: ps.get(k) for k in ("available", "is_playing", "device", "error")}
            if isinstance(ps, dict)
            else ps,
            "devices=",
            len(ps.get("devices") or []) if isinstance(ps, dict) else None,
        )
        sug, _ = compact_json(base, "/api/chat/suggestions")
        print(
            "suggestions:",
            [(c.get("kind"), c.get("label")) for c in (sug.get("suggestions") or [])][
                :5
            ]
            if isinstance(sug, dict)
            else sug,
        )
        cost, _ = compact_json(base, "/api/system/cost")
        print(
            "cost:",
            {k: cost.get(k) for k in ("month", "spent_usd", "budget_usd", "percent")}
            if isinstance(cost, dict)
            else cost,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
