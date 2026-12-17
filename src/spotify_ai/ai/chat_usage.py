"""Honest LLM usage normalization for chat telemetry.

Provider wire formats differ (OpenAI uses ``prompt_tokens``/``completion_tokens``,
Anthropic uses ``input_tokens``/``output_tokens``, Bedrock uses camelCase), so
:func:`normalize_provider_usage` maps them to one schema and keeps only what
the provider actually reported.  Missing fields stay ``None``; they are never
filled with zeroes or character-count guesses.

The chat metadata schema produced by :func:`build_chat_meta` is::

    {
        "tokens_in": int | None,
        "tokens_out": int | None,
        "total_tokens": int | None,
        "usage_source": "provider" | "estimated",
        "usage_estimated": bool,
        "usage_complete": bool,       # both tokens_in and tokens_out present
        "cost_usd": float | None,     # only provider usage + configured pricing
        "cost_source": "configured" | "unavailable",
        "pricing_available": bool,
        "model": str,
        "provider": str,
        "latency_ms": float | int | None,
        "memories_saved": int,
        "memory_ids": list[str],
        "context_usage": Any,
    }

Cost is emitted only when both token counts come from the provider *and* a
pricing table was explicitly supplied for that model.  Estimates are labelled
``usage_source="estimated"`` and always leave ``cost_usd`` as ``None``; the
same is true for partial provider usage.

Usage capture is per-turn and context-local: :func:`reset_usage` creates a
fresh capture box, :func:`record_provider_usage` updates it (and the optional
client's ``_last_usage``), and :func:`get_last_usage` reads the latest
provider-reported usage without changing ``LLMClient.invoke()``'s return type.
"""

import math
from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Literal

UsageSource = Literal["provider", "estimated"]

_INPUT_TOKEN_KEYS = (
    "prompt_tokens",
    "input_tokens",
    "inputTokens",
    "promptTokens",
    "prompt_token_count",
    "tokens_in",
)
_OUTPUT_TOKEN_KEYS = (
    "completion_tokens",
    "output_tokens",
    "outputTokens",
    "completionTokens",
    "completion_token_count",
    "candidates_token_count",
    "tokens_out",
)
_TOTAL_TOKEN_KEYS = ("total_tokens", "totalTokens")
_INPUT_RATE_KEYS = (
    "input_usd_per_million",
    "input_per_million",
    "prompt_usd_per_million",
)
_OUTPUT_RATE_KEYS = (
    "output_usd_per_million",
    "output_per_million",
    "completion_usd_per_million",
)


@dataclass(frozen=True)
class TokenPricing:
    """Explicit token pricing in USD per one million tokens."""

    input_usd_per_million: float
    output_usd_per_million: float

    def cost_usd(self, tokens_in: int, tokens_out: int) -> float:
        """Return the exact cost for the given usage under these rates."""
        return round(
            (
                tokens_in * self.input_usd_per_million
                + tokens_out * self.output_usd_per_million
            )
            / 1_000_000,
            6,
        )


@dataclass
class _UsageBox:
    """Mutable per-turn capture box shared with child asyncio tasks."""

    usage: dict[str, Any] | None = None


_LAST_USAGE: ContextVar[_UsageBox | None] = ContextVar(
    "spotify_ai_last_usage", default=None
)


