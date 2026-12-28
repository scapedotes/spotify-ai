"""F-3 · the now-playing strip's Spotify **Connect** read and its transport controls.

The owner's account is Premium (DECIDED 2026-09-26), so the strip is a real
player and not a display: it reads what is playing, and its controls issue
``user-modify-playback-state`` calls.  Three decisions are in this module, and
each one is a failure the item's acceptance criteria name.

**Every control reads the device state back.**  Spotify answers a modify call
with ``204`` and no body, so the response cannot be trusted for anything but
"the request was accepted".  :meth:`ConnectPlaybackClient.command` therefore
issues the modify request and *then* calls :meth:`read_state`, and
:class:`TransportResult` carries both halves plus a verdict
(:attr:`TransportResult.agrees`) about whether the device state really matches
what was asked.  A UI built on the modify call alone would draw an optimistic
state that the device never entered; this one draws what the device reports.

**When no device is active, transfer playback is the only control offered.**
``user-modify-playback-state`` targets a *Connect device*; a browser tab cannot
become one (that is the Web Playback SDK, which this item puts out of scope
because it only plays inside an open page and dies when a phone backgrounds the
app).  With nothing active, ``GET /me/player`` answers ``204``: play/pause/skip
would target nothing, so :func:`available_controls` offers exactly
``("transfer",)`` and the route refuses the rest rather than sending a request
that cannot land.

**The poll interval is A-13's, and A-13 has now measured.**  :data:`POLL_INTERVAL_SECONDS` is 30 s —
the interval the dashboard's own stats bar already polls at (``docs/caching-strategy.md``, I-10,
inside the 300 s cache TTL) — and the poll is gated on the tab being visible
(``partials/_now_playing.html``).  A-13 measured the cold start from ``minScale=0`` on 2026-09-30
(**4.1–5.3 s** from zero, 0.13–0.30 s warm; ``docs/deployment-status.md`` § *A-13 · the measured cold
start*) and kept ``minScale=0`` (``docs/cost-ladder.md`` § *A-13's decision and its monthly line*).
The interval stays at 30 s because it cannot add a wake of its own: a locked or backgrounded phone
becomes hidden, the trigger's condition is false, and no request is sent at all, so the strip never
wakes an instance while the owner is not using the app — the first refresh after an unlock is the
request the owner's own action already requires.  If a page budget ever bounds a cold start below the
measured 4–5 s, the answer is warmth, not a shorter interval.
"""

import logging
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

import httpx

from spotify_ai.analytics.service import spotify_track_id

logger = logging.getLogger(__name__)

#: The Spotify Web API root — the base the repo's other clients use.
SPOTIFY_API_BASE = "https://api.spotify.com/v1"

#: The Connect endpoints this module speaks.  ``PLAYER_PATH`` is the read *and*
#: the transfer target; the rest are one modify call each.
PLAYER_PATH = "/me/player"
DEVICES_PATH = "/me/player/devices"

#: A-13's interval, as a documented default rather than a measurement (see the
#: module docstring).  The template polls on this and pauses on a hidden tab.
POLL_INTERVAL_SECONDS = 30

#: The surfaces the strip's two cards deep-link into: E-2's similar songs and
#: C-5's playback history.  Spelled here, once, so the card and its test agree.
SIMILAR_SURFACE_PATH = "/discover/similar"
HISTORY_SURFACE_PATH = "/history"

#: The route prefix the strip's fragment and its controls answer on.
STRIP_PATH = "/dashboard/now-playing"

#: What the strip states when nothing is active, and why transfer is alone.
NO_DEVICE_REASON = (
    "A browser tab cannot become a Spotify Connect device, so with nothing "
    "active the one control this strip can offer is transferring playback to a "
    "device that is."
)

#: What the strip states when the token does not carry the transport scope.
TRANSPORT_HIDDEN_REASON = (
    "the token does not carry user-modify-playback-state, so the transport "
    "controls are hidden and the track opens on Spotify instead"
)

#: The key of the control that works with no active device at all.
TRANSFER_KEY = "transfer"


# ---------------------------------------------------------------------------
# What the Connect API answered
# ---------------------------------------------------------------------------


