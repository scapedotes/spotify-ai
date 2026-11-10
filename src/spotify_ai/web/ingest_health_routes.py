"""Ingest-health surfaces (roadmap G-7).

Three server-rendered answers, so the owner sees the rail's state without a
dashboard of their own:

``GET  /ingest-health/banner``    the staleness mark, carried by ``base.html``
                                  on every page (an empty body when nothing is
                                  stale, so it costs nothing when the rail is
                                  healthy);
``GET  /ingest-health/table``     the per-category table — last success, the
                                  interval it runs on, and why a category is
                                  marked — for the System Status page;
``POST /ingest-health/sync-now``  the manual run.  It is safe to press twice:
                                  the second press is a follower that starts no
                                  second run and says so.

The routes live here rather than in ``web/pages.py`` because they are a
self-contained fragment set: they own their templates and their one action, and
nothing in ``pages.py`` needs to know about them beyond the include in
``base.html``.
"""

import logging
import threading
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.db.session import get_db
from spotify_ai.services import ingest_health
from spotify_ai.web import pages

logger = logging.getLogger(__name__)

router = APIRouter(tags=["ingest-health"])

#: The templates the fragments render.  Reusing ``pages``' environment keeps
#: one loader and one autoescape setting for the whole application.
_templates = pages.templates

#: The pages each surface is, so the staleness mark can be scoped to the
#: categories the page in front of the reader actually renders.  A path that is
#: not here marks every stale category — a superset, never a false all-clear.
SURFACE_PATHS: dict[str, str] = {
    "/": "dashboard",
    "/dashboard": "dashboard",
    "/insights": "insights",
    "/explore": "explore",
}


def surface_for(reference: str | None) -> str | None:
    """The surface a URL belongs to, or ``None`` when the page is unmapped.

    HTMX puts the page it is running on in ``HX-Current-URL``; a plain browser
    load carries ``Referer``.  Either is only a hint — an unmapped or absent one
    widens the mark rather than hiding a stale category.
    """
    if not reference:
        return None
    path = urlsplit(reference).path.rstrip("/") or "/"
    return SURFACE_PATHS.get(path)


def get_sync_runner() -> Callable[[], dict[str, Any]]:
    """The work a manual "sync now" performs.

    A dependency, not a call inside the handler, so a test can press the button
    against a stand-in that blocks, counts its invocations and touches no
    database — which is how "double press starts one run" is asserted.
    """
    return ingest_health.execute_manual_sync


def _db_offline(request: Request) -> bool:
    """Whether the startup probe already found the database unreachable."""
    return not getattr(request.app.state, "db_available", False)


def _render(request: Request, template: str, context: dict[str, Any]) -> HTMLResponse:
    """Render a fragment with the same flags a full page gets."""
    ctx: dict[str, Any] = {"db_offline": _db_offline(request)}
    ctx.update(context)
    return _templates.TemplateResponse(request, template, ctx)


async def _health(request: Request, db: AsyncSession) -> list[Any] | None:
    """Assess the rail, or ``None`` when the read cannot answer.

    ``None`` and ``[]`` are deliberately different answers, and B-4 is what made
    that difference matter: ``None`` means ``sync_state`` could not be read — the
    table renders its *error* state and names the database — while ``[]`` means
    it was read and holds no categories, which is the table's *empty* state.  A
    fragment that prints "unavailable, the database cannot be read" for a rail
    that is merely empty would be the opposite of the honesty B-4 asks for.

    An unreadable ``sync_state`` must not be reported as "everything is stale":
    a false stall alarm on every page is worse than no mark at all.  The page's
    own degraded banner already covers the unreachable-database case.
    """
    if _db_offline(request):
        return None
    try:
        return await ingest_health.collect_health(db)
    except Exception as exc:  # noqa: BLE001 — a mark is optional, a 500 is not
        logger.warning("Ingest health read failed: %s", exc)
        return None


async def _table(
    request: Request, db: AsyncSession, outcome: str | None = None
) -> HTMLResponse:
    """Render the per-category table, optionally with the press's outcome."""
    return _render(
        request,
        "partials/_ingest_health_table.html",
        {"health": await _health(request, db), "sync_outcome": outcome},
    )


