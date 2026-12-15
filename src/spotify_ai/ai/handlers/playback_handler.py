"""S3 · ``control_playback`` — the chat's transport tool.

The owner says "pause", "skip this", "turn it up", and the chat issues a real
Spotify Connect command instead of describing one.  Three rules shape it:

**The token is borrowed, never re-made.**  ``api.spotify_routes._owner_token`` is
the one path that reads the Appwrite broker and falls back to the stored PKCE
row, and it also carries the scope string the gate is measured against
(``services/spotify_scopes``).  This module imports it lazily, the way
``web/player_routes.py`` does, and never talks to the broker itself.

**Nothing is claimed that was not read back.**  ``ConnectPlaybackClient`` issues
the modify call and *then* reads ``GET /me/player``;
:class:`~spotify_ai.services.playback.TransportResult` carries that state, and the
artifact the chat renders is the device's report — not the request's optimism.

**The client's newer verbs are optional.**  ``services/playback.py`` is another
lane's file and is growing ``play_uri``/``queue``; this handler reaches them with
``getattr`` and falls back to ``client.command(key, …)``, so it lands whether or
not those methods exist yet.  A verb that exists in neither answers honestly
(``reason: "unsupported"``) rather than pretending.
"""

import logging
import re
from dataclasses import dataclass
from typing import Any

import anyio

from spotify_ai.ai.handlers import HandlerBase, HandlerResult, Intent
from spotify_ai.services import spotify_scopes
from spotify_ai.services.playback import ConnectPlaybackClient

logger = logging.getLogger(__name__)

#: Every action this tool understands.  ``resume`` is Spotify's ``play``; the two
#: are separate here because the owner's words are separate.
ACTIONS: tuple[str, ...] = (
    "play",
    "pause",
    "resume",
    "next",
    "previous",
    "seek",
    "shuffle",
    "repeat",
    "queue",
    "transfer",
    "devices",
    "volume",
)

#: The transport control each action issues through ``client.command``.
COMMAND_KEY: dict[str, str] = {
    "play": "play",
    "resume": "play",
    "pause": "pause",
    "next": "next",
    "previous": "previous",
    "seek": "seek",
    "shuffle": "shuffle",
    "repeat": "repeat",
    "transfer": "transfer",
}

#: The capability and scope group a transport command needs (A-11's table).
TRANSPORT_CAPABILITY = "transport"

#: How far one "turn it up" moves the volume.  Ten points is audible and cannot
#: jump from nothing to deafening; the device clamps at 0/100 itself.
VOLUME_STEP = 10


@dataclass(frozen=True)
class OwnerAccess:
    """The owner's token, the report measured from it, and any read error."""

    token: str | None
    report: Any = None
    error: str | None = None

    @property
    def transport(self) -> Any:
        """The transport capability's verdict, or ``None`` when unmeasured."""
        report = self.report
        if report is None:
            return None
        try:
            return report.capability(TRANSPORT_CAPABILITY)
        except Exception:  # noqa: BLE001 — a report shape change is not a crash
            return None


async def owner_access() -> OwnerAccess:
    """Read the owner's Spotify token once, the way every other surface does.

    A failure to read is *reported* (``error``), never raised: a chat turn that
    cannot reach the broker still owes the owner a sentence, and the handler is
    where that sentence is written.
    """
    try:
        from spotify_ai.api.spotify_routes import _owner_token
        from spotify_ai.db.session import async_session_factory

        async with async_session_factory() as session:
            owner = await _owner_token(session)
    except Exception as exc:  # noqa: BLE001 — the caller answers honestly
        logger.warning("Owner token read failed (%s).", type(exc).__name__)
        return OwnerAccess(token=None, error=type(exc).__name__)
    return OwnerAccess(
        token=owner.token,
        report=spotify_scopes.token_report(owner),
        error=owner.error,
    )


def state_payload(state: Any) -> dict[str, Any]:
    """The device state as JSON-safe data — the shape the ``player`` event carries."""
    if state is None:
        return {"available": False, "is_playing": False, "device": None, "track": None}
    device = getattr(state, "device", None)
    track = getattr(state, "track", None)
    return {
        "available": bool(getattr(state, "available", False)),
        "is_playing": bool(getattr(state, "is_playing", False)),
        "progress_ms": getattr(state, "progress_ms", None),
        "device": (
            {
                "id": getattr(device, "id", None),
                "name": getattr(device, "name", None),
                "volume_percent": getattr(device, "volume_percent", None),
            }
            if device is not None
            else None
        ),
        "track": (
            {
                "name": getattr(track, "name", None),
                "artists": getattr(track, "artists", None),
                "uri": getattr(track, "uri", None),
                "image_url": getattr(track, "image_url", None),
                "duration_ms": getattr(track, "duration_ms", None),
            }
            if track is not None
            else None
        ),
        "error": getattr(state, "error", None),
    }


