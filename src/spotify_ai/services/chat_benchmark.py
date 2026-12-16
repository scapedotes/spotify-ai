"""Revision-pinned chat latency and memory benchmarks (TASK-009).

The harness measures one real SSE chat turn at a time and reports percentiles
for the four phases the audit asked for:

* ``cold_start_ms`` — time to the first successful ``GET /health`` response;
* ``time_to_first_token_ms`` — request start to the first ``text`` SSE event;
* ``total_turn_ms`` — request start to the terminal ``done`` event;
* ``tool_time_ms`` — request start to the first ``intent`` event (the time the
  router/tool phase took before an answer existed).

It also records the memory source reported by ``memory_status`` and whether the
provider differed from the expected primary provider (fallback).  Every report
is pinned to the current git revision (commit and dirty flag) so two runs from
different checkouts cannot be confused.

Live mode talks to any running deployment::

    uv run python scripts/benchmark_chat.py --base-url https://spotrecap.cloud

Local mode (default) runs the real FastAPI chat route in-process against a
deterministic stub router so the harness itself is repeatable without network,
database, or LLM credentials.
"""

from __future__ import annotations

import asyncio
import json
import math
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, AsyncIterable

import httpx

from spotify_ai.ai.handlers import HandlerResult, Intent, IntentResult
from spotify_ai.config.settings import Settings


def git_revision(repo_root: Path | None = None) -> dict[str, Any]:
    """Return the current commit, short SHA, branch and dirty flag."""
    root = repo_root or Path(__file__).resolve().parents[3]

    def _git(*args: str) -> str:
        try:
            return subprocess.check_output(
                ["git", *args],
                cwd=str(root),
                stderr=subprocess.DEVNULL,
                text=True,
            ).strip()
        except Exception:  # noqa: BLE001 — revision pinning must not break runs
            return ""

    commit = _git("rev-parse", "HEAD")
    branch = _git("rev-parse", "--abbrev-ref", "HEAD")
    status = _git("status", "--porcelain")
    return {
        "commit": commit or "unknown",
        "short": commit[:7] if commit else "unknown",
        "branch": branch or "unknown",
        "dirty": bool(status),
    }


def percentile(values: list[float], pct: float) -> float | None:
    """Nearest-rank percentile with linear interpolation, rounded to 2 dp."""
    if not values:
        return None
    ordered = sorted(float(v) for v in values)
    if len(ordered) == 1:
        return round(ordered[0], 2)
    rank = (pct / 100.0) * (len(ordered) - 1)
    lower = math.floor(rank)
    upper = math.ceil(rank)
    if lower == upper:
        return round(ordered[lower], 2)
    weight = rank - lower
    return round(ordered[lower] * (1 - weight) + ordered[upper] * weight, 2)


def summarize(values: list[float]) -> dict[str, Any]:
    """Summarize latency samples as count/min/p50/p95/p99/max/mean."""
    clean = [float(v) for v in values if isinstance(v, (int, float))]
    if not clean:
        return {
            "count": 0,
            "min": None,
            "p50": None,
            "p95": None,
            "p99": None,
            "max": None,
            "mean": None,
        }
    return {
        "count": len(clean),
        "min": round(min(clean), 2),
        "p50": percentile(clean, 50),
        "p95": percentile(clean, 95),
        "p99": percentile(clean, 99),
        "max": round(max(clean), 2),
        "mean": round(sum(clean) / len(clean), 2),
    }


def _parse_meta(comment: str) -> dict[str, Any] | None:
    payload = comment.strip()
    if payload.startswith(":"):
        payload = payload.lstrip(":").strip()
    if payload.startswith("meta "):
        payload = payload[len("meta ") :]
    try:
        parsed = json.loads(payload)
    except json.JSONDecodeError, TypeError:
        return None
    return parsed if isinstance(parsed, dict) else None