def _text(value: Any) -> str | None:
    """A non-empty string, or ``None`` — Spotify sends ``""`` for absent fields."""
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


@dataclass(frozen=True)
class PlaybackDevice:
    """One Connect device, as ``GET /me/player`` or ``/devices`` reports it."""

    id: str
    name: str
    kind: str
    is_active: bool = False
    volume_percent: int | None = None
    is_private_session: bool = False
    supports_volume: bool = True

    @property
    def is_restricted(self) -> bool:
        """A private session cannot be commanded by a third-party client."""
        return self.is_private_session


@dataclass(frozen=True)
class TrackInfo:
    """The item the device is playing, flattened for the strip."""

    spotify_id: str | None
    uri: str | None
    name: str
    artists: str
    album: str | None = None
    image_url: str | None = None
    duration_ms: int | None = None
    preview_url: str | None = None


@dataclass(frozen=True)
class PlaybackState:
    """What ``GET /me/player`` said — *the device state*, read and re-read.

    ``available`` is False when the read itself failed (no token, a transport
    error, an unexpected status): that is a different answer from "nothing is
    playing", which is ``available=True`` with no active device, and the strip
    renders them differently because they are different facts.
    """

    available: bool = False
    is_playing: bool = False
    device: PlaybackDevice | None = None
    devices: tuple[PlaybackDevice, ...] = ()
    track: TrackInfo | None = None
    progress_ms: int | None = None
    repeat_state: str = "off"
    shuffle_state: bool = False
    #: The playing item's length, in ms — ``progress_ms``'s denominator.
    duration_ms: int | None = None
    #: The actions this state allows (``available_actions``, filled on read), so
    #: the API's payload and the endpoint's enforcement cannot disagree.
    controls: tuple[str, ...] = ()
    error: str | None = None
    read_at: datetime | None = None

    @property
    def has_device(self) -> bool:
        """Whether a Connect device is active — the precondition for aiming a call."""
        return self.device is not None


def _device_from_payload(
    payload: Any, *, active: bool = False
) -> PlaybackDevice | None:
    """One device, or ``None`` when the payload has no usable id."""
    if not isinstance(payload, dict):
        return None
    device_id = _text(payload.get("id"))
    if device_id is None:
        return None
    volume = payload.get("volume_percent")
    return PlaybackDevice(
        id=device_id,
        name=_text(payload.get("name")) or device_id,
        kind=_text(payload.get("type")) or "Device",
        is_active=active or bool(payload.get("is_active")),
        volume_percent=volume if isinstance(volume, int) else None,
        is_private_session=bool(payload.get("is_private_session")),
        supports_volume=bool(payload.get("supports_volume", True)),
    )


def _track_from_payload(payload: Any) -> TrackInfo | None:
    """The playing item, with its artists joined the way the strip shows them."""
    if not isinstance(payload, dict):
        return None
    name = _text(payload.get("name"))
    if name is None:
        return None
    artists = ", ".join(
        artist
        for artist in (_text(item.get("name")) for item in payload.get("artists") or [])
        if artist
    )
    album_payload: dict[str, Any] = {}
    album = payload.get("album")
    if isinstance(album, dict):
        album_payload = album
    images = album_payload.get("images") or []
    image_url = None
    if images and isinstance(images[0], dict):
        image_url = _text(images[0].get("url"))
    duration = payload.get("duration_ms")
    return TrackInfo(
        spotify_id=spotify_track_id(payload.get("id"))
        or spotify_track_id(payload.get("uri")),
        uri=_text(payload.get("uri")),
        name=name,
        artists=artists or "Unknown artist",
        album=_text(album_payload.get("name")),
        image_url=image_url,
        duration_ms=duration if isinstance(duration, int) else None,
        preview_url=_text(payload.get("preview_url")),
    )


