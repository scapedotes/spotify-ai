"""Per-rail LLM health circuit breaker for dead-rail auto-skip (Roadmap v5 P4.1).

Prevents every chat turn from paying full timeout or 401/403 penalties against
an unauthenticated or unreachable rail (such as an unconfigured Google/Vertex
rail or offline local gateway):

* **Auth / config failures** (HTTP 401/403, ``UNAUTHENTICATED``,
  ``PERMISSION_DENIED``, missing credentials) immediately open the circuit for
  ``AUTH_COOLDOWN_SECONDS`` (300s).
* **Transient failures** (timeouts, connection errors, 5xx) open the circuit
  for ``TRANSIENT_COOLDOWN_SECONDS`` (60s) after ``FAILURE_THRESHOLD`` (2)
  consecutive failures.
* **Any successful call or healthy probe** immediately closes the circuit.
"""

import time
from dataclasses import dataclass
from typing import Any

AUTH_COOLDOWN_SECONDS = 300.0
TRANSIENT_COOLDOWN_SECONDS = 60.0
FAILURE_THRESHOLD = 2

_AUTH_MARKERS = (
    "401",
    "403",
    "unauthenticated",
    "permission_denied",
    "invalid api key",
    "no vertex credentials",
    "missing api key",
    "unauthorized",
)


@dataclass
class RailState:
    """Mutable health state for one LLM provider rail."""

    rail: str
    failures: int = 0
    reason: str | None = None
    cooldown_until: float = 0.0
    last_failure_at: float = 0.0


def _is_auth_failure(reason: str, status_code: int | None = None) -> bool:
    if status_code in (401, 403):
        return True
    lowered = reason.lower()
    return any(marker in lowered for marker in _AUTH_MARKERS)


class RailCircuitBreaker:
    """TTL-backed circuit breaker tracking dead LLM rails."""

    def __init__(
        self,
        *,
        auth_cooldown_s: float = AUTH_COOLDOWN_SECONDS,
        transient_cooldown_s: float = TRANSIENT_COOLDOWN_SECONDS,
        failure_threshold: int = FAILURE_THRESHOLD,
    ) -> None:
        self._auth_cooldown_s = max(1.0, auth_cooldown_s)
        self._transient_cooldown_s = max(1.0, transient_cooldown_s)
        self._failure_threshold = max(1, failure_threshold)
        self._rails: dict[str, RailState] = {}

    @staticmethod
    def _norm(rail: str) -> str:
        key = (rail or "").strip().lower()
        if key in ("google_vertexai", "google_genai", "gemini"):
            return "google"
        if key == "opencode":
            return "opencode_go"
        return key

    def record_success(self, rail: str) -> None:
        """Close the circuit for *rail* and clear its failure count."""
        key = self._norm(rail)
        if not key:
            return
        self._rails.pop(key, None)

    def record_failure(
        self,
        rail: str,
        reason: str | Exception,
        *,
        status_code: int | None = None,
        now: float | None = None,
    ) -> RailState:
        """Record a failed call or probe for *rail*, opening the circuit if tripped."""
        key = self._norm(rail)
        ts = now if now is not None else time.monotonic()
        msg = str(reason) or type(reason).__name__
        state = self._rails.get(key)
        if state is None:
            state = RailState(rail=key)
            self._rails[key] = state
        state.failures += 1
        state.reason = msg[:200]
        state.last_failure_at = ts

        if _is_auth_failure(msg, status_code=status_code):
            state.cooldown_until = ts + self._auth_cooldown_s
        elif state.failures >= self._failure_threshold:
            state.cooldown_until = ts + self._transient_cooldown_s
        return state

    def cooldown_remaining(self, rail: str, *, now: float | None = None) -> float:
        """Seconds remaining before *rail* should be retried (0.0 when closed)."""
        key = self._norm(rail)
        state = self._rails.get(key)
        if state is None or state.cooldown_until <= 0.0:
            return 0.0
        ts = now if now is not None else time.monotonic()
        rem = state.cooldown_until - ts
        return round(rem, 1) if rem > 0.0 else 0.0

    def is_open(self, rail: str, *, now: float | None = None) -> bool:
        """Return True when *rail* is in cooldown and should be auto-skipped."""
        return self.cooldown_remaining(rail, now=now) > 0.0

    def skip_reason(self, rail: str, *, now: float | None = None) -> str | None:
        """Return the failure reason if *rail* is currently open, else ``None``."""
        if not self.is_open(rail, now=now):
            return None
        state = self._rails.get(self._norm(rail))
        return state.reason if state is not None else None

    def snapshot(self, *, now: float | None = None) -> dict[str, dict[str, Any]]:
        """Return a JSON-serializable summary of all open rails."""
        ts = now if now is not None else time.monotonic()
        out: dict[str, dict[str, Any]] = {}
        for key, state in self._rails.items():
            rem = self.cooldown_remaining(key, now=ts)
            if rem > 0.0:
                out[key] = {
                    "circuit_open": True,
                    "cooldown_remaining_s": rem,
                    "failures": state.failures,
                    "skip_reason": state.reason,
                }
        return out

    def clear(self) -> None:
        """Reset all tracked rail states (used in tests and manual health reset)."""
        self._rails.clear()


global_rail_circuit = RailCircuitBreaker()