def _start_sync_thread(
    runner: Callable[[], dict[str, Any]], gate: ingest_health.ManualSyncGate
) -> threading.Thread:
    """Run the sync on a worker thread, releasing the gate whatever happens.

    The request must not wait for a Spotify round-trip: the run is idempotent
    per category, the table below it refreshes on its own, and blocking here
    would let a slow ``playlists`` sync time out the very press that started it.
    """

    def _work() -> None:
        try:
            runner()
        except Exception:  # noqa: BLE001 — the gate is the point of this thread
            logger.exception("Manual ingest sync failed")
        finally:
            gate.release()

    thread = threading.Thread(target=_work, name="manual-ingest-sync", daemon=True)
    thread.start()
    return thread


@router.get(
    "/ingest-health/banner", response_class=HTMLResponse, include_in_schema=False
)
async def ingest_health_banner(
    request: Request, db: AsyncSession = Depends(get_db)
) -> HTMLResponse:
    """The staleness mark: which categories are behind, in one line.

    Scoped to the page that asked for it when the browser tells us which that
    is — a stale ``playlists`` must not warn over a page that shows none — and
    widened to every stale category when it does not.
    """
    health = await _health(request, db)
    surface = surface_for(
        request.headers.get("hx-current-url") or request.headers.get("referer")
    )
    # ``None`` (could not read) and ``[]`` (nothing registered) both mean "no
    # category to warn about", which is what the banner's empty body says.
    known = health or []
    if surface is None:
        stale = ingest_health.stale_sources(known)
    else:
        stale = ingest_health.surface_staleness(known, surface)
    return _render(
        request,
        "partials/_ingest_health_banner.html",
        {"stale": stale, "surface": surface},
    )


@router.get(
    "/ingest-health/pill", response_class=HTMLResponse, include_in_schema=False
)
async def ingest_health_pill(
    request: Request, db: AsyncSession = Depends(get_db)
) -> HTMLResponse:
    """The header's one-line statement of the rail, or of its unreadability.

    Same inputs and same honesty rule as the banner: ``health is None`` means
    the read failed, which the pill names as *unknown* rather than reporting a
    healthy rail it could not see.
    """
    health = await _health(request, db)
    known = health or []
    # Scope the count exactly as the banner does: the header must not claim
    # "7 stale" over a page whose banner names 3.  The pill is fetched from the
    # page it sits on, so HTMX's own ``hx-current-url`` is the surface.
    surface = surface_for(
        request.headers.get("hx-current-url") or request.headers.get("referer")
    )
    stale = (
        ingest_health.stale_sources(known)
        if surface is None
        else ingest_health.surface_staleness(known, surface)
    )
    return _render(
        request,
        "partials/_ingest_health_pill.html",
        {"health": health, "stale": stale, "surface": surface},
    )


@router.get(
    "/ingest-health/table", response_class=HTMLResponse, include_in_schema=False
)
async def ingest_health_table(
    request: Request, db: AsyncSession = Depends(get_db)
) -> HTMLResponse:
    """Last success and interval per category, with the manual run beside it."""
    return await _table(request, db)


@router.post(
    "/ingest-health/sync-now", response_class=HTMLResponse, include_in_schema=False
)
async def ingest_health_sync_now(
    request: Request,
    db: AsyncSession = Depends(get_db),
    runner: Callable[[], dict[str, Any]] = Depends(get_sync_runner),
) -> HTMLResponse:
    """Start one run of every due category.  Pressing it twice starts one.

    The gate is taken *here*, in the request, before the worker thread exists —
    so a second press that arrives while the first run is in flight is decided
    synchronously, not by a race between two threads starting at once.
    """
    gate = ingest_health.manual_sync_gate
    if not gate.acquire():
        return await _table(request, db, outcome="already_running")
    try:
        _start_sync_thread(runner, gate)
    except Exception:  # noqa: BLE001 — a thread that cannot start must unblock
        logger.exception("Could not start the manual ingest thread")
        gate.release()
        return await _table(request, db, outcome="failed")
    return await _table(request, db, outcome="started")
