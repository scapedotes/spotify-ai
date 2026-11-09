"""Runtime LLM provider selection endpoints.

The chat UI lets the owner switch the model it talks to without a redeploy:
these routes read the provider registry, persist a choice (and its API key), and
probe the resulting rail with one tiny prompt.

Endpoints:

- ``GET  /api/system/llm``            — registry + current selection (no secrets)
- ``POST /api/system/llm``            — persist provider/model (and optionally a key)
- ``POST /api/system/llm/test``       — send one prompt through the selection
- ``POST /api/system/llm/key/clear``  — forget a stored key
- ``DELETE /api/system/llm``          — fall back to the environment rail

Keys are write-only from the API's point of view: ``has_key`` says whether one
is stored, and the value is never serialised back to the browser.
"""

import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from spotify_ai.ai import runtime_llm
from spotify_ai.ai.client import LLMClient
from spotify_ai.config.settings import Settings

router = APIRouter(prefix="/api/system/llm", tags=["llm"])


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