def _as_token(value: Any) -> int | None:
    """Coerce a provider token count to ``int``, or ``None`` when unusable."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        if not math.isfinite(float(value)) or value < 0:
            return None
        return int(value)
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        try:
            parsed = float(stripped)
        except ValueError:
            return None
        if not math.isfinite(parsed) or parsed < 0:
            return None
        return int(parsed)
    return None


def _first_token(mapping: Mapping[str, Any], keys: tuple[str, ...]) -> int | None:
    """Return the first parseable token value among *keys*."""
    for key in keys:
        if key not in mapping:
            continue
        token = _as_token(mapping[key])
        if token is not None:
            return token
    return None


def _first_rate(mapping: Mapping[str, Any], keys: tuple[str, ...]) -> float | None:
    """Return the first finite, non-negative rate among *keys*."""
    for key in keys:
        if key not in mapping:
            continue
        value = mapping[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        rate = float(value)
        if math.isfinite(rate) and rate >= 0:
            return rate
    return None


def _non_empty_text(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value
    return None


def normalize_provider_usage(
    raw_usage: Any,
    *,
    provider: str | None = None,
    model: str | None = None,
) -> dict[str, Any] | None:
    """Normalize provider-reported usage, or return ``None`` when none exists.

    Accepts both raw provider payloads and an already-normalized usage mapping
    (for example the value returned by :func:`get_last_usage`).  Only fields
    present in the payload are populated; the rest remain ``None``.
    """
    if not isinstance(raw_usage, Mapping):
        return None

    tokens_in = _first_token(raw_usage, _INPUT_TOKEN_KEYS)
    tokens_out = _first_token(raw_usage, _OUTPUT_TOKEN_KEYS)
    total_tokens = _first_token(raw_usage, _TOTAL_TOKEN_KEYS)
    if tokens_in is None and tokens_out is None and total_tokens is None:
        return None

    return {
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "total_tokens": total_tokens,
        "usage_source": "provider",
        "usage_estimated": False,
        "usage_complete": tokens_in is not None and tokens_out is not None,
        "provider": _non_empty_text(raw_usage.get("provider"))
        or _non_empty_text(provider),
        "model": _non_empty_text(raw_usage.get("model")) or _non_empty_text(model),
    }


def _coerce_pricing(value: Any) -> TokenPricing | None:
    """Convert an explicit single pricing mapping/object to :class:`TokenPricing`."""
    if isinstance(value, TokenPricing):
        return value
    if not isinstance(value, Mapping):
        return None
    input_rate = _first_rate(value, _INPUT_RATE_KEYS)
    output_rate = _first_rate(value, _OUTPUT_RATE_KEYS)
    if input_rate is None or output_rate is None:
        return None
    return TokenPricing(
        input_usd_per_million=input_rate,
        output_usd_per_million=output_rate,
    )


def resolve_pricing(
    model: str | None,
    pricing: Mapping[str, Any] | TokenPricing | None,
) -> TokenPricing | None:
    """Resolve configured pricing for *model*.

    Accepts a :class:`TokenPricing`, a single rate mapping (applies to any
    model), or a model-name mapping of rate mappings (exact model match only).
    Unconfigured models return ``None`` so no guessed rate is applied.
    """
    direct = _coerce_pricing(pricing)
    if direct is not None:
        return direct
    if isinstance(pricing, Mapping) and model:
        return _coerce_pricing(pricing.get(model))
    return None


def pricing_from_settings(settings: Any) -> Any:
    """Return configured token pricing from a settings-like object, if present.

    The current :class:`Settings` does not define a pricing field, so this
    returns ``None`` by default.  If a future deployment adds ``llm_token_pricing``
    (or another supported attribute), callers can pass this result straight to
    :func:`build_chat_meta`.
    """
    if settings is None:
        return None
    for attr in ("llm_token_pricing", "token_pricing", "model_pricing"):
        value = getattr(settings, attr, None)
        if value:
            return value
    return None


def estimate_tokens(text: Any) -> int:
    """Return a labelled character-based token estimate; empty text yields 0."""
    if not isinstance(text, str) or not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def reset_usage(client: Any = None) -> None:
    """Start a fresh per-turn usage capture box (safe across async tasks)."""
    _LAST_USAGE.set(_UsageBox())
    if client is not None:
        client._last_usage = None


def clear_usage(client: Any = None) -> None:
    """Clear last-call usage while keeping the current turn's capture box."""
    box = _LAST_USAGE.get()
    if box is not None:
        box.usage = None
    if client is not None:
        client._last_usage = None


