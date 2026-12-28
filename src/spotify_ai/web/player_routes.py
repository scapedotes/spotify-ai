"""F-3 · the now-playing strip's routes: the fragment, and the transport calls.

Two surfaces, and the split between them is the item's design:

``GET  /dashboard/now-playing``          the strip as a fragment — what is
                                         playing, the transport row, and the
                                         two cards.  The dashboard's now-playing
                                         card loads it and polls it (A-13).
``POST /dashboard/now-playing/<control>`` one transport control.  It issues the
                                         ``user-modify-playback-state`` call,
                                         **then reads the device state back**,
                                         and answers with the strip rendered
                                         from the read-back — so what the owner
                                         sees after a press is the device's own
                                         report, never the press's optimism.

The routes live here rather than in ``web/pages.py`` for the reason
:mod:`spotify_ai.web.ingest_health_routes` and
:mod:`spotify_ai.web.lyrics_routes` give: they own their template and their
actions, and nothing in ``pages.py`` needs to know more about them than the card
in ``dashboard.html``.

Two gates, both from A-11's measured scope table, and both *hide* rather than
offer something that would fail on use:

* without ``user-read-playback-state`` + ``user-read-currently-playing`` the
  strip cannot poll, so it states that and stops (``now_playing`` capability);
* without ``user-modify-playback-state`` the strip still shows what is playing
  and hides the controls behind the stated reason, offering the track on Spotify
  instead — B-6's dual-action row is the precedent (``transport`` capability).

The no-active-device rule is enforced here as well as in the strip: a control
that needs a Connect device is refused with ``409`` and the reason, because a
browser tab cannot become one — only *transfer playback* is offered.
"""

import logging
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from spotify_ai.db.models import Track
from spotify_ai.db.session import get_db
from spotify_ai.services import playback, spotify_scopes
from spotify_ai.services.playback import ConnectPlaybackClient
from spotify_ai.web import pages
from spotify_ai.web.deep_links import track_uri

logger = logging.getLogger(__name__)

router = APIRouter(tags=["player"])

#: The one template, for both the fragment and every control's answer.
STRIP_TEMPLATE = "partials/_now_playing.html"

#: The card the dashboard polls, and the element every answer replaces.
CARD_ID = "now-playing-card"

#: Reuse ``pages``' environment: one loader and one autoescape setting app-wide.
_templates = pages.templates

#: The local catalogue id of the playing track, so the two cards can be seeded:
#: a row is found by the ``spotify:track:`` URI the schema stores (a track's
#: ``spotify_uri`` is unique, and imported history's synthetic ids are not
#: Spotify ids at all — ``deep_links.track_uri`` returns ``None`` for those).


def strip_path() -> str:
    """The fragment's address, in one place (the template gets it as context)."""
    return playback.STRIP_PATH


@dataclass(frozen=True)
class PlaybackAccess:
    """The owner's token and the measured verdicts that gate the strip.

    ``report`` is a :class:`spotify_scopes.ScopeReport` built from the token
    read that produced ``token``, so the gate is a *measurement* rather than a
    stored flag: a broker that is unreachable, slow or not yet re-consented
    yields an unmeasured report, and an unmeasured report hides the strip with
    its own stated reason (A-11).
    """

    token: str | None
    report: spotify_scopes.ScopeReport
    error: str | None = None

    @property
    def now_playing(self) -> spotify_scopes.CapabilityState:
        """Whether the token can read the player state at all."""
        return self.report.capability("now_playing")

    @property
    def transport(self) -> spotify_scopes.CapabilityState:
        """Whether the token can change it."""
        return self.report.capability("transport")