async def measure_turn(
    lines: AsyncIterable[str],
    *,
    started_at: float,
    expected_provider: str | None = None,
) -> dict[str, Any]:
    """Consume SSE lines from one chat turn and return its measurements."""
    intent_at: float | None = None
    first_text_at: float | None = None
    done_at: float | None = None
    memory_source = "unknown"
    meta: dict[str, Any] = {}
    error: str | None = None
    events: list[str] = []
    async for line in lines:
        if not line:
            continue
        now = time.perf_counter()
        stripped = line.strip()
        if stripped.startswith(":"):
            parsed_meta = _parse_meta(stripped)
            if parsed_meta is not None:
                meta = parsed_meta
            continue
        if not stripped.startswith("data: "):
            continue
        try:
            payload = json.loads(stripped[6:])
        except json.JSONDecodeError:
            continue
        event_type = payload.get("type")
        if not isinstance(event_type, str):
            continue
        events.append(event_type)
        if event_type == "intent" and intent_at is None:
            intent_at = now
        elif event_type == "text" and first_text_at is None and payload.get("content"):
            first_text_at = now
        elif event_type == "done":
            done_at = now
        elif event_type == "error":
            error = str(payload.get("content") or "stream error")
        elif event_type == "memory_status":
            try:
                status_payload = json.loads(payload.get("content") or "{}")
            except json.JSONDecodeError:
                status_payload = {}
            source = status_payload.get("source")
            if isinstance(source, str) and source:
                memory_source = source
        elif event_type == "memory_used":
            if memory_source == "unknown":
                memory_source = "memory_used"

    finished_at = done_at or time.perf_counter()
    provider = meta.get("provider") if isinstance(meta.get("provider"), str) else None
    model = meta.get("model") if isinstance(meta.get("model"), str) else None
    fallback_used = False
    if expected_provider and provider:
        fallback_used = provider.strip().lower() != expected_provider.strip().lower()
    return {
        "time_to_first_token_ms": round((first_text_at - started_at) * 1000, 2)
        if first_text_at is not None
        else None,
        "total_turn_ms": round((finished_at - started_at) * 1000, 2),
        "tool_time_ms": round((intent_at - started_at) * 1000, 2)
        if intent_at is not None
        else None,
        "memory_source": memory_source,
        "provider": provider,
        "model": model,
        "provider_fallback": fallback_used,
        "events": events,
        "usage_source": meta.get("usage_source"),
        "tokens_in": meta.get("tokens_in"),
        "tokens_out": meta.get("tokens_out"),
        "error": error,
    }


async def _measure_health(client: httpx.AsyncClient, base_url: str) -> float | None:
    started = time.perf_counter()
    try:
        response = await client.get(f"{base_url.rstrip('/')}/health", timeout=10.0)
        if response.status_code < 500:
            return round((time.perf_counter() - started) * 1000, 2)
    except httpx.HTTPError:
        return None
    return None


