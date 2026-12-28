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

import asyncio
import time as _time
from datetime import UTC, datetime
import hashlib
import json
import logging
import math
import re
from typing import Any

import httpx
from fastapi import APIRouter, Body, Depends, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from spotify_ai.ai.memory.provenance import MemoryProvenance, MemorySource
from spotify_ai.ai.memory.scorer import score_memory_text
from spotify_ai.db.models import (
    PlaylistUndoSnapshot,
    SavedTrack,
    Track,
    TrackFeatures,
)
from spotify_ai.db.session import async_session_factory, get_db
from spotify_ai.services import (
    instant_dj,
    liked_sync,
    playback,
    playlist_creation,
    playlist_undo,
    prompt_playlist,
    spotify_rate_limit,
    spotify_scopes,
)
from spotify_ai.services.playback import ConnectPlaybackClient, PlaybackState
from spotify_ai.services.spotify_service import SPOTIFY_API_BASE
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
        "id": track.spotify_id,
        "spotify_id": track.spotify_id,
        "uri": track.uri,
        "name": track.name,
        "artist": track.artists,
        "album": track.album,
        "cover_url": track.image_url,
        "duration_ms": track.duration_ms,
        "preview_url": track.preview_url,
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


_PLAYER_STATE_TTL_SECONDS = 5.0
_SAVED_TRACKS_TTL_SECONDS = 30.0

#: Spotify 429 circuit breaker for playback-state reads.  The cooldown honours
#: ``Retry-After`` when it is known and is otherwise a short default; it is capped
#: so a long quota ban cannot silence the player for hours (the quota guard in
#: ``spotify_rate_limit`` owns that window — this one only stops per-poll probing).
_RATE_LIMIT_DEFAULT_COOLDOWN_S = 30.0
_RATE_LIMIT_MAX_COOLDOWN_S = 120.0
_RETRY_AFTER_RE = re.compile(r"retry[-_ ]after\D{0,3}(\d+)", re.IGNORECASE)
_BREAKER_STATE_ATTR = "_player_state_breaker_until"


def _retry_after_hint(error: object) -> float:
    """``Retry-After`` seconds found in a read error, else the default cooldown."""
    match = _RETRY_AFTER_RE.search(str(error or ""))
    return float(match.group(1)) if match else _RATE_LIMIT_DEFAULT_COOLDOWN_S


def _breaker_remaining(request: Request) -> float:
    """Seconds left on this app's 429 cooldown (0 when closed)."""
    until = getattr(request.app.state, _BREAKER_STATE_ATTR, 0.0)
    return max(0.0, float(until) - _time.monotonic())


def _trip_breaker(request: Request, seconds: float) -> int:
    """Open the cooldown for ``seconds`` (clamped to 1..max); return it as an int."""
    cooldown = min(max(float(seconds), 1.0), _RATE_LIMIT_MAX_COOLDOWN_S)
    setattr(request.app.state, _BREAKER_STATE_ATTR, _time.monotonic() + cooldown)
    return math.ceil(cooldown)


def _rate_limited_payload(retry_after: int | None) -> dict[str, Any]:
    """The honest 200 body for a rate-limited read — same schema as a live state."""
    detail = (
        "Spotify playback is temporarily paused by a rate limit. Try again shortly."
    )
    return {
        "connected": True,
        "playing": False,
        "available": False,
        "is_playing": False,
        "progress_ms": 0,
        "duration_ms": 0,
        "progress_percent": 0,
        "shuffle": False,
        "repeat": "off",
        "device": None,
        "devices": [],
        "track": None,
        "controls": [],
        "read_at": datetime.now(UTC).isoformat(),
        "reason": "rate_limited",
        "detail": detail,
        "error": detail,
        "retry_after_seconds": retry_after,
    }


def _token_cache_key(token: str | None) -> str:
    if not token:
        return "anon"
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]


def _invalidate_player_state_cache(request: Request | None = None) -> None:
    if request is not None:
        setattr(request.app.state, "_player_state_cache", None)


def _invalidate_saved_tracks_cache(request: Request | None = None) -> None:
    if request is not None:
        cache = getattr(request.app.state, "_saved_tracks_cache", None)
        if isinstance(cache, dict):
            cache.clear()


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
    now = _time.monotonic()
    tok_key = _token_cache_key(access.token)
    bypass = request.query_params.get("fresh") in ("1", "true")
    poller = getattr(request.app.state, "playback_poller", None)
    if not bypass and poller is not None:
        poller_state = poller.get_snapshot()
        if poller_state is not None and poller_state.available:
            return _conditional_json(request, state_payload(poller_state))
    cached_state = getattr(request.app.state, "_player_state_cache", None)
    if (
        not bypass
        and cached_state is not None
        and cached_state[1] == tok_key
        and (now - cached_state[0]) < _PLAYER_STATE_TTL_SECONDS
    ):
        return _conditional_json(request, cached_state[2])
    breaker_s = _breaker_remaining(request)
    if breaker_s > 0:
        return _conditional_json(request, _rate_limited_payload(math.ceil(breaker_s)))
    state = await run_in_threadpool(client.read_state)
    if poller is not None:
        await poller.observe_and_dispatch(state)
    if not state.available:
        remaining = spotify_rate_limit.is_quota_blocked("read") or 0
        rate_limited = remaining > 0 or "429" in str(state.error or "")
        if rate_limited:
            # A Spotify quota pause is a temporary, expected state — not an
            # internal error.  Answer 200 with available=false so the player
            # draws its calm "unavailable" state without a failed-request
            # console error on every page load, and open the in-process
            # breaker so the pause is not re-probed on every poll.
            retry_after = _trip_breaker(
                request, remaining or _retry_after_hint(state.error)
            )
            return _conditional_json(request, _rate_limited_payload(retry_after))
        return _error(
            502,
            f"the player state could not be read: {state.error}",
            reason="read_failed",
        )
    payload = state_payload(state)
    setattr(request.app.state, "_player_state_cache", (now, tok_key, payload))
    return _conditional_json(request, payload)


#: Server-sent player state pushes at most one frame per changed snapshot; a
#: silent stream gets a heartbeat so proxies do not time it out.
_PLAYER_STREAM_TICK_SECONDS = 1.0
_PLAYER_STREAM_HEARTBEAT_SECONDS = 15.0