def state_from_payload(
    payload: Any, *, read_at: datetime | None = None
) -> PlaybackState:
    """The state a ``200`` from ``GET /me/player`` describes.

    A ``200`` with ``device: null`` and no item is Spotify saying "the account
    has no active device", which is a read that *worked* — so ``available`` is
    True and the strip's no-device path is the one that runs.
    """
    if not isinstance(payload, dict):
        return PlaybackState(
            available=False,
            error="GET /me/player answered a body that is not an object",
            read_at=read_at,
        )
    device = _device_from_payload(payload.get("device"), active=True)
    progress = payload.get("progress_ms")
    track = _track_from_payload(payload.get("item"))
    return PlaybackState(
        available=True,
        is_playing=bool(payload.get("is_playing")),
        device=device,
        track=track,
        progress_ms=progress if isinstance(progress, int) else None,
        repeat_state=_text(payload.get("repeat_state")) or "off",
        shuffle_state=bool(payload.get("shuffle_state")),
        duration_ms=track.duration_ms if track else None,
        read_at=read_at,
    )


def devices_from_payload(payload: Any) -> tuple[PlaybackDevice, ...]:
    """Every Connect device the account can transfer to, in Spotify's order.

    Collapses duplicate entries with the same normalized ``(name, type)``
    (for example stale browser Web Playback SDK sessions), preferring an
    active device when one exists.
    """
    if not isinstance(payload, dict):
        return ()
    by_key: dict[tuple[str, str], int] = {}
    deduped: list[PlaybackDevice] = []
    for entry in payload.get("devices") or []:
        device = _device_from_payload(entry)
        if device is None:
            continue
        key = (device.name.strip().lower(), device.kind.strip().lower())
        if not key[0]:
            deduped.append(device)
            continue
        existing_idx = by_key.get(key)
        if existing_idx is None:
            by_key[key] = len(deduped)
            deduped.append(device)
        elif device.is_active and not deduped[existing_idx].is_active:
            deduped[existing_idx] = device
    return tuple(deduped)


# ---------------------------------------------------------------------------
# The controls, and the rule for which ones exist
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Control:
    """One transport control: what it is called and the call it makes."""

    key: str
    label: str
    method: str
    path: str
    #: True when the call only means something with a Connect device behind it.
    needs_device: bool = True


PLAY = Control("play", "Play", "PUT", f"{PLAYER_PATH}/play")
PAUSE = Control("pause", "Pause", "PUT", f"{PLAYER_PATH}/pause")
NEXT = Control("next", "Next", "POST", f"{PLAYER_PATH}/next")
PREVIOUS = Control("previous", "Previous", "POST", f"{PLAYER_PATH}/previous")
SEEK = Control("seek", "Seek", "PUT", f"{PLAYER_PATH}/seek")
VOLUME = Control("volume", "Volume", "PUT", f"{PLAYER_PATH}/volume")

#: ``PUT /me/player`` — the transfer call.  It is the one control that is not
#: aimed *through* an active device: its body names the device to move to, which
#: is why it is the only control available when none is active.
TRANSFER = Control(
    TRANSFER_KEY, "Transfer playback", "PUT", PLAYER_PATH, needs_device=False
)

#: Every control, in the order the strip shows them.
CONTROLS: tuple[Control, ...] = (PLAY, PAUSE, NEXT, PREVIOUS, SEEK, VOLUME, TRANSFER)

#: S2 · the queue action — ``POST /me/player/queue?uri=``.  It appends one item
#: and answers ``204``; nothing about the queue is readable back, which is why
#: :func:`_verdict` reports it as unverifiable rather than as success.
QUEUE = Control("queue", "Add to queue", "POST", f"{PLAYER_PATH}/queue")

#: S2 · shuffle and repeat are device *settings*, and both are readable back in
#: ``GET /me/player`` (``shuffle_state`` / ``repeat_state``), so their verdict is
#: a real comparison rather than an assumption.
SHUFFLE = Control("shuffle", "Shuffle", "PUT", f"{PLAYER_PATH}/shuffle")
REPEAT = Control("repeat", "Repeat", "PUT", f"{PLAYER_PATH}/repeat")

#: S2 · play *something*, now: a track becomes ``{"uris": [...]}`` and a context
#: (album, playlist, artist) becomes ``{"context_uri": ...}`` on ``PUT /play``.
PLAY_URI = Control("play_uri", "Play", "PUT", f"{PLAYER_PATH}/play")

