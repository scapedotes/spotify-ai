"""Unit tests for QueryCache and SystemTelemetryTracker."""

from spotify_ai.analytics.cache import QueryCache
from spotify_ai.analytics.telemetry import SystemTelemetryTracker


def test_query_cache_hit_and_miss():
    cache = QueryCache(default_ttl_seconds=2)
    assert cache.get("key1") is None
    assert cache.misses == 1

    cache.set("key1", {"data": "hello"})
    val = cache.get("key1")
    assert val == {"data": "hello"}
    assert cache.hits == 1

    stats = cache.get_stats()
    assert stats["active_entries"] == 1
    assert stats["hits"] == 1
    assert stats["misses"] == 1
    assert stats["hit_ratio_percent"] == 50.0


def test_query_cache_clear():
    cache = QueryCache()
    cache.set("a", 1)
    cache.set("b", 2)
    assert cache.get_stats()["active_entries"] == 2

    cleared = cache.clear()
    assert cleared == 2
    assert cache.get_stats()["active_entries"] == 0


def test_system_telemetry_tracker():
    telemetry = SystemTelemetryTracker()
    telemetry.record_llm_call(prompt_tokens=100, completion_tokens=50, latency_ms=250.0)
    telemetry.record_db_query(duration_ms=45.0)
    telemetry.track_sse_connect()
    telemetry.track_sse_message()

    summary = telemetry.get_summary()
    assert summary["llm"]["total_calls"] == 1
    assert summary["llm"]["total_tokens"] == 150
    assert summary["llm"]["estimated_cost_usd"] > 0
    assert summary["database"]["total_queries"] == 1
    assert summary["sse"]["active_connections"] == 1
    assert summary["sse"]["total_messages_sent"] == 1

    telemetry.track_sse_disconnect()
    assert telemetry.get_summary()["sse"]["active_connections"] == 0
