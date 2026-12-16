"""Shared rendering primitives for web page routers.

Extracted from ``pages.py`` so extracted page groups (starting with first-run
onboarding) can render through the same Jinja environment, degraded-database
guard, and analytics-service dependency without importing the monolithic pages
module back.
"""

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import Depends, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from jinja2 import Environment, FileSystemLoader
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.analytics.schemas import TotalStats
from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.caching import data_generation
from spotify_ai.config.settings import Settings
from spotify_ai.db.session import get_db
from spotify_ai.services.chat_thread import owner_thread_id
from spotify_ai.services.playback import POLL_INTERVAL_SECONDS
from spotify_ai.web.deep_links import TEMPLATE_GLOBALS

log = logging.getLogger(__name__)

_TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"

# ``jinja2.ext.do`` is required: the chart partials build SVG path strings with
# ``{% do parts.append(...) %}``. Starlette's Jinja2Templates no longer forwards
# Environment options, so the environment is built here and handed over.
_jinja_env = Environment(
    loader=FileSystemLoader(str(_TEMPLATES_DIR)),
    extensions=["jinja2.ext.do"],
    autoescape=True,
)
# E-10 · the Spotify link shapes are built by ``web/deep_links.py`` and handed to
# the environment, so no template spells a scheme or an origin itself.  The bare
# ``Environment`` in ``tests/test_action_row.py`` registers the same dict, which
# is what keeps both render paths on the same markup.
_jinja_env.globals.update(TEMPLATE_GLOBALS)
# F-3 · the now-playing strip's poll interval, stated once.  It is a Jinja
# global rather than a per-render context key because two render paths need it
# (the dashboard's card carries the ``hx-trigger``, and the fragment answers the
# poll) and neither should be able to state a different number.
_jinja_env.globals.setdefault("now_playing_poll", POLL_INTERVAL_SECONDS)
templates = Jinja2Templates(env=_jinja_env)

_settings = Settings()

_EMPTY_TOTAL_STATS = TotalStats(
    total_plays=0,
    total_hours=0.0,
    timespan_years=0.0,
    unique_artists=0,
    unique_tracks=0,
    avg_daily_plays=0.0,
)


def get_service(db: AsyncSession = Depends(get_db)) -> AnalyticsService:
    """FastAPI dependency — the analytics service backing every page."""
    return AnalyticsService(db, data_anchor_date=_settings.effective_data_anchor_date())


ServiceDep = Depends(get_service)


def _db_offline(request: Request) -> bool:
    """Whether the lifespan probe failed to reach the database."""
    return not getattr(request.app.state, "db_available", False)


def _render(
    request: Request,
    template: str,
    context: dict[str, Any] | None = None,
    *,
    status_code: int = 200,
) -> HTMLResponse:
    ctx = dict(context or {})
    ctx.setdefault("db_offline", _db_offline(request))
    # I-10 · every page states when *it* rendered and which data generation it
    # is showing, so a stale number is labelled as one instead of being drawn as
    # if it were live.  ``setdefault`` so a fragment that stamps its own (the
    # stats-bar partial does) keeps that value.
    rendered_at = datetime.now(UTC)
    ctx.setdefault("refreshed_at", rendered_at.isoformat(timespec="seconds"))
    ctx.setdefault("refreshed_display", rendered_at.strftime("%H:%M:%S"))
    ctx.setdefault("data_generation", data_generation())
    # B-7 · the owner's stored choice, when this request read one (the
    # ``_profile_theme`` dependency above).  It is ``setdefault`` on purpose: a
    # route that passes its own ``theme`` (the B-1 component gallery) keeps it,
    # and base.html still lets an explicit ``?theme=`` outrank both.
    stored_theme = getattr(request.state, "profile_theme", None)
    if stored_theme is not None:
        ctx.setdefault("theme", stored_theme)
    # F-1 · the chat sheet is part of the shell, so every page has to say whose
    # thread it opens on — the composer posts it as the session id.  Derived
    # from the owner's identity and not from this request or this process
    # (``services/chat_thread.py``), because a thread has to still be there
    # after the process that started it is gone.  Without a configured session
    # secret it is "default", which is what the page-shaped chat did before
    # this item, so the turns already stored under that id stay reachable.
    ctx.setdefault(
        "chat_thread_id",
        owner_thread_id(
            getattr(request.app.state, "session_settings", None) or _settings
        ),
    )
    # F-2 · and which surface that thread is being asked *about*.  The page
    # decides (``ai/surface_context.py``): a route that has an entity to name
    # passes a ``SurfaceContext``, and every other page leaves this ``None`` and
    # renders no chip -- the sheet never carries a context in from anywhere but
    # the document being rendered.
    ctx.setdefault("chat_context", None)
    return templates.TemplateResponse(request, template, ctx, status_code=status_code)


async def _safe(
    request: Request,
    call: Callable[[], Awaitable[Any]],
    fallback: Any,
    *,
    what: str,
) -> Any:
    """Run an analytics query, falling back to *fallback* on any failure.

    A page must never 500 because one aggregate query timed out or the
    database dropped: it renders with empty data and the degraded banner.

    When the startup probe already failed (``db_available`` is False) the query
    is skipped entirely rather than attempted and caught: there is no point
    holding a request open on a database we know is unreachable.
    """
    if _db_offline(request):
        return fallback
    try:
        return await call()
    except Exception as exc:  # noqa: BLE001
        log.warning("page query %s failed (%s) — rendering empty", what, exc)
        return fallback


async def _discard_failed_read(db: AsyncSession) -> None:
    """End a transaction that a failed statement left aborted.

    Postgres refuses every statement on a connection until it is rolled back
    (``InFailedSqlTransaction``), so a failed read here would otherwise poison the rest of the
    request. Best effort: if the rollback itself fails, the caller still answers.
    """
    try:
        await db.rollback()
    except Exception as exc:  # noqa: BLE001
        log.warning("could not roll back after a failed read: %s", exc)
