"""First-run onboarding page and helpers (B-9).

Extracted from ``pages.py`` as one cohesive page group; the routes keep their
URLs and response behavior and are included into the pages router with the
shared profile-theme dependency.
"""

import logging
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.db.models import (
    ConversationMemory,
    ListeningHistory,
    SyncState,
    TasteProfile,
)
from spotify_ai.db.session import get_db
from spotify_ai.web.rendering import (
    _EMPTY_TOTAL_STATS,
    ServiceDep,
    _db_offline,
    _discard_failed_read,
    _render,
    _safe,
)

log = logging.getLogger(__name__)

router = APIRouter(tags=["onboarding"])

#: ``sync_state.source`` under which the first-run dismissal is recorded.
#:
#: The dismissal is *server state*, not a cookie: a phone that has never opened
#: the app must not be greeted by it either, and a redeploy must not bring it
#: back.  ``sync_state`` is the app's existing server-side flag store — a
#: ``source`` primary key plus a JSONB ``details`` payload — so the flag costs
#: no migration and no new table (models and migrations are owned elsewhere);
#: the row is bookkeeping, exactly like the ingest cursors sharing the table.
_ONBOARDING_SOURCE = "onboarding"

#: Genre window used when the history has no readable first play (empty or
#: unreachable database).  Otherwise the window is derived from the data.
_FALLBACK_GENRE_WINDOW_DAYS = 3650


async def _onboarding_dismissed(request: Request, db: AsyncSession) -> bool:
    """Whether the owner has already dismissed the first-run screen."""
    if _db_offline(request):
        return False
    try:
        stmt = select(SyncState.details).where(SyncState.source == _ONBOARDING_SOURCE)
        details = (await db.execute(stmt)).scalar_one_or_none()
    except Exception as exc:  # noqa: BLE001
        # A read that FAILS is not a flag that is ABSENT, and the difference is user-visible
        # (KI-026): treating a failure as "first run" redirects a returning owner to a screen they
        # already dismissed. A failure therefore fails OPEN - the dashboard renders, which is what
        # the app did before this gate existed and never contradicts a choice already made. The
        # session is rolled back first, because the failed statement left it refusing every later
        # statement in the same request.
        await _discard_failed_read(db)
        log.warning(
            "onboarding flag unreadable (%s) - rendering the dashboard rather than claiming a "
            "first run (KI-026)",
            exc,
        )
        return True
    return bool(details and details.get("dismissed"))


async def _record_onboarding_dismissed(db: AsyncSession) -> None:
    """Persist the dismissal server-side, idempotently."""
    stmt = pg_insert(SyncState).values(
        source=_ONBOARDING_SOURCE,
        details={"dismissed": True, "dismissed_at": datetime.now(UTC).isoformat()},
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[SyncState.source],
        set_={"details": stmt.excluded.details},
    )
    await db.execute(stmt)
    await db.commit()


async def _onboarding_facts(request: Request, db: AsyncSession) -> dict[str, Any]:
    """The facts only a live query can answer: span, memory size, taste model.

    The play count and the genres come from :class:`AnalyticsService`; there is
    no analytics method for the span, the memory count or the taste-model
    version, so those three are read straight from their tables here — the
    smallest query that answers the question, in the module that renders it.
    """
    facts: dict[str, Any] = {
        "first_play": None,
        "last_play": None,
        "memory_count": None,
        "taste_version": None,
        "taste_confidence": None,
        "taste_computed_at": None,
    }
    if _db_offline(request):
        return facts
    try:
        span = (
            await db.execute(
                select(func.min(ListeningHistory.ts), func.max(ListeningHistory.ts))
            )
        ).one()
        facts["first_play"], facts["last_play"] = span[0], span[1]
        count = (
            await db.execute(select(func.count()).select_from(ConversationMemory))
        ).scalar()
        facts["memory_count"] = int(count or 0)
        profile = (
            await db.execute(
                select(
                    TasteProfile.version,
                    TasteProfile.confidence,
                    TasteProfile.computed_at,
                )
                .order_by(TasteProfile.id.desc())
                .limit(1)
            )
        ).one_or_none()
        if profile is not None:
            facts["taste_version"] = int(profile[0])
            facts["taste_confidence"] = round(float(profile[1]), 3)
            facts["taste_computed_at"] = profile[2]
    except Exception as exc:  # noqa: BLE001
        log.warning("onboarding facts query failed (%s) — rendering what is known", exc)
    return facts


async def _onboarding_context(
    request: Request, service: AnalyticsService, db: AsyncSession
) -> dict[str, Any]:
    """Everything the first-run screen renders, all of it from a live query."""
    stats = await _safe(
        request,
        service.total_stats,
        _EMPTY_TOTAL_STATS,
        what="onboarding_total_stats",
    )
    facts = await _onboarding_facts(request, db)
    first_play = facts["first_play"]
    # Ask for a genre window that actually covers the history: the fixed 30-day
    # default would render a near-empty chart beside a decade of plays.
    window = (
        max((datetime.now(UTC).date() - first_play.date()).days + 1, 30)
        if first_play is not None
        else _FALLBACK_GENRE_WINDOW_DAYS
    )
    genres = await _safe(
        request,
        lambda: service.genre_distribution(period_days=window),
        [],
        what="onboarding_genres",
    )
    return {
        "total_plays": stats.total_plays,
        "total_hours": stats.total_hours,
        "first_play": first_play,
        "last_play": facts["last_play"],
        "memory_count": facts["memory_count"],
        "taste_version": facts["taste_version"],
        "taste_confidence": facts["taste_confidence"],
        "taste_computed_at": facts["taste_computed_at"],
        "top_genres": list(genres)[:5],
        "genre_window_days": window,
    }


@router.get("/onboarding", response_class=HTMLResponse, include_in_schema=False)
async def page_onboarding(
    request: Request,
    service: AnalyticsService = ServiceDep,
    db: AsyncSession = Depends(get_db),
) -> Response:
    """What the app knows about the owner — history span, plays, genres, memory.

    Shown once.  Dismissal is a server-side flag, so once it is set this URL
    stops rendering the screen and simply returns to the dashboard.
    """
    force_show = request.query_params.get("welcome") == "1" or (
        request.query_params.get("preview") == "1"
    )
    if not force_show and await _onboarding_dismissed(request, db):
        return RedirectResponse("/", status_code=303)
    context = await _onboarding_context(request, service, db)
    return _render(request, "onboarding.html", context)


@router.post("/onboarding/dismiss", include_in_schema=False)
async def dismiss_onboarding(db: AsyncSession = Depends(get_db)) -> RedirectResponse:
    """Record the dismissal server-side and return to the dashboard."""
    try:
        await _record_onboarding_dismissed(db)
    except Exception as exc:  # noqa: BLE001
        # The screen must not 500 because the flag could not be written; it
        # simply comes back on the next visit rather than losing the request.
        log.warning("onboarding dismissal could not be persisted (%s)", exc)
    return RedirectResponse("/", status_code=303)
