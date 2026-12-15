#!/usr/bin/env python3
"""Live API probe for the QA harness: LLM rails, suggestions, streaming chat."""

from __future__ import annotations

import json
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _api_key() -> str:
    for line in (ROOT / ".env").read_text().splitlines():
        if line.startswith("API_KEY="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


KEY = _api_key()


def req(base: str, path: str, data: dict | None = None, timeout: int = 90):
    h = {"X-API-Key": KEY, "Accept": "application/json"}
    body = None
    if data is not None:
        body = json.dumps(data).encode()
        h["Content-Type"] = "application/json"
    r = urllib.request.Request(base + path, data=body, headers=h)
    t0 = time.time()
    with urllib.request.urlopen(r, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
        return resp.status, raw, round(time.time() - t0, 2)


def cmd_health(base: str) -> None:
    st, raw, dt = req(base, "/api/system/llm/health", timeout=60)
    print("health", st, dt, "s")
    d = json.loads(raw)
    print("selection:", json.dumps(d.get("selection"), ensure_ascii=False)[:600])
    for rail in d.get("rails", []):
        print(
            "rail:",
            rail.get("provider"),
            rail.get("id") or rail.get("label") or rail.get("name"),
            "reachable=",
            rail.get("reachable"),
            "status=",
            rail.get("status") or rail.get("error"),
            "ms=",
            rail.get("latency_ms"),
            "model=",
            rail.get("model"),
            "detail=",
            str(rail.get("detail") or rail.get("message") or "")[:140],
        )
    print("rails:", len(d.get("rails", [])))


def cmd_suggestions(base: str) -> None:
    st, raw, dt = req(base, "/api/chat/suggestions")
    print("suggestions", st, dt)
    print(json.dumps(json.loads(raw), ensure_ascii=False)[:1800])


def cmd_chat(base: str, question: str) -> None:
    body = {
        "question": question,
        "session_id": "qa-harness",
        "show_sql": False,
        "progress": True,
    }
    h = {
        "X-API-Key": KEY,
        "Accept": "text/event-stream",
        "Content-Type": "application/json",
    }
    r = urllib.request.Request(
        base + "/api/chat/query", data=json.dumps(body).encode(), headers=h
    )
    t0 = time.time()
    events = []
    try:
        with urllib.request.urlopen(r, timeout=110) as resp:
            print("chat status", resp.status)
            buf = b""
            raw_all = b""
            done = False
            while not done:
                chunk = resp.read1(4096) if hasattr(resp, "read1") else resp.read(4096)
                if not chunk:
                    break
                raw_all += chunk
                buf += chunk.replace(b"\r\n", b"\n")
                while b"\n\n" in buf:
                    block, buf = buf.split(b"\n\n", 1)
                    ev = "message"
                    data = []
                    for ln in block.decode("utf-8", "replace").splitlines():
                        if ln.startswith("event:"):
                            ev = ln[6:].strip()
                        elif ln.startswith("data:"):
                            data.append(ln[5:].strip())
                    payload = "\n".join(data)
                    events.append((round(time.time() - t0, 2), ev, payload[:300]))
                    if ev in ("done", "error"):
                        done = True
                        break
            print(
                "events",
                len(events),
                "elapsed",
                round(time.time() - t0, 2),
                "bytes",
                len(raw_all),
            )
            for e in events[:60]:
                print(e)
            if not events:
                print("RAW", raw_all[:1000])
    except Exception as exc:  # noqa: BLE001
        print(
            "chat ERROR",
            type(exc).__name__,
            str(exc)[:300],
            "after",
            round(time.time() - t0, 2),
        )


def main() -> int:
    base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8770"
    cmd = sys.argv[2] if len(sys.argv) > 2 else "health"
    if cmd == "health":
        cmd_health(base)
    elif cmd == "suggestions":
        cmd_suggestions(base)
    elif cmd == "chat":
        cmd_chat(
            base,
            sys.argv[3] if len(sys.argv) > 3 else "How many plays do I have in total?",
        )
    elif cmd == "get":
        st, raw, dt = req(base, sys.argv[3], timeout=60)
        print("get", sys.argv[3], st, dt, "s")
        print(raw[:1800])
    else:
        print("usage: qa_live.py BASE health|suggestions|get PATH|chat [question]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
