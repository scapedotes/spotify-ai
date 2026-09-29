"""The lyrics pane's routes (roadmap **F-4**) — server-rendered, cache-first.

Four surfaces, and the split between them is the item's design:

``GET  /track/<id>/lyrics``          the pane as a page: the two modes, the
                                     provenance (provider + ``fetched_at``), the
                                     fetch button, the translate form.
``GET  /track/<id>/lyrics/pane``     the same pane as a fragment, which is what
                                     the track page's *Lyrics* card loads.
``POST /track/<id>/lyrics/fetch``    the one call out to LRCLIB.  It caches the
                                     answer *whatever it is* and answers 303 to
                                     the pane, so a reload cannot fire a second
                                     provider call (deliberately not a plain
                                     page render).
``POST /track/<id>/lyrics/translate`` the LLM pass.  This one answers with the
                                     page rather than a redirect, because what
                                     happened is not a row: a refused translation
                                     (line-count mismatch, no LLM rail) has to be
                                     *stated* where the translation would have
                                     been, and a redirect would drop it.

The routes live here rather than in ``web/pages.py`` for the reason
:mod:`spotify_ai.web.ingest_health_routes` gives: they are a self-contained
surface that owns its templates and its two actions, and nothing in ``pages.py``
needs to know about them beyond the card in ``track.html``.

Reading is free of side effects on purpose — no route below calls the provider
while answering a GET — so a slow or throttled LRCLIB cannot slow a page down,
and a reader who never presses *fetch* never causes a request at all.
"""

import logging
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.db.queries import get_track_lyrics_lookup
from spotify_ai.db.session import get_db
from spotify_ai.lyrics import (
    LyricsPaneService,
    LrclibLookup,
    default_pane_service,
    normalize_mode,
)
from spotify_ai.web import pages

logger = logging.getLogger(__name__)

router = APIRouter(tags=["lyrics"])

#: Reuse ``pages``' environment: one loader and one autoescape setting app-wide.
_templates = pages.templates

#: The two modes, named in one place so the tabs and the query parameters agree.
MODES: tuple[tuple[str, str], ...] = (("synced", "Synced"), ("plain", "Plain"))

#: Language tags offered by the translate form.  Free text is accepted too (the
#: validator in :mod:`spotify_ai.lyrics.translate` is the gate); these are the
#: ones worth one click.
TRANSLATE_LANGS: tuple[tuple[str, str], ...] = (
    ("en", "English"),
    ("de", "German"),
    ("es", "Spanish"),
    ("fr", "French"),
    ("pt-BR", "Portuguese (BR)"),
    ("it", "Italian"),
    ("ja", "Japanese"),
)


def get_pane_service() -> LyricsPaneService:
    """The pane service — a dependency, so a test can inject a stand-in.

    Nothing in these routes constructs a client or an LLM directly: the provider
    call and the translation both go through this object, which is what makes
    "the pane never calls out while rendering" and "a 429 is honoured" testable
    without a socket.
    """
    return default_pane_service()


def _db_offline(request: Request) -> bool:
    """Whether the lifespan probe already found the database unreachable."""
    return not getattr(request.app.state, "db_available", False)


def pane_url(
    track_id: int,
    *,
    mode: str | None = None,
    lang: str | None = None,
    extra: dict[str, Any] | None = None,
) -> str:
    """One pane URL, with only the query parameters that mean something.

    A bare pane is ``/track/<id>/lyrics``; the mode and the language appear only
    when they are not the default, so the common URL stays the canonical one.
    """
    params: dict[str, str] = {}
    if mode and mode != "synced":
        params["mode"] = mode
    if lang:
        params["lang"] = lang
    params.update({k: str(v) for k, v in (extra or {}).items() if v is not None})
    base = f"/track/{int(track_id)}/lyrics"
    return f"{base}?{urlencode(params)}" if params else base


def _render(
    request: Request,
    template: str,
    context: dict[str, Any],
    *,
    status_code: int = 200,
) -> HTMLResponse:
    """Render a fragment with the same flags a full page gets."""
    ctx: dict[str, Any] = {"db_offline": _db_offline(request)}
    ctx.update(context)
    return _templates.TemplateResponse(request, template, ctx, status_code=status_code)


def _lookup_from_row(row: Any) -> LrclibLookup:
    """The provider lookup for one row of :func:`get_track_lyrics_lookup`.

    The duration is converted to whole seconds because that is the signature's
    unit (LRCLIB matches within ±2 s); a row with no duration or no album makes
    the lookup a name search rather than a signature match — LRCLIB's own
    fallback, chosen by the data we have rather than guessed at.
    """
    duration_ms = row.duration_ms
    seconds = int(round(duration_ms / 1000)) if duration_ms else None
    return LrclibLookup(
        track_name=row.track_name,
        artist_name=row.artist_name,
        album_name=row.album_name,
        duration_seconds=seconds,
    )


async def _track_row(db: AsyncSession, track_id: int) -> Any | None:
    """The track this pane is for, or ``None`` — which is the pane's 404."""
    result = await db.execute(get_track_lyrics_lookup(track_id))
    return result.fetchone()


def _context(
    request: Request,
    track_id: int,
    row: Any | None,
    pane: Any,
    mode: str,
    lang: str | None,
    **extra: Any,
) -> dict[str, Any]:
    """The context both pane surfaces render from."""
    ctx: dict[str, Any] = {
        "track_id": track_id,
        "track": row,
        "pane": pane,
        "mode": mode,
        "modes": MODES,
        "lang": lang,
        "langs": TRANSLATE_LANGS,
        "pane_url": pane_url,
    }
    ctx.update(extra)
    return ctx


