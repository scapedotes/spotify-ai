"""D-9 · the real client: one HTTP request per planned call, plus the re-read.

The engine only needs :class:`~spotify_ai.writeback.engine.WriteBackClient` — the
seven methods below — which is what lets its tests run the whole executor against
a recording fake and never touch the owner's account.  This module is the *real*
implementation, and it is deliberately thin: it maps a planned call onto an HTTP
request and Spotify's answers back onto :class:`WriteBackError`, with the message
Spotify itself sent.

**The endpoints are Spotify's documented ones**, named here so a reader can check
them rather than trust them:

* ``GET /me`` — the owner's own id, needed by the create endpoint's path;
* ``POST /users/{user_id}/playlists`` — create (name, ``public``, description);
* ``PUT /playlists/{id}`` — rename (the only writable field here is the name);
* ``PUT /playlists/{id}/tracks`` — reorder (``range_start``/``insert_before``);
* ``POST /playlists/{id}/tracks`` — add uris, at most
  :data:`~spotify_ai.writeback.ops.TRACK_BATCH` per request;
* ``DELETE /playlists/{id}/tracks`` — remove uris at positions;
* ``DELETE /playlists/{id}/followers`` — "delete": Spotify's Web API has no hard
  delete, and the plan says so rather than pretending otherwise;
* ``GET /playlists/{id}`` and ``GET /playlists/{id}/tracks`` — the read-back.

Nothing here runs against the live account in this campaign: A-11 measured the
owner's token as carrying none of ``playlist-modify-*``, so the surface hides the
controls and the engine refuses the write.  The request *shapes* are proven
against ``httpx.MockTransport`` in ``tests/test_writeback.py``.
"""

import logging
from typing import Any

import httpx

from spotify_ai.writeback.engine import WriteBackError
from spotify_ai.writeback.verify import ReadBackView

logger = logging.getLogger(__name__)

#: Spotify's Web API root — the same host every other call in this repository uses.
API_BASE = "https://api.spotify.com/v1"

#: A call that has not answered in this long is a transport failure, and the
#: engine records it as one rather than holding the request open.
REQUEST_TIMEOUT_SECONDS = 15.0

#: How many 100-row pages the read-back walks before it stops.  A read that hit
#: this bound says so (:attr:`~verify.ReadBackView.truncated`) and the verifier
#: answers *unconfirmed* for anything it could not look at.
READ_BACK_PAGES = 5

#: One page of a playlist read.
READ_BACK_PAGE = 100


def _detail(response: httpx.Response) -> str:
    """Spotify's own error message, when it sent one — never the whole body."""
    try:
        payload: Any = response.json()
    except ValueError:
        return response.text[:200] if response.text else ""
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict) and isinstance(error.get("message"), str):
            return error["message"]
        if isinstance(error, str):
            return error
    return ""


