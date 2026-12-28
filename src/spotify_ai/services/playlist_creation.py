"""Create a Spotify playlist from a set of tracks, honestly.

The chat's ``create_spotify_playlist`` tool needs three things the rest of the
app already knows how to do:

* **the owner's token** — ``api.spotify_routes._owner_token`` is the one path
  (broker first, stored PKCE row second).  It is borrowed, never re-implemented;
* **the owner's id** — ``GET /v1/me``, kept for compatibility; the Personal
  Web API creates playlists through ``POST /v1/me/playlists``;
* **the tracks' URIs** — nothing here invents one.  A name is resolved against
  the local catalogue first (``tracks``/``artists``), then — only when a token
  exists — against ``GET /v1/search``; a name that resolves to neither stays
  unresolved and is reported as such.

Every failure is **typed data**, never an exception that reaches the chat
bubble::

    {"ok": False, "error": {"reason": "no_token"}}
    {"ok": False, "error": {"reason": "missing_scope",
                            "missing": ["playlist-modify-private"]}}
    {"ok": False, "error": {"reason": "spotify_status", "status": 403,
                            "endpoint": "/me/playlists",
                            "detail": "Insufficient client scope"}}

``reason`` is the vocabulary the handler and the card speak; ``detail`` is a
short excerpt of Spotify's body, capped by :data:`BODY_EXCERPT_LIMIT` so a
gateway's HTML error page cannot be pasted into a chat message.

Tracks are added in chunks of :data:`TRACK_CHUNK` — Spotify's
``POST /v1/playlists/{id}/items`` accepts at most 100 URIs per call, and a
playlist bigger than that is the normal case, not an edge case.
"""

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.services.setlist_creator import normalize_name, normalize_title
from spotify_ai.services.spotify_rate_limit import (
    get_cached_me,
    get_cached_search,
    parse_retry_after,
    set_cached_me,
    set_cached_search,
    spotify_request_async,
)

logger = logging.getLogger(__name__)

#: The Spotify Web API root — the base every client in this repo speaks.
SPOTIFY_API_BASE = "https://api.spotify.com/v1"

#: Spotify's per-call cap on ``POST /v1/playlists/{id}/items``.
TRACK_CHUNK = 100

#: How much of a failing response body is quoted back.  Enough to read a
#: Spotify message, short enough that a proxy's HTML page cannot fill the chat.
BODY_EXCERPT_LIMIT = 180

#: Playlist write scopes — either one covers a private playlist, and
#: ``playlist-modify-public`` is what a public one needs.
PLAYLIST_WRITE_SCOPES: tuple[str, ...] = (
    "playlist-modify-public",
    "playlist-modify-private",
)

#: The reason names the UI and the tests agree on.
REASON_NO_TOKEN = "no_token"
REASON_MISSING_SCOPE = "missing_scope"
REASON_SPOTIFY_STATUS = "spotify_status"


@dataclass(frozen=True)
class SpotifyCaller:
    """An HTTP client plus the headers one call needs.

    ``token`` is set when this module built the client (a token was handed in);
    it is ``None`` when the caller passed its own client, which then owns the
    ``Authorization`` header.  Keeping the two shapes behind one dataclass is
    what lets a test hand in ``httpx.AsyncClient(transport=MockTransport(...))``
    and drive the real code path.
    """

    client: httpx.AsyncClient
    token: str | None = None

    @property
    def headers(self) -> dict[str, str]:
        """The headers a request carries — the bearer only when we hold it."""
        if self.token:
            return {"Authorization": f"Bearer {self.token}"}
        return {}


def _caller(client_or_token: httpx.AsyncClient | str | None) -> SpotifyCaller | None:
    """Normalise ``client or token`` into a :class:`SpotifyCaller`, or ``None``."""
    if client_or_token is None:
        return None
    if isinstance(client_or_token, str):
        token = client_or_token.strip()
        if not token:
            return None
        return SpotifyCaller(
            client=httpx.AsyncClient(timeout=httpx.Timeout(15.0)), token=token
        )
    return SpotifyCaller(client=client_or_token, token=None)


def _excerpt(response: httpx.Response) -> str:
    """A short, single-line excerpt of a failing response body."""
    try:
        body = response.text
    except Exception:  # noqa: BLE001 — an unreadable body is not an error here
        body = ""
    return " ".join((body or "").split())[:BODY_EXCERPT_LIMIT]