def _stream_state_payload(state: PlaybackState) -> dict[str, Any]:
    """State payload, folding a Spotify 429 into the honest rate-limited shape."""
    remaining = spotify_rate_limit.is_quota_blocked("read") or 0
    if remaining > 0 or (not state.available and "429" in str(state.error or "")):
        return _rate_limited_payload(
            int(math.ceil(remaining or _retry_after_hint(state.error)))
        )
    return state_payload(state)


async def _initial_stream_payload(
    request: Request,
    poller: Any,
    client: ConnectPlaybackClient | None,
) -> dict[str, Any] | None:
    """The first SSE frame: fresh poller snapshot, breaker, then one live read."""
    if poller is not None:
        snapshot = poller.get_snapshot()
        if snapshot is not None:
            return _stream_state_payload(snapshot)
    breaker_s = _breaker_remaining(request)
    if breaker_s > 0:
        return _rate_limited_payload(math.ceil(breaker_s))
    quota_s = spotify_rate_limit.is_quota_blocked("read") or 0
    if quota_s > 0:
        return _rate_limited_payload(math.ceil(quota_s))
    if client is None:  # pragma: no cover - token gating covers real requests
        return None
    state = await run_in_threadpool(client.read_state)
    if poller is not None:
        await poller.observe_and_dispatch(state)
    return _stream_state_payload(state)


async def _player_state_stream(
    request: Request,
    poller: Any,
    client: ConnectPlaybackClient | None,
    *,
    tick_s: float = _PLAYER_STREAM_TICK_SECONDS,
    heartbeat_s: float = _PLAYER_STREAM_HEARTBEAT_SECONDS,
    max_frames: int | None = None,
):
    """Yield SSE ``state`` frames whenever the shared playback snapshot changes."""
    last_encoded: str | None = None
    last_emit = 0.0
    frames = 0
    initial = await _initial_stream_payload(request, poller, client)
    if initial is not None:
        last_encoded = json.dumps(initial, sort_keys=True)
        last_emit = _time.monotonic()
        frames += 1
        yield (
            "event: state\ndata: " + json.dumps(initial, separators=(",", ":")) + "\n\n"
        )
        if max_frames is not None and frames >= max_frames:
            return

    while True:
        is_disconnected = getattr(request, "is_disconnected", None)
        if callable(is_disconnected):
            try:
                if await is_disconnected():
                    return
            except Exception:  # noqa: BLE001 - a synthetic request may not track it
                pass
        payload: dict[str, Any] | None = None
        if poller is not None:
            breaker_s = _breaker_remaining(request)
            if breaker_s > 0:
                payload = _rate_limited_payload(math.ceil(breaker_s))
            else:
                snapshot = poller.get_snapshot()
                if snapshot is not None:
                    payload = _stream_state_payload(snapshot)
        now = _time.monotonic()
        if payload is not None:
            encoded = json.dumps(payload, sort_keys=True)
            if encoded != last_encoded:
                last_encoded = encoded
                last_emit = now
                frames += 1
                yield (
                    "event: state\ndata: "
                    + json.dumps(payload, separators=(",", ":"))
                    + "\n\n"
                )
                if max_frames is not None and frames >= max_frames:
                    return
        if now - last_emit >= heartbeat_s:
            last_emit = now
            frames += 1
            yield ": heartbeat\n\n"
            if max_frames is not None and frames >= max_frames:
                return
        await asyncio.sleep(tick_s)


