"""S2 · the live player as JSON: state, devices, token, commands, features.

The mini player (``templates/partials/_mini_player.html`` + ``js/player.js``),
the per-card play buttons and the chat layer's tools all read *one* contract,
stated in ``ROADMAP_AND_TODO.md`` §1.1:

``GET  /api/spotify/player/state``            what the device reports now
``GET  /api/spotify/player/devices``          every Connect device, and the active one
``GET  /api/spotify/player/token``            the SDK token, and whether it may stream
``POST /api/spotify/player/command``          one transport action, then the read-back
``GET  /api/spotify/player/features?spotify_id=``  our *local* audio features

The gates are refusals, never hopeful successes — each names its reason so the
UI can print it:

===========================  =========================================
no owner token / no read     503 ``{"reason": "no_token"}``
scope missing                403 ``{"missing_scopes": [...]}``
no active Connect device     409 ``{"reason": "no_device"}``
action that does not exist   422 ``{"reason": "unknown_action"}``
===========================  =========================================

Everything that *sends* a call goes through
:class:`spotify_ai.services.playback.ConnectPlaybackClient`, and every command
answers with the state the device **reported back** (``agrees`` is the verdict),
so an optimistic UI is corrected on the same round-trip that drew it.

This module owns no transport logic of its own: it imports
:func:`spotify_ai.web.player_routes.get_playback_access` and
:func:`~spotify_ai.web.player_routes.get_playback_client` — the gate and the
client the strip already uses — rather than copying them, so the HTML strip and
the JSON player can never disagree about what a token may do.
"""

import hashlib
import json
import logging
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.db.models import Track, TrackFeatures
from spotify_ai.db.session import get_db
from spotify_ai.services import playback, spotify_scopes
from spotify_ai.services.playback import ConnectPlaybackClient, PlaybackState
from spotify_ai.web.player_routes import (
    PlaybackAccess,
    get_playback_access,
    get_playback_client,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["player"])

BASE = "/api/spotify/player"

#: The five features the drawer's radar draws.  Named here so the payload and
#: the drawing cannot drift apart; the endpoint returns every stored feature.
RADAR_FEATURES: tuple[str, ...] = (
    "energy",
    "valence",
    "danceability",
    "acousticness",
    "tempo",
)

#: Tempo is not a 0–1 quantity; the radar divides by this so the five spokes are
#: comparable.  Stated once, here, and echoed in the payload the drawer draws.
TEMPO_CEILING = 200.0


# ---------------------------------------------------------------------------
# The payloads
# ---------------------------------------------------------------------------


def _device_payload(device: playback.PlaybackDevice) -> dict[str, Any]:
    return {
        "id": device.id,
        "name": device.name,
        "type": device.kind,
        "is_active": device.is_active,
        "volume_percent": device.volume_percent,
        "is_restricted": device.is_restricted,
    }


def _track_payload(track: playback.TrackInfo | None) -> dict[str, Any] | None:
    if track is None:
        return None
    return {
        "spotify_id": track.spotify_id,
        "uri": track.uri,
        "name": track.name,
        "artist": track.artists,
        "album": track.album,
        "cover_url": track.image_url,
        "duration_ms": track.duration_ms,
    }


def state_payload(state: PlaybackState) -> dict[str, Any]:
    """One device state, as §1.1 states it.

    ``progress_ms`` / ``duration_ms`` are the seek slider's two numbers, and
    ``controls`` is :func:`playback.available_actions` — the same list the
    command endpoint enforces, so a control the UI draws is one the API accepts.
    """
    return {
        "available": state.available,
        "is_playing": state.is_playing,
        "progress_ms": state.progress_ms,
        "duration_ms": state.duration_ms,
        "shuffle": state.shuffle_state,
        "repeat": state.repeat_state,
        "device": _device_payload(state.device) if state.device else None,
        "devices": [_device_payload(device) for device in state.devices],
        "track": _track_payload(state.track),
        "progress_percent": _progress_percent(state),
        "controls": list(state.controls),
        "read_at": state.read_at.isoformat() if state.read_at else None,
        "error": state.error,
    }


def _progress_percent(state: PlaybackState) -> int:
    if not state.progress_ms or not state.duration_ms:
        return 0
    return max(0, min(100, round(state.progress_ms / state.duration_ms * 100)))


def _error(status_code: int, detail: str, *, reason: str, **extra: Any) -> JSONResponse:
    """A refusal that says which refusal it is — never a bare status code."""
    body: dict[str, Any] = {"detail": detail, "reason": reason}
    body.update(extra)
    return JSONResponse(status_code=status_code, content=body)