#: The actions the JSON player API (``api/player_api.py``) adds on top of the
#: strip's set.  They stay out of :data:`CONTROLS` on purpose: that tuple is the
#: strip's rendered transport row, and its order is a contract the strip's own
#: tests pin.  The player API offers the union (:data:`ALL_CONTROLS`).
EXTRA_CONTROLS: tuple[Control, ...] = (QUEUE, SHUFFLE, REPEAT, PLAY_URI)

#: Every control this module can issue, in the order the API lists them.
ALL_CONTROLS: tuple[Control, ...] = CONTROLS + EXTRA_CONTROLS

#: Every control, by key — the JSON API validates an action name against this,
#: so an unknown action is a stated refusal rather than a ``KeyError``.
#: Every control, by key — exactly the strip's set.  ``web/player_routes.py``
#: validates a form control against *this*, so an action only the JSON API
#: offers (``shuffle``, ``repeat``, ``queue``, ``play_uri``) is still a 404 on the
#: strip's own HTML endpoint, which never offered it.
CONTROL_BY_KEY: dict[str, Control] = {control.key: control for control in CONTROLS}

#: Every action, by key — what the JSON player API validates an action name
#: against, so an unknown action is a stated 422 rather than a ``KeyError``.
ACTION_BY_KEY: dict[str, Control] = {control.key: control for control in ALL_CONTROLS}

#: Offered when nothing is active: transfer, and nothing else.
TRANSFER_ONLY: tuple[str, ...] = (TRANSFER_KEY,)


def available_actions(state: PlaybackState) -> tuple[str, ...]:
    """Every action the JSON player API accepts for this device state.

    Same rule as :func:`available_controls` — no active Connect device means
    nothing to aim at — but over the full set, so a card's play button and a
    chat tool see the same list the endpoint enforces.
    """
    if not state.available or not state.has_device:
        return TRANSFER_ONLY
    return tuple(control.key for control in ALL_CONTROLS)


def available_controls(state: PlaybackState) -> tuple[str, ...]:
    """The controls that can land, given the device state just read.

    This is the acceptance criterion as code: no active Connect device means the
    modify endpoints have no target, so only *transfer playback* is offered.  It
    is deliberately a function of the *state*, and it is called by both the strip
    and the route, so the UI and the endpoint cannot disagree about the rule.
    """
    if not state.available or not state.has_device:
        return TRANSFER_ONLY
    return tuple(control.key for control in CONTROLS)


# ---------------------------------------------------------------------------
# The calls
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TransportResult:
    """One transport control, and the device state that followed it.

    ``issued`` is whether the modify request went out at all; ``status_code`` is
    what it answered (``204`` is the normal success); ``read_back`` is whether
    the second request — the device state read — happened, which it always does,
    including after a rejected command.  ``agrees`` is the verdict:
    ``True``/``False`` when the read-back can be compared against what was asked,
    ``None`` when it cannot be (a skip has no target to compare against).
    """

    control: str
    label: str
    issued: bool
    status_code: int | None
    accepted: bool
    read_back: bool
    agrees: bool | None
    detail: str
    state: PlaybackState


#: The document a repeat command may name.  Spotify refuses anything else with a
#: 400, so the set is checked here and the refusal is a stated 422 at the edge.
REPEAT_STATES: tuple[str, ...] = ("off", "context", "track")


def _play_body(
    *, uri: str | None, context_uri: str | None, position_ms: int | None
) -> dict[str, Any] | None:
    """``PUT /play``'s body: a track list, or a context to start playing.

    A ``spotify:track:`` URI is one item (``uris``); every other URI
    (``spotify:album:``, ``spotify:playlist:``, ``spotify:artist:``) is a context
    (``context_uri``).  No target at all means *resume*, which is a body-less
    ``PUT /play`` — the same call the strip's play button makes.
    """
    target = context_uri or uri
    if not target:
        return None
    if not isinstance(target, str) or not target.startswith(
        ("spotify:track:", "spotify:album:", "spotify:playlist:", "spotify:artist:")
    ):
        raise ValueError(f"play target must be a Spotify URI; got {str(target)[:64]!r}")
    body: dict[str, Any] = (
        {"uris": [target]}
        if target.startswith("spotify:track:")
        else {"context_uri": target}
    )
    if position_ms is not None:
        body["position_ms"] = int(position_ms)
    return body


