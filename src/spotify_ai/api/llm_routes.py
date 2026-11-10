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
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from spotify_ai.ai import runtime_llm
from spotify_ai.ai.client import LLMClient
from spotify_ai.config.settings import Settings

router = APIRouter(prefix="/api/system/llm", tags=["llm"])

#: The rails the chat header offers, in display order.
RAIL_PROVIDERS: tuple[str, ...] = ("litellm", "opencode_go", "9router")

#: How long one probe result is reused.  A tooltip that is hovered repeatedly
#: must not fan out three HTTP calls each time, and a rail that just failed
#: should not be hammered.
HEALTH_TTL_SECONDS = 15.0

#: Deployment-level base-URL aliases, checked before the Settings rail.
_BASE_URL_ENV: dict[str, tuple[str, ...]] = {
    "litellm": ("LITELLM_URL",),
    "opencode_go": ("OPENCODE_GO_BASE_URL",),
    "9router": ("NINEROUTER_URL",),
}

_health_cache: dict[str, Any] = {"key": "", "at": 0.0, "payload": None}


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
        count = 0
        try:
            body = response.json()
        except ValueError:
            body = None
        data = body.get("data") if isinstance(body, dict) else None
        if isinstance(data, list):
            count = len(data)
        return {
            "status": "ok",
            "ok": True,
            "http_status": status_code,
            "latency_ms": latency_ms,
            "detail": f"{count} models",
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


@router.get("", summary="Get the LLM provider registry and current selection")
async def get_runtime_llm(request: Request) -> dict[str, Any]:
    """Return every selectable provider and which one is active."""
    settings = _settings(request)
    selection = runtime_llm.get_selection(settings)
    return {
        "providers": runtime_llm.list_providers(settings),
        "selection": selection.as_public() if selection else None,
        "default": {
            "provider": settings.llm_provider,
            "model": settings.llm_model,
        },
    }


@router.get("/health", summary="Probe the three chat rails and report reachability")
async def rail_health(request: Request) -> dict[str, Any]:
    """Live health for the header's provider chips.

    Each rail is probed once per ``HEALTH_TTL_SECONDS`` and the result is cached
    for that window, so hovering the tooltip is free.  The response carries no
    secret: a key is reported only as ``has_key``.
    """
    settings = _settings(request)
    selection = runtime_llm.get_selection(settings)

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
        payload["cached"] = True
        return payload

    probes = await asyncio.gather(
        *(
            _probe_rail(
                row["base_url"], runtime_llm.provider_key(settings, row["provider"])
            )
            for row in rails
        )
    )
    for row, probe in zip(rails, probes, strict=True):
        row.update(probe)

    payload = {
        "checked_at": datetime.now(UTC).isoformat(),
        "ttl_seconds": HEALTH_TTL_SECONDS,
        "cached": False,
        "selection": selection.as_public() if selection else None,
        "default": {
            "provider": settings.llm_provider,
            "model": settings.llm_model,
        },
        "rails": rails,
    }
    _health_cache.update({"key": cache_key, "at": now, "payload": payload})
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
    """Send a one-token prompt through the selection and report the outcome."""
    settings = _settings(request)
    selection = runtime_llm.get_selection(settings)
    if selection is None:
        raise HTTPException(status_code=400, detail="No runtime selection configured")

    token = runtime_llm.set_override(selection)
    started = time.monotonic()
    try:
        client = LLMClient(settings=settings)
        text = await client.invoke(
            "You are a connectivity probe. Answer with one word.",
            [{"role": "user", "content": "Reply OK."}],
            max_tokens=32,
        )
    except Exception as exc:  # noqa: BLE001 - the point is to report the failure
        return {
            "ok": False,
            "provider": selection.provider,
            "model": selection.model,
            "latency_ms": round((time.monotonic() - started) * 1000, 1),
            "error": f"{type(exc).__name__}: {exc}",
        }
    finally:
        runtime_llm.reset_override(token)

    return {
        "ok": True,
        "provider": client._active_provider or selection.provider,
        "model": client._active_model or selection.model,
        "latency_ms": round((time.monotonic() - started) * 1000, 1),
        "reply": text.strip()[:200],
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