class SpotifyWriteBackClient:
    """The real client: Spotify's playlist write endpoints and their read-back."""

    def __init__(
        self,
        access_token: str,
        *,
        base_url: str = API_BASE,
        timeout: float = REQUEST_TIMEOUT_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._token = access_token
        self._base = base_url.rstrip("/")
        self._timeout = timeout
        self._transport = transport
        self._user_id: str | None = None

    # -- the transport -----------------------------------------------------

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: dict[str, Any] | None = None,
        allow_404: bool = False,
    ) -> httpx.Response:
        """One authorised call; any answer outside 2xx/3xx becomes an error."""
        headers = {"Authorization": f"Bearer {self._token}"}
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout, transport=self._transport
            ) as http:
                response = await http.request(
                    method,
                    f"{self._base}{path}",
                    params=params,
                    json=json,
                    headers=headers,
                )
        except httpx.HTTPError as exc:
            raise WriteBackError(f"{method} {path} did not complete: {exc}") from exc
        if response.status_code == 404 and allow_404:
            return response
        if response.status_code >= 400:
            detail = _detail(response)
            raise WriteBackError(
                f"{method} {path} -> {response.status_code}"
                + (f": {detail}" if detail else "")
            )
        return response

    async def resolve_user_id(self) -> str:
        """The owner's Spotify id, read once and remembered."""
        if self._user_id is None:
            response = await self._request("GET", "/me")
            payload = response.json()
            user_id = payload.get("id") if isinstance(payload, dict) else None
            if not user_id:
                raise WriteBackError("GET /me answered without an id")
            self._user_id = str(user_id)
        return self._user_id

    # -- the six writes ----------------------------------------------------

    async def create_playlist(self, *, name: str, public: bool) -> str:
        """Create an empty playlist and return **the id Spotify gave it**."""
        user_id = await self.resolve_user_id()
        response = await self._request(
            "POST",
            f"/users/{user_id}/playlists",
            json={
                "name": name,
                "public": bool(public),
                "description": "Created by the Spotify AI analytics studio.",
            },
        )
        payload = response.json()
        playlist_id = payload.get("id") if isinstance(payload, dict) else None
        if not playlist_id:
            raise WriteBackError("POST /users/{id}/playlists answered without an id")
        return str(playlist_id)

    async def rename_playlist(self, playlist_id: str, name: str) -> None:
        """Rename one playlist.  The Web API writes the name and nothing else."""
        await self._request("PUT", f"/playlists/{playlist_id}", json={"name": name})

    async def reorder_playlist(
        self,
        playlist_id: str,
        *,
        range_start: int,
        insert_before: int,
        range_length: int = 1,
    ) -> None:
        """Move one row, in Spotify's own ``range_start``/``insert_before`` terms."""
        await self._request(
            "PUT",
            f"/playlists/{playlist_id}/tracks",
            json={
                "range_start": int(range_start),
                "insert_before": int(insert_before),
                "range_length": int(range_length),
            },
        )

    async def add_tracks(self, playlist_id: str, uris: list[str]) -> None:
        """Add one batch of uris — the engine chunks them at Spotify's ceiling."""
        await self._request(
            "POST", f"/playlists/{playlist_id}/tracks", json={"uris": list(uris)}
        )

    async def remove_tracks(
        self, playlist_id: str, rows: list[tuple[str, tuple[int, ...]]]
    ) -> None:
        """Remove uris at positions: ``{"tracks": [{"uri": ..., "positions": [...]}]}``."""
        body = {
            "tracks": [
                {"uri": uri, "positions": [int(p) for p in positions]}
                for uri, positions in rows
            ]
        }
        await self._request("DELETE", f"/playlists/{playlist_id}/tracks", json=body)

    async def delete_playlist(self, playlist_id: str) -> None:
        """The Web API's own "delete": unfollow, which removes it from the library."""
        await self._request("DELETE", f"/playlists/{playlist_id}/followers")

    # -- the read-back -----------------------------------------------------

    async def read_back(self, playlist_id: str) -> ReadBackView:
        """Re-read *playlist_id* through the API — the item's evidence.

        A 404 is not an error here: it is exactly what a successful
        ``delete_playlist`` reads back as, so it becomes ``present=False`` and the
        verifier decides what that means for the operation that ran.
        """
        response = await self._request(
            "GET", f"/playlists/{playlist_id}", allow_404=True
        )
        if response.status_code == 404:
            return ReadBackView(playlist_id=playlist_id, present=False)
        payload = response.json()
        name = payload.get("name") if isinstance(payload, dict) else None
        uris, total, truncated = await self._read_uris(playlist_id)
        return ReadBackView(
            playlist_id=playlist_id,
            name=str(name) if name is not None else None,
            uris=uris,
            total=total,
            present=True,
            truncated=truncated,
        )

    async def _read_uris(self, playlist_id: str) -> tuple[tuple[str, ...], int, bool]:
        """The playlist's track uris, bounded at :data:`READ_BACK_PAGES` pages."""
        uris: list[str] = []
        total = 0
        truncated = False
        for page in range(READ_BACK_PAGES):
            response = await self._request(
                "GET",
                f"/playlists/{playlist_id}/tracks",
                params={
                    "limit": READ_BACK_PAGE,
                    "offset": page * READ_BACK_PAGE,
                    "fields": "items(track(uri)),total,next",
                },
            )
            payload = response.json()
            if not isinstance(payload, dict):
                break
            items = payload.get("items") or []
            for item in items:
                track = item.get("track") if isinstance(item, dict) else None
                uri = track.get("uri") if isinstance(track, dict) else None
                uris.append(str(uri) if uri else "")
            total = int(payload.get("total") or len(uris))
            if not payload.get("next"):
                break
            if page == READ_BACK_PAGES - 1:
                truncated = True
        return tuple(uris), total, truncated


def build_client(
    access_token: str | None, **kwargs: Any
) -> SpotifyWriteBackClient | None:
    """A client for *access_token*, or ``None`` when there is no token to use."""
    if not access_token or not access_token.strip():
        return None
    return SpotifyWriteBackClient(access_token, **kwargs)
