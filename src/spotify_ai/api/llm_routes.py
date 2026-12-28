"""Runtime LLM provider selection endpoints.

The chat UI lets the owner switch the model it talks to without a redeploy:
these routes read the provider registry, persist a choice (and its API key), and
probe the resulting rail with one tiny prompt.

Endpoints:

- ``GET  /api/system/llm``            — registry + current selection (no secrets)
- ``GET  /api/system/llm/health``     — live reachability of the three chat rails
- ``POST /api/system/llm``            — persist provider/model (and optionally a key)
- ``POST /api/system/llm/test``       — send one prompt through the selection
- ``POST /api/system/llm/key/clear``  — forget a stored key
- ``DELETE /api/system/llm``          — fall back to the environment rail

Keys are write-only from the API's point of view: ``has_key`` says whether one
is stored, and the value is never serialised back to the browser.
"""

import asyncio
import os
import time
from collections import deque
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from spotify_ai.ai import runtime_llm
from spotify_ai.ai.client import LLMClient
from spotify_ai.ai.rail_circuit import global_rail_circuit
from spotify_ai.api.session import (
    is_request_authenticated,
    redact_internal_url,
    session_gate_enabled,
)
from spotify_ai.config.settings import Settings

router = APIRouter(prefix="/api/system/llm", tags=["llm"])
models_router = APIRouter(tags=["models"])

#: The rails the chat header offers, in display order.  Every concrete
#: provider in ``runtime_llm.PROVIDERS`` except the free-form ``custom`` rail
#: (which has no default endpoint/model and is configured via Settings).
RAIL_PROVIDERS: tuple[str, ...] = (
    "opencode_go",
    "opencode",
    "agy",
    "google",
    "hermes",
    "litellm",
    "9router",
    "deepseek",
    "vertex_ai",
    "openai",
    "anthropic",
    "xai",
    "openrouter",
)

#: Extra model ids a rail serves that the registry's single ``default_model``
#: does not name.  The picker's search box looks through these, so adding a model
#: a rail gained is one entry here — not a schema change and not a UI change.
#: The registry's ``default_model`` is always included, first.
MODEL_CATALOG: dict[str, tuple[str, ...]] = {
    # v0.2 · the exact installed-Hermes ladder (opencode-go rail): the primary
    # DeepSeek V4.1 Flash, then GLM/MiMo/Kimi/Qwen models on OpenCode Go.
    "opencode_go": (
        "deepseek-v4.1-flash",
        "deepseek-v4-pro",
        "glm-5.3-flash",
        "glm-5.3",
        "glm-5.4",
        "mimo-v2.6-flash",
        "mimo-v2.6-pro",
        "kimi-k3",
        "kimi-k3.1-pro",
        "qwen3.8-max",
        "gemini-4-argon",
    ),
    "opencode": (
        "deepseek-v4.1-flash-free",
        "big-pickle",
        "mimo-v2.6-flash-free",
        "nemotron-3.5-lightning-free",
        "hy4-flash-free",
    ),
    # v0.2 · the LiteLLM gateway's live, working catalogue (verified against
    # /v1/models on the host): Gemini 4/3.x family, the strict shims and the
    # cascade routes, plus the OCG passthroughs.
    "litellm": (
        "gemini-3.8-flash",
        "gemini-4-hydrogen",
        "gemini-4-argon",
        "gemini-4-carbon",
        "gemini-3.8-proxy",
        "gemini-3.7-flash",
        "gemini-3.6-flash",
        "gemini-3.5-flash",
        "gemini-3.1-pro-preview",
        "gemini-3.1-flash-lite",
        "gemini-4-hydrogen-strict",
        "gemini-3.8-strict",
        "gemini-3.7-strict",
        "gemini-3.6-strict",
        "gemini-3.5-strict",
        "gemini-3.5-lite-strict",
        "gemini-3.1-flash-lite-strict",
        "gemini-2.5-flash-strict",
        "gemini-2.5-lite-strict",
        "cascade-4-hydrogen",
        "cascade-3.5-lite",
        "gemini-cascade",
        "Cascade",
        "gemini-lite-cascade",
        "Cascade Lite",
        "gemini-cascade-36",
        "ocg-deepseek-v4.1-flash",
        "ocg-glm-5.3-flash",
    ),
    "9router": (
        "vx/gemini-3.8-flash",
        "litellm/gemini-3.6-strict",
        "litellm/gemini-cascade",
        "ocg/deepseek-v4-flash",
    ),
    "agy": (
        "Gemini 4 Neon (Medium)",
        "Gemini 4 Neon (High)",
        "Gemini 4 Hydrogen (High)",
        "Gemini 4 Hydrogen (Medium)",
        "Gemini 4 Carbon (High)",
        "Claude Sonnet 5.5 (High)",
        "Claude Opus 5.5 (High)",
    ),
    "hermes": (
        "hermes-agent",
        "opencode-go/deepseek-v4.1-flash",
        "opencode-go/glm-5.3-flash",
    ),
    "google": (
        "gemini-3.8-flash",
        "gemini-3.7-flash",
        "gemini-2.5-pro",
        "gemini-2.5-flash",
    ),
    "deepseek": ("deepseek-chat", "deepseek-reasoner"),
    "vertex_ai": ("gemini-2.5-flash",),
    "openai": ("gpt-5-mini", "gpt-5", "gpt-5-nano"),
    "anthropic": ("claude-sonnet-4-5", "claude-opus-4-1", "claude-haiku-4-5"),
    "xai": ("grok-3-mini", "grok-4", "grok-code-fast-1"),
    "openrouter": (
        "google/gemini-2.5-flash-lite",
        "google/gemini-3.5-flash-lite",
        "google/gemini-3.8-flash",
        "deepseek/deepseek-v4.1-flash",
    ),
}