def action_from_text(text: str) -> str | None:
    """The action an owner's sentence names, or ``None`` when it names none.

    Order is the whole of it: "turn it down" is a volume move, not a pause;
    "skip to the next one" is a skip, not a play.  The intent classifier uses
    this too, so the words that classify an intent and the words that pick an
    action cannot drift apart.
    """
    lowered = (text or "").lower()
    if any(
        word in lowered for word in ("turn it up", "turn up", "louder", "volume up")
    ):
        return "volume_up"
    if any(
        word in lowered
        for word in ("turn it down", "turn down", "quieter", "volume down")
    ):
        return "volume_down"
    if re.search(r"\b(?:resume|unpause|carry on|keep playing)\b", lowered):
        return "resume"
    if any(word in lowered for word in ("pause", "hold on", "stop the music")):
        return "pause"
    if re.search(r"\bstop\b", lowered) and "playlist" not in lowered:
        return "pause"
    if any(word in lowered for word in ("skip", "next track", "next song")):
        return "next"
    if re.search(r"\bnext\b", lowered) and "playlist" not in lowered:
        return "next"
    # The account-level verbs come first: "transfer playback" carries both
    # "play" and "back", and queueing names no transport action at all.
    if re.search(r"\b(?:shuffle|random order)\b", lowered):
        return "shuffle"
    if re.search(r"\b(?:repeat|loop)\b", lowered):
        return "repeat"
    if re.search(r"\b(?:seek|jump to|skip to \d)\b", lowered):
        return "seek"
    if re.search(
        r"\b(?:list devices|spotify devices|available devices|which devices)\b", lowered
    ):
        return "devices"
    if re.search(r"\bqueue\b", lowered):
        return "queue"
    if re.search(r"\b(?:transfer|move playback)\b", lowered) or "move it to" in lowered:
        return "transfer"
    if re.search(r"\b(?:previous|last track|last song)\b", lowered):
        return "previous"
    # "back" alone is "the previous track" ("go back a track"); "playback" is
    # not, which is why the account-level verbs were settled above.
    if re.search(r"\bback\b", lowered):
        return "previous"
    if re.search(r"\bplay\b", lowered):
        return "play"
    return None


#: How the owner names the thing to play.  "play X by Y" is the shape the brief
#: uses ("Play Liquor Sto' by EARTHGANG"), and it is the shape that has to work:
#: a transport tool that can only pause is a remote control, not a request.
_PLAY_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\bplay\s+(?:me\s+)?(?:some\s+|the\s+track\s+|track\s+)?(?P<name>.+?)\s+by\s+(?P<artist>.+)$",
        re.I,
    ),
    re.compile(r"\bput\s+on\s+(?P<name>.+?)(?:\s+by\s+(?P<artist>.+))?$", re.I),
    re.compile(r"\bplay\s+(?P<name>[^,]+?)(?:\s+by\s+(?P<artist>.+))?$", re.I),
)


#: Openers that name a *state* rather than a track.
_NOT_A_TRACK = frozenset(
    {
        "music",
        "something",
        "anything",
        "it",
        "again",
        "here",
        "this",
        "that",
        "now",
        "more",
    }
)


def _unquote(value: str) -> str:
    """Trim whitespace and *paired* quotes — never a title's own apostrophe.

    "Liquor Sto'" is the title; stripping every quote character would turn it
    into "Liquor Sto" and make the catalogue miss a track the owner named
    exactly.  So only a matched pair is removed.
    """
    text = (value or "").strip()
    for left, right in (('"', '"'), ("'", "'"), ("\u201c", "\u201d"), ("`", "`")):
        if len(text) >= 2 and text.startswith(left) and text.endswith(right):
            text = text[1:-1].strip()
            break
    return text


def track_query_from_text(text: str) -> dict[str, str] | None:
    """The `(name, artist)` an owner's sentence names, or ``None``.

    Deliberately conservative: it only answers when the sentence actually names
    a *thing* (a track, an artist's track).  "play" alone, "play something",
    "play my top tracks" and "resume" name nothing to resolve, so they stay
    transport actions — inventing a track for them would be the exact failure
    this project refuses to make.
    """
    sentence = (text or "").strip().strip("?!. ")
    if not sentence:
        return None
    for pattern in _PLAY_PATTERNS:
        match = pattern.search(sentence)
        if not match:
            continue
        name = _unquote(match.groupdict().get("name") or "")
        artist = _unquote(match.groupdict().get("artist") or "")
        if not name:
            continue
        # Words that name a *state*, not a track: "play music", "play here",
        # "play it again" are all transport verbs wearing a noun.  The test is on
        # the sentence's first significant word, because "it again" is two.
        first = name.lower().split()[0] if name.split() else ""
        if first in _NOT_A_TRACK or name.lower() in _NOT_A_TRACK:
            return None
        return {"name": name, "artist": artist}
    return None


