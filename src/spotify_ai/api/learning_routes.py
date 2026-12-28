"""Active Hindsight directives, signal toggles & learning narrative (v6 P3.4)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.db.session import get_db
from spotify_ai.services import learning_service

router = APIRouter(prefix="/api/learning", tags=["learning"])


class DirectiveCreate(BaseModel):
    directive: str = Field(..., min_length=2, max_length=500)
    enabled: bool = True


class DirectiveUpdate(BaseModel):
    directive: str | None = Field(default=None, min_length=2, max_length=500)
    enabled: bool | None = None


class SignalUpdate(BaseModel):
    plays: bool | None = None
    skips: bool | None = None
    repeats: bool | None = None
    likes: bool | None = None
    prompt_feedback: bool | None = None


@router.get("/directives", summary="List editable learning Directives")
async def list_directives(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    try:
        return {"directives": await learning_service.list_directives(db)}
    except Exception:  # noqa: BLE001
        return {"directives": []}


@router.post("/directives", summary="Create a learning Directive")
async def create_directive(
    body: DirectiveCreate, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    try:
        row = await learning_service.create_directive(
            db, body.directive, enabled=body.enabled
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"ok": True, "directive": row}


@router.patch("/directives/{directive_id}", summary="Update a learning Directive")
async def update_directive(
    directive_id: int, body: DirectiveUpdate, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    row = await learning_service.update_directive(
        db, directive_id, directive=body.directive, enabled=body.enabled
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Directive not found")
    return {"ok": True, "directive": row}


@router.delete("/directives/{directive_id}", summary="Delete a learning Directive")
async def delete_directive(
    directive_id: int, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    deleted = await learning_service.delete_directive(db, directive_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Directive not found")
    return {"ok": True, "deleted": directive_id}


@router.get("/signals", summary="Get learning signal-source toggles")
async def get_signals(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    try:
        return {"signals": await learning_service.get_signal_settings(db)}
    except Exception:  # noqa: BLE001
        return {"signals": dict(learning_service.DEFAULT_SIGNALS)}


@router.put("/signals", summary="Update learning signal-source toggles")
async def put_signals(
    body: SignalUpdate, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    values = {k: v for k, v in body.model_dump().items() if v is not None}
    return {"signals": await learning_service.set_signal_settings(db, values)}


@router.get("/narrative", summary="What SpotRecap learned, with honest provenance")
async def narrative(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    try:
        return await learning_service.learning_narrative(db)
    except Exception:  # noqa: BLE001
        return {
            "total": 0,
            "items": [],
            "provenance": "Local Memory (pgvector)",
            "narrative": "Learning memory is unavailable while the database cannot be read.",
        }


@router.get("/summary", summary="Compact summary of recent learned memories for Chat")
async def summary(
    limit: int = 4,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    try:
        clamped = max(1, min(limit, 20))
        return await learning_service.learning_narrative(db, limit=clamped)
    except Exception:  # noqa: BLE001
        return {
            "total": 0,
            "items": [],
            "provenance": "Local Memory (pgvector)",
            "narrative": "",
        }
