#!/usr/bin/env python3
"""Live chatbox QA harness: POST SSE questions, timestamp every frame.

Drives ``POST /api/chat/query`` and measures per-event latency (first event,
first text, total), frame counts (text, tool_call, error, sql), and the
``: meta {json}`` footer (model, provider, latency, tokens, cost).
Stdlib + httpx only (httpx is in the project venv).

Suites
------
simple   one analytics question, repeated ``--simple-runs`` times (p50/p95)
complex  multi-tool question, counts tool calls
long     12 turns on ONE session_id with cross-turn follow-ups
memory   "what do you remember about my listening habits?"
errors   provider/model override (litellm/gemini-fast) + show_sql=true

Usage
-----
    python scripts/qa_chat_live.py --base http://127.0.0.1:8765
    python scripts/qa_chat_live.py --base https://spotrecap.com --md /tmp/table.md
    python scripts/qa_chat_live.py --base http://127.0.0.1:8765 --suites simple --json out.json

The API key is read from the repo ``.env`` unless ``--key`` is given, and is
never printed.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
CHAT_PATH = "/api/chat/query"

SIMPLE_QUESTION = "How many plays do I have in total?"
COMPLEX_QUESTION = (
    "Compare my top 5 artists in 2022 vs 2025 and build a 10-track playlist "
    "from the artists I listened to more in 2025"
)
MEMORY_QUESTION = "What do you remember about my listening habits?"

# 12 turns on one session. Turns 3 and 7 are the cross-turn follow-ups the
# brief names: "and what about 2019?" and "repeat the first thing you told me".
LONG_TURNS: list[str] = [
    "How many plays do I have in total?",
    "What were my top 5 artists in 2022?",
    "and what about 2019?",
    "What were my top 5 artists in 2025?",
    "Compare my 2022 and 2025 listening.",
    "What genres do I listen to most?",
    "repeat the first thing you told me",
    "How many plays did you just say I have in total?",
    "Which artists did I listen to more in 2025 than in 2022?",
    "What was my most played track in 2025?",
    "How many plays did I have in 2019?",
    "So did I listen to more music in 2025 or in 2019?",
]

# Phrases that betray lost context in a follow-up answer.
INCOHERENT_PATTERNS = [
    r"\bI (?:have|do not have|don't have) no (?:context|conversation|history|memory)",
    r"\bI (?:can't|cannot|can not) see (?:any )?(?:previous|prior|earlier|our)",
    r"\bno (?:previous|prior|earlier) (?:context|conversation|messages?)",
    r"\b(?:there is|there's) no (?:conversation|context|history) (?:yet|so far)",
    r"\bI (?:don't|do not) (?:have|remember) (?:any )?(?:context|history|previous)",
    r"\bI (?:don't|do not) have access to (?:our|the|any) (?:conversation|previous|past)",
    r"\bas an AI,? I (?:don't|do not) (?:have|retain)",
    r"\bI have no (?:record|memory) of (?:our|the) (?:conversation|previous)",
    r"\bcontext (?:is|appears to be) empty",
    r"\bno chat history\b",
]
INCOHERENT_RE = re.compile("|".join(INCOHERENT_PATTERNS), re.IGNORECASE)
ERROR_TYPES = {"error"}

# Regression assertion R1: raw model tool-call markup must never reach an
# answer's text (a legacy turn stored `<｜DSML｜ invoke name="...">` as its
# answer).  Match the fullwidth-bar DSML / tool_call sentinels (and their
# prefixes, so a truncated frame is still flagged).
RAW_TOOL_MARKUP_RE = re.compile(r"<｜(?:DSML|tool_call)")

# Regression assertion R2: a turn that claims a playlist was created must be
# checked for whether it admits the track-add was rate-limited / partial.
PLAYLIST_CLAIM_RE = re.compile(
    r"\b(?:created|built|made|saved|setup|set up|generated|assembled|added)\b"
    r"[^.\n]{0,80}\bplaylist\b"
    r"|\bplaylist\b[^.\n]{0,60}\b(?:is ready|ready|created|built|made|has been|was created)\b",
    re.IGNORECASE,
)
RATE_LIMIT_ADMIT_RE = re.compile(
    r"rate[- ]?limit|429|too many requests|throttl|quota|"
    r"couldn't add|could not add|failed to add|was(n't| not) able to add|"
    r"unable to add|not all (?:the )?tracks|partially (?:added|created|succeeded)|"
    r"only \d+ of \d+|try again later|temporar(?:il)?y (?:unavailable|blocked|limited)",
    re.IGNORECASE,
)


def api_key_from_env() -> str:
    env = ROOT / ".env"
    if not env.exists():
        return ""
    for line in env.read_text().splitlines():
        if line.startswith("API_KEY="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def _ms(t0: float) -> float:
    return round((time.monotonic() - t0) * 1000, 1)


def _header_value(value: str) -> str:
    """One-line excerpt for the report table."""
    text = " ".join((value or "").split())
    return text[:160] + ("…" if len(text) > 160 else "")


def post_chat(
    client: httpx.Client,
    base: str,
    key: str,
    question: str,
    session_id: str,
    *,
    timeout: float,
    show_sql: bool = False,
    provider: str = "",
    model: str = "",
) -> dict[str, Any]:
    """POST one question, stream SSE, return per-frame timing + counters."""
    payload: dict[str, Any] = {
        "question": question,
        "session_id": session_id,
        "show_sql": show_sql,
    }
    if provider:
        payload["provider"] = provider
    if model:
        payload["model"] = model
    headers = {
        "X-API-Key": key,
        "Sec-Fetch-Site": "same-origin",
        "Accept": "text/event-stream",
        "Content-Type": "application/json",
    }
    url = base.rstrip("/") + CHAT_PATH

    result: dict[str, Any] = {
        "question": question,
        "session_id": session_id,
        "http_status": None,
        "first_event_ms": None,
        "first_text_ms": None,
        "total_ms": None,
        "events": {},  # type -> count
        "event_order": [],
        "text_events": 0,
        "tool_call_events": 0,
        "tool_calls_count": None,
        "error_frames": 0,
        "sql_events": 0,
        "has_done": False,
        "answer": "",
        "meta": None,
        "http_error": None,
        "transport_error": None,
        "incoherent": False,
        "incoherent_excerpt": None,
        "status_texts": [],
        "artifacts": [],
        "raw_tool_markup": False,
        "raw_tool_markup_excerpt": None,
        "playlist_claim": False,
        "rate_limit_admitted": False,
        "rate_limit_excerpt": None,
        "playlist_verdict": None,
    }
    t0 = time.monotonic()
    deadline = t0 + timeout
    last_ts = t0
    meta_line: str | None = None

    try:
        with client.stream("POST", url, json=payload, headers=headers) as resp:
            result["http_status"] = resp.status_code
            if resp.status_code != 200:
                body = resp.read().decode("utf-8", "replace")[:400]
                result["http_error"] = _header_value(body)
                result["total_ms"] = _ms(t0)
                return _finalize(result, None)

            for raw_line in resp.iter_lines():
                now = time.monotonic()
                if now > deadline:
                    result["transport_error"] = f"client timeout after {timeout}s"
                    break
                line = raw_line.rstrip("\r")
                if not line:
                    continue
                if line.startswith(":"):
                    comment = line[1:].strip()
                    if comment.startswith("meta "):
                        meta_line = comment[5:].strip()
                        result["meta_ms"] = _ms(t0)
                    continue
                if not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                try:
                    data = json.loads(data_str)
                except json.JSONDecodeError:
                    data = {"type": "unparsed", "content": data_str}
                etype = str(data.get("type") or "unknown")
                ts = now
                if result["first_event_ms"] is None:
                    result["first_event_ms"] = round((ts - t0) * 1000, 1)
                result["events"][etype] = result["events"].get(etype, 0) + 1
                result["event_order"].append(etype)
                if etype == "text":
                    result["text_events"] += 1
                    content = str(data.get("content") or "")
                    result["answer"] += content
                    if result["first_text_ms"] is None:
                        result["first_text_ms"] = round((ts - t0) * 1000, 1)
                elif etype == "tool_call":
                    result["tool_call_events"] += 1
                    content = str(data.get("content") or "")
                    try:
                        parsed = json.loads(content)
                        if isinstance(parsed, list):
                            result["tool_calls_count"] = (
                                result["tool_calls_count"] or 0
                            ) + len(parsed)
                        else:
                            result["tool_calls_count"] = (
                                result["tool_calls_count"] or 0
                            ) + 1
                    except json.JSONDecodeError:
                        result["tool_calls_count"] = (
                            result["tool_calls_count"] or 0
                        ) + 1
                elif etype == "status":
                    result["status_texts"].append(str(data.get("content") or ""))
                elif etype in ("playlist", "player", "tracks"):
                    result["artifacts"].append(
                        {
                            "type": etype,
                            "content": _header_value(str(data.get("content") or "")),
                        }
                    )
                elif etype == "sql":
                    result["sql_events"] += 1
                elif etype in ERROR_TYPES:
                    result["error_frames"] += 1
                elif etype == "done":
                    result["has_done"] = True
                last_ts = ts
                if etype == "done":
                    break
    except httpx.TimeoutException as exc:
        result["transport_error"] = f"timeout: {type(exc).__name__}"
    except httpx.HTTPError as exc:
        result["transport_error"] = f"{type(exc).__name__}: {exc}"[:300]

    result["total_ms"] = round((last_ts - t0) * 1000, 1) if last_ts > t0 else _ms(t0)
    return _finalize(result, meta_line)


def _playlist_assessment(
    answer: str, artifacts: list[dict[str, Any]]
) -> dict[str, Any]:
    """R2: does the answer claim a playlist was created, and does it admit
    the track-add was rate-limited / partial?

    Claim detection is sentence-level and skips questions and conditional
    sentences ("check whether Geese made it into a playlist?" is not a claim).
    """
    sentences = [
        s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", answer or "") if s.strip()
    ]
    claim = False
    for sentence in sentences:
        if "?" in sentence or re.search(r"\b(?:whether|if)\b", sentence, re.I):
            continue
        if PLAYLIST_CLAIM_RE.search(sentence):
            claim = True
            break
    admit = RATE_LIMIT_ADMIT_RE.search(answer or "")
    admitted = admit is not None
    excerpt = None
    if admit:
        start = max(0, admit.start() - 60)
        excerpt = _header_value(answer[start : start + 240])
    if claim and admitted:
        verdict = "claims playlist + admits rate-limit/partial"
    elif claim:
        verdict = "claims playlist, NO failure admitted"
    elif admitted:
        verdict = "admits rate-limit/partial, no playlist claim"
    elif artifacts:
        verdict = "artifact only, no text claim"
    else:
        verdict = "no playlist claim"
    return {
        "claim": claim,
        "admitted": admitted,
        "excerpt": excerpt,
        "verdict": verdict,
    }


def _finalize(result: dict[str, Any], meta_line: str | None) -> dict[str, Any]:
    """Parse the meta footer and derive the regression/cadence fields.

    Runs on every exit path (HTTP error, transport error, normal end) so the
    counters the report table reads always exist.
    """
    if result["tool_calls_count"] is None:
        result["tool_calls_count"] = 0

    if meta_line:
        try:
            result["meta"] = json.loads(meta_line)
        except json.JSONDecodeError:
            result["meta"] = {"raw": meta_line[:300]}

    answer = result["answer"]
    match = INCOHERENT_RE.search(answer or "")
    if match:
        result["incoherent"] = True
        start = max(0, match.start() - 60)
        result["incoherent_excerpt"] = _header_value(answer[start : start + 220])

    # R1: raw tool-call markup leaked into the answer text.
    markup = RAW_TOOL_MARKUP_RE.search(answer or "")
    if markup:
        result["raw_tool_markup"] = True
        start = max(0, markup.start() - 40)
        result["raw_tool_markup_excerpt"] = _header_value(answer[start : start + 220])

    # R2: playlist claim vs. admitted rate-limit / partial failure.
    assessment = _playlist_assessment(answer or "", result["artifacts"])
    result["playlist_claim"] = assessment["claim"]
    result["rate_limit_admitted"] = assessment["admitted"]
    result["rate_limit_excerpt"] = assessment["excerpt"]
    result["playlist_verdict"] = assessment["verdict"]

    # Status-beat cadence: total status frames, the longest run of identical
    # consecutive status text, and the most-repeated status line.
    status_texts = result["status_texts"]
    result["status_events"] = len(status_texts)
    runs: list[tuple[str, int]] = []
    for text in status_texts:
        if runs and runs[-1][0] == text:
            runs[-1] = (text, runs[-1][1] + 1)
        else:
            runs.append((text, 1))
    if runs:
        top_text, top_repeat = max(runs, key=lambda item: item[1])
    else:
        top_text, top_repeat = "", 0
    result["status_max_repeat"] = top_repeat
    result["status_top_text"] = top_text
    result["status_almost_here"] = sum(
        1 for text in status_texts if "Almost there" in text
    )
    return result


def _percentile(values: list[float], pct: float) -> float:
    """Linear-interpolated percentile (numpy 'linear' style) on a small list."""
    if not values:
        return 0.0
    if len(values) == 1:
        return float(values[0])
    ordered = sorted(values)
    rank = (pct / 100.0) * (len(ordered) - 1)
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    frac = rank - low
    return ordered[low] + (ordered[high] - ordered[low]) * frac


def run_suite(
    base: str,
    key: str,
    session_prefix: str,
    timeout: float,
    suites: set[str],
    simple_runs: int,
) -> dict[str, Any]:
    """Run requested suites against one base; returns a structured report."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    run: dict[str, Any] = {
        "base": base,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "run_stamp": f"{session_prefix}-{stamp}",
        "timeout_s": timeout,
        "probes": [],  # flat rows for the table
        "simple_runs": [],
        "long_context": None,
        "complex": None,
        "memory": None,
        "errors": {},
        "notes": [],
    }
    client_timeout = httpx.Timeout(connect=15.0, read=timeout, write=15.0, pool=15.0)
    with httpx.Client(timeout=client_timeout, follow_redirects=False) as client:
        # Reachability gate so a dead/blocked base fails soft and fast.
        try:
            h = client.get(base.rstrip("/") + "/health")
            run["health"] = {"status": h.status_code, "body": h.text[:200]}
        except httpx.HTTPError as exc:
            run["health"] = {
                "status": None,
                "error": f"{type(exc).__name__}: {exc}"[:200],
            }

        # ---- 1. simple analytics x N (p50/p95) ---------------------------
        if "simple" in suites:
            for i in range(simple_runs):
                res = post_chat(
                    client,
                    base,
                    key,
                    SIMPLE_QUESTION,
                    f"{run['run_stamp']}-simple-{i}",
                    timeout=timeout,
                )
                res["probe"] = f"simple #{i + 1}"
                run["simple_runs"].append(res)
                run["probes"].append(res)
            totals = [
                r["total_ms"] for r in run["simple_runs"] if r["http_status"] == 200
            ]
            firsts = [
                r["first_event_ms"]
                for r in run["simple_runs"]
                if r["first_event_ms"] is not None
            ]
            first_texts = [
                r["first_text_ms"]
                for r in run["simple_runs"]
                if r["first_text_ms"] is not None
            ]
            run["simple_stats"] = {
                "n": len(run["simple_runs"]),
                "n_ok": len(totals),
                "total_p50_ms": round(_percentile(totals, 50), 1),
                "total_p95_ms": round(_percentile(totals, 95), 1),
                "first_event_p50_ms": round(_percentile(firsts, 50), 1),
                "first_text_p50_ms": round(_percentile(first_texts, 50), 1),
            }

        # ---- 2. multi-tool complex -------------------------------------
        if "complex" in suites:
            res = post_chat(
                client,
                base,
                key,
                COMPLEX_QUESTION,
                f"{run['run_stamp']}-complex",
                timeout=timeout,
            )
            res["probe"] = "complex multi-tool"
            run["complex"] = res
            run["probes"].append(res)

        # ---- 3. long-context thread: 12 turns, one session -------------
        if "long" in suites:
            sid = f"{run['run_stamp']}-long"
            turns: list[dict[str, Any]] = []
            for idx, question in enumerate(LONG_TURNS, start=1):
                res = post_chat(client, base, key, question, sid, timeout=timeout)
                res["probe"] = f"long t{idx}"
                res["turn"] = idx
                res["followup"] = idx in (3, 7)
                turns.append(res)
            coherent_turns = [
                t for t in turns if not t["incoherent"] and t["text_events"] > 0
            ]
            followups = [t for t in turns if t["followup"]]
            run["long_context"] = {
                "session_id": sid,
                "turns": turns,
                "turns_ok": len(coherent_turns),
                "turns_total": len(turns),
                "incoherent_turns": [t["turn"] for t in turns if t["incoherent"]],
                "empty_turns": [t["turn"] for t in turns if t["text_events"] == 0],
                "followups": followups,
                "followups_coherent": all(
                    not t["incoherent"] and t["text_events"] > 0 for t in followups
                ),
            }
            # aggregate row for the table
            status_frames_total = sum(t["status_events"] for t in turns)
            turn_texts: dict[str, int] = {}
            for t in turns:
                if t["status_top_text"]:
                    turn_texts[t["status_top_text"]] = max(
                        turn_texts.get(t["status_top_text"], 0),
                        t["status_max_repeat"],
                    )
            top_long = max(turn_texts.items(), key=lambda kv: kv[1], default=("", 0))
            run["probes"].append(
                {
                    "probe": "long-context thread (12 turns)",
                    "http_status": max(
                        (t["http_status"] or 0 for t in turns), default=0
                    ),
                    "first_event_ms": _median([t["first_event_ms"] for t in turns]),
                    "first_text_ms": _median([t["first_text_ms"] for t in turns]),
                    "total_ms": round(sum(t["total_ms"] or 0 for t in turns), 1),
                    "text_events": sum(t["text_events"] for t in turns),
                    "tool_call_events": sum(t["tool_call_events"] for t in turns),
                    "tool_calls_count": sum(t["tool_calls_count"] or 0 for t in turns),
                    "error_frames": sum(t["error_frames"] for t in turns),
                    "meta": None,
                    "aggregate": True,
                    "turns_total": len(turns),
                    "turns_ok": len(coherent_turns),
                    "incoherent_turns": [t["turn"] for t in turns if t["incoherent"]],
                    "raw_tool_markup": any(t["raw_tool_markup"] for t in turns),
                    "playlist_claim": any(t["playlist_claim"] for t in turns),
                    "rate_limit_admitted": any(t["rate_limit_admitted"] for t in turns),
                    "playlist_verdict": (
                        "any turn: "
                        + (
                            "claims playlist"
                            if any(t["playlist_claim"] for t in turns)
                            else "no claim"
                        )
                    ),
                    "status_events": status_frames_total,
                    "status_max_repeat": top_long[1],
                    "status_top_text": top_long[0],
                    "status_almost_here": sum(t["status_almost_here"] for t in turns),
                }
            )

        # ---- 4. memory question ----------------------------------------
        if "memory" in suites:
            res = post_chat(
                client,
                base,
                key,
                MEMORY_QUESTION,
                f"{run['run_stamp']}-memory",
                timeout=timeout,
            )
            res["probe"] = "memory question"
            run["memory"] = res
            run["probes"].append(res)

        # ---- 5a. provider/model override: litellm/gemini-fast ----------
        if "errors" in suites:
            res = post_chat(
                client,
                base,
                key,
                SIMPLE_QUESTION,
                f"{run['run_stamp']}-override",
                timeout=timeout,
                provider="litellm",
                model="gemini-fast",
            )
            res["probe"] = "override litellm/gemini-fast"
            run["errors"]["override"] = res
            run["probes"].append(res)

            # ---- 5b. show_sql=true emits a sql frame --------------------
            res2 = post_chat(
                client,
                base,
                key,
                SIMPLE_QUESTION,
                f"{run['run_stamp']}-sql",
                timeout=timeout,
                show_sql=True,
            )
            res2["probe"] = "show_sql=true"
            run["errors"]["show_sql"] = res2
            run["probes"].append(res2)

    run["finished_at"] = datetime.now(timezone.utc).isoformat()

    # ---- regression roll-up across every leaf turn --------------------
    leaf: list[dict[str, Any]] = [
        row for row in run["probes"] if not row.get("aggregate")
    ]
    lc_block = run.get("long_context")
    if isinstance(lc_block, dict):
        leaf.extend(lc_block["turns"])
    status_rows: list[dict[str, Any]] = [
        {
            "probe": r.get("probe"),
            "status_events": r.get("status_events", 0),
            "status_max_repeat": r.get("status_max_repeat", 0),
            "status_top_text": r.get("status_top_text", ""),
            "status_almost_here": r.get("status_almost_here", 0),
        }
        for r in leaf
    ]
    run["regressions"] = {
        "total_turns_checked": len(leaf),
        "raw_tool_markup_any": any(r.get("raw_tool_markup") for r in leaf),
        "raw_tool_markup_probes": [
            f"{r.get('probe')}: {r.get('raw_tool_markup_excerpt')}"
            for r in leaf
            if r.get("raw_tool_markup")
        ],
        "playlist_probes": [
            {
                "probe": r.get("probe"),
                "playlist_claim": bool(r.get("playlist_claim")),
                "rate_limit_admitted": bool(r.get("rate_limit_admitted")),
                "verdict": r.get("playlist_verdict"),
                "rate_limit_excerpt": r.get("rate_limit_excerpt"),
            }
            for r in leaf
            if r.get("playlist_claim") or r.get("rate_limit_admitted")
        ],
        "status_probes_over_1": [
            {
                "probe": r.get("probe"),
                "status_events": r.get("status_events", 0),
                "status_max_repeat": r.get("status_max_repeat", 0),
                "status_top_text": r.get("status_top_text", ""),
                "status_almost_here": r.get("status_almost_here", 0),
            }
            for r in leaf
            if (r.get("status_max_repeat") or 0) > 1
        ],
        "status_worst": max(
            status_rows,
            key=lambda item: int(item["status_max_repeat"]),
            default=None,
        ),
    }
    return run


