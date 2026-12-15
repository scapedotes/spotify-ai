"""S3 · ``create_spotify_playlist`` — curate, then write a real playlist.

The tool is a pipeline, and every stage is one the app already owns:

1. **curate** — ``QueueCurationHandler`` is the recommender the queue tool uses;
   this handler *calls* it rather than re-prompting a model, so a playlist and a
   queue for the same vibe cannot disagree about what the app likes;
2. **resolve** — ``services.playlist_creation.find_track_uris`` turns the curated
   ``(name, artist)`` pairs into ``spotify:track:`` URIs from the local
   catalogue first and Spotify search second.  The LLM's own ``spotify_uri``
   field is *ignored*: a model inventing an id is exactly the failure this stage
   exists to prevent, and a track that resolves nowhere is reported, not faked;
3. **write** — ``create_playlist`` posts to
   ``/v1/users/{id}/playlists`` and then ``/v1/playlists/{id}/tracks`` in
   chunks of 100;
4. **render** — the artifact is the card payload the browser draws
   (``templates/partials/_playlist_card.html`` + ``js/chat-playlist-card.js``).

The answer is a sentence built from the *response*: the real playlist id, its
real URL, and the count of tracks Spotify accepted — or the honest reason it did
not happen (no token, a scope that was measured missing, a non-2xx status).
"""

import logging
import re
from typing import Any

from spotify_ai.ai.handlers import HandlerBase, HandlerResult, Intent
from spotify_ai.ai.handlers.playback_handler import owner_access
from spotify_ai.ai.handlers.queue_curation_handler import QueueCurationHandler
from spotify_ai.db.session import async_session_factory
from spotify_ai.services.playlist_creation import create_playlist, find_track_uris

logger = logging.getLogger(__name__)

#: The capability whose scopes a playlist write needs (A-11's table).
PLAYLIST_CAPABILITY = "playlist_write"

#: Spotify caps a description at 300 characters; the handler keeps it short on
#: purpose so the card's subtitle is one line.
DESCRIPTION_LIMIT = 300

#: ``playlist named X`` / ``playlist called 'X'`` — the owner's own name for it.
_NAMED_RE = re.compile(
    r"(?:playlist|mix)\s+(?:named|called)\s+(?P<quote>[\"'“”‘’]?)(?P<name>.+?)(?P=quote)"
    r"(?:\s+(?:for|with|of|that|to)\b|[.?!]|$)",
    re.IGNORECASE,
)

#: Where the vibe starts once a name has been taken out of the sentence.
_VIBE_RE = re.compile(
    r"\b(?:for|with|of|that|to match|based on|full of|featuring)\b\s+(?P<vibe>.+)$",
    re.IGNORECASE,
)

#: The scaffolding words a generated name must not keep.
_FILLER_RE = re.compile(
    r"^(?:please\s+)?(?:can you\s+|could you\s+|would you\s+)?"
    r"(?:make|build|create|generate|put together|whip up)\s+(?:me\s+)?"
    r"(?:a|an|some)?\s*(?:new\s+)?(?:spotify\s+)?",
    re.IGNORECASE,
)

#: A trailing "mix"/"playlist", which a generated name must not repeat.
_TAIL_RE = re.compile(r"(?:^|\s)(?:playlist|mix|list)\s*$", re.IGNORECASE)

#: Speaker filler that adds nothing to a name.
_LEAD_RE = re.compile(
    r"^(?:i want|i'd like|i would like|give me|let's have|lets have)\s+", re.IGNORECASE
)


def _clean(value: str) -> str:
    """One line, no wrapping quotes, no scaffolding."""
    text = " ".join(str(value or "").split()).strip()
    text = _FILLER_RE.sub("", text)
    text = _LEAD_RE.sub("", text)
    return text.strip(" .,:;-—\"'“”‘’")


def parse_request(
    question: str, params: dict[str, Any] | None = None
) -> tuple[str, str]:
    """The playlist's name and the vibe it is curated for.

    Args:
        question: The owner's sentence.
        params: Extra parameters already extracted (``name``, ``vibe``).

    Returns:
        ``(name, vibe)``.  ``name`` is never empty — when the owner named
        nothing, it is built from the vibe (``"Late night jazz"`` →
        ``"Late Night Jazz Mix"``); ``vibe`` is the text the curator is given,
        which is the whole question when nothing narrower can be read out of it.
    """
    params = params or {}
    text = " ".join(str(question or "").split())
    name = _clean(str(params.get("name") or ""))
    vibe = _clean(str(params.get("vibe") or ""))

    match = _NAMED_RE.search(text)
    if match and not name:
        name = _clean(match.group("name"))
    remainder = text
    if match:
        remainder = (text[: match.start()] + " " + text[match.end() :]).strip()

    if not vibe:
        vibe_match = _VIBE_RE.search(remainder)
        vibe = _clean(vibe_match.group("vibe") if vibe_match else remainder)
    if not vibe:
        # A sentence that was only a name ("playlist named Sunday Slow") has no
        # vibe to read, and the name is the best description of it there is.
        vibe = name if match and not _clean(remainder) else _clean(text)

    if not name:
        base = _clean(vibe) or _clean(text) or "Chat"
        base = _TAIL_RE.sub("", base).strip(" .,:;-—")[:60]
        name = f"{base[0].upper()}{base[1:]} Mix" if base else "Chat mix"
    return name[:100], vibe or name