def status_error(response: httpx.Response, endpoint: str) -> dict[str, Any]:
    """The typed error for a non-2xx Spotify answer."""
    err: dict[str, Any] = {
        "reason": REASON_SPOTIFY_STATUS,
        "status": response.status_code,
        "endpoint": endpoint,
        "detail": _excerpt(response),
    }
    if response.status_code == 429:
        err["retry_after_s"] = round(parse_retry_after(response, 1), 1)
    return {
        "ok": False,
        "error": err,
    }


def missing_scope_error(missing: Sequence[str]) -> dict[str, Any]:
    """The typed error for a token that measurably lacks a write scope."""
    return {
        "ok": False,
        "error": {
            "reason": REASON_MISSING_SCOPE,
            "missing": [scope for scope in missing],
        },
    }


def no_token_error() -> dict[str, Any]:
    """The typed error when the owner has no Spotify token at all."""
    return {"ok": False, "error": {"reason": REASON_NO_TOKEN}}


def _playlist_payload(response: httpx.Response) -> dict[str, Any]:
    """The created playlist, in the shape the card consumes."""
    try:
        body = response.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}
    external = (
        body.get("external_urls") if isinstance(body.get("external_urls"), dict) else {}
    )
    tracks = body.get("tracks")
    return {
        "id": body.get("id"),
        "uri": body.get("uri"),
        "url": external.get("spotify"),
        "name": body.get("name"),
        "description": body.get("description"),
        "track_count": tracks.get("total") if isinstance(tracks, dict) else None,
        "snapshot_id": body.get("snapshot_id"),
    }


async def read_me(caller: SpotifyCaller) -> dict[str, Any]:
    """``GET /v1/me`` — the owner's id, or a typed error.

    The path parameter of playlist creation is a user id; reading it from the
    token is what keeps the call aimed at the owner even if Spotify ever stops
    accepting the literal ``me`` there.
    """
    if caller.token:
        cached = get_cached_me(caller.token)
        if cached is not None:
            return cached
    try:
        response = await spotify_request_async(
            caller.client, "GET", f"{SPOTIFY_API_BASE}/me", headers=caller.headers
        )
    except httpx.HTTPError as exc:
        return {
            "ok": False,
            "error": {
                "reason": REASON_SPOTIFY_STATUS,
                "status": None,
                "endpoint": "/v1/me",
                "detail": type(exc).__name__,
            },
        }
    if response.status_code != 200:
        return status_error(response, "/v1/me")
    try:
        body = response.json()
    except ValueError:
        body = {}
    user_id = body.get("id") if isinstance(body, dict) else None
    if not user_id:
        return {
            "ok": False,
            "error": {
                "reason": REASON_SPOTIFY_STATUS,
                "status": response.status_code,
                "endpoint": "/v1/me",
                "detail": "the profile carried no user id",
            },
        }
    out = {"ok": True, "user_id": user_id, "display_name": body.get("display_name")}
    if caller.token:
        set_cached_me(caller.token, out)
    return out