# ---------------------------------------------------------------------------
# The gates
# ---------------------------------------------------------------------------


def _token_gate(access: PlaybackAccess) -> JSONResponse | None:
    """``503`` when there is no token to call Spotify with at all."""
    if access.token:
        return None
    return _error(
        503,
        "no Spotify token is available, so there is nothing to read the player "
        f"state with{f': {access.error}' if access.error else ''}",
        reason="no_token",
    )


def _scope_gate(
    access: PlaybackAccess, capability: str, *, status_code: int = 403
) -> JSONResponse | None:
    """``403`` naming the exact scopes the token is missing."""
    state = access.report.capability(capability)
    if state.enabled:
        return None
    missing = list(state.missing)
    if not access.report.measured or not missing:
        # Unmeasured: no scope string has been read, which is not the same fact
        # as "the token lacks it" — say so rather than invent a scope list.
        return _error(
            status_code,
            f"{state.label} is unavailable: {state.reason}",
            reason="scopes_unmeasured",
            missing_scopes=[],
        )
    return _error(
        status_code,
        f"{state.label} needs {', '.join(missing)}: {state.reason}",
        reason="missing_scope",
        missing_scopes=missing,
    )


# ---------------------------------------------------------------------------
# GET /state · GET /devices · GET /token
# ---------------------------------------------------------------------------