MODEL_DISPLAY_NAMES: dict[str, str] = {
    "deepseek-v4.1-flash": "DeepSeek V4.1 Flash (1M)",
    "glm-5.3-flash": "GLM 5.3 Flash (Hermes fallback)",
    "glm-5.3": "GLM 5.3 (Hermes fallback)",
    "mimo-v2.6-flash": "MiMo v2.6 Flash (Hermes fallback)",
    "gemini-3.8-flash": "Google Gemini 3.8 Flash",
    "gemini-4-hydrogen": "Gemini 4 Hydrogen",
    "hermes/deepseek-v4.1-flash": "Hermes DeepSeek V4.1 Flash",
    "gemini-4-argon": "Gemini 4 Argon",
    "gemini-4-carbon": "Gemini 4 Carbon",
    "gemini-3.8-proxy": "Gemini 3.8 Proxy",
    "gemini-3.7-flash": "Gemini 3.7 Flash",
    "gemini-3.6-flash": "Gemini 3.6 Flash",
    "gemini-3.5-flash": "Gemini 3.5 Flash",
    "gemini-3.1-pro-preview": "Gemini 3.1 Pro Preview",
    "gemini-3.1-flash-lite": "Gemini 3.1 Flash Lite",
    "gemini-3.8-strict": "Gemini 3.8 Strict",
    "gemini-3.7-strict": "Gemini 3.7 Strict",
    "gemini-3.5-strict": "Gemini 3.5 Strict",
    "cascade-4-hydrogen": "Cascade 4 Hydrogen",
    "cascade-3.5-lite": "Cascade 3.5 Lite",
    "ocg-glm-5.3-flash": "OCG GLM 5.3 Flash",
    "vertex-gemini-3.8-flash": "Vertex Gemini 3.8 Flash",
    "gemini-cascade": "Gemini Cascade",
    "gemini-3.6-strict": "Google Gemini 3.6 Strict",
    "gemini-3.5-lite-strict": "Gemini 3.5 Lite Strict",
    "gemini-4-hydrogen-strict": "Gemini 4 Hydrogen Strict",
    "gemini-lite-cascade": "Gemini Lite Cascade",
    "ocg-deepseek-v4.1-flash": "OCG DeepSeek V4.1 Flash",
    "vx/gemini-3.8-flash": "Vertex Gemini 3.8 Flash (9Router)",
    "litellm/gemini-3.6-strict": "LiteLLM Gemini 3.6 Strict (9Router)",
    "litellm/gemini-cascade": "LiteLLM Gemini Cascade (9Router)",
    "ocg/deepseek-v4-flash": "DeepSeek V4 Flash (9Router)",
    "gemini-2.5-flash": "Google Gemini 2.5 Flash",
    "gemini-2.5-pro": "Google Gemini 2.5 Pro",
    "deepseek-chat": "DeepSeek Chat",
    "deepseek-reasoner": "DeepSeek Reasoner",
    "gpt-5-mini": "OpenAI GPT-5 Mini",
    "gpt-5": "OpenAI GPT-5",
    "gpt-5-nano": "OpenAI GPT-5 Nano",
    "claude-sonnet-4-5": "Claude Sonnet 4.5",
    "claude-opus-4-1": "Claude Opus 4.1",
    "claude-haiku-4-5": "Claude Haiku 4.5",
    "grok-3-mini": "Grok 3 Mini",
    "grok-4": "Grok 4",
    "grok-code-fast-1": "Grok Code Fast 1",
    "google/gemini-2.5-flash-lite": "OpenRouter Gemini 2.5 Flash Lite",
    "google/gemini-3.5-flash-lite": "OpenRouter Gemini 3.5 Flash Lite",
    "google/gemini-3.8-flash": "OpenRouter Gemini 3.8 Flash",
    "deepseek/deepseek-v4.1-flash": "OpenRouter DeepSeek V4.1 Flash",
}


def _is_blocked_model(model_id: str) -> bool:
    """Block retired/disallowed Azure or gpt-4.1 model routes."""
    low = (model_id or "").strip().lower()
    return (
        not low
        or low.startswith("gpt-4.1")
        or "/gpt-4.1" in low
        or low.startswith("azure/")
        or low.startswith("az6/")
    )


