"""TASK-009 · revision-pinned chat latency/memory benchmark harness tests."""

import asyncio
import json
from pathlib import Path

from spotify_ai.services.chat_benchmark import (
    build_hermetic_transport,
    git_revision,
    measure_turn,
    percentile,
    run_benchmark,
    summarize,
    write_report,
)


class TestStatistics:
    def test_percentile_linear_interpolation(self) -> None:
        values = [10.0, 20.0, 30.0, 40.0, 50.0]
        assert percentile(values, 50) == 30.0
        assert percentile(values, 95) == 48.0
        assert percentile([7.5], 95) == 7.5
        assert percentile([], 50) is None

    def test_summarize_reports_percentiles(self) -> None:
        summary = summarize([10.0, 20.0, 30.0])
        assert summary["count"] == 3
        assert summary["min"] == 10.0
        assert summary["p50"] == 20.0
        assert summary["max"] == 30.0
        assert summary["mean"] == 20.0
        empty = summarize([])
        assert empty["count"] == 0 and empty["p50"] is None


class TestRevision:
    def test_revision_is_pinned_to_git_commit(self) -> None:
        revision = git_revision()
        assert len(revision["commit"]) == 40 or revision["commit"] == "unknown"
        assert isinstance(revision["dirty"], bool)
        if revision["commit"] != "unknown":
            assert revision["short"] == revision["commit"][:7]


class TestSseMeasurement:
    def test_parser_collects_ttft_tool_time_source_and_fallback(self) -> None:
        meta = {
            "provider": "fallback-provider",
            "model": "fallback-model",
            "usage_source": "provider",
            "tokens_in": 12,
            "tokens_out": 5,
        }

        async def lines():
            yield 'data: {"type": "intent", "content": "query_db"}'
            yield 'data: {"type": "memory_status", "content": "{\\"source\\": \\"hindsight\\"}"}'
            yield 'data: {"type": "text", "content": "Answer."}'
            yield f": meta {json.dumps(meta)}"
            yield 'data: {"type": "done"}'

        async def run():
            import time

            return await measure_turn(
                lines(),
                started_at=time.perf_counter(),
                expected_provider="primary-provider",
            )

        result = asyncio.run(run())
        assert result["memory_source"] == "hindsight"
        assert result["provider"] == "fallback-provider"
        assert result["provider_fallback"] is True
        assert result["time_to_first_token_ms"] is not None
        assert result["total_turn_ms"] is not None
        assert result["tool_time_ms"] is not None
        assert result["error"] is None


class TestHermeticBenchmark:
    def test_report_is_revision_pinned_with_percentiles(self) -> None:
        transport = build_hermetic_transport(simulated_tool_ms=1.0)
        report = asyncio.run(
            run_benchmark(
                base_url="http://benchmark.local",
                transport=transport,
                runs=2,
                warmup=1,
                question="test question",
                session_id="benchmark-test",
            )
        )
        assert report["revision"]["commit"]
        assert report["runs"] == 2
        assert len(report["turns"]) == 2
        for key in (
            "time_to_first_token_ms",
            "total_turn_ms",
            "tool_time_ms",
            "cold_start_ms",
        ):
            assert key in report["metrics"]
        for key in (
            "time_to_first_token_ms",
            "total_turn_ms",
            "tool_time_ms",
        ):
            summary = report["metrics"][key]
            assert summary["count"] == 2
            assert summary["p50"] is not None
            assert summary["p95"] is not None
        assert report["memory_sources"] == {"postgres_local": 2}
        assert report["provider_fallbacks"]["turns"] == 2
        assert all(turn["error"] is None for turn in report["turns"])

    def test_report_serializes_and_writes(self, tmp_path: Path) -> None:
        report = {
            "revision": {"commit": "abc", "short": "abc", "dirty": False},
            "metrics": {"total_turn_ms": summarize([1.0])},
        }
        output = tmp_path / "nested" / "bench.json"
        write_report(report, output)
        loaded = json.loads(output.read_text())
        assert loaded["revision"]["commit"] == "abc"
        assert loaded["metrics"]["total_turn_ms"]["p50"] == 1.0