async def resolve_track_uri(
    query: dict[str, str], token: str | None
) -> dict[str, Any] | None:
    """Resolve a named track to a Spotify URI, or ``None`` when nothing matches.

    The catalogue first, Spotify search second — the same order (and the same
    helper) ``create_spotify_playlist`` uses, so a track the app can put in a
    playlist is a track it can play.  ``None`` is a real answer here: the caller
    tells the owner the track was not found instead of playing something else.
    """
    from spotify_ai.db.session import async_session_factory
    from spotify_ai.services.playlist_creation import find_track_uris

    try:
        async with async_session_factory() as session:
            resolved = await find_track_uris([query], session, token)
    except Exception as exc:  # noqa: BLE001 — resolution failing is an answer
        logger.warning("Track resolution failed (%s).", type(exc).__name__)
        return None
    for entry in resolved or []:
        if entry.get("uri"):
            return entry
    return None


def normalise_action(value: Any, question: str = "") -> str:
    """Resolve ``params['action']`` (or the question) to one of :data:`ACTIONS`."""
    candidate = str(value or "").strip().lower()
    if candidate in ("volume_up", "volume_down"):
        return "volume"
    if candidate in ACTIONS:
        return candidate
    derived = action_from_text(candidate or question)
    if derived in ("volume_up", "volume_down"):
        return "volume"
    return derived or "play"


