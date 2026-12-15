"""3-Pronged System Telemetry tracker for DB latency, LLM cost/tokens, and SSE stream health."""

from dataclasses import dataclass
from datetime import datetime, timezone
import logging
import threading
from typing import Any, Dict, List

logger = logging.getLogger(__name__)


@dataclass
class LLMTelemetry:
    total_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    estimated_cost_usd: float = 0.0
    total_latency_ms: float = 0.0


@dataclass
class DatabaseTelemetry:
    total_queries: int = 0
    total_duration_ms: float = 0.0
    slow_queries_count: int = 0


@dataclass
class SSETelemetry:
    active_connections: int = 0
    total_messages_sent: int = 0
    connection_errors: int = 0


class SystemTelemetryTracker:
    """Centralized metrics tracker for system observability."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.llm = LLMTelemetry()
        self.db = DatabaseTelemetry()
        self.sse = SSETelemetry()
        self.recent_events: List[Dict[str, Any]] = []
        # v0.2 · deep usage telemetry: per-model distribution, latency
        # percentiles, fallback frequency, chat turns and auto-saved memories.
        self._llm_latencies_ms: List[float] = []
        self._llm_models: Dict[str, int] = {}
        self.llm_fallback_calls: int = 0
        self.chat_turns: int = 0
        self.memories_saved: int = 0

    def record_llm_call(
        self,
        prompt_tokens: int,
        completion_tokens: int,
        latency_ms: float,
        model: str = "gemini-2.5-flash",
        fallback: bool = False,
    ) -> None:
        """Record an LLM invocation."""
        with self._lock:
            self.llm.total_calls += 1
            self.llm.prompt_tokens += prompt_tokens
            self.llm.completion_tokens += completion_tokens
            self.llm.total_latency_ms += latency_ms
            self._llm_latencies_ms.append(float(latency_ms))
            if len(self._llm_latencies_ms) > 500:
                self._llm_latencies_ms.pop(0)
            label = model or "unknown"
            self._llm_models[label] = self._llm_models.get(label, 0) + 1
            if fallback:
                self.llm_fallback_calls += 1
            # Estimated pricing (~$0.075 per 1M input, $0.30 per 1M output tokens for Flash)
            cost = (prompt_tokens * 0.000000075) + (completion_tokens * 0.00000030)
            self.llm.estimated_cost_usd += cost

            self._add_event(
                f"LLM Call ({model}): {prompt_tokens + completion_tokens} tokens in {latency_ms:.0f}ms (${cost:.6f})"
            )

    def record_llm_fallback(self, model: str = "fallback") -> None:
        """Record that a call fell through to a fallback rail/model."""
        with self._lock:
            self.llm_fallback_calls += 1
            self._add_event(f"LLM fallback used ({model})")

    def record_chat_turn(self, memories: int = 0) -> None:
        """Record one completed chat turn and any memories auto-saved from it."""
        with self._lock:
            self.chat_turns += 1
            if memories > 0:
                self.memories_saved += int(memories)

    @staticmethod
    def _percentile(values: List[float], pct: float) -> float:
        if not values:
            return 0.0
        ordered = sorted(values)
        rank = max(
            0, min(len(ordered) - 1, int(round((pct / 100.0) * (len(ordered) - 1))))
        )
        return round(ordered[rank], 1)

    def record_db_query(self, duration_ms: float, is_slow: bool = False) -> None:
        """Record a database query execution."""
        with self._lock:
            self.db.total_queries += 1
            self.db.total_duration_ms += duration_ms
            if is_slow or duration_ms > 200.0:
                self.db.slow_queries_count += 1
                self._add_event(f"Slow DB Query: {duration_ms:.1f}ms")

    def track_sse_connect(self) -> None:
        with self._lock:
            self.sse.active_connections += 1
            self._add_event("SSE Client Connected")

    def track_sse_disconnect(self) -> None:
        with self._lock:
            self.sse.active_connections = max(0, self.sse.active_connections - 1)
            self._add_event("SSE Client Disconnected")

    def track_sse_message(self) -> None:
        with self._lock:
            self.sse.total_messages_sent += 1

    def _add_event(self, msg: str) -> None:
        self.recent_events.append(
            {
                "timestamp": datetime.now(timezone.utc).strftime("%H:%M:%S"),
                "event": msg,
            }
        )
        if len(self.recent_events) > 20:
            self.recent_events.pop(0)

    def get_summary(self) -> Dict[str, Any]:
        """Return full system observability summary."""
        with self._lock:
            avg_llm_latency = (
                (self.llm.total_latency_ms / self.llm.total_calls)
                if self.llm.total_calls > 0
                else 0.0
            )
            avg_db_latency = (
                (self.db.total_duration_ms / self.db.total_queries)
                if self.db.total_queries > 0
                else 0.0
            )
            return {
                "llm": {
                    "total_calls": self.llm.total_calls,
                    "prompt_tokens": self.llm.prompt_tokens,
                    "completion_tokens": self.llm.completion_tokens,
                    "total_tokens": self.llm.prompt_tokens + self.llm.completion_tokens,
                    "estimated_cost_usd": round(self.llm.estimated_cost_usd, 6),
                    "avg_latency_ms": round(avg_llm_latency, 1),
                    "p50_latency_ms": self._percentile(self._llm_latencies_ms, 50),
                    "p95_latency_ms": self._percentile(self._llm_latencies_ms, 95),
                    "model_distribution": dict(self._llm_models),
                    "fallback_calls": self.llm_fallback_calls,
                    "fallback_rate": round(
                        (self.llm_fallback_calls / self.llm.total_calls) * 100.0
                        if self.llm.total_calls
                        else 0.0,
                        1,
                    ),
                    "chat_turns": self.chat_turns,
                    "memories_saved": self.memories_saved,
                },
                "database": {
                    "total_queries": self.db.total_queries,
                    "avg_duration_ms": round(avg_db_latency, 2),
                    "slow_queries": self.db.slow_queries_count,
                },
                "sse": {
                    "active_connections": self.sse.active_connections,
                    "total_messages_sent": self.sse.total_messages_sent,
                    "connection_errors": self.sse.connection_errors,
                },
                "recent_events": list(self.recent_events),
            }


# Global singleton telemetry instance
global_telemetry = SystemTelemetryTracker()