def _request_parts(
    control: Control,
    *,
    device_id: str | None,
    position_ms: int | None,
    volume_percent: int | None,
    start_playing: bool,
    uri: str | None = None,
    context_uri: str | None = None,
    shuffle: bool | None = None,
    repeat_state: str | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """The query parameters and body one control's modify call carries."""
    if control.key == TRANSFER_KEY:
        if not device_id:
            raise ValueError("transfer playback needs the device to transfer to")
        return None, {"device_ids": [device_id], "play": bool(start_playing)}
    params: dict[str, Any] = {}
    if device_id:
        params["device_id"] = device_id
    if control.key == "seek":
        if position_ms is None:
            raise ValueError("seek needs position_ms")
        params["position_ms"] = int(position_ms)
    if control.key == "volume":
        if volume_percent is None:
            raise ValueError("volume needs volume_percent")
        params["volume_percent"] = int(volume_percent)
    if control.key == "queue":
        if not uri:
            raise ValueError("queue needs the uri of the item to enqueue")
        params["uri"] = uri
    if control.key == "shuffle":
        if shuffle is None:
            raise ValueError("shuffle needs state (true or false)")
        params["state"] = "true" if shuffle else "false"
    if control.key == "repeat":
        if repeat_state not in REPEAT_STATES:
            raise ValueError(
                f"repeat needs one of {', '.join(REPEAT_STATES)}; got {repeat_state!r}"
            )
        params["state"] = repeat_state
    body = None
    if control.key in ("play", "play_uri"):
        body = _play_body(uri=uri, context_uri=context_uri, position_ms=position_ms)
        if control.key == "play_uri" and body is None:
            raise ValueError("play_uri needs a uri or a context_uri to play")
    return params or None, body


def _verdict(
    control: Control,
    after: PlaybackState,
    *,
    device_id: str | None,
    position_ms: int | None,
    volume_percent: int | None,
    uri: str | None = None,
    context_uri: str | None = None,
    shuffle: bool | None = None,
    repeat_state: str | None = None,
) -> tuple[bool | None, str]:
    """Whether the device state after the call matches what the call asked for.

    Only comparisons that are actually sound are made.  ``play``/``pause`` and a
    transfer are directly observable; a volume change is observable on the
    device; a seek and a skip are not — the read-back is the state *at read
    time*, and Spotify's own progress moves between the two requests — so those
    return ``None`` and say so instead of inventing a verdict.
    """
    if not after.available:
        return None, "the device state could not be read back, so nothing is claimed"
    if control.key == "pause":
        return (not after.is_playing), f"the device reports playing={after.is_playing}"
    if control.key == "play" and not (uri or context_uri):
        return after.is_playing, f"the device reports playing={after.is_playing}"
    if control.key == TRANSFER_KEY:
        observed = after.device.id if after.device else None
        return observed == (device_id or None), (
            f"the active device is {observed or 'none'}"
        )
    if control.key == "volume":
        observed = after.device.volume_percent if after.device else None
        if observed is None or volume_percent is None:
            return None, "the device does not report a volume to compare"
        return abs(
            observed - int(volume_percent)
        ) <= 1, f"the device reports {observed}%"
    if control.key == "seek":
        # A read-back position can only be compared loosely: playback advances
        # between the modify call and the read, so equality is not the test.
        observed = after.progress_ms
        if observed is None or position_ms is None:
            return None, "the device reports no position to compare"
        return observed >= int(position_ms), (
            f"the device reports {observed} ms; the read is at read time, so it is "
            "not compared for equality"
        )
    if control.key == "shuffle":
        if shuffle is None:
            return None, "the device does not report a shuffle state to compare"
        return after.shuffle_state == bool(shuffle), (
            f"the device reports shuffle={str(after.shuffle_state).lower()}"
        )
    if control.key == "repeat":
        if repeat_state is None:
            return None, "the device does not report a repeat state to compare"
        return after.repeat_state == repeat_state, (
            f"the device reports repeat={after.repeat_state}"
        )
    if control.key in ("play", "play_uri") and (uri or context_uri):
        target = context_uri or uri
        observed_uri = after.track.uri if after.track else None
        if target and target.startswith("spotify:track:"):
            return observed_uri == target, (
                f"the device reports {observed_uri or 'no track'}"
            )
        # A context has no single item to compare: the album/playlist is a
        # container, and what is playing is one track inside it.
        return None, (
            f"a context has no single item to compare; the device reports "
            f"{after.track.name if after.track else 'no track'}"
        )
    if control.key == "queue":
        # Spotify answers 204 and reads nothing back about the queue, so the
        # read is reported as an observation and never as a match.
        return None, (
            "Spotify reports nothing about the queue, so the read-back is the "
            "device state, not a confirmation that the item was enqueued"
        )
    return None, "a skip has no target to compare the read-back against"


#: Short server-side micro-cache for live GET /me/player (5s) and /devices (15s)
#: so multi-tab polling and HTMX strips do not burn Spotify's daily Dev Mode quota.
_PLAYER_READ_CACHE: dict[str, tuple[float, httpx.Response]] = {}


class ConnectPlaybackClient:
    """One owner's Connect-API client: read the device state, then change it.

    The ``token`` is the owner's access token (the broker's, or the stored PKCE
    row's).  ``transport`` exists so the whole class can be driven through
    ``httpx.MockTransport`` in tests: no test in this repository issues a
    mutating call against the owner's real account, so every control's request
    *sequence* is asserted against a fake transport instead.
    """

    def __init__(
        self,
        token: str,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 10.0,
        base_url: str = SPOTIFY_API_BASE,
    ) -> None:
        self._token = token
        self._transport = transport
        self._timeout = timeout
        self._base_url = base_url.rstrip("/")

    # ── the two requests ────────────────────────────────────────────────

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
    ) -> httpx.Response:
        """One authenticated request with a short micro-cache on GET player/devices reads."""
        import time as _time

        from spotify_ai.services.spotify_rate_limit import (
            spotify_request_sync,
            token_fingerprint,
        )

        is_live = self._transport is None
        cache_ttl = (
            5.0
            if method == "GET" and path == PLAYER_PATH and not params
            else (
                15.0 if method == "GET" and path == DEVICES_PATH and not params else 0.0
            )
        )
        cache_key = (
            f"{token_fingerprint(self._token)}:{path}"
            if is_live and cache_ttl > 0
            else None
        )
        if cache_key is not None:
            cached = _PLAYER_READ_CACHE.get(cache_key)
            if cached and cached[0] > _time.monotonic():
                return cached[1]
        elif is_live and method != "GET":
            # Any transport mutation invalidates the short player/devices cache.
            fp = token_fingerprint(self._token)
            _PLAYER_READ_CACHE.pop(f"{fp}:{PLAYER_PATH}", None)
            _PLAYER_READ_CACHE.pop(f"{fp}:{DEVICES_PATH}", None)

        with httpx.Client(timeout=self._timeout, transport=self._transport) as client:
            if is_live:
                resp = spotify_request_sync(
                    client,
                    method,
                    f"{self._base_url}{path}",
                    headers={"Authorization": f"Bearer {self._token}"},
                    params=params,
                    json=json,
                )
            else:
                resp = client.request(
                    method,
                    f"{self._base_url}{path}",
                    headers={"Authorization": f"Bearer {self._token}"},
                    params=params,
                    json=json,
                )
            if cache_key is not None and resp.status_code in (200, 204):
                _PLAYER_READ_CACHE[cache_key] = (_time.monotonic() + cache_ttl, resp)
            return resp

    def read_devices(self) -> tuple[PlaybackDevice, ...]:
        """Every Connect device the account has, for the transfer picker."""
        try:
            response = self._request("GET", DEVICES_PATH)
        except httpx.HTTPError as exc:  # pragma: no cover - transport fault
            logger.warning("Connect devices read failed (%s).", exc)
            return ()
        if response.status_code != 200:
            logger.info("Connect devices read answered %s.", response.status_code)
            return ()
        return devices_from_payload(response.json())

    def read_state(self) -> PlaybackState:
        """The device state, as Spotify reports it right now — 204 included.

        A ``204`` means no Connect device is active anywhere.  That is a read
        that worked, so the state is ``available`` with no device, and the
        device list is read too: with nothing active the *only* useful control is
        a transfer, and a transfer needs somewhere to transfer to.
        """
        try:
            response = self._request("GET", PLAYER_PATH)
        except httpx.HTTPError as exc:
            return PlaybackState(
                available=False, error=f"the player state could not be read ({exc})"
            )
        read_at = datetime.now(UTC)
        if response.status_code == 204:
            return PlaybackState(
                available=True,
                devices=self.read_devices(),
                controls=TRANSFER_ONLY,
                read_at=read_at,
            )
        if response.status_code == 429:
            return PlaybackState(
                available=False,
                error="Spotify rate limit active (429) — retrying shortly",
                read_at=read_at,
            )
        if response.status_code != 200:
            return PlaybackState(
                available=False,
                error=f"GET {PLAYER_PATH} answered {response.status_code}",
                read_at=read_at,
            )
        state = state_from_payload(response.json(), read_at=read_at)
        if state.available and not state.has_device:
            state = PlaybackState(
                available=True,
                is_playing=state.is_playing,
                devices=self.read_devices(),
                track=state.track,
                progress_ms=state.progress_ms,
                repeat_state=state.repeat_state,
                shuffle_state=state.shuffle_state,
                duration_ms=state.duration_ms,
                read_at=read_at,
            )
        if not state.available:
            return state
        # The actions are a function of the state that was just read, filled in
        # one place so the API's payload and its enforcement agree.
        return replace(state, controls=available_actions(state))

    def command(
        self,
        key: str,
        *,
        device_id: str | None = None,
        position_ms: int | None = None,
        volume_percent: int | None = None,
        start_playing: bool = False,
        uri: str | None = None,
        context_uri: str | None = None,
        shuffle: bool | None = None,
        repeat_state: str | None = None,
    ) -> TransportResult:
        """Issue one modify call and then read the device state back.

        The order is the item: modify, then a *second* request for the truth.
        A rejected modify still reads back — the point of the pair is that the
        strip shows what the device did, whether or not it did what was asked.
        """
        control = ACTION_BY_KEY[key]
        params, body = _request_parts(
            control,
            device_id=device_id,
            position_ms=position_ms,
            volume_percent=volume_percent,
            start_playing=start_playing,
            uri=uri,
            context_uri=context_uri,
            shuffle=shuffle,
            repeat_state=repeat_state,
        )
        try:
            response = self._request(
                control.method, control.path, params=params, json=body
            )
            status_code: int | None = response.status_code
            accepted = status_code in (200, 202, 204)
            failure = None if accepted else f"answered {status_code}"
        except httpx.HTTPError as exc:
            status_code = None
            accepted = False
            failure = f"could not be sent ({exc})"

        after = self.read_state()
        agrees, observation = _verdict(
            control,
            after,
            device_id=device_id,
            position_ms=position_ms,
            volume_percent=volume_percent,
            uri=uri,
            context_uri=context_uri,
            shuffle=shuffle,
            repeat_state=repeat_state,
        )
        asked = f"{control.method} {control.path}"
        detail = (
            f"{asked} {failure}; the device state was read back and {observation}."
            if failure
            else f"{asked} was accepted; the device state was read back and {observation}."
        )
        return TransportResult(
            control=control.key,
            label=control.label,
            issued=status_code is not None,
            status_code=status_code,
            accepted=accepted,
            read_back=after.available,
            agrees=agrees,
            detail=detail,
            state=after,
        )