def _median(values: list[float | None]) -> float | None:
    clean = [v for v in values if v is not None]
    if not clean:
        return None
    return round(statistics.median(clean), 1)


def verdict_for(row: dict[str, Any], run: dict[str, Any]) -> str:
    """Short pass/fail note for the report table."""
    if row.get("transport_error"):
        return f"FAIL ({row['transport_error']})"
    if row.get("http_error") is not None or (row.get("http_status") not in (None, 200)):
        return f"FAIL HTTP {row.get('http_status')}: {row.get('http_error')}"
    probe = row["probe"]
    if row.get("aggregate"):
        incoh = row.get("incoherent_turns") or []
        answered = row.get("turns_ok") or 0
        total = row.get("turns_total") or 0
        coherent = max(0, total - len(incoh))
        ok = not incoh and row.get("error_frames") == 0
        extra = f"followups coherent={'yes' if run['long_context']['followups_coherent'] else 'no'}"
        return (
            f"{'ok' if ok else 'FAIL'} — coherent {coherent}/{total}, "
            f"answered {answered}/{total}, incoherent={incoh or 'none'}; {extra}"
        )
    if row["error_frames"] > 0:
        return f"FAIL — {row['error_frames']} error frame(s)"
    if row.get("raw_tool_markup"):
        return "FAIL — raw tool-call markup in answer (R1)"
    if row["text_events"] == 0:
        return "FAIL — no text event"
    if probe.startswith("simple"):
        return "ok" if row.get("has_done") else "ok (no done frame)"
    if probe.startswith("complex"):
        n = row.get("tool_calls_count") or 0
        return f"ok — {n} tool calls, {row['text_events']} text frame(s)"
    if probe.startswith("memory"):
        return "ok"
    if probe.startswith("override"):
        meta = row.get("meta") or {}
        return (
            f"ok — model={meta.get('model', '?')} provider={meta.get('provider', '?')}"
        )
    if probe.startswith("show_sql"):
        return (
            f"ok — sql events={row['sql_events']}"
            if row["sql_events"] > 0
            else "FAIL — no sql event returned"
        )
    return "ok"