def _models_for(row: dict[str, Any], discovered: list[str] | None = None) -> list[str]:
    """The model ids the picker offers for one registry row, default first."""
    provider = str(row.get("provider") or "")
    ordered: list[str] = []
    for model in (
        row.get("default_model"),
        *MODEL_CATALOG.get(provider, ()),
        *(discovered or ()),
    ):
        if (
            isinstance(model, str)
            and model
            and not _is_blocked_model(model)
            and model not in ordered
        ):
            ordered.append(model)
    return ordered


#: How long one probe result is reused.  A tooltip that is hovered repeatedly
#: must not fan out three HTTP calls each time, and a rail that just failed
#: should not be hammered.
HEALTH_TTL_SECONDS = 15.0

#: Rolling latency history kept per rail in memory: the last N probe latencies
#: (ms).  ``/health`` reduces this to p50/p95 so the Settings tooltip can show
#: which rail is actually fast instead of only whether it answered.
LATENCY_HISTORY_LIMIT = 20

#: Hard ceiling for ``POST /api/system/llm/test``.  A hung provider must never
#: hold the Settings panel (or an SSE connection) open, so the probe is raced
#: against this timeout and reported as an ``error_kind: timeout`` failure.
TEST_TIMEOUT_SECONDS = 8.0

_rail_latency_history: dict[str, deque[float]] = {}


def _record_latency(provider: str, latency_ms: Any) -> None:
    """Append one probe latency to *provider*'s rolling ring (bounded)."""
    if not provider or latency_ms is None:
        return
    try:
        value = float(latency_ms)
    except TypeError, ValueError:
        return
    if value < 0:
        return
    ring = _rail_latency_history.get(provider)
    if ring is None or ring.maxlen != LATENCY_HISTORY_LIMIT:
        ring = deque(ring or (), maxlen=LATENCY_HISTORY_LIMIT)
        _rail_latency_history[provider] = ring
    ring.append(value)


def _percentile(values: list[float], pct: float) -> float:
    """Linear-interpolated percentile of *values* (empty list → 0.0)."""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 1)
    rank = (len(ordered) - 1) * (pct / 100.0)
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    fraction = rank - low
    return round(ordered[low] + (ordered[high] - ordered[low]) * fraction, 1)


def latency_summary(provider: str) -> dict[str, Any]:
    """p50/p95 latency stats for *provider* from the rolling ring."""
    ring = _rail_latency_history.get(provider)
    samples = list(ring) if ring else []
    return {
        "samples": len(samples),
        "last_ms": round(samples[-1], 1) if samples else None,
        "p50_ms": _percentile(samples, 50.0),
        "p95_ms": _percentile(samples, 95.0),
    }