@router.get(f"{BASE}/stream")
async def player_stream(
    request: Request,
    access: PlaybackAccess = Depends(get_playback_access),
    client: ConnectPlaybackClient | None = Depends(get_playback_client),
) -> Any:
    """Server-Sent Events stream of the shared player snapshot (20s poll fallback)."""
    for refusal in (
        _token_gate(access),
        _scope_gate(access, "now_playing"),
    ):
        if refusal is not None:
            return refusal
    poller = getattr(request.app.state, "playback_poller", None)
    if poller is None and client is None:  # pragma: no cover - token gate covers this
        return _error(503, "no Spotify client could be built", reason="no_token")
    return StreamingResponse(
        _player_state_stream(request, poller, client),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


def _dedupe_devices(devices: list[Any]) -> list[Any]:
    """Collapse duplicate Connect entries (e.g. stale Hermes Web Player tabs).

    Preserves order while preferring an ``is_active`` instance when multiple
    devices share the same normalized ``(name, type)``.
    """
    by_key: dict[tuple[str, str], int] = {}
    deduped: list[Any] = []
    for device in devices:
        name = (getattr(device, "name", "") or "").strip().lower()
        dtype = (
            (getattr(device, "kind", None) or getattr(device, "type", "") or "")
            .strip()
            .lower()
        )
        key = (name, dtype)
        if not name:
            deduped.append(device)
            continue
        existing_idx = by_key.get(key)
        if existing_idx is None:
            by_key[key] = len(deduped)
            deduped.append(device)
        elif getattr(device, "is_active", False) and not getattr(
            deduped[existing_idx], "is_active", False
        ):
            deduped[existing_idx] = device
    return deduped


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
    devices = _dedupe_devices(await run_in_threadpool(client.read_devices))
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

    state = await run_in_threadpool(client.read_state)
    if not state.available:
        return _error(
            502,
            f"the player state could not be read before the command: {state.error}",
            reason="read_failed",
        )
    allowed = playback.available_actions(state)
    if body.action not in allowed:
        # Wave 5 · "Play" with nothing active used to dead-end in a 409 even
        # when the account listed a ready device.  Aim play/play_uri at the
        # device the caller named, else the first unrestricted one Spotify
        # lists: ``play`` becomes a transfer that resumes, ``play_uri`` plays
        # on that device directly.  Nothing listed is still the honest 409.
        auto = _auto_target(body, state)
        if auto is not None:
            return await run_in_threadpool(
                _command_reply, client, body, auto, auto=True
            )
        return _error(
            409,
            f"{body.action} needs an active Connect device; {playback.NO_DEVICE_REASON}",
            reason="no_device",
            devices=[_device_payload(device) for device in state.devices],
        )

    target = body.device_id or (state.device.id if state.device else None)
    return await run_in_threadpool(_command_reply, client, body, target)


#: The actions that may wake an idle account on a listed device.
_AUTO_TARGET_ACTIONS = frozenset({"play", "play_uri", "queue"})


def _auto_target(body: CommandRequest, state: PlaybackState) -> str | None:
    """Choose the best Connect device when none is active.

    Preference order:
    1. Explicit ``body.device_id`` from the caller.
    2. An already-active unrestricted device.
    3. ``Hermes Web Player`` (the in-browser Web Playback SDK device).
    4. The first unrestricted Connect device on the account.
    """
    if body.action not in _AUTO_TARGET_ACTIONS or not state.available:
        return None
    if body.device_id:
        return body.device_id
    unrestricted = [
        d for d in state.devices if d.id and not getattr(d, "is_restricted", False)
    ]
    if not unrestricted:
        return None
    for device in unrestricted:
        if getattr(device, "is_active", False):
            return device.id
    for device in unrestricted:
        if "hermes" in (getattr(device, "name", "") or "").lower():
            return device.id
    return unrestricted[0].id


def _command_reply(
    client: ConnectPlaybackClient,
    body: CommandRequest,
    target: str | None,
    *,
    auto: bool = False,
) -> Any:
    """Send one action at ``target`` and answer with the read-back.

    An auto-targeted ``play`` (no active device, none named by the caller)
    is sent as ``transfer`` with ``start_playing`` so Spotify resumes the
    account's last context on that device — a bare ``PUT /play`` at an idle
    device answers 404 on some clients.
    """
    action = body.action
    start_playing = body.start_playing
    if action == "play" and target and body.device_id is None and auto:
        action = "transfer"
        start_playing = True
    try:
        result = client.command(
            action,
            device_id=target,
            position_ms=body.position_ms,
            volume_percent=body.volume_percent,
            start_playing=start_playing,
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
    """Accept a bare id, Spotify URL, or ``spotify:track:`` URI."""
    raw = str(value or "").strip()
    if raw.startswith("spotify:track:"):
        return raw.rsplit(":", 1)[-1]
    if "open.spotify.com/track/" in raw:
        return raw.rsplit("/", 1)[-1].split("?", 1)[0]
    return raw


def _normalise_track_uri(value: str) -> str | None:
    tid = _normalise_track_id(value)
    return f"spotify:track:{tid}" if tid else None


def _normalise_playlist_id(value: str) -> str:
    """Accept a bare id, Spotify URL, or ``spotify:playlist:`` URI."""
    raw = str(value or "").strip()
    if raw.startswith("spotify:playlist:"):
        return raw.rsplit(":", 1)[-1]
    if "open.spotify.com/playlist/" in raw:
        return raw.rsplit("/", 1)[-1].split("?", 1)[0]
    return raw


async def _sync_liked_track_local(spotify_id: str, liked: bool) -> None:
    """Best-effort upsert/delete in Postgres ``saved_tracks`` when the track exists locally."""
    uri = f"spotify:track:{spotify_id}"
    try:
        async with async_session_factory() as session:
            track_id = (
                await session.execute(
                    select(Track.id).where(Track.spotify_uri == uri).limit(1)
                )
            ).scalar_one_or_none()
            if track_id is None:
                return
            if liked:
                existing = (
                    await session.execute(
                        select(SavedTrack.id)
                        .where(SavedTrack.track_id == track_id)
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if existing is None:
                    session.add(
                        SavedTrack(track_id=track_id, added_at=datetime.now(UTC))
                    )
            else:
                await session.execute(
                    delete(SavedTrack).where(SavedTrack.track_id == track_id)
                )
            await session.commit()
    except Exception:  # noqa: BLE001 — unit tests may omit live DB
        logger.debug(
            "Local saved_tracks sync skipped for %s", spotify_id, exc_info=True
        )


async def _local_saved_map(track_ids: list[str]) -> dict[str, bool]:
    result = {tid: False for tid in track_ids}
    if not track_ids:
        return result
    uris = [f"spotify:track:{tid}" for tid in track_ids]
    try:
        async with async_session_factory() as session:
            rows = (
                (
                    await session.execute(
                        select(Track.spotify_uri)
                        .join(SavedTrack, SavedTrack.track_id == Track.id)
                        .where(Track.spotify_uri.in_(uris))
                    )
                )
                .scalars()
                .all()
            )
        for uri in rows:
            tid = _normalise_track_id(str(uri or ""))
            if tid in result:
                result[tid] = True
    except Exception:  # noqa: BLE001
        pass
    return result


async def _mirror_taste_signal(
    memory_store: Any,
    content: str,
    *,
    rule: str,
    session_id: str = "default",
    confidence: float = 0.92,
) -> None:
    if memory_store is None or not content.strip():
        return
    score, mood = score_memory_text(content)
    try:
        await memory_store.store_memory(
            session_id,
            "preference",
            content,
            provenance=MemoryProvenance(
                source=MemorySource.CHAT,
                observed_at=datetime.now(UTC),
                confidence=confidence,
                rule=rule,
            ),
            sentiment_score=score,
            mood_tag=mood,
        )
    except Exception:  # noqa: BLE001 — taste telemetry never fails user action
        logger.warning("Failed mirroring taste signal (%s)", rule, exc_info=True)


async def toggle_liked_track(
    *,
    access: PlaybackAccess,
    spotify_id: str,
    liked: bool,
    track_name: str = "",
    artist_name: str = "",
    memory_store: Any = None,
    session_id: str = "default",
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Shared canonical Liked Songs saver/remover across REST API and chat agent."""
    _invalidate_saved_tracks_cache()
    tid = _normalise_track_id(spotify_id)
    if not tid:
        return {
            "ok": False,
            "status_code": 422,
            "reason": "bad_parameters",
            "detail": "spotify_id or uri is required",
        }
    if not access.token:
        return {
            "ok": False,
            "status_code": 503,
            "reason": "no_token",
            "detail": "No Spotify token is available",
        }
    cap = access.report.capability("library_write") if access.report else None
    if cap is not None and not cap.enabled:
        if not access.report.measured or not cap.missing:
            return {
                "ok": False,
                "status_code": 403,
                "reason": "scopes_unmeasured",
                "missing": [],
                "detail": cap.reason,
            }
        return {
            "ok": False,
            "status_code": 403,
            "reason": "missing_scope",
            "missing": list(cap.missing),
            "detail": f"{cap.label} needs {', '.join(cap.missing)}",
        }

    method = "PUT" if liked else "DELETE"
    headers = {"Authorization": f"Bearer {access.token}"}
    params = {"uris": f"spotify:track:{tid}"}
    try:
        if http_client is not None:
            resp = await http_client.request(
                method,
                f"{SPOTIFY_API_BASE}/me/library",
                headers=headers,
                params=params,
            )
        else:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.request(
                    method,
                    f"{SPOTIFY_API_BASE}/me/library",
                    headers=headers,
                    params=params,
                )
    except httpx.HTTPError as exc:
        return {
            "ok": False,
            "status_code": 502,
            "reason": "spotify_unreachable",
            "detail": f"Spotify Web API request failed: {exc}",
        }

    if resp.status_code not in (200, 204):
        return {
            "ok": False,
            "status_code": resp.status_code if resp.status_code >= 400 else 502,
            "reason": "spotify_status",
            "detail": f"Spotify /me/library returned HTTP {resp.status_code}",
        }

    await _sync_liked_track_local(tid, liked)
    if liked and memory_store is not None:
        label = track_name.strip() or tid
        artist = artist_name.strip()
        note = (
            f"Saved '{label}'"
            + (f" by {artist}" if artist else "")
            + " to Liked Songs."
        )
        await _mirror_taste_signal(
            memory_store, note, rule="liked song save", session_id=session_id
        )

    return {"ok": True, "spotify_id": tid, "liked": liked}


class LikeRequest(BaseModel):
    spotify_id: str | None = Field(default=None, max_length=256)
    uri: str | None = Field(default=None, max_length=256)
    name: str = Field(default="", max_length=256)
    artist: str = Field(default="", max_length=256)


class BulkLikeRequest(BaseModel):
    """v4 · save or unsave up to 100 tracks in one request."""

    spotify_ids: list[str] = Field(..., min_length=1, max_length=100)
    liked: bool = True


class CreatePlaylistRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: str = Field(default="", max_length=300)
    public: bool = False
    uris: list[str] = Field(default_factory=list, max_length=100)


class PromptPlaylistRequest(BaseModel):
    """v5 · build a playlist from a natural-language prompt."""

    prompt: str = Field(min_length=5, max_length=2000)
    create: bool = True
    preview: bool = False
    previous_tracks: list[dict[str, Any]] = Field(default_factory=list)


class RefinePlaylistRequest(BaseModel):
    """v5 · refine an existing prompted playlist with new instructions."""

    prompt: str = Field(default="", max_length=2000)
    instruction: str = Field(min_length=2, max_length=1000)
    previous_tracks: list[dict[str, Any]] = Field(default_factory=list)
    preview: bool = False
    accepted_uris: list[str] | None = Field(default=None, max_length=100)
    rejected_uris: list[str] = Field(default_factory=list, max_length=100)


class UndoPlaylistRequest(BaseModel):
    """Optional explicit snapshot id; omitted means the latest active one."""

    snapshot_id: int | None = None


class RenamePlaylistRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=300)


class AddPlaylistTracksRequest(BaseModel):
    uris: list[str] = Field(default_factory=list, max_length=100)
    uri: str | None = Field(default=None, max_length=256)
    name: str = Field(default="", max_length=256)
    artist: str = Field(default="", max_length=256)


def _memory_store_from(request: Request) -> Any:
    cs = getattr(request.app.state, "chat_services", None)
    return getattr(cs, "memory_store", None) if cs is not None else None


@router.get(f"{BASE}/saved")
async def player_saved_tracks(
    request: Request,
    ids: str = Query(..., description="Comma-separated Spotify track ids or URIs"),
    access: PlaybackAccess = Depends(get_playback_access),
) -> Any:
    """Check whether tracks are saved in the owner's Liked Songs."""
    gate = _token_gate(access)
    if gate is not None:
        return gate

    if access.report.measured and not access.report.grants_raw("user-library-read"):
        return _error(
            403,
            "Checking Liked Songs requires user-library-read",
            reason="missing_scope",
            missing_scopes=["user-library-read"],
        )

    clean_ids: list[str] = []
    for raw in ids.split(","):
        tid = _normalise_track_id(raw)
        if tid and tid not in clean_ids:
            clean_ids.append(tid)
    clean_ids = clean_ids[:50]
    if not clean_ids:
        return {"saved": {}, "source": "spotify"}

    saved_cache: dict[tuple[str, tuple[str, ...]], tuple[float, dict[str, Any]]] = (
        getattr(request.app.state, "_saved_tracks_cache", None)
    )
    if saved_cache is None:
        saved_cache = {}
        setattr(request.app.state, "_saved_tracks_cache", saved_cache)

    cache_key = (_token_cache_key(access.token), tuple(sorted(clean_ids)))
    now = _time.monotonic()
    cached = saved_cache.get(cache_key)
    if cached is not None and (now - cached[0]) < _SAVED_TRACKS_TTL_SECONDS:
        return cached[1]

    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.get(
                f"{SPOTIFY_API_BASE}/me/library/contains",
                headers={"Authorization": f"Bearer {access.token}"},
                params={"uris": ",".join(f"spotify:track:{tid}" for tid in clean_ids)},
            )
        if resp.status_code == 200:
            flags = resp.json()
            if isinstance(flags, list) and len(flags) == len(clean_ids):
                result = {
                    "saved": {tid: bool(flag) for tid, flag in zip(clean_ids, flags)},
                    "source": "spotify",
                }
                saved_cache[cache_key] = (now, result)
                return result
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("Spotify /me/library/contains fallback to local DB: %s", exc)

    local_result = {"saved": await _local_saved_map(clean_ids), "source": "local"}
    saved_cache[cache_key] = (now, local_result)
    return local_result


@router.post(f"{BASE}/sync-liked")
async def player_sync_liked(
    request: Request,
    access: PlaybackAccess = Depends(get_playback_access),
) -> Any:
    """Manually run the top-50 native Liked Songs diff (P3.3)."""
    gate = _token_gate(access)
    if gate is not None:
        return gate
    if access.report.measured and not access.report.grants_raw("user-library-read"):
        return _error(
            403,
            "Syncing Liked Songs requires user-library-read",
            reason="missing_scope",
            missing_scopes=["user-library-read"],
        )
    memory_store = _memory_store_from(request)

    async def _mirror(item: dict[str, Any]) -> None:
        await _mirror_taste_signal(
            memory_store,
            f"Liked \u201c{item.get('name')}\u201d by {item.get('artist')} in native Spotify.",
            rule="native liked diff",
        )

    try:
        async with async_session_factory() as session:
            result = await liked_sync.sync_liked_tracks(
                session, access.token or "", on_new_liked=_mirror
            )
            await session.commit()
    except SQLAlchemyError as exc:
        logger.warning("Native liked sync failed: %s", exc)
        return _error(
            503,
            "Could not persist the Liked Songs diff right now.",
            reason="db_unavailable",
        )
    if not result.get("ok"):
        return _error(
            int(result.get("status") or 502),
            "Could not read Liked Songs from Spotify.",
            reason=str(result.get("reason") or "spotify_status"),
            detail=result.get("detail"),
        )
    return result


@router.put(f"{BASE}/like")
async def player_like_track(
    request: Request,
    body: LikeRequest,
    access: PlaybackAccess = Depends(get_playback_access),
) -> Any:
    """Save a track to Spotify Liked Songs and mirror positive signal to Hindsight."""
    for gate in (_token_gate(access), _scope_gate(access, "library_write")):
        if gate is not None:
            return gate
    raw = body.spotify_id or body.uri or ""
    result = await toggle_liked_track(
        access=access,
        spotify_id=raw,
        liked=True,
        track_name=body.name,
        artist_name=body.artist,
        memory_store=_memory_store_from(request),
    )
    if not result.get("ok"):
        return _error(
            int(result.get("status_code") or 502),
            str(result.get("detail") or "Like request failed"),
            reason=str(result.get("reason") or "command_failed"),
            missing_scopes=result.get("missing") or [],
        )
    return result


@router.delete(f"{BASE}/like")
async def player_unlike_track(
    request: Request,
    spotify_id: str | None = Query(default=None),
    uri: str | None = Query(default=None),
    body: LikeRequest | None = Body(default=None),
    access: PlaybackAccess = Depends(get_playback_access),
) -> Any:
    """Remove a track from Spotify Liked Songs."""
    for gate in (_token_gate(access), _scope_gate(access, "library_write")):
        if gate is not None:
            return gate
    raw = (
        spotify_id
        or uri
        or (body.spotify_id if body else None)
        or (body.uri if body else None)
        or ""
    )
    result = await toggle_liked_track(
        access=access,
        spotify_id=raw,
        liked=False,
    )
    if not result.get("ok"):
        return _error(
            int(result.get("status_code") or 502),
            str(result.get("detail") or "Unlike request failed"),
            reason=str(result.get("reason") or "command_failed"),
            missing_scopes=result.get("missing") or [],
        )
    return result


@router.post("/api/spotify/like/bulk")
async def player_bulk_like_tracks(
    request: Request,
    body: BulkLikeRequest,
    access: PlaybackAccess = Depends(get_playback_access),
) -> Any:
    """Save/un-save several tracks, reporting each outcome separately.

    Partial success is a normal outcome: one expired URI must not roll back the
    saves that did work.  The response always says how many succeeded.
    """
    for gate in (_token_gate(access), _scope_gate(access, "library_write")):
        if gate is not None:
            return gate
    seen: set[str] = set()
    ids: list[str] = []
    for raw in body.spotify_ids:
        tid = _normalise_track_id(raw)
        if tid and tid not in seen:
            seen.add(tid)
            ids.append(tid)
    if not ids:
        return _error(
            422, "No usable Spotify track ids in the request", reason="bad_parameters"
        )

    memory_store = _memory_store_from(request)
    results: list[dict[str, Any]] = []
    async with httpx.AsyncClient(timeout=15.0) as client:
        for tid in ids:
            result = await toggle_liked_track(
                access=access,
                spotify_id=tid,
                liked=body.liked,
                memory_store=memory_store if body.liked else None,
                http_client=client,
            )
            results.append(
                {
                    "spotify_id": tid,
                    "ok": bool(result.get("ok")),
                    "detail": str(result.get("detail") or ""),
                    "reason": str(result.get("reason") or ""),
                }
            )
    succeeded = sum(1 for row in results if row["ok"])
    payload = {
        "ok": succeeded == len(results),
        "partial": 0 < succeeded < len(results),
        "liked": body.liked,
        "requested": len(results),
        "succeeded": succeeded,
        "failed": len(results) - succeeded,
        "results": results,
    }
    if succeeded == 0:
        first = results[0] if results else {}
        return _error(
            int(first.get("status_code") or 502) if isinstance(first, dict) else 502,
            str(first.get("detail") or "No track could be saved"),
            reason=str(first.get("reason") or "command_failed"),
        )
    return payload


@router.get("/api/spotify/playlists/mine")
async def list_owner_playlists(
    limit: int = Query(default=50, ge=1, le=50),
    access: PlaybackAccess = Depends(get_playback_access),
) -> Any:
    """List the owner's Spotify playlists for the mobile Add-to-Playlist picker."""
    for gate in (_token_gate(access), _scope_gate(access, "playlist_read")):
        if gate is not None:
            return gate

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(
                f"{SPOTIFY_API_BASE}/me/playlists",
                headers={"Authorization": f"Bearer {access.token}"},
                params={"limit": limit},
            )
        if resp.status_code == 200:
            payload = resp.json()
            items = payload.get("items") or []
            playlists = []
            for pl in items:
                if not isinstance(pl, dict) or not pl.get("id"):
                    continue
                imgs = pl.get("images") or []
                img = imgs[0].get("url") if imgs and isinstance(imgs[0], dict) else None
                tracks_meta = pl.get("tracks") or {}
                owner_meta = pl.get("owner") or {}
                ext_urls = pl.get("external_urls") or {}
                playlists.append(
                    {
                        "id": pl["id"],
                        "name": pl.get("name") or "Untitled playlist",
                        "track_count": int(tracks_meta.get("total") or 0),
                        "image_url": img,
                        "owner": owner_meta.get("display_name")
                        or owner_meta.get("id")
                        or "",
                        "public": bool(pl.get("public")),
                        "url": ext_urls.get("spotify") or "",
                    }
                )
            return {"playlists": playlists, "source": "spotify"}
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning(
            "Spotify /me/playlists failed, falling back to local DB: %s", exc
        )

    try:
        async with async_session_factory() as session:
            rows = (
                (
                    await session.execute(
                        text(
                            """
                        SELECT spotify_id, name, track_count
                        FROM user_playlists
                        ORDER BY last_modified DESC NULLS LAST, id DESC
                        LIMIT :lim
                        """
                        ),
                        {"lim": limit},
                    )
                )
                .mappings()
                .all()
            )
        playlists_out: list[dict[str, Any]] = []
        for r in rows:
            pid = _normalise_playlist_id(str(r.get("spotify_id") or ""))
            if not pid:
                continue
            playlists_out.append(
                {
                    "id": pid,
                    "name": r["name"],
                    "track_count": int(r["track_count"] or 0),
                    "image_url": None,
                    "owner": "",
                    "public": False,
                    "url": f"https://open.spotify.com/playlist/{pid}",
                }
            )
        return {
            "playlists": playlists_out,
            "source": "local",
        }
    except Exception:  # noqa: BLE001
        return {"playlists": [], "source": "local"}


@router.post("/api/spotify/playlists/create")
async def create_owner_playlist(
    request: Request,
    body: CreatePlaylistRequest,
    access: PlaybackAccess = Depends(get_playback_access),
) -> Any:
    """Create a Spotify playlist and optionally populate initial tracks."""
    for gate in (_token_gate(access), _scope_gate(access, "playlist_write")):
        if gate is not None:
            return gate

    clean_uris = [u for u in (_normalise_track_uri(raw) for raw in body.uris) if u]
    created = await playlist_creation.create_playlist(
        access.token or "",
        name=body.name.strip(),
        description=body.description.strip(),
        track_uris=clean_uris,
        is_public=body.public,
    )
    if not created.get("ok"):
        err = created.get("error") or {}
        return _error(
            int(err.get("status") or 502),
            str(err.get("detail") or "Failed to create playlist"),
            reason=str(err.get("reason") or "spotify_status"),
            missing_scopes=err.get("missing") or [],
        )

    await _mirror_taste_signal(
        _memory_store_from(request),
        f"Created Spotify playlist '{created.get('name') or body.name}' ({len(clean_uris)} tracks).",
        rule="playlist created via player",
    )
    return {"ok": True, "playlist": created}


def _prompt_playlist_llm(request: Request) -> Any:
    cs = getattr(request.app.state, "chat_services", None)
    return getattr(cs, "llm", None) if cs is not None else None


@router.get("/api/spotify/playlists/prompt/examples")
async def prompted_playlist_examples(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> Any:
    """LLM-generated prompt suggestions for the Prompted Playlist panel."""
    llm = _prompt_playlist_llm(request)
    if llm is None:
        return {"examples": list(prompt_playlist._EXAMPLES_FALLBACK)}
    examples = await prompt_playlist.generate_prompt_examples(llm, db)
    return {"examples": examples}


@router.post("/api/spotify/playlists/prompt")
async def create_prompted_playlist(
    request: Request,
    body: PromptPlaylistRequest,
    access: PlaybackAccess = Depends(get_playback_access),
    db: AsyncSession = Depends(get_db),
) -> Any:
    """Generate a heavily-reasoned playlist from a prompt and create it."""
    llm = _prompt_playlist_llm(request)
    if llm is None:
        return _error(
            503,
            "No LLM rail is configured yet — connect a model in Settings.",
            reason="no_llm",
        )
    plan = await prompt_playlist.generate_plan(
        llm,
        prompt=body.prompt,
        db=db,
        token=access.token,
    )
    if not plan.get("ok"):
        return JSONResponse(
            status_code=200,
            content={
                "ok": False,
                "error": {
                    "reason": plan.get("reason") or "generation_failed",
                    "detail": plan.get("detail") or "Could not generate a playlist",
                },
            },
        )

    created: dict[str, Any] | None = None
    create_error: dict[str, Any] | None = None
    diff = prompt_playlist.compute_playlist_diff(body.previous_tracks, plan["tracks"])
    if body.preview:
        return {
            "ok": True,
            "preview": True,
            "created": False,
            "plan": plan,
            "diff": diff,
            "playlist": None,
            "create_error": None,
        }
    if body.create and plan.get("uris"):
        created = await playlist_creation.create_playlist(
            access.token or "",
            name=plan["name"],
            description=plan["description"],
            track_uris=plan["uris"],
        )
        if not created.get("ok"):
            create_error = created.get("error") or {
                "reason": "spotify_status",
                "detail": "Could not create the playlist",
            }
        else:
            note = (
                f"Prompted playlist '{created.get('name') or plan['name']}' "
                f"({plan['resolved_count']} tracks) requested with: "
                f"{body.prompt.strip()[:280]}. Strategy: {plan.get('strategy', '')[:300]}"
            )
            await _mirror_taste_signal(
                _memory_store_from(request),
                note,
                rule="prompted playlist",
            )
    elif body.create and not plan.get("uris"):
        create_error = {
            "reason": "no_resolved_tracks",
            "detail": "No suggested track could be matched to Spotify.",
        }

    return {
        "ok": created is not None and bool(created.get("ok")),
        "preview": False,
        "plan": plan,
        "diff": diff,
        "created": bool(created and created.get("ok")),
        "playlist": created if created and created.get("ok") else None,
        "create_error": create_error,
    }


@router.post("/api/spotify/playlists/{playlist_id}/refine")
async def refine_prompted_playlist(
    playlist_id: str,
    request: Request,
    body: RefinePlaylistRequest,
    access: PlaybackAccess = Depends(get_playback_access),
    db: AsyncSession = Depends(get_db),
) -> Any:
    """Refine a prompted playlist with heavier reasoning and replace its tracks."""
    llm = _prompt_playlist_llm(request)
    if llm is None:
        return _error(
            503,
            "No LLM rail is configured yet — connect a model in Settings.",
            reason="no_llm",
        )
    clean_pid = _normalise_playlist_id(playlist_id)
    if not clean_pid:
        return _error(422, "Invalid playlist id", reason="bad_parameters")

    previous = list(body.previous_tracks)
    if not previous and access.token:
        previous = await prompt_playlist.fetch_playlist_tracks(access.token, clean_pid)
    plan = await prompt_playlist.generate_plan(
        llm,
        prompt=body.prompt or "Refine this playlist",
        db=db,
        token=access.token,
        refinement=body.instruction,
        previous_tracks=previous,
    )
    if not plan.get("ok"):
        return JSONResponse(
            status_code=200,
            content={
                "ok": False,
                "error": {
                    "reason": plan.get("reason") or "generation_failed",
                    "detail": plan.get("detail") or "Could not refine the playlist",
                },
            },
        )

    diff = prompt_playlist.compute_playlist_diff(previous, plan["tracks"])
    if body.preview:
        return {
            "ok": True,
            "preview": True,
            "updated": False,
            "plan": plan,
            "diff": diff,
            "playlist_id": clean_pid,
            "url": f"https://open.spotify.com/playlist/{clean_pid}",
            "update_error": None,
        }

    proposed_uris = [
        uri
        for uri in (_normalise_track_uri(raw) for raw in plan.get("uris") or [])
        if uri
    ]
    accepted = (
        {
            uri
            for uri in (_normalise_track_uri(raw) for raw in (body.accepted_uris or []))
            if uri
        }
        if body.accepted_uris is not None
        else None
    )
    rejected = {
        uri for uri in (_normalise_track_uri(raw) for raw in body.rejected_uris) if uri
    }
    target_uris = [
        uri
        for uri in proposed_uris
        if (accepted is None or uri in accepted) and uri not in rejected
    ]
    updated = await playlist_creation.replace_playlist_tracks(
        access.token or "", clean_pid, target_uris
    )
    update_error: dict[str, Any] | None = None
    readback: list[dict[str, str]] = []
    verified = False
    undo_payload: dict[str, Any] | None = None
    if updated.get("ok"):
        readback = await prompt_playlist.fetch_playlist_tracks(
            access.token or "", clean_pid
        )
        readback_uris = [
            str(row.get("uri") or "") for row in readback if row.get("uri")
        ]
        verified = readback_uris == target_uris
        if not readback_uris and not target_uris:
            verified = True
        previous_uris = [str(row.get("uri")) for row in previous if row.get("uri")]
        try:
            undo_payload = await playlist_undo.record_snapshot(
                db,
                playlist_id=clean_pid,
                playlist_name=(body.prompt or "playlist")[:100],
                previous_uris=previous_uris,
                new_uris=target_uris,
                reason=body.instruction.strip()[:200],
            )
        except Exception as exc:  # noqa: BLE001 — snapshot must not lose the edit
            logger.warning("Playlist undo snapshot could not be stored: %s", exc)
        note = (
            f"Refined prompted playlist {clean_pid} with: {body.instruction.strip()[:280]}. "
            f"Now {len(target_uris)} tracks. Changes: {plan.get('changes', '')[:300]}"
        )
        await _mirror_taste_signal(
            _memory_store_from(request),
            note,
            rule="prompted playlist refine",
        )
    else:
        update_error = updated.get("error") or {
            "reason": "spotify_status",
            "detail": "Could not update the playlist",
        }
    return {
        "ok": bool(updated.get("ok")),
        "preview": False,
        "plan": plan,
        "diff": diff,
        "updated": bool(updated.get("ok")),
        "playlist_id": clean_pid,
        "url": f"https://open.spotify.com/playlist/{clean_pid}",
        "update_error": update_error,
        "verified": verified,
        "readback": readback,
        "snapshot_id": updated.get("snapshot_id"),
        "undo": undo_payload,
        "undo_token": undo_payload.get("id") if undo_payload else None,
    }


@router.post("/api/spotify/playlists/{playlist_id}/undo")
async def undo_owner_playlist_edit(
    playlist_id: str,
    request: Request,
    body: UndoPlaylistRequest | None = Body(default=None),
    access: PlaybackAccess = Depends(get_playback_access),
    db: AsyncSession = Depends(get_db),
) -> Any:
    """Restore the pre-edit track list from the latest 24h snapshot (P2.4)."""
    for gate in (_token_gate(access), _scope_gate(access, "playlist_write")):
        if gate is not None:
            return gate
    clean_pid = _normalise_playlist_id(playlist_id)
    if not clean_pid:
        return _error(422, "Invalid playlist id", reason="bad_parameters")

    snapshot = None
    if body and body.snapshot_id is not None:
        snapshot = (
            await db.execute(
                select(PlaylistUndoSnapshot)
                .where(
                    PlaylistUndoSnapshot.id == body.snapshot_id,
                    PlaylistUndoSnapshot.playlist_id == clean_pid,
                    PlaylistUndoSnapshot.undone_at.is_(None),
                )
                .limit(1)
            )
        ).scalar_one_or_none()
    if snapshot is None:
        snapshot = await playlist_undo.latest_active_snapshot(db, clean_pid)
    if snapshot is None:
        return _error(
            404,
            "No playlist Undo is available within the last 24 hours.",
            reason="no_undo_snapshot",
        )

    restored = await playlist_creation.replace_playlist_tracks(
        access.token or "", clean_pid, list(snapshot.previous_uris or [])
    )
    if not restored.get("ok"):
        err = restored.get("error") or {}
        return _error(
            int(err.get("status") or 502),
            str(err.get("detail") or "Could not restore the playlist"),
            reason=str(err.get("reason") or "spotify_status"),
            missing_scopes=err.get("missing") or [],
        )
    await playlist_undo.mark_undone(db, snapshot)
    await _mirror_taste_signal(
        _memory_store_from(request),
        f"Undid a playlist edit on {clean_pid}; restored {len(snapshot.previous_uris or [])} tracks.",
        rule="playlist undo",
    )
    return {
        "ok": True,
        "playlist_id": clean_pid,
        "restored_count": len(snapshot.previous_uris or []),
        "snapshot_id": snapshot.id,
        "url": f"https://open.spotify.com/playlist/{clean_pid}",
    }


@router.post("/api/spotify/playlists/{playlist_id}/rename")
async def rename_owner_playlist(
    playlist_id: str,
    request: Request,
    body: RenamePlaylistRequest,
    access: PlaybackAccess = Depends(get_playback_access),
) -> Any:
    """Rename (and optionally re-describe) an owner playlist."""
    for gate in (_token_gate(access), _scope_gate(access, "playlist_write")):
        if gate is not None:
            return gate
    clean_pid = _normalise_playlist_id(playlist_id)
    if not clean_pid:
        return _error(422, "Invalid playlist id", reason="bad_parameters")
    result = await playlist_creation.update_playlist_details(
        access.token or "", clean_pid, body.name.strip(), body.description
    )
    if not result.get("ok"):
        err = result.get("error") or {}
        return _error(
            int(err.get("status") or 502),
            str(err.get("detail") or "Could not rename playlist"),
            reason=str(err.get("reason") or "spotify_status"),
            missing_scopes=err.get("missing") or [],
        )
    await _mirror_taste_signal(
        _memory_store_from(request),
        f"Renamed Spotify playlist {clean_pid} to '{body.name.strip()}'.",
        rule="playlist rename",
    )
    return {
        "ok": True,
        "playlist_id": clean_pid,
        "name": body.name.strip(),
        "url": f"https://open.spotify.com/playlist/{clean_pid}",
    }


@router.post("/api/spotify/playlists/{playlist_id}/tracks")
async def add_tracks_to_owner_playlist(
    playlist_id: str,
    request: Request,
    body: AddPlaylistTracksRequest,
    access: PlaybackAccess = Depends(get_playback_access),
) -> Any:
    """Add one or more tracks to an existing Spotify playlist."""
    for gate in (_token_gate(access), _scope_gate(access, "playlist_write")):
        if gate is not None:
            return gate

    raw_list = list(body.uris)
    if body.uri:
        raw_list.append(body.uri)
    clean_uris = [u for u in (_normalise_track_uri(raw) for raw in raw_list) if u]
    if not clean_uris:
        return _error(
            422, "At least one track URI or id is required", reason="bad_parameters"
        )

    clean_pid = _normalise_playlist_id(playlist_id)
    if not clean_pid:
        return _error(422, "Invalid playlist id", reason="bad_parameters")

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await spotify_rate_limit.spotify_request_async(
                client,
                "POST",
                f"{SPOTIFY_API_BASE}/playlists/{clean_pid}/items",
                headers={
                    "Authorization": f"Bearer {access.token}",
                    "Content-Type": "application/json",
                },
                json={"uris": clean_uris[:100]},
            )
    except httpx.HTTPError as exc:
        return _error(
            502, f"Spotify request failed: {exc}", reason="spotify_unreachable"
        )

    if resp.status_code not in (200, 201):
        extra: dict[str, Any] = {}
        if resp.status_code == 429:
            extra["retry_after"] = spotify_rate_limit.parse_retry_after(resp, 1)
            extra["reason"] = "rate_limited"
        return _error(
            resp.status_code if resp.status_code >= 400 else 502,
            f"Spotify returned HTTP {resp.status_code}",
            reason=str(extra.pop("reason", "spotify_status")),
            **extra,
        )

    label = body.name.strip() or f"{len(clean_uris)} track(s)"
    artist = body.artist.strip()
    note = (
        f"Added '{label}'"
        + (f" by {artist}" if artist else "")
        + f" to playlist {playlist_id}."
    )
    await _mirror_taste_signal(
        _memory_store_from(request),
        note,
        rule="playlist track save",
    )
    try:
        snap = resp.json().get("snapshot_id")
    except ValueError:
        snap = None
    return {
        "ok": True,
        "playlist_id": playlist_id,
        "added": len(clean_uris[:100]),
        "snapshot_id": snap,
    }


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


# ---------------------------------------------------------------------------
# Roadmap v7 P1.2 & P1.3 · Instant Mood/Radio DJ & 1-Tap Diff Track Swap
# ---------------------------------------------------------------------------


class DJMixRequest(BaseModel):
    """Natural-language Instant Spotify DJ request."""

    prompt: str = Field(..., min_length=1, max_length=300)
    mood: str = Field("", max_length=80)
    artist: str = Field("", max_length=120)
    limit: int = Field(6, ge=1, le=20)
    auto_play: bool = True
    device_id: str | None = None


class SwapTrackRequest(BaseModel):
    """Request a single fresh un-picked track to replace one slot in a diff card."""

    prompt: str = Field("", max_length=300)
    artist: str = Field("", max_length=120)
    exclude_uris: list[str] = Field(default_factory=list)


@router.post(f"{BASE}/dj")
async def player_instant_dj(
    request: Request,
    body: DJMixRequest,
    access: PlaybackAccess = Depends(get_playback_access),
    client: ConnectPlaybackClient | None = Depends(get_playback_client),
    db: AsyncSession = Depends(get_db),
) -> Any:
    """Resolve mood/artist tracks, auto-wake a Connect device, play #1 & queue the rest."""
    tracks = await instant_dj.select_dj_tracks(
        db,
        prompt=body.prompt,
        mood=body.mood,
        artist=body.artist,
        limit=body.limit,
    )
    if not tracks:
        return _error(
            404,
            "No matching tracks found in your library for that vibe yet.",
            reason="no_matching_tracks",
        )

    started = False
    queued_count = 0
    device_payload: dict[str, Any] | None = None
    reason: str | None = None
    detail = f"Selected {len(tracks)} track(s) for '{body.prompt.strip()}'."

    quota_rem = spotify_rate_limit.is_quota_blocked("write")
    if not body.auto_play:
        reason = "preview_only"
    elif quota_rem and quota_rem > 0:
        reason = "quota_exceeded"
        detail = (
            f"Prepared {len(tracks)} track(s), but Spotify playback writes are paused "
            f"({math.ceil(quota_rem)}s cooldown)."
        )
    elif client is not None and access.token:
        state = await run_in_threadpool(client.read_state)
        target_id = (
            instant_dj.pick_preferred_device_id(
                list(state.devices), explicit_device_id=body.device_id
            )
            if state.available
            else body.device_id
        )
        if not target_id:
            reason = "no_device"
            detail = (
                f"Prepared {len(tracks)} track(s). Open Spotify or tap the player bar "
                "to wake Hermes Web Player, then tap Play."
            )
        else:
            matched_dev = next(
                (d for d in (state.devices or []) if d.id == target_id), None
            )
            if matched_dev is not None:
                device_payload = _device_payload(matched_dev)
            first_uri = tracks[0]["uri"]
            play_res = await run_in_threadpool(
                client.command,
                "play_uri",
                uri=first_uri,
                device_id=target_id,
            )
            started = bool(getattr(play_res, "ok", False))
            if started:
                for extra in tracks[1 : min(len(tracks), 6)]:
                    q_res = await run_in_threadpool(
                        client.command,
                        "queue",
                        uri=extra["uri"],
                        device_id=target_id,
                    )
                    if getattr(q_res, "ok", False):
                        queued_count += 1
                _invalidate_player_state_cache(request)
                detail = (
                    f"Now playing {tracks[0]['name']} and queued {queued_count} more."
                    if queued_count
                    else f"Now playing {tracks[0]['name']}."
                )
            else:
                reason = "playback_failed"
                detail = (
                    f"Prepared {len(tracks)} track(s), but playback could not start: "
                    f"{getattr(play_res, 'detail', '') or 'no active device'}"
                )
    else:
        reason = "no_token"

    return {
        "ok": True,
        "type": "dj_mix",
        "title": body.prompt.strip()[:80],
        "prompt": body.prompt.strip(),
        "started": started,
        "queued_count": queued_count,
        "device": device_payload,
        "tracks": tracks,
        "detail": detail,
        "reason": reason,
    }


@router.post("/api/spotify/playlists/swap-track")
async def swap_playlist_diff_track(
    body: SwapTrackRequest,
    db: AsyncSession = Depends(get_db),
) -> Any:
    """Return one fresh un-picked track from the owner's library for 1-tap Swap."""
    candidates = await instant_dj.select_dj_tracks(
        db,
        prompt=body.prompt,
        artist=body.artist,
        limit=1,
        exclude_uris=body.exclude_uris,
    )
    if not candidates:
        return {"ok": False, "track": None, "reason": "no_candidates"}
    return {"ok": True, "track": candidates[0]}