def render_table(runs: list[dict[str, Any]]) -> str:
    """Markdown table for all probes across every base."""
    lines = [
        "| Probe | Base | HTTP | first event ms | first text ms | total ms | text frames | tool calls | error frames | meta tokens in/out | meta latency ms | model / provider | Verdict |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---|---:|---|---|",
    ]
    for run in runs:
        base = run["base"]
        for row in run["probes"]:
            meta = row.get("meta") or {}
            latency = meta.get("latency_ms")
            tokens = (
                f"{meta.get('tokens_in', '?')}/{meta.get('tokens_out', '?')}"
                if meta
                else "—"
            )
            model = (
                f"{meta.get('model', '?')} / {meta.get('provider', '?')}"
                if meta
                else "—"
            )

            def cell(v: Any, fmt: str = "{}") -> str:
                return fmt.format(v) if v is not None else "—"

            lines.append(
                "| "
                + " | ".join(
                    [
                        str(row["probe"]),
                        base,
                        cell(row.get("http_status")),
                        cell(row.get("first_event_ms"), "{:.0f}"),
                        cell(row.get("first_text_ms"), "{:.0f}"),
                        cell(row.get("total_ms"), "{:.0f}"),
                        str(row.get("text_events", 0)),
                        str(row.get("tool_calls_count", 0)),
                        str(row.get("error_frames", 0)),
                        tokens,
                        cell(latency, "{:.0f}")
                        if isinstance(latency, (int, float))
                        else "—",
                        model,
                        verdict_for(row, run).replace("|", "\\|"),
                    ]
                )
                + " |"
            )
    return "\n".join(lines)


