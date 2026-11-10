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
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.db.session import get_db
from spotify_ai.services import ingest_health
from spotify_ai.services import ingest_service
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


def _with_live_diagnosis(entries: Sequence[Any]) -> list[Any]:
    """Give every stale entry the broker's real cause when ``sync_state`` has none.

    A category that never ran has no ``last_error`` to read — but the reason is
    not unknown: the credential chain upstream of the worker is the reason, and
    it can be probed.  This asks once per render (cached a minute) and only when
    a stale entry is missing a reason, so a healthy rail pays nothing.
    """
    if not any(entry.reason is None for entry in entries):
        return list(entries)
    diagnosis = ingest_service.credential_diagnosis()
    if diagnosis is None:
        return list(entries)
    patched: list[Any] = []
    for entry in entries:
        details = dict(entry.details or {})
        if entry.root_cause is None:
            details["root_cause"] = diagnosis.root_cause
        if entry.reason is None:
            details["reason"] = diagnosis.reason
        patched.append(
            replace(
                entry,
                last_error=entry.last_error or diagnosis.reason,
                details=details,
            )
        )
    return patched


def _pill_title(stale: Sequence[Any]) -> str:
    """The pill's tooltip: each distinct reason once, never seven times over.

    Seven categories blocked by one broker outage is one fact, not seven; the
    per-category list lives behind the pill's link, where there is room to name
    each category and its own ``Read more``.
    """
    reasons: list[str] = []
    for entry in stale:
        if entry.reason and entry.reason not in reasons:
            reasons.append(entry.reason)
    if not reasons:
        return ", ".join(entry.label for entry in stale)
    title = reasons[0]
    if len(reasons) > 1:
        title += f" (+{len(reasons) - 1} more cause{'s' if len(reasons) > 2 else ''})"
    return title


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
    health = await _health(request, db)
    if health:
        health = _with_live_diagnosis(health)
    return _render(
        request,
        "partials/_ingest_health_table.html",
        {"health": health, "sync_outcome": outcome},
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
    stale = _with_live_diagnosis(stale)
    if _wants_json(request):
        return _banner_payload(stale, surface)
    return _render(
        request,
        "partials/_ingest_health_banner.html",
        {"stale": stale, "surface": surface},
    )


def _wants_json(request: Request) -> bool:
    """Whether this request asked for the machine-readable form."""
    if (request.query_params.get("format") or "").lower() == "json":
        return True
    return "application/json" in (request.headers.get("accept") or "")


def _banner_payload(stale: Sequence[Any], surface: str | None) -> JSONResponse:
    """The banner as data, with the old keys kept and ``root_cause`` added.

    ``stale`` keeps its per-entry keys (``source``/``label``/``overdue_label``)
    so existing readers do not break; ``root_cause`` is the dominant code at the
    top level and per entry, so a client can decide whether to offer a fix
    without parsing prose.
    """
    entries = [
        {
            "source": entry.source,
            "label": entry.label,
            "overdue_label": entry.overdue_label,
            "last_error": entry.last_error,
            "reason": entry.reason,
            "root_cause": entry.root_cause,
            "remediation": entry.remediation if entry.root_cause else None,
        }
        for entry in stale
    ]
    dominant = next(
        (entry["root_cause"] for entry in entries if entry["root_cause"]), None
    )
    return JSONResponse(
        {
            "surface": surface or "all",
            "count": len(entries),
            "root_cause": dominant,
            "stale": entries,
        }
    )


@router.get("/ingest-health/pill", response_class=HTMLResponse, include_in_schema=False)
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
    stale = _with_live_diagnosis(stale)
    return _render(
        request,
        "partials/_ingest_health_pill.html",
        {
            "health": health,
            "stale": stale,
            "surface": surface,
            "pill_title": _pill_title(stale) if stale else "",
        },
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


@router.post(
    "/ingest-health/sync-now.json",
    response_class=JSONResponse,
    include_in_schema=False,
)
async def ingest_health_sync_now_json(
    db: AsyncSession = Depends(get_db),
    runner: Callable[[], dict[str, Any]] = Depends(get_sync_runner),
) -> JSONResponse:
    """Run one sync and report per category, with the real reason for each.

    The HTML button starts the run on a thread and returns before it finishes;
    this endpoint is the diagnostic shape: it waits, then answers
    ``{attempted_at, status, results: [{category, ok, reason}]}``.  ``reason`` is
    the same sentence written to ``sync_state`` — for this deployment that is
    the Appwrite broker's HTTP 402, not a bare ``no_token``.
    """
    attempted_at = datetime.now(UTC).isoformat()
    gate = ingest_health.manual_sync_gate
    if not gate.acquire():
        return JSONResponse(
            {
                "attempted_at": attempted_at,
                "status": "already_running",
                "results": [],
                "ran": [],
                "skipped": [],
            }
        )
    try:
        outcome = await run_in_threadpool(runner)
    except Exception as exc:  # noqa: BLE001 — the report is the point
        logger.exception("Manual ingest sync failed")
        return JSONResponse(
            {
                "attempted_at": attempted_at,
                "status": "failed",
                "error": str(exc)[:500],
                "results": [],
                "ran": [],
                "skipped": [],
            },
            status_code=500,
        )
    finally:
        gate.release()
    return JSONResponse(
        {
            "attempted_at": attempted_at,
            "status": "completed",
            "results": ingest_service.run_report(outcome),
            "ran": (outcome or {}).get("ran", []),
            "skipped": (outcome or {}).get("skipped", []),
        }
    )


@router.post(
    "/api/ingest/sync-now",
    response_class=JSONResponse,
)
async def api_ingest_sync_now(
    runner: Callable[[], dict[str, Any]] = Depends(get_sync_runner),
) -> JSONResponse:
    """Run one ingest sync immediately and return HTTP 200 with JSON summary."""
    gate = ingest_health.manual_sync_gate
    if not gate.acquire():
        return JSONResponse(
            {
                "status": "already_running",
                "results": [],
                "ran": [],
                "skipped": [],
            }
        )
    try:
        outcome = await run_in_threadpool(runner)
    except Exception as exc:  # noqa: BLE001 — report failure
        logger.exception("Manual ingest sync failed")
        return JSONResponse(
            {
                "status": "failed",
                "error": str(exc)[:500],
                "results": [],
                "ran": [],
                "skipped": [],
            },
            status_code=500,
        )
    finally:
        gate.release()
    return JSONResponse(
        {
            "status": "completed",
            "results": ingest_service.run_report(outcome),
            "ran": (outcome or {}).get("ran", []),
            "skipped": (outcome or {}).get("skipped", []),
        }
    )


# ── S5 · the Discover mood-queue chips' track source ────────────────────────
# The chips live between the ownership markers in discover.html and push to the
# player rail one track at a time.  This endpoint is the honest source of *which*
# tracks: a bounded selection from the local catalogue's audio features, in the
# words the chip uses.  It never invents a track: an empty library — which is
# this deployment today, ingest has never run — answers an empty list with the
# reason, and the chip toast says so.

#: Per chip: the ``track_features`` band the selection reads.  A band is a
#: statement about the audio features, not a claim about what the owner likes.
MOOD_QUEUE_FILTERS: dict[str, dict[str, Any]] = {
    "late_night": {
        "label": "Late night",
        "filters": {"energy": (0.0, 0.45), "valence": (0.0, 0.45)},
    },
    "focus": {
        "label": "Focus",
        "filters": {"instrumentalness": (0.5, 1.0), "energy": (0.2, 0.7)},
    },
    "commute": {
        "label": "Commute",
        "filters": {"valence": (0.5, 1.0), "energy": (0.35, 0.85)},
    },
    "gym": {
        "label": "Gym",
        "filters": {"energy": (0.7, 1.0)},
    },
}

#: How many tracks one chip queues.  Small on purpose: this appends to the
#: owner's live queue, and an unbounded selection is a hijack of their session.
MOOD_QUEUE_LIMIT = 8

MOOD_QUEUE_EMPTY_REASON = (
    "No tracks with audio features match this mood yet — the ingest rail has not "
    "stored features for this library, so there is nothing to queue."
)


@router.get("/discover/mood-queue/{slug}", include_in_schema=False)
async def mood_queue(slug: str, db: AsyncSession = Depends(get_db)) -> JSONResponse:
    """The tracks one chip would queue, or the reason there are none."""
    from sqlalchemy import select

    from spotify_ai.db.models import Artist, Track, TrackFeatures

    spec = MOOD_QUEUE_FILTERS.get(slug)
    if spec is None:
        return JSONResponse(
            {"mood": slug, "label": None, "tracks": [], "reason": "unknown mood"},
            status_code=404,
        )

    stmt = (
        select(Track.spotify_uri, Track.name, Artist.name)
        .join(TrackFeatures, TrackFeatures.track_id == Track.id)
        .outerjoin(Artist, Artist.id == Track.artist_id)
        .where(Track.spotify_uri.is_not(None))
    )
    for column, (low, high) in spec["filters"].items():
        stmt = stmt.where(getattr(TrackFeatures, column).between(low, high))
    stmt = stmt.order_by(TrackFeatures.energy.desc(), Track.name).limit(
        MOOD_QUEUE_LIMIT
    )

    tracks: list[dict[str, Any]] = []
    try:
        rows = (await db.execute(stmt)).all()
    except Exception:  # noqa: BLE001 — the chip reports, it never 500s the page
        logger.exception("Mood queue read failed for %s", slug)
        return JSONResponse(
            {
                "mood": slug,
                "label": spec["label"],
                "tracks": [],
                "reason": "the catalogue could not be read",
            },
            status_code=503,
        )
    for uri, name, artist_name in rows:
        tracks.append({"uri": uri, "name": name, "artist": artist_name or ""})
    return JSONResponse(
        {
            "mood": slug,
            "label": spec["label"],
            "tracks": tracks,
            "reason": None if tracks else MOOD_QUEUE_EMPTY_REASON,
        }
    )