async def get_playback_access(db: AsyncSession = Depends(get_db)) -> PlaybackAccess:
    """The owner's token and its scope report — the path ``/api/spotify/me`` uses.

    One broker document read (plus the broker's own refresh when the stored
    token is expiring), which is what reading the player state costs anyway.  A
    test replaces this dependency with a stand-in, so no test in this repository
    reads the owner's real token.
    """
    # Imported lazily: ``api.spotify_routes`` builds a ``Settings()`` at import
    # time and owns the private token helper; the web layer only borrows it.
    from spotify_ai.api.spotify_routes import _owner_token

    owner = await _owner_token(db)
    return PlaybackAccess(
        token=owner.token,
        report=spotify_scopes.token_report(owner),
        error=owner.error,
    )


def get_playback_client(
    access: PlaybackAccess = Depends(get_playback_access),
) -> ConnectPlaybackClient | None:
    """The Connect client for the owner's token, or ``None`` when there is none."""
    if not access.token:
        return None
    return ConnectPlaybackClient(access.token)


@dataclass(frozen=True)
class PlaybackSession:
    """What the routes need: the gate's verdicts and a client to speak with."""

    access: PlaybackAccess
    client: ConnectPlaybackClient | None

    @property
    def readable(self) -> bool:
        """Whether the token carries the scopes the poll needs."""
        return self.access.now_playing.enabled


async def get_playback_session(
    access: PlaybackAccess = Depends(get_playback_access),
    client: ConnectPlaybackClient | None = Depends(get_playback_client),
) -> PlaybackSession:
    """The gate and the client, as one dependency a test can replace."""
    return PlaybackSession(access=access, client=client)


def _db_offline(request: Request) -> bool:
    """Whether the lifespan probe already found the database unreachable."""
    return not getattr(request.app.state, "db_available", False)


def _render(
    request: Request,
    context: dict[str, Any],
    *,
    status_code: int = 200,
) -> HTMLResponse:
    """Render the strip with the flags every fragment gets."""
    ctx: dict[str, Any] = {
        "db_offline": _db_offline(request),
        "strip_path": strip_path(),
    }
    ctx.update(context)
    return _templates.TemplateResponse(
        request, STRIP_TEMPLATE, ctx, status_code=status_code
    )


def _hidden_strip(
    request: Request, reason: str, *, status_code: int = 200
) -> HTMLResponse:
    """The strip with no reading: an empty state whose *reason* is the gate's.

    The reason is the capability's own sentence, so what the owner is told is
    the same fact ``/api/spotify/capabilities`` reports.
    """
    return _render(
        request,
        {"now_playing": None, "now_playing_reason": reason},
        status_code=status_code,
    )


async def seed_track_id(db: AsyncSession, spotify_id: str | None) -> int | None:
    """Our catalogue id for the playing item, or ``None`` when we do not hold it.

    The two cards deep-link into E-2 (``/discover/similar?seed=``) and C-5
    (``/history``).  C-5's address needs no seed; E-2's does, and a seed the
    catalogue does not have is worse than E-2's own chooser — the strip says so
    by linking to the chooser instead (``playback.similar_href``).
    """
    uri = track_uri(spotify_id)
    if uri is None:
        return None
    result = await db.execute(select(Track.id).where(Track.spotify_uri == uri).limit(1))
    return result.scalar_one_or_none()


async def _strip_from_state(
    session: PlaybackSession, db: AsyncSession, state: playback.PlaybackState
) -> dict[str, Any]:
    """The strip for one device state, seed and all.

    Used by the poll and by every control's answer, and in both cases the state
    is one that was *read*: for a control that is the read-back that followed the
    modify call, so the strip shows the device's own report rather than a second
    guess at what happened.
    """
    seed = await seed_track_id(db, state.track.spotify_id if state.track else None)
    return {
        "now_playing": playback.build_strip(
            state,
            seed_track_id=seed,
            transport_granted=session.access.transport.enabled,
        )
    }