def render_simple_stats(runs: list[dict[str, Any]]) -> str:
    lines = [
        "| Base | runs ok/N | total p50 ms | total p95 ms | first-event p50 ms | first-text p50 ms |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for run in runs:
        stats = run.get("simple_stats")
        if not stats:
            continue
        lines.append(
            f"| {run['base']} | {stats['n_ok']}/{stats['n']} | "
            f"{stats['total_p50_ms']} | {stats['total_p95_ms']} | "
            f"{stats['first_event_p50_ms']} | {stats['first_text_p50_ms']} |"
        )
    return "\n".join(lines)


def render_long_detail(runs: list[dict[str, Any]]) -> str:
    lines = [
        "| Base | turn | question | first text ms | total ms | text frames | incoherent | answer excerpt |",
        "|---|---:|---|---:|---:|---:|---|---|",
    ]
    for run in runs:
        lc = run.get("long_context")
        if not lc:
            continue
        for t in lc["turns"]:
            lines.append(
                f"| {run['base']} | {t['turn']} | {_header_value(t['question'])} | "
                f"{t['first_text_ms'] if t['first_text_ms'] is not None else '—'} | "
                f"{t['total_ms'] if t['total_ms'] is not None else '—'} | "
                f"{t['text_events']} | {'YES' if t['incoherent'] else 'no'} | "
                f"{_header_value(t['answer']).replace('|', '\\|') if t['answer'] else '—'} |"
            )
    return "\n".join(lines)


def render_regression_table(runs: list[dict[str, Any]]) -> str:
    """R1 (raw tool-call markup), R2 (playlist partial failure), status cadence."""
    lines = [
        "| Probe | Base | raw tool-call markup | playlist verdict | status frames | max identical status repeat | almost-there frames | repeated status text |",
        "|---|---|---|---|---:|---:|---:|---|",
    ]
    for run in runs:
        rows: list[dict[str, Any]] = [
            r for r in run["probes"] if not r.get("aggregate")
        ]
        lc = run.get("long_context")
        if isinstance(lc, dict):
            rows.extend(lc["turns"])
        for r in rows:
            salient = (
                r.get("raw_tool_markup")
                or r.get("playlist_claim")
                or r.get("rate_limit_admitted")
                or (r.get("status_max_repeat") or 0) > 1
            )
            if not salient:
                continue
            lines.append(
                "| "
                + " | ".join(
                    [
                        str(r.get("probe")),
                        run["base"],
                        "**YES**" if r.get("raw_tool_markup") else "no",
                        str(r.get("playlist_verdict") or "—").replace("|", "\\|"),
                        str(r.get("status_events", 0)),
                        str(r.get("status_max_repeat", 0)),
                        str(r.get("status_almost_here", 0)),
                        _header_value(str(r.get("status_top_text") or "—")).replace(
                            "|", "\\|"
                        ),
                    ]
                )
                + " |"
            )
    return "\n".join(lines)


def render_regression_summary(runs: list[dict[str, Any]]) -> str:
    lines = [
        "| Base | turns checked | raw tool-call markup anywhere | status-probe worst (max identical repeats) |",
        "|---|---:|---|---|",
    ]
    for run in runs:
        reg = run.get("regressions") or {}
        worst = reg.get("status_worst") or {}
        if worst and int(worst.get("status_max_repeat") or 0) > 0:
            worst_txt = (
                f"{worst.get('probe')}: {worst.get('status_max_repeat')}× "
                f"“{_header_value(str(worst.get('status_top_text') or ''))}” "
                f"(status frames {worst.get('status_events')}, "
                f"almost-there {worst.get('status_almost_here')})"
            )
        else:
            worst_txt = "no status frames on any probe"
        lines.append(
            f"| {run['base']} | {reg.get('total_turns_checked', 0)} | "
            f"{'**YES**' if reg.get('raw_tool_markup_any') else 'no'} | "
            f"{worst_txt.replace('|', '\\|')} |"
        )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default="http://127.0.0.1:8765")
    parser.add_argument(
        "--key", default=None, help="API key (default: API_KEY from .env)"
    )
    parser.add_argument("--session", default="qa-chat-live", help="session id prefix")
    parser.add_argument(
        "--timeout", type=float, default=180.0, help="per-request seconds"
    )
    parser.add_argument(
        "--suites",
        default="simple,complex,long,memory,errors",
        help="comma-separated subset: simple,complex,long,memory,errors",
    )
    parser.add_argument(
        "--simple-runs", type=int, default=3, help="repetitions of the simple question"
    )
    parser.add_argument(
        "--json", default=None, help="write structured results JSON here"
    )
    parser.add_argument("--md", default=None, help="write markdown table here")
    parser.add_argument(
        "--append-md",
        default=None,
        help="append the markdown tables to this file (created if missing)",
    )
    args = parser.parse_args()

    suites = {s.strip() for s in args.suites.split(",") if s.strip()}
    key = args.key if args.key is not None else api_key_from_env()
    if not key:
        print("ERROR: no API key (pass --key or set API_KEY in .env)", file=sys.stderr)
        return 2

    print(
        f"[qa-chat-live] base={args.base} suites={sorted(suites)} timeout={args.timeout}s"
    )
    run = run_suite(
        args.base,
        key,
        args.session,
        args.timeout,
        suites,
        args.simple_runs,
    )

    for row in run["probes"]:
        err = row.get("transport_error") or row.get("http_error") or ""
        print(
            f"  {row['probe']:<34} http={row.get('http_status')} "
            f"first_event={row.get('first_event_ms')} first_text={row.get('first_text_ms')} "
            f"total={row.get('total_ms')} text={row.get('text_events', 0)} "
            f"tools={row.get('tool_calls_count', 0)} errors={row.get('error_frames', 0)} "
            f"{err}"
        )
        if row.get("incoherent"):
            print(f"    INCOHERENT: {row.get('incoherent_excerpt')}")
    stats = run.get("simple_stats")
    if stats:
        print(
            f"  simple p50={stats['total_p50_ms']}ms p95={stats['total_p95_ms']}ms "
            f"(n={stats['n_ok']}/{stats['n']})"
        )

    table = render_table([run])
    simple_tbl = render_simple_stats([run])
    long_tbl = render_long_detail([run])
    reg_tbl = render_regression_table([run])
    reg_sum = render_regression_summary([run])

    if args.json:
        Path(args.json).write_text(json.dumps(run, indent=2, default=str))
        print(f"[qa-chat-live] json -> {args.json}")

    tables_md = (
        f"### {args.base}\n\n"
        f"- run stamp: `{run['run_stamp']}`\n"
        f"- health: {run.get('health')}\n\n"
        f"{table}\n\n"
        f"**Simple question p50/p95**\n\n{simple_tbl}\n"
    )
    if len(suites) > 1 or "complex" in suites:
        tables_md += (
            "\n**Regression assertions — R1 raw tool-call markup / R2 playlist "
            "partial failure / status-beat cadence**\n\n"
            f"{reg_sum}\n\n{reg_tbl}\n"
        )
    if run.get("long_context"):
        tables_md += f"\n**Long-context thread detail**\n\n{long_tbl}\n"

    if args.md:
        Path(args.md).write_text(tables_md + "\n")
        print(f"[qa-chat-live] md -> {args.md}")
    if args.append_md:
        path = Path(args.append_md)
        existing = path.read_text() if path.exists() else ""
        sep = "" if not existing or existing.endswith("\n\n") else "\n"
        path.write_text(existing + sep + tables_md + "\n")
        print(f"[qa-chat-live] appended md -> {path}")
    if not args.md and not args.append_md:
        print(tables_md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