# ---------------------------------------------------------------------------
# The strip's view of all of it
# ---------------------------------------------------------------------------


def _clock(milliseconds: int | None) -> str:
    """``m:ss`` for a millisecond value, ``0:00`` for anything unusable."""
    if not isinstance(milliseconds, int) or milliseconds < 0:
        milliseconds = 0
    total_seconds = milliseconds // 1000
    return f"{total_seconds // 60}:{total_seconds % 60:02d}"


def similar_href(track_id: int | None) -> tuple[str, bool]:
    """E-2's address for a seed, and whether the seed is real.

    With a catalogue track id this is the seeded list the owner wants; without
    one (the playing item is not in our catalogue) it is E-2's own chooser —
    an address that works, rather than a query the surface would reject.
    """
    if track_id is None:
        return SIMILAR_SURFACE_PATH, False
    return f"{SIMILAR_SURFACE_PATH}?seed={int(track_id)}", True


def history_href() -> str:
    """C-5's address: the playback history, newest first."""
    return HISTORY_SURFACE_PATH


def track_context_href(track_id: int | None) -> str | None:
    """The track's own page (C-5's *Open context* shape), or ``None``."""
    if track_id is None:
        return None
    return f"/track/{int(track_id)}"


@dataclass(frozen=True)
class NowPlayingStrip:
    """Everything ``partials/_now_playing.html`` renders, decided here.

    The partial does no arithmetic and builds no address: it reads fields off
    this object, so the strip's rules (which control is the toggle, which cards
    are seeded, why the controls are hidden) are unit-testable without a
    template, and the template cannot invent a second version of them.
    """

    state: PlaybackState
    controls: tuple[Control, ...]
    primary: Control | None
    transfers: tuple[PlaybackDevice, ...]
    transport_reason: str | None
    similar_href: str
    similar_seeded: bool
    history_href: str
    track_href: str | None
    poll_interval: int
    read_at: datetime

    @property
    def track(self) -> TrackInfo | None:
        return self.state.track

    @property
    def device(self) -> PlaybackDevice | None:
        return self.state.device

    @property
    def transfer_only(self) -> bool:
        """The acceptance criterion, as the template reads it."""
        return tuple(control.key for control in self.controls) == TRANSFER_ONLY

    @property
    def no_device_reason(self) -> str | None:
        """The sentence a transfer-only strip states — why nothing else is offered."""
        return NO_DEVICE_REASON if self.transfer_only else None

    @property
    def progress_percent(self) -> int:
        duration = self.state.track.duration_ms if self.state.track else None
        progress = self.state.progress_ms
        if not duration or progress is None:
            return 0
        return max(0, min(100, round(100 * progress / duration)))

    @property
    def progress_label(self) -> str:
        return _clock(self.state.progress_ms)

    @property
    def duration_label(self) -> str:
        duration = self.state.track.duration_ms if self.state.track else None
        return _clock(duration)

    @property
    def state_label(self) -> str:
        if not self.state.has_device:
            return "No device active"
        return "Playing" if self.state.is_playing else "Paused"

    @property
    def seek_points(self) -> tuple[tuple[int, str], ...]:
        """Quarter marks on the track, as ``(ms, label)`` for the seek control.

        Empty when the track's duration is unknown, which is also when a seek
        control has nothing to aim at: the template draws it only when there is
        somewhere to jump to.
        """
        duration = self.state.track.duration_ms if self.state.track else None
        if not duration:
            return ()
        return tuple(
            (int(duration * fraction), _clock(int(duration * fraction)))
            for fraction in (0.0, 0.25, 0.5, 0.75)
        )