# ---------------------------------------------------------------------------
# The pane as a page
# ---------------------------------------------------------------------------


@router.get(
    "/track/{track_id}/lyrics", response_class=HTMLResponse, include_in_schema=False
)
async def page_track_lyrics(
    request: Request,
    track_id: int,
    mode: str | None = None,
    lang: str | None = None,
    db: AsyncSession = Depends(get_db),
    service: LyricsPaneService = Depends(get_pane_service),
) -> HTMLResponse:
    """One track's lyrics: the modes, the provenance, and the two actions.

    A track the catalogue does not have is a 404 — stated as *no such track*,
    not as a missing lyric; a *database* that could not be read is not, because
    "we could not look" and "it is not there" are different answers, the same
    rule the track page states (C-5).
    """
    resolved = normalize_mode(mode)
    language = (lang or "").strip() or None
    if _db_offline(request):
        return pages._render(
            request,
            "lyrics.html",
            _context(request, track_id, None, None, resolved, language),
        )
    row = await _track_row(db, track_id)
    if row is None:
        return pages._render(
            request,
            "lyrics.html",
            _context(request, track_id, None, None, resolved, language),
            status_code=404,
        )
    pane = await service.pane(db, track_id, resolved, language)
    return pages._render(
        request,
        "lyrics.html",
        _context(request, track_id, row, pane, resolved, language),
    )


@router.get(
    "/track/{track_id}/lyrics/pane",
    response_class=HTMLResponse,
    include_in_schema=False,
)
async def pane_fragment(
    request: Request,
    track_id: int,
    mode: str | None = None,
    lang: str | None = None,
    db: AsyncSession = Depends(get_db),
    service: LyricsPaneService = Depends(get_pane_service),
) -> HTMLResponse:
    """The pane as the fragment the track page's card loads."""
    resolved = normalize_mode(mode)
    language = (lang or "").strip() or None
    if _db_offline(request):
        return _render(
            request,
            "partials/_lyrics_pane.html",
            _context(request, track_id, None, None, resolved, language),
        )
    pane = await service.pane(db, track_id, resolved, language)
    return _render(
        request,
        "partials/_lyrics_pane.html",
        _context(request, track_id, None, pane, resolved, language),
    )


# ---------------------------------------------------------------------------
# The one call out
# ---------------------------------------------------------------------------


@router.post("/track/{track_id}/lyrics/fetch", include_in_schema=False)
async def fetch_lyrics(
    request: Request,
    track_id: int,
    mode: str | None = Query(None),
    lang: str | None = Query(None),
    db: AsyncSession = Depends(get_db),
    service: LyricsPaneService = Depends(get_pane_service),
) -> RedirectResponse:
    """Ask LRCLIB once and cache the answer, then send the browser back.

    303 rather than a re-render: pressing *fetch* is a deliberate, counted call
    to a free service, and a refresh must not fire a second one.  Everything the
    outcome says — found, not found, rate-limited with its ``Retry-After``,
    errored — is *in the cache row*, so the redirect loses nothing.

    A track the catalogue does not have is a 404 and no provider call is made:
    there is no signature to ask with.
    """
    resolved = normalize_mode(mode)
    language = (lang or "").strip() or None
    target = pane_url(track_id, mode=resolved, lang=language)
    if _db_offline(request):
        return RedirectResponse(target, status_code=303)
    row = await _track_row(db, track_id)
    if row is None:
        return RedirectResponse(target, status_code=303)
    payload, _pane = await service.fetch(
        db, track_id, _lookup_from_row(row), mode=resolved, lang=language
    )
    logger.info(
        "Lyrics fetch %s for track %d (%s)",
        payload.status,
        track_id,
        payload.provider,
    )
    return RedirectResponse(
        pane_url(
            track_id,
            mode=resolved,
            lang=language,
            extra={"fetched": payload.status},
        ),
        status_code=303,
    )


@router.post(
    "/track/{track_id}/lyrics/translate",
    response_class=HTMLResponse,
    include_in_schema=False,
)
async def translate_lyrics(
    request: Request,
    track_id: int,
    mode: str | None = Query(None),
    lang: str | None = Query(None),
    db: AsyncSession = Depends(get_db),
    service: LyricsPaneService = Depends(get_pane_service),
) -> HTMLResponse:
    """Translate the pane's own lines into *lang* — and state the outcome.

    Answered with the page instead of a redirect, because a *refused*
    translation is not a row: the line-count mismatch (or a missing LLM rail)
    has to be said where the translation would have appeared.  A successful one
    is stored, so the same page shows it on the next read.
    """
    resolved = normalize_mode(mode)
    language = (lang or "").strip() or None
    if _db_offline(request):
        return pages._render(
            request,
            "lyrics.html",
            _context(request, track_id, None, None, resolved, language),
        )
    row = await _track_row(db, track_id)
    if row is None:
        return pages._render(
            request,
            "lyrics.html",
            _context(request, track_id, None, None, resolved, language),
            status_code=404,
        )
    if language is None:
        pane = await service.pane(db, track_id, resolved)
        return pages._render(
            request,
            "lyrics.html",
            _context(
                request,
                track_id,
                row,
                pane,
                resolved,
                None,
                translate_outcome=None,
                translate_error="Pick a language to translate into.",
            ),
            status_code=400,
        )
    outcome = await service.translate(db, track_id, language, resolved)
    pane = await service.pane(db, track_id, resolved, language)
    return pages._render(
        request,
        "lyrics.html",
        _context(
            request, track_id, row, pane, resolved, language, translate_outcome=outcome
        ),
    )