async def run_benchmark(
    *,
    base_url: str = "http://testserver",
    transport: httpx.AsyncBaseTransport | None = None,
    runs: int = 3,
    warmup: int = 1,
    question: str = "What are my top tracks this month?",
    timeout: float = 60.0,
    expected_provider: str | None = None,
    session_id: str = "benchmark",
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Run the benchmark against *base_url* (or an in-process ASGI *transport*)."""
    started_iso = datetime.now(UTC).isoformat(timespec="seconds")
    async with httpx.AsyncClient(
        transport=transport,
        base_url=base_url,
        timeout=httpx.Timeout(timeout),
    ) as client:
        cold_start_ms = await _measure_health(client, base_url)
        # Warm-up turns are excluded from the sample set.
        for _ in range(max(0, warmup)):
            await _one_turn(
                client,
                question=question,
                session_id=session_id,
                expected_provider=expected_provider,
            )
        turns: list[dict[str, Any]] = []
        for _ in range(max(1, runs)):
            result = await _one_turn(
                client,
                question=question,
                session_id=session_id,
                expected_provider=expected_provider,
            )
            turns.append(result)

    ttft = [
        t["time_to_first_token_ms"]
        for t in turns
        if isinstance(t.get("time_to_first_token_ms"), (int, float))
    ]
    total = [
        t["total_turn_ms"]
        for t in turns
        if isinstance(t.get("total_turn_ms"), (int, float))
    ]
    tool = [
        t["tool_time_ms"]
        for t in turns
        if isinstance(t.get("tool_time_ms"), (int, float))
    ]
    sources: dict[str, int] = {}
    for turn in turns:
        source = str(turn.get("memory_source") or "unknown")
        sources[source] = sources.get(source, 0) + 1
    return {
        "generated_at": started_iso,
        "revision": git_revision(repo_root),
        "runs": len(turns),
        "warmup": max(0, warmup),
        "input": {
            "question": question,
            "expected_provider": expected_provider,
            "base_url": base_url if transport is None else "in-process",
        },
        "metrics": {
            "cold_start_ms": cold_start_ms,
            "time_to_first_token_ms": summarize(ttft),
            "total_turn_ms": summarize(total),
            "tool_time_ms": summarize(tool),
        },
        "memory_sources": sources,
        "provider_fallbacks": {
            "turns": len(turns),
            "fallback_used": sum(1 for t in turns if t.get("provider_fallback")),
        },
        "turns": turns,
    }


async def _one_turn(
    client: httpx.AsyncClient,
    *,
    question: str,
    session_id: str,
    expected_provider: str | None,
) -> dict[str, Any]:
    started = time.perf_counter()
    payload = {"question": question, "session_id": session_id}
    async with client.stream("POST", "/api/chat/query", json=payload) as response:
        status_code = response.status_code
        if status_code != 200:
            await response.aread()
            return {
                "time_to_first_token_ms": None,
                "total_turn_ms": round((time.perf_counter() - started) * 1000, 2),
                "tool_time_ms": None,
                "memory_source": "unknown",
                "provider": None,
                "model": None,
                "provider_fallback": False,
                "events": [],
                "usage_source": None,
                "tokens_in": None,
                "tokens_out": None,
                "error": f"HTTP {status_code}",
            }
        result = await measure_turn(
            response.aiter_lines(),
            started_at=started,
            expected_provider=expected_provider,
        )
        result["status_code"] = status_code
        return result


def build_hermetic_transport(*, simulated_tool_ms: float = 20.0) -> httpx.ASGITransport:
    """An in-process ASGI app whose chat route uses a deterministic stub router."""
    from fastapi import FastAPI

    from spotify_ai.ai import routes

    class _Conversation:
        async def get_context_async(self, *args: Any, **kwargs: Any) -> list[Any]:
            return []

        async def add_turn_async(self, *args: Any, **kwargs: Any) -> None:
            return None

    class _Router:
        async def route(self, *args: Any, **kwargs: Any):
            if simulated_tool_ms > 0:
                await asyncio.sleep(simulated_tool_ms / 1000.0)
            return (
                IntentResult(
                    intent=Intent.QUERY_DB,
                    confidence=0.99,
                    params={"question": "benchmark"},
                ),
                HandlerResult(
                    intent=Intent.QUERY_DB,
                    context={"rows": []},
                    sql=None,
                    answer="Benchmark answer.",
                    tool_calls=[{"tool": "benchmark_stub", "params": {}}],
                ),
            )

    class _MemoryInjector:
        async def inject(self, *args: Any, **kwargs: Any) -> list[Any]:
            return []

        def used_memories(self) -> list[Any]:
            return []

        def recall_telemetry(self) -> dict[str, Any]:
            return {
                "source": "postgres_local",
                "fallback_reason": None,
                "bank": None,
            }

    class _MemoryExtractor:
        async def extract(self, *args: Any, **kwargs: Any) -> list[Any]:
            return []

    class _LLM:
        def __init__(self) -> None:
            self.settings = Settings(
                llm_provider="proxy",
                proxy_endpoint="http://127.0.0.1:1/v1/chat/completions",
                proxy_token="benchmark",
                proxy_model="benchmark-stub",
            )
            self._active_provider = "hermetic"
            self._active_model = "benchmark-stub"

    app = FastAPI()

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(routes.router)
    app.state.chat_services = type(
        "BenchmarkServices",
        (),
        {
            "llm": _LLM(),
            "conversation": _Conversation(),
            "router": _Router(),
            "memory_injector": _MemoryInjector(),
            "memory_extractor": _MemoryExtractor(),
        },
    )()
    return httpx.ASGITransport(app=app)


def write_report(report: dict[str, Any], path: Path) -> None:
    """Write the benchmark report as stable, human-readable JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