def build_strip(
    state: PlaybackState,
    *,
    seed_track_id: int | None = None,
    transport_granted: bool = True,
    poll_interval: int = POLL_INTERVAL_SECONDS,
) -> NowPlayingStrip:
    """The strip for one device state, with the scope gate applied.

    ``transport_granted`` is A-11's measured verdict for
    ``user-modify-playback-state``.  When it is False the strip still shows what
    is playing — that read needs a different scope — and hides the controls
    behind a stated reason, which is the precedent B-6's dual-action row and
    A-11's capability table both set: a missing scope *hides* an affordance, it
    does not offer one that would fail on use.
    """
    if not transport_granted:
        controls: tuple[Control, ...] = ()
        primary = None
        transport_reason = TRANSPORT_HIDDEN_REASON
    else:
        allowed = available_controls(state)
        controls = tuple(control for control in CONTROLS if control.key in allowed)
        if state.is_playing:
            primary = PAUSE if "pause" in allowed else None
        else:
            primary = PLAY if "play" in allowed else None
        transport_reason = None
    similar, seeded = similar_href(seed_track_id)
    return NowPlayingStrip(
        state=state,
        controls=controls,
        primary=primary,
        transfers=state.devices,
        transport_reason=transport_reason,
        similar_href=similar,
        similar_seeded=seeded,
        history_href=history_href(),
        track_href=track_context_href(seed_track_id),
        poll_interval=poll_interval,
        read_at=state.read_at or datetime.now(UTC),
    )