async def _strip_context(
    request: Request,
    session: PlaybackSession,
    db: AsyncSession,
) -> dict[str, Any]:
    """The context the strip renders from — the poll, without any control."""
    if not session.readable:
        return {
            "now_playing": None,
            "now_playing_reason": f"the now-playing strip is hidden: {session.access.now_playing.reason}",
        }
    client = session.client
    if client is None:
        return {
            "now_playing": None,
            "now_playing_reason": (
                "no Spotify token could be read, so there is nothing to read the "
                "player state with"
            ),
        }
    poller = getattr(request.app.state, "playback_poller", None)
    state = poller.get_snapshot() if poller is not None else None
    if state is None:
        state = await run_in_threadpool(client.read_state)
        if poller is not None:
            await poller.observe_and_dispatch(state)
    if not state.available:
        return {"now_playing": None, "now_playing_error": state.error}
    if not state.has_device and not state.devices:
        # The read worked and there is *nothing*: no active device, and no device
        # anywhere to transfer to.  That is the surface's empty state (B-4) —
        # "nothing is playing right now" — not a hidden one.
        return {"now_playing": None}
    return await _strip_from_state(session, db, state)


@router.get(playback.STRIP_PATH, response_class=HTMLResponse, include_in_schema=False)
async def now_playing_strip(
    request: Request,
    session: PlaybackSession = Depends(get_playback_session),
    db: AsyncSession = Depends(get_db),
) -> HTMLResponse:
    """What is playing now, as the fragment the dashboard's card polls."""
    context = await _strip_context(request, session, db)
    return _render(request, context)


@router.post(
    f"{playback.STRIP_PATH}/{{control}}",
    response_class=HTMLResponse,
    include_in_schema=False,
)
async def now_playing_command(
    request: Request,
    control: str,
    device_id: str = Form(""),
    position_ms: int | None = Form(None),
    volume_percent: int | None = Form(None),
    session: PlaybackSession = Depends(get_playback_session),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """One transport control: modify, read the device state back, then render it.

    The refusals are the point of the acceptance criterion, and each states which
    one it is:

    * ``404`` for a control that does not exist;
    * ``403`` when the token does not carry ``user-modify-playback-state`` — the
      affordance is hidden in the strip, and the endpoint refuses it too, so a
      hand-made request cannot route around the hide;
    * ``409`` when the control needs an active Connect device and there is none.
      Only *transfer playback* is offered then, exactly as the strip shows;
    * ``400`` when a transfer names no device to transfer to.
    """
    wanted = playback.CONTROL_BY_KEY.get(control)
    if wanted is None:
        raise HTTPException(
            status_code=404, detail=f"no such playback control: {control}"
        )
    if not session.access.transport.enabled:
        raise HTTPException(
            status_code=403,
            detail=f"user-modify-playback-state is not granted: {session.access.transport.reason}",
        )
    client = session.client
    if client is None:
        raise HTTPException(
            status_code=503,
            detail="no Spotify token is available to control playback with",
        )

    # The rule, applied before anything is sent: what the state allows is what
    # the endpoint accepts.  ``available_controls`` is the same function the
    # strip renders from, so the two cannot disagree.
    state = client.read_state()
    allowed = playback.available_controls(state)
    if control not in allowed:
        raise HTTPException(
            status_code=409,
            detail=(
                f"{control} needs an active Connect device; {playback.NO_DEVICE_REASON}"
            ),
        )
    target = device_id or (state.device.id if state.device else None)
    if control == playback.TRANSFER_KEY and not target:
        raise HTTPException(
            status_code=400, detail="transfer playback needs the device to transfer to"
        )

    result = client.command(
        control,
        device_id=target,
        position_ms=position_ms,
        volume_percent=volume_percent,
    )

    if request.headers.get("HX-Request") != "true":
        # A form post from a browser with no script lands on the dashboard,
        # where the strip is; the fragment is not a page.
        return RedirectResponse(f"/#{CARD_ID}", status_code=303)

    context = await _strip_from_state(session, db, result.state)
    context["command_result"] = result
    return _render(request, context)
