#!/usr/bin/env python3
"""Revision-pinned chat latency and memory benchmark (TASK-009).

Local (hermetic) default:
    uv run python scripts/benchmark_chat.py --runs 5 --output audit/task-009/benchmark-local.json

Live / opt-in deployed:
    uv run python scripts/benchmark_chat.py \
        --base-url https://spotrecap.cloud \
        --runs 10 --warmup 2 \
        --expected-provider opencode_go \
        --output audit/task-009/benchmark-live.json
"""

import argparse
import asyncio
import sys
from pathlib import Path

from spotify_ai.services.chat_benchmark import (
    build_hermetic_transport,
    run_benchmark,
    write_report,
)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base-url",
        default=None,
        help="Any running deployment; omit to use the in-process hermetic app.",
    )
    parser.add_argument("--runs", type=int, default=3, help="Measured turns")
    parser.add_argument("--warmup", type=int, default=1, help="Unmeasured turns")
    parser.add_argument(
        "--question",
        default="What are my top tracks this month?",
        help="Question sent to /api/chat/query",
    )
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument(
        "--expected-provider",
        default=None,
        help="Primary provider name; a different reported provider counts as fallback",
    )
    parser.add_argument(
        "--simulated-tool-ms",
        type=float,
        default=20.0,
        help="Hermetic mode only: deterministic delay before the stub answer",
    )
    parser.add_argument("--output", type=Path, default=None, help="JSON report path")
    parser.add_argument(
        "--pretty",
        action="store_true",
        help="Print the full JSON report instead of a compact summary",
    )
    return parser.parse_args(argv)


async def run(args: argparse.Namespace) -> dict:
    if args.base_url:
        return await run_benchmark(
            base_url=args.base_url,
            runs=args.runs,
            warmup=args.warmup,
            question=args.question,
            timeout=args.timeout,
            expected_provider=args.expected_provider,
        )
    transport = build_hermetic_transport(simulated_tool_ms=args.simulated_tool_ms)
    return await run_benchmark(
        base_url="http://benchmark.local",
        transport=transport,
        runs=args.runs,
        warmup=args.warmup,
        question=args.question,
        timeout=args.timeout,
        expected_provider=args.expected_provider,
    )


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    report = asyncio.run(run(args))
    report["mode"] = "live" if args.base_url else "hermetic"
    if not args.base_url:
        report["input"]["simulated_tool_ms"] = args.simulated_tool_ms
    if args.output:
        write_report(report, args.output)
    if args.pretty:
        import json

        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        metrics = report["metrics"]
        print(
            f"mode={report['mode']} revision={report['revision']['short']}"
            f"{'+dirty' if report['revision']['dirty'] else ''} runs={report['runs']}"
        )
        print(f"cold_start_ms={metrics['cold_start_ms']}")
        for key in ("time_to_first_token_ms", "total_turn_ms", "tool_time_ms"):
            summary = metrics[key]
            print(
                f"{key}: p50={summary['p50']} p95={summary['p95']} "
                f"p99={summary['p99']} mean={summary['mean']}"
            )
        print(f"memory_sources={report['memory_sources']}")
        print(f"provider_fallbacks={report['provider_fallbacks']}")
        if args.output:
            print(f"wrote {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