def _compute_etag(payload: dict[str, Any]) -> str:
    """Compute a weak ETag over the canonical state/device payload.

    ``read_at`` is omitted so two polls of an unchanged playback state produce
    the same weak ETag, allowing mobile browsers to receive a 0-byte ``304 Not
    Modified`` response instead of re-downloading and re-painting identical JSON.
    """
    canonical = {k: v for k, v in payload.items() if k != "read_at"}
    raw = json.dumps(canonical, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return f'W/"{digest}"'


def _if_none_match_hit(if_none_match: str | None, etag: str) -> bool:
    """Return True when the client's ``If-None-Match`` header matches ``etag``."""
    if not if_none_match:
        return False
    stripped_target = etag[2:] if etag.startswith("W/") else etag
    for candidate in (part.strip() for part in if_none_match.split(",")):
        if candidate == "*":
            return True
        stripped_cand = candidate[2:] if candidate.startswith("W/") else candidate
        if stripped_cand == stripped_target:
            return True
    return False


def _conditional_json(request: Request, payload: dict[str, Any]) -> Response:
    """Return ``304 Not Modified`` on ETag match, else ``200`` with ETag headers."""
    etag = _compute_etag(payload)
    headers = {"ETag": etag, "Cache-Control": "private, no-cache"}
    if _if_none_match_hit(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers=headers)
    return JSONResponse(status_code=200, content=payload, headers=headers)


@router.get(f"{BASE}/state")
async def player_state(
    request: Request,
    access: PlaybackAccess = Depends(get_playback_access),
    client: ConnectPlaybackClient | None = Depends(get_playback_client),
) -> Any:
    """What is playing now, as the device reports it."""
    for refusal in (
        _token_gate(access),
        _scope_gate(access, "now_playing"),
    ):
        if refusal is not None:
            return refusal
    if client is None:  # pragma: no cover - token_gate already covers this
        return _error(503, "no Spotify client could be built", reason="no_token")
    state = client.read_state()
    if not state.available:
        return _error(
            502,
            f"the player state could not be read: {state.error}",
            reason="read_failed",
        )
    return _conditional_json(request, state_payload(state))


@router.get(f"{BASE}/devices")
async def player_devices(
    request: Request,
    access: PlaybackAccess = Depends(get_playback_access),
    client: ConnectPlaybackClient | None = Depends(get_playback_client),
) -> Any:
    """Every Connect device the account has, and which one is active."""
    for refusal in (
        _token_gate(access),
        _scope_gate(access, "now_playing"),
    ):
        if refusal is not None:
            return refusal
    if client is None:  # pragma: no cover - token_gate already covers this
        return _error(503, "no Spotify client could be built", reason="no_token")
    devices = client.read_devices()
    active = next((device for device in devices if device.is_active), None)
    payload = {
        "devices": [_device_payload(device) for device in devices],
        "active_id": active.id if active else None,
        "reason": None if devices else playback.NO_DEVICE_REASON,
    }
    return _conditional_json(request, payload)


def _sdk_verdict(access: PlaybackAccess) -> dict[str, Any]:
    """Whether a page may stream, and if not, the scopes it would need.

    ``streaming`` is what the Web Playback SDK spends; a token without it must
    never be handed to ``sdk.scdn.co``, because the SDK fails inside the page
    with no diagnosis anybody can act on.
    """
    report = access.report
    missing = [
        scope for scope in spotify_scopes.SDK_SCOPES if not report.grants_raw(scope)
    ]
    if not report.measured:
        return {
            "enabled": False,
            "missing": list(spotify_scopes.SDK_SCOPES),
            "reason": spotify_scopes.UNMEASURED_REASON,
        }
    if missing:
        return {
            "enabled": False,
            "missing": missing,
            "reason": (
                "the token does not carry "
                f"{', '.join(missing)}, so this page cannot become a Spotify "
                "device; playback is controlled on the account's other devices"
            ),
        }
    return {"enabled": True, "missing": [], "reason": None}


@router.get(f"{BASE}/token")
async def player_token(
    access: PlaybackAccess = Depends(get_playback_access),
) -> Any:
    """The owner's token for the Web Playback SDK — gated on ``streaming``.

    The token is returned even when ``streaming`` is absent (the drawer needs the
    ``sdk`` verdict either way), but the SDK is only loaded when
    ``sdk.enabled`` is true, and that flag is a measurement of the token's own
    scope string.  It is never a guess and never logged.
    """
    refusal = _token_gate(access)
    if refusal is not None:
        return refusal
    report = access.report
    sdk = _sdk_verdict(access)
    return {
        "token": access.token,
        "expires_at": None,
        "expires_note": (
            "the broker read does not surface the token's expiry; the SDK "
            "re-fetches this endpoint on every player init instead of caching"
        ),
        "scopes": sorted(report.raw),
        "granted": {
            scope: report.grants_raw(scope)
            for scope in (
                *spotify_scopes.REQUIRED_SCOPES,
                spotify_scopes.STREAMING_SCOPE,
            )
        },
        "streaming": bool(report.grants_raw(spotify_scopes.STREAMING_SCOPE)),
        "sdk": sdk,
        "checked_at": report.checked_at.isoformat(),
    }


# ---------------------------------------------------------------------------
# POST /command
# ---------------------------------------------------------------------------


class CommandRequest(BaseModel):
    """One transport action.  Every field is optional except the action name."""

    action: str = Field(
        description="play, pause, next, previous, seek, volume, "
        "transfer, queue, shuffle, repeat or play_uri"
    )
    uri: str | None = Field(
        default=None, description="A Spotify URI to play or enqueue"
    )
    context_uri: str | None = Field(
        default=None, description="An album/playlist/artist URI to play"
    )
    position_ms: int | None = Field(default=None, ge=0)
    volume_percent: int | None = Field(default=None, ge=0, le=100)
    device_id: str | None = Field(default=None, description="The device to aim at")
    shuffle: bool | None = Field(default=None, description="shuffle state to set")
    repeat: str | None = Field(default=None, description="off, context or track")
    start_playing: bool = Field(default=False, description="for a transfer")


#: The value each action requires, checked before anything is sent.  A missing
#: one is a 422 that names the field rather than a Spotify 400 passed through.
_REQUIRED: dict[str, str] = {
    "seek": "position_ms",
    "volume": "volume_percent",
    "queue": "uri",
    "shuffle": "shuffle",
    "repeat": "repeat",
}


def _action_refusal(body: CommandRequest) -> str | None:
    """The reason this action's parameters cannot be sent, or ``None``."""
    if body.action not in playback.ACTION_BY_KEY:
        return (
            f"no such player action: {body.action!r}; "
            f"known actions are {', '.join(sorted(playback.ACTION_BY_KEY))}"
        )
    if body.action == "play_uri" and not (body.uri or body.context_uri):
        return "play_uri needs a uri or a context_uri to play"
    if body.action == "transfer" and not body.device_id:
        return "transfer needs the device_id to transfer playback to"
    if body.action == "repeat" and body.repeat not in playback.REPEAT_STATES:
        return (
            "repeat needs one of "
            f"{', '.join(playback.REPEAT_STATES)}; got {body.repeat!r}"
        )
    field = _REQUIRED.get(body.action)
    if field is not None and getattr(body, field) is None:
        return f"{body.action} needs {field}"
    return None


@router.post(f"{BASE}/command")
async def player_command(
    body: CommandRequest,
    access: PlaybackAccess = Depends(get_playback_access),
    client: ConnectPlaybackClient | None = Depends(get_playback_client),
) -> Any:
    """One transport action, then the device state read back.

    ``ok`` is whether the modify call was *accepted*; ``agrees`` is the verdict
    from the read-back — ``True``/``False``/``None`` where the device reports
    nothing comparable (a skip, a context play, a queue append).  The UI draws
    ``state``, so what it shows after a press is the device's own report.
    """
    refusal = _action_refusal(body)
    if refusal is not None:
        known = body.action in playback.ACTION_BY_KEY
        return _error(
            422,
            refusal,
            reason="bad_parameters" if known else "unknown_action",
            actions=sorted(playback.ACTION_BY_KEY),
        )

    for gate in (
        _token_gate(access),
        _scope_gate(access, "transport"),
    ):
        if gate is not None:
            return gate
    if client is None:  # pragma: no cover - token_gate already covers this
        return _error(503, "no Spotify client could be built", reason="no_token")

    state = client.read_state()
    if not state.available:
        return _error(
            502,
            f"the player state could not be read before the command: {state.error}",
            reason="read_failed",
        )
    allowed = playback.available_actions(state)
    if body.action not in allowed:
        return _error(
            409,
            f"{body.action} needs an active Connect device; {playback.NO_DEVICE_REASON}",
            reason="no_device",
            devices=[_device_payload(device) for device in state.devices],
        )

    target = body.device_id or (state.device.id if state.device else None)
    try:
        result = client.command(
            body.action,
            device_id=target,
            position_ms=body.position_ms,
            volume_percent=body.volume_percent,
            start_playing=body.start_playing,
            uri=body.uri,
            context_uri=body.context_uri,
            shuffle=body.shuffle,
            repeat_state=body.repeat,
        )
    except ValueError as exc:
        return _error(422, str(exc), reason="bad_parameters")
    except Exception as exc:  # noqa: BLE001 - the reply must state the failure
        logger.warning("player command %s failed: %s", body.action, exc)
        return _error(
            502,
            f"the {body.action} call did not complete: {exc}",
            reason="command_failed",
        )

    return {
        "ok": result.accepted,
        "action": body.action,
        "detail": result.detail,
        "agrees": result.agrees,
        "status_code": result.status_code,
        "state": state_payload(result.state),
    }


# ---------------------------------------------------------------------------
# GET /features — our own table, never Spotify's
# ---------------------------------------------------------------------------


def _normalise_track_id(value: str) -> str:
    """Accept a bare id or a whole ``spotify:track:`` URI; store nothing else."""
    text = value.strip()
    prefix = "spotify:track:"
    return text[len(prefix) :] if text.startswith(prefix) else text


def features_payload(track_id: str, row: TrackFeatures) -> dict[str, Any]:
    """The stored features, with the radar's five named separately."""
    values = {
        "danceability": row.danceability,
        "energy": row.energy,
        "loudness": row.loudness,
        "speechiness": row.speechiness,
        "acousticness": row.acousticness,
        "instrumentalness": row.instrumentalness,
        "liveness": row.liveness,
        "valence": row.valence,
        "tempo": row.tempo,
    }
    return {
        "spotify_id": track_id,
        "track_id": row.track_id,
        "available": True,
        "source": "local",
        "features": values,
        "radar": {name: values[name] for name in RADAR_FEATURES},
        "tempo_ceiling": TEMPO_CEILING,
    }


@router.get(f"{BASE}/features")
async def player_features(
    spotify_id: str = Query(
        description="A Spotify track id, or its spotify:track: URI"
    ),
    db: AsyncSession = Depends(get_db),
) -> Any:
    """The *local* audio features for a track — never a call to Spotify.

    Spotify deprecated ``/audio-features`` for new applications, so the radar is
    drawn from ``track_features`` and nothing else.  A track we do not hold is a
    ``404`` with ``reason: "no_audio_features"``, which the drawer prints as
    "audio features unavailable" instead of drawing a shape out of zeros.
    """
    track_id = _normalise_track_id(spotify_id)
    if not track_id:
        return _error(422, "spotify_id is required", reason="bad_parameters")
    stmt = (
        select(TrackFeatures)
        .join(Track, Track.id == TrackFeatures.track_id)
        .where(Track.spotify_uri == f"spotify:track:{track_id}")
        .limit(1)
    )
    try:
        row = (await db.execute(stmt)).scalar_one_or_none()
    except SQLAlchemyError as exc:
        logger.warning("player features read failed: %s", exc)
        return _error(
            503,
            "the audio-feature table could not be read",
            reason="db_unavailable",
        )
    if row is None:
        return _error(
            404,
            f"no local audio features are stored for {track_id}",
            reason="no_audio_features",
            spotify_id=track_id,
        )
    return features_payload(track_id, row)
