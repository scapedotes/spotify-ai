"""Tests for Roadmap v5 Phase 4 — LLM Dead-Rail Auto-Skip & Turn Telemetry."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

from spotify_ai.ai import runtime_llm
from spotify_ai.ai.client import LLMClient
from spotify_ai.ai.rail_circuit import RailCircuitBreaker, global_rail_circuit
from spotify_ai.config.settings import Settings


def test_rail_circuit_breaker_auth_and_transient_cooldowns() -> None:
    """Auth failures open immediately (300s); transient failures open after 2 consecutive misses (60s)."""
    cb = RailCircuitBreaker(
        auth_cooldown_s=300.0, transient_cooldown_s=60.0, failure_threshold=2
    )

    # Auth / 403 error opens immediately on first failure
    cb.record_failure(
        "google", "HTTP 403 PERMISSION_DENIED", status_code=403, now=100.0
    )
    assert cb.is_open("google", now=105.0) is True
    assert cb.cooldown_remaining("google", now=105.0) == 295.0
    assert "403" in (cb.skip_reason("google", now=105.0) or "")

    # Single transient timeout stays closed until failure_threshold (2)
    cb.record_failure("litellm", "ReadTimeout", now=100.0)
    assert cb.is_open("litellm", now=101.0) is False

    cb.record_failure("litellm", "ReadTimeout", now=102.0)
    assert cb.is_open("litellm", now=103.0) is True
    assert cb.cooldown_remaining("litellm", now=103.0) == 59.0

    # Snapshot exposes open rails
    snap = cb.snapshot(now=105.0)
    assert set(snap.keys()) == {"google", "litellm"}

    # Success closes circuit immediately
    cb.record_success("litellm")
    assert cb.is_open("litellm", now=106.0) is False

    # Cooldown expires naturally
    assert cb.is_open("google", now=401.0) is False


def test_llm_client_auto_skips_dead_primary_rail_and_records_telemetry(
    monkeypatch,
) -> None:
    """When primary rail circuit is open, LLMClient skips it with 0 calls and invokes fallback immediately."""
    monkeypatch.setattr(runtime_llm, "current_selection", lambda _s: None)
    global_rail_circuit.clear()
    try:
        # Simulate /api/system/llm/health probe failing on canonical "google" rail
        global_rail_circuit.record_failure(
            "google", "HTTP 403 UNAUTHENTICATED", status_code=403
        )
        assert global_rail_circuit.is_open("google_vertexai") is True
        settings = Settings(
            llm_provider="google_vertexai",
            llm_fallback_provider="openai_compatible",
            llm_fallback_endpoint="http://127.0.0.1:4000/v1",
            llm_fallback_api_key="test-key",
            llm_fallback_model="deepseek-chat",
        )
        client = LLMClient(settings=settings, rail="chat")
        client._ensure_universal_service = MagicMock(
            side_effect=AssertionError("dead primary rail must not be called")
        )
        client._invoke_fallback_rail = AsyncMock(return_value="fallback-ok")

        result = asyncio.run(
            client.invoke(
                system_prompt="You are helpful.",
                messages=[{"role": "user", "content": "hi"}],
            )
        )
        assert result == "fallback-ok"
        client._invoke_fallback_rail.assert_awaited_once()
        telemetry = client.last_turn_telemetry()
        assert "google_vertexai" in telemetry["skipped_rails"]
        assert telemetry["fallback_reason"] == "skipped_dead_rail:google_vertexai"
    finally:
        global_rail_circuit.clear()