def _card(
    *,
    ok: bool,
    name: str,
    description: str,
    url: str | None,
    uri: str | None,
    playlist_id: str | None,
    tracks: list[dict[str, Any]],
    reason: str | None = None,
    detail: str | None = None,
) -> dict[str, Any]:
    """The card payload — the one shape the browser and the tests both read."""
    durations = [
        t.get("duration_ms") for t in tracks if isinstance(t.get("duration_ms"), int)
    ]
    card: dict[str, Any] = {
        "type": "playlist",
        "ok": ok,
        "id": playlist_id,
        "name": name,
        "description": description,
        "url": url,
        "uri": uri,
        "track_count": len(tracks),
        "duration_ms": sum(durations) if durations else None,
        "cover_urls": [t["image_url"] for t in tracks if t.get("image_url")][:4],
        "tracks": tracks,
    }
    if reason:
        card["reason"] = reason
    if detail:
        card["detail"] = detail
    return card


class PlaylistHandler(HandlerBase):
    """Curate a vibe into tracks and write them to a new Spotify playlist."""

    async def execute(self, params: dict[str, Any]) -> HandlerResult:
        """Run the tool: curate → resolve → create → card.

        Args:
            params: ``question`` (the owner's sentence), optionally ``name`` and
                ``vibe`` when the classifier already pulled them out.

        Returns:
            A HandlerResult whose ``artifact`` is the playlist card — success or
            blocked, never a raw exception — and whose ``answer`` is the sentence
            the owner reads.
        """
        question = str(params.get("question") or "")
        name, vibe = parse_request(question, params)

        curated = await QueueCurationHandler(self.llm).execute(
            {"question": vibe or question}
        )
        queue = curated.context.get("queue") or []
        if not queue:
            return self._blocked(
                name,
                "no_tracks",
                f'I could not curate "{name}": no tracks in your library matched '
                f'"{vibe}". Nothing was created on Spotify.',
                playlist_params={"name": name, "vibe": vibe},
            )

        access = await owner_access()
        if not access.token:
            return self._blocked(
                name,
                "no_token",
                f'I curated "{name}" but could not create it: no Spotify token is '
                "connected — connect it on the Settings page. Nothing was written.",
                playlist_params={"name": name, "vibe": vibe},
                tracks=self._unwritten_tracks(queue),
            )

        capability = None
        if access.report is not None:
            try:
                capability = access.report.capability(PLAYLIST_CAPABILITY)
            except Exception:  # noqa: BLE001 — an unmeasured report is not a block
                capability = None
        if capability is not None and capability.measured and not capability.enabled:
            return self._blocked(
                name,
                "missing_scope",
                f'"{name}" is curated, but this Spotify token cannot write playlists: '
                f"it does not carry {', '.join(capability.missing) or 'playlist-modify-private'}. "
                "Re-consent on the Settings page and ask again.",
                playlist_params={"name": name, "vibe": vibe},
                missing=list(capability.missing),
                tracks=self._unwritten_tracks(queue),
            )

        async with async_session_factory() as session:
            resolved = await find_track_uris(queue, session, token=access.token)

        uris = [row["uri"] for row in resolved if row.get("uri")]
        unresolved = [row for row in resolved if not row.get("uri")]
        if not uris:
            return self._blocked(
                name,
                "unresolved_tracks",
                f'I curated "{name}" but none of its {len(queue)} tracks could be '
                "resolved to a Spotify id, so no playlist was created.",
                playlist_params={"name": name, "vibe": vibe},
                tracks=self._unwritten_tracks(queue),
            )

        description = f"Curated in the chat for: {vibe}"[:DESCRIPTION_LIMIT]
        created = await create_playlist(
            access.token,
            name=name,
            description=description,
            track_uris=uris,
            is_public=False,
        )
        if not created.get("ok"):
            error = created.get("error") or {}
            reason = str(error.get("reason") or "spotify_status")
            return self._blocked(
                name,
                reason,
                self._creation_failure_answer(name, error),
                playlist_params={"name": name, "vibe": vibe},
                detail=error.get("detail"),
                missing=error.get("missing"),
                tracks=self._unwritten_tracks(queue),
            )

        written = [row for row in resolved if row.get("uri")]
        card_tracks = []
        for row in written:
            entry: dict[str, Any] = {
                "name": row["name"],
                "artist": row["artist"],
                "uri": row["uri"],
                "duration_ms": row.get("duration_ms"),
            }
            for opt in ("spotify_id", "image_url", "preview_url"):
                if row.get(opt):
                    entry[opt] = row[opt]
            card_tracks.append(entry)
        card = _card(
            ok=True,
            name=created.get("name") or name,
            description=created.get("description") or description,
            url=created.get("url"),
            uri=created.get("uri"),
            playlist_id=created.get("id"),
            tracks=card_tracks,
        )
        answer = (
            f'Created "{card["name"]}" on Spotify with '
            f"{created.get('track_count', len(card_tracks))} tracks"
            + (f" — {card['url']}" if card["url"] else "")
            + "."
        )
        if unresolved:
            answer += (
                f" {len(unresolved)} curated track"
                f"{'' if len(unresolved) == 1 else 's'} could not be resolved and "
                "was left out."
            )

        return HandlerResult(
            intent=Intent.CREATE_PLAYLIST,
            context={
                "name": card["name"],
                "vibe": vibe,
                "playlist": {
                    "id": card["id"],
                    "url": card["url"],
                    "uri": card["uri"],
                    "track_count": card["track_count"],
                },
                "unresolved": [row["name"] for row in unresolved],
                "unresolved_count": len(unresolved),
            },
            answer=answer,
            tool_calls=[
                {
                    "tool": "create_spotify_playlist",
                    "params": {
                        "name": card["name"],
                        "description": description,
                        "track_uris": uris,
                        "is_public": False,
                        "vibe": vibe,
                    },
                }
            ],
            artifact=card,
        )

    # ------------------------------------------------------------------
    # Blocked answers
    # ------------------------------------------------------------------

    def _blocked(
        self,
        name: str,
        reason: str,
        answer: str,
        *,
        playlist_params: dict[str, Any] | None = None,
        tracks: list[dict[str, Any]] | None = None,
        detail: str | None = None,
        missing: Any = None,
    ) -> HandlerResult:
        """A playlist that was not written — the reason in the card and the answer."""
        card = _card(
            ok=False,
            name=name,
            description="",
            url=None,
            uri=None,
            playlist_id=None,
            tracks=tracks or [],
            reason=reason,
            detail=detail,
        )
        if missing:
            card["missing"] = list(missing)
        return HandlerResult(
            intent=Intent.CREATE_PLAYLIST,
            context={
                "name": name,
                "ok": False,
                "reason": reason,
                "missing": list(missing) if missing else [],
                "detail": detail,
                "tracks": len(tracks or []),
            },
            answer=answer,
            tool_calls=[
                {
                    "tool": "create_spotify_playlist",
                    "params": {
                        "name": name,
                        "track_uris": [],
                        "reason": reason,
                        **(playlist_params or {}),
                    },
                }
            ],
            artifact=card,
        )

    @staticmethod
    def _unwritten_tracks(queue: list[Any]) -> list[dict[str, Any]]:
        """The curated tracks as card rows, with the URI deliberately absent.

        A blocked playlist still shows *what was curated* — that is the honest
        half of the answer — but a row here carries no ``uri`` because nothing
        resolved and nothing was written.
        """
        rows: list[dict[str, Any]] = []
        for entry in queue:
            if not isinstance(entry, dict):
                continue
            rows.append(
                {
                    "name": entry.get("track_name") or entry.get("name") or "",
                    "artist": entry.get("artist_name") or entry.get("artist") or "",
                    "uri": None,
                    "duration_ms": entry.get("duration_ms"),
                }
            )
        return rows

    @staticmethod
    def _creation_failure_answer(name: str, error: dict[str, Any]) -> str:
        """The sentence for a create call Spotify refused."""
        reason = error.get("reason")
        if reason == "missing_scope":
            missing = ", ".join(error.get("missing") or []) or "playlist-modify-private"
            return (
                f'Spotify refused to create "{name}": the token does not carry '
                f"{missing}. Re-consent on the Settings page and ask again."
            )
        if reason == "no_token":
            return (
                f'Could not create "{name}": no Spotify token is connected — connect '
                "it on the Settings page."
            )
        status = error.get("status")
        detail = error.get("detail") or "no detail came back"
        return (
            f'Spotify refused to create "{name}" (HTTP {status}): {detail}. '
            "Nothing was written."
        )
