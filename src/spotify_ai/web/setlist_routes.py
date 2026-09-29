"""G-3 · the Setlist Creator's routes.

Two routes, one page: ``GET /setlist`` is the paste form and ``POST /setlist``
builds the playlist from what was pasted.  Both render the same template, so the
form and its result cannot drift apart — and neither writes anything (see
:mod:`spotify_ai.services.setlist_creator`: the saved-playlist write would need
an owner-applied migration, and D-9 owns the Spotify write).

Why a router of its own rather than another block in ``web/pages.py``: the pages
router's page list is asserted exactly by ``tests/test_tab_nav.py`` (every page
needs a home in the shell's tab mapping), and G-3 is a one-off tool that is
neither a tab nor one of E-1's five discovery cards.  Keeping it in its own
module leaves that mapping — and every other page test — untouched; the app
still serves the page, registered in ``api/main.py`` beside the pages router.

The page is renderable with the database down: the form renders, and the POST
falls back to the degraded state (this module's pages never 500 on a read, the
same contract ``web/pages.py`` keeps).
"""

import logging

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.db.session import get_db
from spotify_ai.services import setlist_creator as creator
from spotify_ai.services.setlist_creator import (
    PATH,
    SOURCE_PASTE,
    SetlistPlaylist,
)
from spotify_ai.web import pages

log = logging.getLogger(__name__)

router = APIRouter(tags=["setlist"])

#: The page's heading, and the label the form's own copy uses.
TITLE = "Setlist Creator"


def _context(
    request: Request,
    *,
    text: str = "",
    name: str = "",
    playlist: SetlistPlaylist | None = None,
    read_failed: bool = False,
) -> dict[str, object]:
    """The template context both routes render with.

    Every sentence the page prints comes from ``services.setlist_creator``, so
    the screen and the tests read one wording instead of two; this helper only
    decides *which* of the states it is in.
    """
    nonblank = sum(1 for line in text.splitlines() if line.strip())
    truncated = False
    truncated_reason = ""
    if playlist is not None:
        if (
            nonblank > playlist.parsed_count
            and playlist.parsed_count >= creator.SETLIST_MAX_ENTRIES
        ):
            truncated = True
            truncated_reason = creator.truncated_reason(playlist.parsed_count)
    return {
        "title": TITLE,
        "subtitle": creator.SUBTITLE,
        "setlist_path": PATH,
        "paste_statement": creator.PASTE_ONLY_STATEMENT,
        "source_statement": creator.source_statement(),
        "submitted_text": text,
        "submitted_name": name,
        "playlist": playlist,
        "empty_reason": creator.empty_reason(),
        "nothing_parsed_reason": creator.nothing_parsed_reason(),
        "truncated": truncated,
        "truncated_reason": truncated_reason,
        "read_failed": read_failed,
        # ``_render`` ``setdefault``s this, so a failed read renders the degraded
        # banner even when the startup probe believed the database was up.
        "db_offline": read_failed,
    }


@router.get(PATH, response_class=HTMLResponse, include_in_schema=False)
async def page_setlist(request: Request) -> HTMLResponse:
    """The paste form.  Nothing is read and nothing is required to render it."""
    return pages._render(request, "setlist.html", _context(request))


@router.post(PATH, response_class=HTMLResponse, include_in_schema=False)
async def create_setlist(
    request: Request,
    text: str = Form(""),
    name: str = Form(""),
    session: AsyncSession = Depends(get_db),
) -> HTMLResponse:
    """Parse the pasted setlist, match it against the catalogue, render it.

    A read that failed renders the degraded state and is never a 404: *"the
    database could not be read"* and *"nothing in that paste was a song"* are
    different answers, and the page says which one it is (E-3's rule).
    """
    playlist: SetlistPlaylist | None = None
    read_failed = False
    if not pages._db_offline(request):
        try:
            playlist = await creator.build_from_paste(
                session, text, name=name, source=SOURCE_PASTE
            )
        except Exception as exc:  # noqa: BLE001 — a page must not 500 on a read
            log.warning("setlist build failed (%s) — degraded state", exc)
            read_failed = True
    return pages._render(
        request,
        "setlist.html",
        _context(
            request,
            text=text,
            name=name,
            playlist=playlist,
            read_failed=read_failed,
        ),
    )