async def create_playlist(
    client: httpx.AsyncClient | str | None,
    name: str,
    description: str = "",
    track_uris: Sequence[str] = (),
    is_public: bool = False,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Create a playlist and add *track_uris* to it, in chunks of 100.

    Args:
        client: An ``httpx.AsyncClient`` (its own headers must carry the bearer)
            **or** the owner's access token as a string, **or** ``None`` — the
            ``no_token`` answer.
        name: The playlist name.
        description: The playlist description (Spotify caps it at 300 chars; a
            longer one is truncated here rather than rejected there).
        track_uris: The ``spotify:track:…`` URIs to add, in order.  Empty entries
            are dropped — a playlist may legitimately be created empty.
        is_public: ``public`` on the create call.
        user_id: The owner's Spotify id.  When omitted it is read from
            ``GET /v1/me`` first.

    Returns:
        ``{"ok": True, id, uri, url, name, description, track_count,
        snapshot_id, added}`` on success, or ``{"ok": False, "error": {...}}``
        with one of the typed reasons at the top of this module.
    """
    spotify = _caller(client)
    if spotify is None:
        return no_token_error()

    owns_client = isinstance(client, str)
    try:
        if not user_id:
            me = await read_me(spotify)
            if not me.get("ok"):
                return me
            user_id = me["user_id"]

        body: dict[str, Any] = {
            "name": (name or "New playlist").strip()[:100] or "New playlist",
            "public": bool(is_public),
        }
        if description:
            body["description"] = description.strip()[:300]

        endpoint = "/me/playlists"
        try:
            response = await spotify_request_async(
                spotify.client,
                "POST",
                f"{SPOTIFY_API_BASE}{endpoint}",
                headers=spotify.headers,
                json=body,
            )
        except httpx.HTTPError as exc:
            return {
                "ok": False,
                "error": {
                    "reason": REASON_SPOTIFY_STATUS,
                    "status": None,
                    "endpoint": endpoint,
                    "detail": type(exc).__name__,
                },
            }
        if response.status_code not in (200, 201):
            return status_error(response, endpoint)

        created = _playlist_payload(response)
        playlist_id = created.get("id")
        if not playlist_id:
            return {
                "ok": False,
                "error": {
                    "reason": REASON_SPOTIFY_STATUS,
                    "status": response.status_code,
                    "endpoint": endpoint,
                    "detail": "the create answer carried no playlist id",
                },
            }

        uris = [uri for uri in track_uris if isinstance(uri, str) and uri.strip()]
        added = 0
        tracks_endpoint = f"/playlists/{playlist_id}/items"
        for start in range(0, len(uris), TRACK_CHUNK):
            chunk = uris[start : start + TRACK_CHUNK]
            try:
                chunk_response = await spotify_request_async(
                    spotify.client,
                    "POST",
                    f"{SPOTIFY_API_BASE}{tracks_endpoint}",
                    headers=spotify.headers,
                    json={"uris": chunk},
                )
            except httpx.HTTPError as exc:
                return {
                    "ok": False,
                    "error": {
                        "reason": REASON_SPOTIFY_STATUS,
                        "status": None,
                        "endpoint": tracks_endpoint,
                        "detail": type(exc).__name__,
                        "playlist_id": playlist_id,
                        "added": added,
                    },
                }
            if chunk_response.status_code not in (200, 201):
                error = status_error(chunk_response, tracks_endpoint)
                error["error"]["playlist_id"] = playlist_id
                error["error"]["added"] = added
                return error
            added += len(chunk)

        return {
            "ok": True,
            "id": playlist_id,
            "uri": created.get("uri") or f"spotify:playlist:{playlist_id}",
            "url": created.get("url")
            or f"https://open.spotify.com/playlist/{playlist_id}",
            "name": created.get("name") or body["name"],
            "description": created.get("description") or body.get("description", ""),
            "track_count": added,
            "snapshot_id": created.get("snapshot_id"),
            "added": added,
        }
    finally:
        if owns_client:
            await spotify.client.aclose()


#: The catalogue lookup: an exact title match, ranked by artist agreement.
#: ``spotify_uri`` is only ever read out of a row that already carries one, so a
#: row imported without it cannot produce an invented uri.
_LOCAL_LOOKUP_SQL = """
    SELECT
        t.spotify_uri                       AS uri,
        t.name                              AS track_name,
        a.name                              AS artist_name,
        CASE WHEN lower(btrim(a.name)) = :artist_key THEN 0 ELSE 1 END AS rank
    FROM tracks t
    JOIN artists a ON a.id = t.artist_id
    WHERE lower(btrim(t.name)) = :title_key
      AND t.spotify_uri IS NOT NULL
    ORDER BY rank, t.name
    LIMIT 5
"""

#: R5 · Fuzzy ILIKE retry searching both tracks and artists simultaneously,
#: with quotes and apostrophes normalized.
_FUZZY_LOOKUP_SQL = """
    SELECT
        t.spotify_uri                       AS uri,
        t.name                              AS track_name,
        a.name                              AS artist_name,
        CASE
            WHEN lower(btrim(a.name)) = :artist_key THEN 0
            WHEN a.name ILIKE :artist_pattern THEN 1
            ELSE 2
        END AS rank
    FROM tracks t
    JOIN artists a ON a.id = t.artist_id
    WHERE (
        t.name ILIKE :title_pattern
        OR REPLACE(REPLACE(REPLACE(REPLACE(t.name, '''', ''), '’', ''), '`', ''), '"', '') ILIKE :stripped_title_pattern
    )
      AND (
        :artist_pattern = '%%'
        OR a.name ILIKE :artist_pattern
        OR REPLACE(REPLACE(REPLACE(REPLACE(a.name, '''', ''), '’', ''), '`', ''), '"', '') ILIKE :stripped_artist_pattern
      )
      AND t.spotify_uri IS NOT NULL
    ORDER BY rank, t.name
    LIMIT 5
"""


def normalize_quotes(text: str) -> str:
    """Normalize typographic quotes and apostrophes (`'`, `’`, `"`, `` ` ``, `‘`, `“`, `”`) to ASCII."""
    if not text:
        return ""
    table = str.maketrans(
        {
            "’": "'",
            "‘": "'",
            "`": "'",
            "“": '"',
            "”": '"',
            "′": "'",
            "´": "'",
        }
    )
    return text.translate(table)


def strip_quotes(text: str) -> str:
    """Strip quotes and apostrophes for fuzzy ILIKE matching."""
    if not text:
        return ""
    normalized = normalize_quotes(text)
    for ch in ("'", '"', "`", "′", "´"):
        normalized = normalized.replace(ch, "")
    return " ".join(normalized.split()).lower()


async def update_playlist_details(
    client_or_token: httpx.AsyncClient | str | None,
    playlist_id: str,
    name: str,
    description: str | None = None,
) -> dict[str, Any]:
    """Rename (and optionally re-describe) a Spotify playlist."""
    spotify = _caller(client_or_token)
    if spotify is None:
        return no_token_error()
    payload: dict[str, Any] = {"name": name}
    if description is not None:
        payload["description"] = description
    try:
        response = await spotify_request_async(
            spotify.client,
            "PUT",
            f"{SPOTIFY_API_BASE}/playlists/{playlist_id}",
            headers=spotify.headers,
            json=payload,
        )
    except httpx.HTTPError as exc:
        return {
            "ok": False,
            "error": {
                "reason": REASON_SPOTIFY_STATUS,
                "status": 502,
                "endpoint": f"/playlists/{playlist_id}",
                "detail": str(exc)[:BODY_EXCERPT_LIMIT],
            },
        }
    if response.status_code not in (200, 204):
        return status_error(response, f"/playlists/{playlist_id}")
    return {
        "ok": True,
        "playlist_id": playlist_id,
        "name": name,
        "description": description,
    }


async def replace_playlist_tracks(
    client_or_token: httpx.AsyncClient | str | None,
    playlist_id: str,
    track_uris: Sequence[str],
) -> dict[str, Any]:
    """Replace a playlist's tracks with *track_uris* in batches of 100.

    Used by the prompted-playlist "Refine" flow: the first PUT replaces the
    whole playlist, so removed tracks really disappear instead of accumulating;
    any URIs beyond 100 are appended in further POST chunks.  All calls honour
    Spotify's ``Retry-After`` and Development-Mode quota breaker via
    :func:`spotify_rate_limit.spotify_request_async`.
    """
    spotify = _caller(client_or_token)
    if spotify is None:
        return no_token_error()
    clean = [uri for uri in track_uris if isinstance(uri, str) and uri]
    endpoint = f"/playlists/{playlist_id}/items"
    snapshot = None
    for index in range(0, max(len(clean), 1), TRACK_CHUNK):
        chunk = clean[index : index + TRACK_CHUNK]
        method = "PUT" if index == 0 else "POST"
        try:
            response = await spotify_request_async(
                spotify.client,
                method,
                f"{SPOTIFY_API_BASE}{endpoint}",
                headers=spotify.headers,
                json={"uris": chunk},
            )
        except httpx.HTTPError as exc:
            return {
                "ok": False,
                "error": {
                    "reason": REASON_SPOTIFY_STATUS,
                    "status": 502,
                    "endpoint": endpoint,
                    "detail": str(exc)[:BODY_EXCERPT_LIMIT],
                },
            }
        if response.status_code not in (200, 201):
            return status_error(response, endpoint)
        try:
            snapshot = response.json().get("snapshot_id") or snapshot
        except ValueError:
            pass
    return {
        "ok": True,
        "snapshot_id": snapshot,
        "count": len(clean),
        "uris": clean,
        "batches": max(1, (len(clean) + TRACK_CHUNK - 1) // TRACK_CHUNK),
    }


async def find_track_uris(
    names: Sequence[Any],
    db: AsyncSession,
    token: str | None = None,
    *,
    caller: SpotifyCaller | None = None,
    client: httpx.AsyncClient | None = None,
) -> list[dict[str, Any]]:
    """Resolve ``(name, artist)`` pairs to Spotify URIs — or to ``None``.

    Args:
        names: The curated tracks, as dicts carrying ``track_name`` (or ``name``)
            and ``artist_name`` (or ``artist``), the shape
            ``QueueCurationHandler`` produces.  A bare string is accepted as a
            track name with no artist.
        db: An open async session for the catalogue read.
        token: The owner's access token — enables the ``/v1/search`` fallback.
            Without it, a local miss stays unresolved.
        caller: A pre-built :class:`SpotifyCaller` (tests, or a caller that
            already resolved the token).  ``client`` is the plain-client alias.

    Returns:
        One entry per input, in order::

            {"name": ..., "artist": ..., "uri": "spotify:track:…"|None,
             "duration_ms": int|None, "source": "catalogue"|"spotify"|None}

        ``uri`` is ``None`` when nothing resolved — this function never invents a
        URI, which is what makes the handler's answer ("2 of 10 tracks could not
        be found") a measurement rather than a guess.
    """
    resolved: list[dict[str, Any]] = []
    spotify = caller or _caller(client) or _caller(token)
    owns_client = spotify is not None and spotify.token is not None

    try:
        for entry in names:
            if isinstance(entry, str):
                name, artist = entry, ""
            elif isinstance(entry, dict):
                name = str(entry.get("track_name") or entry.get("name") or "")
                artist = str(entry.get("artist_name") or entry.get("artist") or "")
            else:
                name, artist = str(entry), ""
            row: dict[str, Any] = {
                "name": name,
                "artist": artist,
                "uri": None,
                "duration_ms": None,
                "source": None,
            }
            if name.strip():
                row = await _resolve_one(row, db, spotify)
            resolved.append(row)
    finally:
        if owns_client and spotify is not None:
            await spotify.client.aclose()

    return resolved


async def _resolve_one(
    row: dict[str, Any],
    db: AsyncSession,
    spotify: SpotifyCaller | None,
) -> dict[str, Any]:
    """Catalogue first, Spotify second, nothing invented third."""
    title_key = normalize_title(row["name"]) or normalize_name(row["name"])
    artist_key = normalize_name(row["artist"])
    try:
        result = await db.execute(
            text(_LOCAL_LOOKUP_SQL),
            {"title_key": title_key, "artist_key": artist_key},
        )
        matches = result.fetchall()
    except Exception as exc:  # noqa: BLE001 — a catalogue miss must not end a turn
        logger.warning("Catalogue lookup failed for %r: %s", row["name"], exc)
        matches = []

    if not matches:
        try:
            norm_name = normalize_quotes(row["name"]).strip()
            norm_artist = normalize_quotes(row["artist"]).strip()
            result = await db.execute(
                text(_FUZZY_LOOKUP_SQL),
                {
                    "title_pattern": f"%{norm_name}%",
                    "stripped_title_pattern": f"%{strip_quotes(norm_name)}%",
                    "artist_key": artist_key,
                    "artist_pattern": f"%{norm_artist}%" if norm_artist else "%",
                    "stripped_artist_pattern": (
                        f"%{strip_quotes(norm_artist)}%" if norm_artist else "%"
                    ),
                },
            )
            matches = result.fetchall()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Fuzzy catalogue lookup failed for %r: %s", row["name"], exc)
            matches = []

    if matches:
        best = matches[0]
        uri = getattr(best, "uri", None) or (best[0] if best else None)
        if uri:
            row["uri"] = uri
            row["source"] = "catalogue"
            return row

    if spotify is None:
        return row

    query = f"track:{normalize_quotes(row['name'])}"
    if row["artist"]:
        query += f" artist:{normalize_quotes(row['artist'])}"
    cache_key = f"resolve:{query.lower()}"
    if spotify.token:
        cached_item = get_cached_search(cache_key)
        if isinstance(cached_item, dict):
            row.update(cached_item)
            return row
    endpoint = "/search"
    try:
        response = await spotify_request_async(
            spotify.client,
            "GET",
            f"{SPOTIFY_API_BASE}{endpoint}",
            headers=spotify.headers,
            params={"q": query, "type": "track", "limit": 1},
        )
    except httpx.HTTPError as exc:
        logger.warning("Spotify search failed for %r: %s", row["name"], exc)
        return row
    if response.status_code != 200:
        logger.info(
            "Spotify search for %r answered %s.", row["name"], response.status_code
        )
        return row
    try:
        body = response.json()
    except ValueError:
        return row
    tracks = body.get("tracks") if isinstance(body, dict) else None
    items = tracks.get("items") if isinstance(tracks, dict) else None
    if not items and ("'" in row["name"] or "’" in row["name"] or "`" in row["name"]):
        # Retry with quotes stripped
        stripped_q = f"track:{strip_quotes(row['name'])}"
        if row["artist"]:
            stripped_q += f" artist:{strip_quotes(row['artist'])}"
        try:
            retry_res = await spotify_request_async(
                spotify.client,
                "GET",
                f"{SPOTIFY_API_BASE}{endpoint}",
                headers=spotify.headers,
                params={"q": stripped_q, "type": "track", "limit": 1},
            )
            if retry_res.status_code == 200:
                retry_body = retry_res.json()
                retry_tracks = (
                    retry_body.get("tracks") if isinstance(retry_body, dict) else None
                )
                items = (
                    retry_tracks.get("items")
                    if isinstance(retry_tracks, dict)
                    else None
                )
        except Exception:  # noqa: BLE001
            pass
    if not items:
        return row
    first = items[0] if isinstance(items[0], dict) else {}
    uri = first.get("uri")
    if isinstance(uri, str) and uri.startswith("spotify:track:"):
        row["uri"] = uri
        row["source"] = "spotify"
        duration = first.get("duration_ms")
        if isinstance(duration, int):
            row["duration_ms"] = duration
        sid = first.get("id") or uri.rsplit(":", 1)[-1]
        if isinstance(sid, str) and sid:
            row["spotify_id"] = sid
        album_obj = first.get("album")
        if isinstance(album_obj, dict):
            images = album_obj.get("images") or []
            if (
                isinstance(images, list)
                and images
                and isinstance(images[0], dict)
                and isinstance(images[0].get("url"), str)
                and images[0]["url"]
            ):
                row["image_url"] = images[0]["url"]
        preview = first.get("preview_url")
        if isinstance(preview, str) and preview:
            row["preview_url"] = preview
        if spotify.token:
            set_cached_search(
                cache_key,
                {
                    k: row[k]
                    for k in (
                        "uri",
                        "source",
                        "duration_ms",
                        "spotify_id",
                        "image_url",
                        "preview_url",
                    )
                    if k in row
                },
            )
    return row


async def save_local_playlist(
    session: AsyncSession,
    *,
    name: str,
    description: str,
    tracks: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """Persist a curated playlist + tracks into Postgres ``user_playlists``/``playlist_tracks``.

    Used as a reliable fallback when Spotify's Development Mode daily write quota
    (HTTP 429 ``QUOTA_EXCEEDED``) blocks live ``POST /playlists/{id}/items`` so
    the user still gets a real, playable, exportable playlist inside ``/library``.
    """
    local_id = f"local:curated:{uuid.uuid4().hex[:12]}"
    uris = [
        str(t.get("uri")).strip()
        for t in tracks
        if isinstance(t, dict) and str(t.get("uri") or "").strip()
    ]
    total_ms = sum(
        int(t.get("duration_ms") or 0)
        for t in tracks
        if isinstance(t, dict) and isinstance(t.get("duration_ms"), int)
    )
    now_date = datetime.now(UTC).date()
    pl_row = (
        await session.execute(
            text(
                """
                INSERT INTO user_playlists (
                    spotify_id, name, description, last_modified,
                    track_count, total_duration_ms
                )
                VALUES (:sid, :name, :desc, :mod, :cnt, :dur)
                RETURNING id
                """
            ),
            {
                "sid": local_id,
                "name": name[:100],
                "desc": description[:300],
                "mod": now_date,
                "cnt": len(uris),
                "dur": total_ms,
            },
        )
    ).first()
    if pl_row is None:
        return {"ok": False, "error": {"reason": "db_insert_failed"}}
    playlist_pk = int(pl_row[0])

    # Resolve any matching tracks in our catalog by spotify_uri and link them.
    linked = 0
    if uris:
        found = (
            await session.execute(
                text(
                    "SELECT id, spotify_uri FROM tracks WHERE spotify_uri = ANY(:uris)"
                ),
                {"uris": uris},
            )
        ).fetchall()
        id_by_uri = {str(r[1]): int(r[0]) for r in found}
        for pos, uri in enumerate(uris):
            tid = id_by_uri.get(uri)
            if tid is None:
                continue
            await session.execute(
                text(
                    """
                    INSERT INTO playlist_tracks (playlist_id, track_id, position)
                    VALUES (:pid, :tid, :pos)
                    ON CONFLICT DO NOTHING
                    """
                ),
                {"pid": playlist_pk, "tid": tid, "pos": pos},
            )
            linked += 1
    await session.commit()
    return {
        "ok": True,
        "id": local_id,
        "uri": None,
        "url": f"/playlist/{playlist_pk}",
        "name": name[:100],
        "description": description[:300],
        "track_count": len(uris),
        "linked_tracks": linked,
        "saved_locally": True,
    }