def _decorate_rails(rails: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Attach fresh latency stats and the recommended flag to rail rows."""
    decorated: list[dict[str, Any]] = []
    for row in rails:
        updated = dict(row)
        provider = str(updated.get("provider") or "")
        updated["latency"] = latency_summary(provider)
        updated["recommended"] = provider == runtime_llm.DEFAULT_PROVIDER
        decorated.append(updated)
    return decorated


#: Deployment-level base-URL aliases, checked before the Settings rail.
_BASE_URL_ENV: dict[str, tuple[str, ...]] = {
    "litellm": ("LITELLM_URL",),
    "opencode_go": ("OPENCODE_GO_BASE_URL",),
    "9router": ("NINEROUTER_URL",),
    "deepseek": ("DEEPSEEK_BASE_URL",),
    "hermes": ("HERMES_URL", "HERMES_BASE_URL"),
    "openrouter": ("OPENROUTER_BASE_URL",),
}

_health_cache: dict[str, Any] = {"key": "", "at": 0.0, "payload": None}

#: The error vocabulary ``POST /test`` reports.  One kind per failure family, so
#: the Settings panel and the chat header can say *what* broke without parsing
#: the provider's own message — and without ever echoing the API key, which some
#: providers quote back inside the error body.
LLM_ERROR_KINDS: tuple[str, ...] = (
    "timeout",
    "auth",
    "unreachable",
    "rate_limit",
    "model_not_found",
    "bad_request",
    "upstream_error",
    "error",
)

#: What to do about each kind, in one sentence.
LLM_ERROR_HINTS: dict[str, str] = {
    "timeout": "The endpoint accepted the connection but never answered — retry, or raise the request timeout.",
    "auth": "The provider rejected the key — store a valid key for this provider in Settings → Model.",
    "unreachable": "The endpoint could not be reached — check the base URL, DNS and the network path.",
    "rate_limit": "The provider rate-limited the probe — wait a minute and test again.",
    "model_not_found": "The provider does not know this model — pick a model its catalog lists.",
    "bad_request": "The provider rejected the request itself — check the model and the rail's base URL.",
    "upstream_error": "The provider returned a server error — this is on their side, not the key.",
    "error": "The probe failed without a status — read the message above.",
}

#: Status → kind, shared by every provider family: the OpenAI SDK, the
#: Anthropic SDK and a bare httpx call all expose a status one of these ways.
_STATUS_KINDS: dict[int, str] = {
    400: "bad_request",
    401: "auth",
    403: "auth",
    404: "model_not_found",
    408: "timeout",
    422: "bad_request",
    429: "rate_limit",
}


def _error_status(exc: BaseException) -> int | None:
    """The HTTP status an SDK exception carries, however that SDK spells it."""
    direct = getattr(exc, "status_code", None)
    if isinstance(direct, int):
        return direct
    response = getattr(exc, "response", None)
    code = getattr(response, "status_code", None)
    if isinstance(code, int):
        return code
    return None


def classify_llm_failure(exc: BaseException) -> str:
    """Map a provider/SDK exception to one of :data:`LLM_ERROR_KINDS`.

    A timeout is recognised by type first (``httpx.TimeoutException``,
    ``asyncio.TimeoutError``, or an SDK class whose name says timeout), then by
    the status the provider answered with, then by the message — the three
    orders that actually occur across the LiteLLM / OpenAI-compatible /
    9router rails.
    """
    if isinstance(exc, (httpx.TimeoutException, asyncio.TimeoutError)):
        return "timeout"
    if isinstance(exc, (httpx.ConnectError, httpx.NetworkError, ConnectionError)):
        return "unreachable"
    name = type(exc).__name__.lower()
    if "timeout" in name:
        return "timeout"
    if "connection" in name:
        return "unreachable"
    status = _error_status(exc)
    if status is not None:
        if status in _STATUS_KINDS:
            return _STATUS_KINDS[status]
        return "upstream_error" if status >= 500 else "bad_request"
    message = str(exc).lower()
    if "timed out" in message or "timeout" in message:
        return "timeout"
    if "401" in message or "unauthorized" in message or "invalid api key" in message:
        return "auth"
    if "429" in message or "rate limit" in message:
        return "rate_limit"
    if "404" in message or "model_not_found" in message or "does not exist" in message:
        return "model_not_found"
    if (
        "connection" in message
        or "unreachable" in message
        or "name resolution" in message
    ):
        return "unreachable"
    return "error"


def redact_secrets(text: str, secrets: list[str | None]) -> str:
    """Replace every known secret value in *text* with ``[redacted]``.

    Providers sometimes quote the submitted key in a 401 body; the test route
    returns an error string to the browser, so the key must not survive the trip.
    """
    cleaned = str(text or "")
    for secret in secrets:
        if isinstance(secret, str) and len(secret) >= 6:
            cleaned = cleaned.replace(secret, "[redacted]")
    return cleaned


def describe_llm_failure(
    exc: BaseException,
    *,
    provider: str,
    model: str,
    base_url: str = "",
    secrets: list[str | None] | None = None,
) -> dict[str, str]:
    """Build the failed-probe payload: a kind, a sentence, the hint and detail.

    ``error`` stays a plain human sentence (the chat header prints it verbatim)
    and is redacted; ``detail`` keeps the exception's own message for a bug
    report; ``error_kind`` is what the UI branches on.
    """
    kind = classify_llm_failure(exc)
    detail = redact_secrets(f"{type(exc).__name__}: {exc}", secrets or [])
    status = _error_status(exc)
    if kind == "timeout":
        error = f"Timed out waiting for {provider} — the endpoint accepted the connection but never answered."
    elif kind == "auth":
        error = (
            f"{provider} rejected the credential"
            + (f" (HTTP {status})" if status else "")
            + " — store a valid key for this provider."
        )
    elif kind == "unreachable":
        where = f" at {base_url}" if base_url else ""
        error = f"Could not reach {provider}{where} — check the base URL and the network path."
    elif kind == "rate_limit":
        error = f"{provider} rate-limited the probe (HTTP 429) — retry in a minute."
    elif kind == "model_not_found":
        error = (
            f"{provider} does not know model {model} — pick a model its catalog lists."
        )
    elif kind == "bad_request":
        error = (
            f"{provider} rejected the request"
            + (f" (HTTP {status})" if status else "")
            + " — check the model and the rail's base URL."
        )
    elif kind == "upstream_error":
        error = (
            f"{provider} returned a server error"
            + (f" (HTTP {status})" if status else "")
            + " — this is on the provider's side."
        )
    else:
        error = detail
    return {
        "ok": "false",
        "error_kind": kind,
        "error": error,
        "hint": LLM_ERROR_HINTS[kind],
        "detail": detail,
    }


async def _invoke_probe(settings: Settings) -> tuple[str, LLMClient]:
    """Run the one-token probe.  A seam: tests replace it with a fake transport."""
    client = LLMClient(settings=settings)
    text = await client.invoke(
        "You are a connectivity probe. Answer with one word.",
        [{"role": "user", "content": "Reply OK."}],
        max_tokens=32,
    )
    return text, client


def _strip_endpoint(url: str) -> str:
    """Drop a trailing ``/chat/completions`` so both spellings probe the same."""
    cleaned = (url or "").strip().rstrip("/")
    for suffix in ("/chat/completions", "/completions", "/chat"):
        if cleaned.endswith(suffix):
            return cleaned[: -len(suffix)]
    return cleaned


def rail_base_url(
    provider: str, settings: Settings, selection: runtime_llm.RuntimeSelection | None
) -> str:
    """Resolve the endpoint a rail is actually reached on.

    Precedence: the active selection (which carries the owner's override) →
    the deployment's env alias → the Settings rail for that provider → the
    registry default.  The tooltip shows this string, so it must be the URL the
    probe used, not the registry's wish.
    """
    if selection is not None and selection.provider == provider and selection.base_url:
        return _strip_endpoint(selection.base_url)
    for name in _BASE_URL_ENV.get(provider, ()):
        value = os.environ.get(name, "").strip()
        if value:
            return _strip_endpoint(value)
    if provider == "litellm" and settings.llm_resolved_base_url:
        return _strip_endpoint(settings.llm_resolved_base_url)
    if provider == "opencode_go" and settings.llm_resolved_fallback_base_url:
        return _strip_endpoint(settings.llm_resolved_fallback_base_url)
    spec = runtime_llm.PROVIDERS.get(provider, {})
    return _strip_endpoint(str(spec.get("default_base_url") or ""))


async def _probe_rail(base_url: str, api_key: str) -> dict[str, Any]:
    """Ask one rail for its model list and classify the outcome.

    ``status`` is the tooltip's vocabulary: ``ok`` (2xx), ``auth`` (reachable but
    the key is missing/rejected), ``unreachable`` (no TCP/TLS answer) or
    ``error`` (any other HTTP answer).  A probe never raises.
    """
    if not base_url or not base_url.startswith(("http://", "https://")):
        return {
            "status": "unreachable",
            "ok": False,
            "http_status": None,
            "latency_ms": 0.0,
            "detail": "no endpoint configured",
        }
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    started = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(2.5)) as client:
            response = await client.get(f"{base_url}/models", headers=headers)
    except (httpx.HTTPError, OSError) as exc:
        return {
            "status": "unreachable",
            "ok": False,
            "http_status": None,
            "latency_ms": round((time.monotonic() - started) * 1000, 1),
            "detail": type(exc).__name__,
        }

    latency_ms = round((time.monotonic() - started) * 1000, 1)
    status_code = response.status_code
    if 200 <= status_code < 300:
        discovered_models: list[str] = []
        try:
            body = response.json()
        except ValueError:
            body = None
        data = body.get("data") if isinstance(body, dict) else None
        if isinstance(data, list):
            for entry in data:
                if isinstance(entry, dict) and entry.get("id"):
                    mid = str(entry["id"]).strip()
                    if (
                        mid
                        and not _is_blocked_model(mid)
                        and mid not in discovered_models
                    ):
                        discovered_models.append(mid)
        return {
            "status": "ok",
            "ok": True,
            "http_status": status_code,
            "latency_ms": latency_ms,
            "detail": f"{len(discovered_models)} models",
            "models": discovered_models,
        }
    if status_code in (401, 403):
        return {
            "status": "auth",
            "ok": False,
            "http_status": status_code,
            "latency_ms": latency_ms,
            "detail": "key missing or rejected",
        }
    return {
        "status": "error",
        "ok": False,
        "http_status": status_code,
        "latency_ms": latency_ms,
        "detail": f"HTTP {status_code}",
    }


async def _probe_agy() -> dict[str, Any]:
    """Probe the local Antigravity CLI (no HTTP endpoint to ask)."""
    from spotify_ai.ai.abstract.agy_cli import resolve_agy_bin

    agy_bin = resolve_agy_bin()
    if not agy_bin:
        return {
            "status": "unreachable",
            "ok": False,
            "http_status": None,
            "latency_ms": 0.0,
            "detail": "agy CLI not installed",
        }
    started = time.monotonic()
    try:
        process = await asyncio.create_subprocess_exec(
            agy_bin,
            "--version",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await asyncio.wait_for(process.communicate(), timeout=15.0)
    except (OSError, asyncio.TimeoutError) as exc:
        return {
            "status": "unreachable",
            "ok": False,
            "http_status": None,
            "latency_ms": round((time.monotonic() - started) * 1000, 1),
            "detail": type(exc).__name__,
        }
    latency_ms = round((time.monotonic() - started) * 1000, 1)
    version = stdout.decode("utf-8", "replace").strip().splitlines()
    if process.returncode != 0:
        return {
            "status": "error",
            "ok": False,
            "http_status": None,
            "latency_ms": latency_ms,
            "detail": f"agy --version exited {process.returncode}",
        }
    label = version[0].strip() if version else "available"
    return {
        "status": "ok",
        "ok": True,
        "http_status": None,
        "latency_ms": latency_ms,
        "detail": f"CLI {label}",
    }


class SelectionRequest(BaseModel):
    """Body for ``POST /api/system/llm``."""

    provider: str = Field(..., min_length=1)
    model: str = Field(..., min_length=1, max_length=255)
    base_url: str = Field("", max_length=2048)
    api_key: str = Field("", max_length=4096)


class ClearKeyRequest(BaseModel):
    """Body for ``POST /api/system/llm/key/clear``."""

    provider: str = Field(..., min_length=1)


def _settings(request: Request) -> Settings:
    """Resolve the settings the app was started with (kept for test injection)."""
    for attribute in ("session_settings", "settings"):
        candidate = getattr(request.app.state, attribute, None)
        if isinstance(candidate, Settings):
            return candidate
    return Settings()


async def _probe_rails_cached(
    settings: Settings,
    selection: runtime_llm.RuntimeSelection | None,
) -> dict[str, dict[str, Any]]:
    """Build or return cached per-provider health & discovered-model records."""
    health = await _compute_health_payload(settings, selection)
    by_provider: dict[str, dict[str, Any]] = {}
    for rail in health.get("rails") or []:
        prov = str(rail.get("provider") or "")
        if prov:
            by_provider[prov] = rail
    return by_provider


@models_router.get("/api/models", summary="List available models across providers")
@router.get("/models", include_in_schema=False)
async def list_available_models(
    request: Request,
    probe: bool = False,
) -> dict[str, Any]:
    """Return available models across LiteLLM, OpenCode Go, 9Router, Google Gemini, and DeepSeek."""
    settings = _settings(request)
    selection = runtime_llm.get_selection(settings)
    providers = list(RAIL_PROVIDERS)
    live_probe = probe or not os.environ.get("PYTEST_CURRENT_TEST")
    probed_by_provider: dict[str, dict[str, Any]] = {}
    if live_probe:
        if probe:
            probed_by_provider = await _probe_rails_cached(settings, selection)
        else:
            # Fast stale-while-revalidate: never block /chat dropdown load for 2s
            # on cold upstream probes; wait up to 150ms for cache/fast probe,
            # else warm the cache in the background and return the catalog now.
            probe_task = asyncio.create_task(_probe_rails_cached(settings, selection))
            try:
                probed_by_provider = await asyncio.wait_for(
                    asyncio.shield(probe_task), timeout=0.15
                )
            except TimeoutError:
                probed_by_provider = {}

    models: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    for provider in providers:
        spec = runtime_llm.PROVIDERS.get(provider, {})
        rail_probe = probed_by_provider.get(provider) or {}
        discovered = (
            rail_probe.get("models")
            if isinstance(rail_probe.get("models"), list)
            else []
        )
        model_ids: list[str] = []
        default_model = spec.get("default_model")
        if default_model and not _is_blocked_model(str(default_model)):
            model_ids.append(str(default_model))
        for mid in (*MODEL_CATALOG.get(provider, ()), *discovered):
            if (
                isinstance(mid, str)
                and mid
                and not _is_blocked_model(mid)
                and mid not in model_ids
            ):
                model_ids.append(mid)
        rail_health_meta = (
            {
                "status": rail_probe.get("status"),
                "ok": bool(rail_probe.get("ok")),
                "latency_ms": rail_probe.get("latency_ms"),
                "detail": rail_probe.get("detail"),
            }
            if rail_probe
            else None
        )
        for mid in model_ids:
            key = (provider, mid)
            if key not in seen:
                seen.add(key)
                name = MODEL_DISPLAY_NAMES.get(mid, mid.replace("-", " ").title())
                entry: dict[str, Any] = {
                    "id": mid,
                    "provider": provider,
                    "name": name,
                }
                if rail_health_meta is not None:
                    entry["health"] = rail_health_meta
                models.append(entry)

    if selection is not None:
        current_selection = {
            "provider": selection.provider,
            "model": selection.model,
        }
    else:
        current_selection = {
            "provider": settings.llm_provider,
            "model": settings.llm_model,
        }

    return {
        "models": models,
        "providers": providers,
        "current_selection": current_selection,
        "rail_health": {
            prov: {
                "status": r.get("status"),
                "ok": bool(r.get("ok")),
                "latency_ms": r.get("latency_ms"),
                "detail": r.get("detail"),
            }
            for prov, r in probed_by_provider.items()
        }
        if probed_by_provider
        else None,
    }


@router.get("", summary="Get the LLM provider registry and current selection")
async def get_runtime_llm(
    request: Request,
    probe: bool = False,
) -> dict[str, Any]:
    """Return every selectable provider and which one is active."""
    settings = _settings(request)
    selection = runtime_llm.get_selection(settings)
    providers = runtime_llm.list_providers(settings)
    live_probe = probe or not os.environ.get("PYTEST_CURRENT_TEST")
    probed_by_provider: dict[str, dict[str, Any]] = {}
    if live_probe:
        if probe:
            probed_by_provider = await _probe_rails_cached(settings, selection)
        else:
            # Fast stale-while-revalidate: never block /chat dropdown load for 2s
            # on cold upstream probes; wait up to 150ms for cache/fast probe,
            # else warm the cache in the background and return the catalog now.
            probe_task = asyncio.create_task(_probe_rails_cached(settings, selection))
            try:
                probed_by_provider = await asyncio.wait_for(
                    asyncio.shield(probe_task), timeout=0.15
                )
            except TimeoutError:
                probed_by_provider = {}
    # S3 · the picker's searchable half: every row carries the model ids it
    # serves, so the browser can offer a model without a second endpoint.
    for row in providers:
        prov = str(row.get("provider") or "")
        rail_probe = probed_by_provider.get(prov) or {}
        discovered = (
            rail_probe.get("models")
            if isinstance(rail_probe.get("models"), list)
            else None
        )
        row["models"] = _models_for(row, discovered)
        if rail_probe:
            row["health"] = {
                "status": rail_probe.get("status"),
                "ok": bool(rail_probe.get("ok")),
                "latency_ms": rail_probe.get("latency_ms"),
                "detail": rail_probe.get("detail"),
            }
    return {
        "providers": providers,
        "selection": selection.as_public() if selection else None,
        "default": {
            "provider": settings.llm_provider,
            "model": settings.llm_model,
        },
    }


async def _compute_health_payload(
    settings: Settings,
    selection: runtime_llm.RuntimeSelection | None,
) -> dict[str, Any]:
    """Probe the configured chat rails with TTL caching."""

    rails: list[dict[str, Any]] = []
    for provider in RAIL_PROVIDERS:
        spec = runtime_llm.PROVIDERS[provider]
        api_key = runtime_llm.provider_key(settings, provider)
        active = selection is not None and selection.provider == provider
        rails.append(
            {
                "provider": provider,
                "label": spec["label"],
                "base_url": rail_base_url(provider, settings, selection),
                "model": (
                    selection.model
                    if active and selection is not None
                    else spec["default_model"]
                ),
                "needs_key": spec["needs_key"],
                "has_key": bool(api_key),
                "active": active,
            }
        )

    cache_key = "|".join(
        f"{row['provider']}:{row['base_url']}:{int(row['has_key'])}" for row in rails
    )
    cache_key += (
        f"|sel:{selection.provider}:{selection.model}"
        if selection is not None
        else "|sel:none"
    )

    now = time.monotonic()
    cached = _health_cache["payload"]
    if (
        isinstance(cached, dict)
        and _health_cache["key"] == cache_key
        and now - float(_health_cache["at"]) < HEALTH_TTL_SECONDS
    ):
        payload = dict(cached)
        # Latency telemetry is kept fresh even when probe results are cached.
        payload["rails"] = _decorate_rails(list(cached.get("rails") or []))
        payload["cached"] = True
        return payload

    probes = await asyncio.gather(
        *(
            _probe_agy()
            if row["provider"] == "agy"
            else _probe_rail(
                row["base_url"], runtime_llm.provider_key(settings, row["provider"])
            )
            for row in rails
        )
    )
    for row, probe in zip(rails, probes, strict=True):
        if (
            row["provider"] in ("google", "vertex_ai")
            and probe.get("status") == "unreachable"
            and probe.get("detail") == "no endpoint configured"
            and not row.get("base_url")
        ):
            # The Google rail is SDK-backed (Vertex AI), not an OpenAI HTTP
            # endpoint, so there is no /models URL to probe.  Report it as
            # usable when local credentials/project are configured instead of
            # permanently claiming "unreachable".
            ready = bool(
                settings.gcp_vertexai_project_id
                or (
                    os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
                    and os.path.exists(
                        os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "")
                    )
                )
                or (
                    os.environ.get("VERTEX_CREDENTIALS_PATH")
                    and os.path.exists(os.environ.get("VERTEX_CREDENTIALS_PATH", ""))
                )
            )
            if ready:
                probe = {
                    "status": "ok",
                    "ok": True,
                    "http_status": None,
                    "latency_ms": 0.0,
                    "detail": "SDK-backed Vertex AI (no HTTP endpoint to probe)",
                }
            else:
                probe = dict(probe)
                probe["detail"] = "no Vertex credentials or project configured"
        row.update(probe)
        provider_key = str(row["provider"])
        _record_latency(provider_key, probe.get("latency_ms"))
        if probe.get("ok"):
            global_rail_circuit.record_success(provider_key)
        elif probe.get("http_status") in (401, 403) or (
            probe.get("detail") == "no Vertex credentials or project configured"
        ):
            global_rail_circuit.record_failure(
                provider_key,
                str(probe.get("detail") or f"HTTP {probe.get('http_status')}"),
                status_code=probe.get("http_status"),
            )
        rem_s = global_rail_circuit.cooldown_remaining(provider_key)
        row["circuit_open"] = rem_s > 0.0
        row["cooldown_remaining_s"] = rem_s
        row["skip_reason"] = global_rail_circuit.skip_reason(provider_key)

    payload = {
        "checked_at": datetime.now(UTC).isoformat(),
        "ttl_seconds": HEALTH_TTL_SECONDS,
        "cached": False,
        "selection": selection.as_public() if selection else None,
        "default": {
            "provider": settings.llm_provider,
            "model": settings.llm_model,
        },
        "recommended": {
            "provider": runtime_llm.DEFAULT_PROVIDER,
            "model": runtime_llm.DEFAULT_MODEL,
        },
        "rails": _decorate_rails(rails),
    }
    _health_cache.update({"key": cache_key, "at": now, "payload": payload})
    return payload


@router.get("/health", summary="Probe the three chat rails and report reachability")
async def rail_health(request: Request) -> dict[str, Any]:
    """Live health for the header's provider chips.

    Each rail is probed once per ``HEALTH_TTL_SECONDS`` and the result is cached
    for that window, so hovering the tooltip is free.  The response carries no
    secret: a key is reported only as ``has_key``.
    """
    settings = _settings(request)
    selection = runtime_llm.get_selection(settings)
    payload = await _compute_health_payload(settings, selection)
    if session_gate_enabled(settings) and not is_request_authenticated(
        request, settings
    ):
        redacted_rails = [
            {
                **rail,
                "base_url": redact_internal_url(
                    str(rail.get("base_url") or ""), authenticated=False
                ),
            }
            for rail in payload.get("rails", [])
        ]
        return {**payload, "rails": redacted_rails}
    return payload


@router.post("", summary="Set the runtime LLM provider/model")
async def set_runtime_llm(body: SelectionRequest, request: Request) -> dict[str, Any]:
    """Persist the provider/model the chat surface should use.

    ``api_key`` is write-only: sending one stores it (mode 0600) and sending an
    empty value leaves any existing key untouched.
    """
    settings = _settings(request)
    try:
        selection = runtime_llm.set_selection(
            settings,
            provider=body.provider,
            model=body.model,
            base_url=body.base_url,
            api_key=body.api_key or None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"selection": selection.as_public()}


@router.post("/test", summary="Probe the selected LLM rail")
async def test_runtime_llm(request: Request) -> dict[str, Any]:
    """Send a one-token prompt through the selection and report the outcome.

    The probe is raced against :data:`TEST_TIMEOUT_SECONDS` and the request is
    cancelled on expiry, so a hung provider fails fast instead of holding the
    Settings panel open.

    The failure shape is the contract: ``error_kind`` names the family
    (``timeout``/``auth``/``unreachable``/``rate_limit``/``model_not_found``/
    ``bad_request``/``upstream_error``/``error``), ``error`` is one redacted
    sentence, and neither field can carry the API key.  Auth is unchanged —
    the session guard is the router's, not this handler's.
    """
    settings = _settings(request)
    selection = runtime_llm.get_selection(settings)
    if selection is None:
        raise HTTPException(status_code=400, detail="No runtime selection configured")

    token = runtime_llm.set_override(selection)
    started = time.monotonic()
    secrets = [
        selection.api_key,
        runtime_llm.provider_key(settings, selection.provider),
        settings.llm_api_key,
    ]
    try:
        text, client = await asyncio.wait_for(
            _invoke_probe(settings), timeout=TEST_TIMEOUT_SECONDS
        )
    except asyncio.TimeoutError:
        elapsed_ms = round((time.monotonic() - started) * 1000, 1)
        _record_latency(selection.provider, elapsed_ms)
        failure = describe_llm_failure(
            asyncio.TimeoutError(
                f"no reply within {TEST_TIMEOUT_SECONDS:.1f}s (hard probe timeout)"
            ),
            provider=selection.provider,
            model=selection.model,
            base_url=rail_base_url(selection.provider, settings, selection),
            secrets=secrets,
        )
        return {
            "ok": False,
            "provider": selection.provider,
            "model": selection.model,
            "latency_ms": elapsed_ms,
            "timeout_seconds": TEST_TIMEOUT_SECONDS,
            "error_kind": failure["error_kind"],
            "error": failure["error"],
            "hint": failure["hint"],
            "detail": failure["detail"],
        }
    except Exception as exc:  # noqa: BLE001 - the point is to report the failure
        elapsed_ms = round((time.monotonic() - started) * 1000, 1)
        _record_latency(selection.provider, elapsed_ms)
        failure = describe_llm_failure(
            exc,
            provider=selection.provider,
            model=selection.model,
            base_url=rail_base_url(selection.provider, settings, selection),
            secrets=secrets,
        )
        return {
            "ok": False,
            "provider": selection.provider,
            "model": selection.model,
            "latency_ms": elapsed_ms,
            "error_kind": failure["error_kind"],
            "error": failure["error"],
            "hint": failure["hint"],
            "detail": failure["detail"],
        }
    finally:
        runtime_llm.reset_override(token)

    elapsed_ms = round((time.monotonic() - started) * 1000, 1)
    _record_latency(selection.provider, elapsed_ms)
    return {
        "ok": True,
        "provider": client._active_provider or selection.provider,
        "model": client._active_model or selection.model,
        "latency_ms": elapsed_ms,
        "reply": redact_secrets(text.strip()[:200], secrets),
    }


@router.post("/key/clear", summary="Forget a stored provider API key")
async def clear_runtime_llm_key(
    body: ClearKeyRequest, request: Request
) -> dict[str, Any]:
    """Remove the stored key for *provider*; other providers are untouched."""
    settings = _settings(request)
    if body.provider not in runtime_llm.PROVIDERS:
        raise HTTPException(status_code=400, detail="Unknown provider")
    runtime_llm.clear_key(settings, body.provider)
    return {"cleared": body.provider}


@router.delete("", summary="Clear the runtime selection")
async def clear_runtime_llm(request: Request) -> dict[str, Any]:
    """Drop the persisted selection so the environment rail applies again."""
    settings = _settings(request)
    runtime_llm.clear_selection(settings)
    return {"selection": None}