def record_provider_usage(
    raw_usage: Any,
    *,
    provider: str | None = None,
    model: str | None = None,
    client: Any = None,
) -> dict[str, Any] | None:
    """Capture normalized provider usage for the current turn and *client*."""
    normalized = normalize_provider_usage(raw_usage, provider=provider, model=model)
    if normalized is None:
        return None
    box = _LAST_USAGE.get()
    if box is None:
        box = _UsageBox()
        _LAST_USAGE.set(box)
    box.usage = normalized
    if client is not None:
        client._last_usage = normalized
    return dict(normalized)


def get_last_usage(client: Any = None) -> dict[str, Any] | None:
    """Return the latest provider-reported usage for this turn/client.

    When a per-turn capture box exists, its value is authoritative — including
    ``None``.  Falling back to the shared client attribute while a box exists
    would let a concurrent request's usage leak into a usage-less turn.
    """
    box = _LAST_USAGE.get()
    if box is not None:
        return dict(box.usage) if box.usage is not None else None
    if client is not None:
        cached = getattr(client, "_last_usage", None)
        if isinstance(cached, Mapping):
            return dict(cached)
    return None


def _meta_text(value: Any) -> str:
    if isinstance(value, str) and value:
        return value
    return "unknown"


def _safe_latency_ms(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    return number


def build_chat_meta(
    *,
    question: Any,
    answer: Any,
    model: Any = None,
    provider: Any = None,
    latency_ms: Any = None,
    memories_saved: Any = 0,
    memory_ids: list[str] | None = None,
    context_usage: Any = None,
    provider_usage: Mapping[str, Any] | None = None,
    pricing: Mapping[str, Any] | TokenPricing | None = None,
) -> dict[str, Any]:
    """Build route-compatible chat telemetry metadata with honest usage labels."""
    raw_provider = (
        provider_usage.get("provider") if isinstance(provider_usage, Mapping) else None
    )
    raw_model = (
        provider_usage.get("model") if isinstance(provider_usage, Mapping) else None
    )
    resolved_model = _meta_text(model if model else raw_model)
    resolved_provider = _meta_text(provider if provider else raw_provider)

    normalized = normalize_provider_usage(
        provider_usage, provider=resolved_provider, model=resolved_model
    )
    token_pricing = resolve_pricing(resolved_model, pricing)
    pricing_available = token_pricing is not None

    tokens_in: int | None
    tokens_out: int | None
    total_tokens: int | None
    cost_usd: float | None = None
    cost_source = "unavailable"

    if normalized is not None:
        tokens_in = normalized["tokens_in"]
        tokens_out = normalized["tokens_out"]
        total_tokens = normalized["total_tokens"]
        usage_source: UsageSource = "provider"
        usage_estimated = False
        usage_complete = bool(normalized["usage_complete"])
        if (
            token_pricing is not None
            and tokens_in is not None
            and tokens_out is not None
        ):
            cost_usd = token_pricing.cost_usd(tokens_in, tokens_out)
            cost_source = "configured"
    else:
        tokens_in = estimate_tokens(question)
        tokens_out = estimate_tokens(answer)
        total_tokens = tokens_in + tokens_out
        usage_source = "estimated"
        usage_estimated = True
        usage_complete = True

    try:
        saved_count = max(0, int(memories_saved))
    except TypeError, ValueError:
        saved_count = 0
    ids = [str(item) for item in (memory_ids or []) if item is not None]

    return {
        "model": resolved_model,
        "provider": resolved_provider,
        "latency_ms": _safe_latency_ms(latency_ms),
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "total_tokens": total_tokens,
        "cost_usd": cost_usd,
        "cost_source": cost_source,
        "pricing_available": pricing_available,
        "usage_source": usage_source,
        "usage_estimated": usage_estimated,
        "usage_complete": usage_complete,
        "memories_saved": saved_count,
        "memory_ids": ids,
        "context_usage": context_usage,
    }