class PlaybackHandler(HandlerBase):
    """Issue one Spotify Connect transport command and report the device state."""

    async def execute(self, params: dict[str, Any]) -> HandlerResult:
        """Run the transport command the owner asked for.

        Args:
            params: ``action`` (or ``question`` to derive it from), and for
                ``queue`` a ``uri``; for ``transfer`` an optional ``device_id``.

        Returns:
            A HandlerResult whose ``artifact`` is the ``player`` payload and
            whose ``answer`` is the sentence the owner reads — including the
            honest reason when Spotify could not be reached.
        """
        question = str(params.get("question") or "")
        action = normalise_action(params.get("action"), question)
        direction = str(params.get("action") or "").lower()
        if direction in ("volume_up", "volume_down"):
            action = "volume"

        access = await owner_access()
        if not access.token:
            return self._blocked(
                action,
                "no_token",
                "I could not reach Spotify: no token is connected — connect it on "
                "the Settings page. Nothing was sent to a device.",
            )

        capability = access.transport
        if capability is not None and capability.measured and not capability.enabled:
            return self._blocked(
                action,
                "missing_scope",
                "Spotify will not take transport commands from this token: it does "
                f"not carry {', '.join(capability.missing) or 'user-modify-playback-state'}"
                ". Re-consent on the Settings page and try again.",
                missing=list(capability.missing),
            )

        # "Play <track> by <artist>" is a *request*, not a transport press: the
        # name has to become a URI before anything can be played.  This happens
        # only when the owner actually named something, and a name that resolves
        # to nothing is answered as "not found" — never as somebody else's track.
        named_track: dict[str, Any] | None = None
        if action in ("play", "queue") and not str(params.get("uri") or "").strip():
            query = track_query_from_text(question)
            if query:
                named_track = await resolve_track_uri(query, access.token)
                if named_track is None:
                    return self._blocked(
                        action,
                        "track_not_found",
                        f"I could not find \u201c{query['name']}\u201d"
                        + (f" by {query['artist']}" if query.get("artist") else "")
                        + " in your library or on Spotify, so nothing was played. "
                        "Try the exact title, or ask me to search for it first.",
                    )
                params = dict(params)
                params["uri"] = named_track["uri"]

        client = ConnectPlaybackClient(access.token)
        try:
            result, reason = await anyio.to_thread.run_sync(
                lambda: self._issue(client, action, direction, params)
            )
        except Exception as exc:  # noqa: BLE001 — a failed command is an answer
            logger.warning("Playback command failed (%s).", type(exc).__name__)
            return self._blocked(
                action,
                "command_failed",
                f"Spotify did not take that command ({type(exc).__name__}). "
                "Nothing about the device state was changed that I can confirm.",
            )

        state = state_payload(getattr(result, "state", None))
        accepted = getattr(result, "accepted", True)
        status_code = getattr(result, "status_code", None)
        if reason is None and accepted is False and action != "devices":
            if status_code == 404:
                reason = "no_device"
            elif status_code == 429:
                reason = "rate_limited"
            elif status_code == 403:
                reason = "missing_scope"
            elif status_code == 401:
                reason = "no_token"
            else:
                reason = "command_failed"
        ok = reason is None
        detail = getattr(result, "detail", "") or ""
        devices_list = getattr(result, "devices", None)
        artifact: dict[str, Any] = {
            "type": "player",
            "ok": ok,
            "action": action,
            "state": state,
        }
        if detail:
            artifact["detail"] = detail
        if reason:
            artifact["reason"] = reason
        if devices_list is not None:
            artifact["devices"] = devices_list
        if not ok or reason in (
            "no_device",
            "command_failed",
            "rate_limited",
            "missing_scope",
            "no_token",
        ):
            track_uri = str(
                params.get("uri") or (state.get("track") or {}).get("uri") or ""
            )
            open_url = (
                f"https://open.spotify.com/track/{track_uri.rsplit(':', 1)[-1]}"
                if track_uri.startswith("spotify:track:")
                else "https://open.spotify.com"
            )
            artifact["recovery"] = {
                "open_spotify_url": open_url,
                "settings_url": "/settings"
                if reason in ("no_token", "missing_scope")
                else None,
                "devices": devices_list or [],
            }

        return HandlerResult(
            intent=Intent.PLAYBACK_CONTROL,
            context={
                "action": action,
                "ok": ok,
                "reason": reason,
                "state": state,
                "detail": detail,
            },
            answer=self._answer(action, ok, reason, state, detail),
            tool_calls=[{"tool": "control_playback", "params": {"action": action}}],
            artifact=artifact,
        )

    # ------------------------------------------------------------------
    # The command itself (sync: ``ConnectPlaybackClient`` is an httpx.Client)
    # ------------------------------------------------------------------

    def _issue(
        self,
        client: ConnectPlaybackClient,
        action: str,
        direction: str,
        params: dict[str, Any],
    ) -> tuple[Any, str | None]:
        """Send one command; return ``(result, reason)`` with ``reason`` when blocked."""
        if action == "queue":
            uri = str(params.get("uri") or "").strip()
            if not uri:
                return _EmptyResult(client.read_state()), "needs_track"
            verb = getattr(client, "queue", None)
            if callable(verb):
                return verb(uri), None
            # ``services/playback.py`` grew ``queue`` as a *control* rather than a
            # method; ``command`` is the one verb every version of the client has.
            try:
                return client.command("queue", uri=uri), None
            except KeyError, TypeError:
                return _EmptyResult(client.read_state()), "unsupported"

        if action == "volume":
            state = client.read_state()
            device = getattr(state, "device", None)
            current = getattr(device, "volume_percent", None)
            base = 50 if not isinstance(current, int) else current
            delta = VOLUME_STEP if direction != "volume_down" else -VOLUME_STEP
            target = max(0, min(100, base + delta))
            return client.command("volume", volume_percent=target), None

        if action == "play":
            uri = str(params.get("uri") or "").strip()
            context_uri = str(params.get("context_uri") or "").strip()
            play_uri = getattr(client, "play_uri", None)
            if (uri or context_uri) and callable(play_uri):
                return (
                    play_uri(
                        uri or context_uri,
                        device_id=params.get("device_id"),
                    ),
                    None,
                )
            if uri or context_uri:
                try:
                    return (
                        client.command(
                            "play_uri", uri=uri or None, context_uri=context_uri or None
                        ),
                        None,
                    )
                except KeyError, TypeError:
                    pass

        if action == "devices":
            devices = client.read_devices()
            dev_dicts = [
                {
                    "id": getattr(d, "id", None),
                    "name": getattr(d, "name", None),
                    "type": getattr(d, "kind", None) or getattr(d, "type", None),
                    "is_active": bool(getattr(d, "is_active", False)),
                    "volume_percent": getattr(d, "volume_percent", None),
                }
                for d in (devices or [])
            ]
            res = _EmptyResult(client.read_state())
            res.devices = dev_dicts
            res.detail = (
                f"Found {len(dev_dicts)} Spotify Connect device(s)."
                if dev_dicts
                else "No active Spotify Connect devices found."
            )
            return res, None

        if action == "seek":
            raw_ms = params.get("position_ms")
            if raw_ms is None:
                raw_sec = params.get("position_seconds")
                raw_ms = int(float(raw_sec) * 1000) if raw_sec is not None else 0
            pos_ms = max(0, int(raw_ms))
            return client.command(
                "seek",
                position_ms=pos_ms,
                device_id=params.get("device_id") or None,
            ), None

        if action == "shuffle":
            shuffle_val = params.get("shuffle")
            if shuffle_val is None:
                lowered_q = str(params.get("question") or "").lower()
                shuffle_val = not any(
                    w in lowered_q for w in ("off", "disable", "stop shuffle")
                )
            return client.command(
                "shuffle",
                shuffle=bool(shuffle_val),
                device_id=params.get("device_id") or None,
            ), None

        if action == "repeat":
            rep = str(params.get("repeat_state") or "").strip().lower()
            if rep not in ("track", "context", "off"):
                lowered_q = str(params.get("question") or "").lower()
                if "off" in lowered_q or "disable" in lowered_q:
                    rep = "off"
                elif "track" in lowered_q or "song" in lowered_q or "one" in lowered_q:
                    rep = "track"
                else:
                    rep = "context"
            return client.command(
                "repeat",
                repeat_state=rep,
                device_id=params.get("device_id") or None,
            ), None

        if action == "transfer":
            device_id = str(params.get("device_id") or "").strip()
            devices = client.read_devices()
            dev_dicts = [
                {
                    "id": getattr(d, "id", None),
                    "name": getattr(d, "name", None),
                    "type": getattr(d, "kind", None) or getattr(d, "type", None),
                    "is_active": bool(getattr(d, "is_active", False)),
                }
                for d in (devices or [])
            ]
            if not device_id:
                device_id = getattr(devices[0], "id", "") if devices else ""
            if not device_id:
                res = _EmptyResult(client.read_state())
                res.devices = dev_dicts
                return res, "no_device"
            res = client.command("transfer", device_id=device_id, start_playing=True)
            return res, None

        key = COMMAND_KEY.get(action)
        if key is None:
            return _EmptyResult(client.read_state()), "unsupported"
        return client.command(key), None

    # ------------------------------------------------------------------
    # Answers
    # ------------------------------------------------------------------

    def _blocked(
        self,
        action: str,
        reason: str,
        answer: str,
        **extra: Any,
    ) -> HandlerResult:
        """A refused command: artifact says why, answer says it in a sentence."""
        artifact: dict[str, Any] = {
            "type": "player",
            "ok": False,
            "action": action,
            "reason": reason,
            "state": {
                "available": False,
                "is_playing": False,
                "device": None,
                "track": None,
            },
            "recovery": {
                "open_spotify_url": "https://open.spotify.com",
                "settings_url": "/settings"
                if reason in ("no_token", "missing_scope")
                else None,
            },
        }
        artifact.update(extra)
        return HandlerResult(
            intent=Intent.PLAYBACK_CONTROL,
            context={"action": action, "ok": False, "reason": reason, **extra},
            answer=answer,
            tool_calls=[{"tool": "control_playback", "params": {"action": action}}],
            artifact=artifact,
        )

    @staticmethod
    def _answer(
        action: str, ok: bool, reason: str | None, state: dict[str, Any], detail: str
    ) -> str:
        """One honest sentence: what was asked, and what the device reports."""
        if reason == "needs_track":
            return (
                "To queue something I need the track — tell me its name and I will "
                "look it up first."
            )
        if reason == "no_device":
            return (
                "There is no active Spotify device to send that to. Open Spotify on "
                "a phone or the desktop app, then ask again."
            )
        if reason == "unsupported":
            return (
                "This build of the player client has no such command yet, so nothing "
                "was sent to Spotify."
            )
        device = state.get("device") or {}
        track = state.get("track") or {}
        where = device.get("name") or "the active device"
        what = track.get("name")
        if what and track.get("artists"):
            what = f"{what} — {track['artists']}"
        playing = "playing" if state.get("is_playing") else "paused"
        if not ok:
            return (
                detail or f"That command did not land; {where} still reports {playing}."
            )
        if what:
            return f"{action.capitalize()} sent to {where}. Now {playing}: {what}."
        return f"{action.capitalize()} sent to {where}. It reports {playing} with nothing loaded."


class _EmptyResult:
    """A result-shaped stand-in for a blocked command: the state, and no verdict.

    ``_issue`` returns ``(result, reason)`` in every branch, and the blocked
    branches still owe the caller the device state they just read — this carries
    it without inventing a ``TransportResult``.
    """

    def __init__(self, state: Any) -> None:
        self.state = state
        self.detail = ""
        self.accepted = False
        self.agrees = None
        self.devices: list[dict[str, Any]] | None = None
