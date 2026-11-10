"""Unit and E2E tests for system status endpoints and page route."""

import pytest
from fastapi.testclient import TestClient
from spotify_ai.api.main import create_app


@pytest.fixture
def client():
    app = create_app()
    return TestClient(app)


@pytest.fixture(autouse=True)
def _reset_globals():
    """Reset telemetry and cache before each test."""
    from spotify_ai.analytics.cache import global_query_cache
    from spotify_ai.analytics.telemetry import global_telemetry

    global_query_cache.clear()
    global_query_cache.hits = 0
    global_query_cache.misses = 0

    with global_telemetry._lock:
        global_telemetry.llm.total_calls = 0
        global_telemetry.llm.prompt_tokens = 0
        global_telemetry.llm.completion_tokens = 0
        global_telemetry.llm.estimated_cost_usd = 0.0
        global_telemetry.llm.total_latency_ms = 0.0
        global_telemetry.db.total_queries = 0
        global_telemetry.db.total_duration_ms = 0.0
        global_telemetry.db.slow_queries_count = 0
        global_telemetry.sse.active_connections = 0
        global_telemetry.sse.total_messages_sent = 0
        global_telemetry.sse.connection_errors = 0
        global_telemetry.recent_events.clear()
    yield


def test_get_system_status_page(client):
    """GET /system-status should return 200 HTML with telemetry elements."""
    resp = client.get("/system-status")
    assert resp.status_code == 200
    assert "System Observability" in resp.text
    # The page now uses the app's sentence-case labels (S1 vocabulary).
    assert "Cache hit ratio" in resp.text


def test_get_system_status_api(client):
    """GET /api/system/status should return system telemetry JSON."""
    resp = client.get("/api/system/status")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert "llm_provider" in data
    assert "llm_model" in data
    assert "db_connected" in data
    assert isinstance(data["db_connected"], bool)
    assert "telemetry" in data
    assert "cache" in data

    # Verify telemetry payload has expected structure
    tel = data["telemetry"]
    assert "llm" in tel
    assert "database" in tel
    assert "sse" in tel
    assert "recent_events" in tel
    assert isinstance(tel["llm"]["total_calls"], int)
    assert isinstance(tel["database"]["total_queries"], int)
    assert isinstance(tel["sse"]["active_connections"], int)

    # Verify cache payload has expected structure
    c = data["cache"]
    assert "active_entries" in c
    assert "hits" in c
    assert "misses" in c
    assert "hit_ratio_percent" in c


def test_post_cache_flush_api(client):
    """POST /api/system/cache/flush should clear cache entries."""
    resp = client.post("/api/system/cache/flush")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "success"
    assert "cleared_entries" in data


def test_llm_telemetry_flows_to_status_api(client):
    """Verify that record_llm_call data appears in the /api/system/status response."""
    from spotify_ai.analytics.telemetry import global_telemetry

    global_telemetry.record_llm_call(
        prompt_tokens=200, completion_tokens=100, latency_ms=500.0, model="test-model"
    )
    global_telemetry.record_db_query(duration_ms=42.0)
    global_telemetry.track_sse_connect()
    global_telemetry.track_sse_message()

    resp = client.get("/api/system/status")
    assert resp.status_code == 200
    data = resp.json()

    llm = data["telemetry"]["llm"]
    assert llm["total_calls"] == 1
    assert llm["prompt_tokens"] == 200
    assert llm["completion_tokens"] == 100
    assert llm["total_tokens"] == 300
    assert llm["avg_latency_ms"] == 500.0

    db = data["telemetry"]["database"]
    assert db["total_queries"] == 1
    assert db["avg_duration_ms"] > 0

    sse = data["telemetry"]["sse"]
    assert sse["active_connections"] == 1
    assert sse["total_messages_sent"] == 1

    events = data["telemetry"]["recent_events"]
    assert len(events) > 0

    cache = data["cache"]
    assert cache["hit_ratio_percent"] >= 0
