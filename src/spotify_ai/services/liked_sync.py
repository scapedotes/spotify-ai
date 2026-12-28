"""Native Liked Songs diff poller (Roadmap v6 P3.3).

Polls the owner's top-50 ``GET /me/tracks`` every 15 minutes (and on demand via
``POST /api/spotify/player/sync-liked``), inserting newly-liked tracks into the
local catalogue + ``saved_tracks`` and reporting them so the caller can mirror
the signal into Hindsight memory.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.db.models import Artist, SavedTrack, Track
from spotify_ai.db.session import async_session_factory
from spotify_ai.services.spotify_rate_limit import spotify_request_async
from spotify_ai.services.spotify_service import SPOTIFY_API_BASE

logger = logging.getLogger(__name__)

LIKED_POLL_INTERVAL_S = 15 * 60
LIKED_TOP_LIMIT = 50


def _spotify_id_from_uri(uri: str | None) -> str:
    raw = str(uri or "")
    return raw.rsplit(":", 1)[-1] if raw.startswith("spotify:track:") else raw


async def sync_liked_tracks(
    db: AsyncSession,
    token: str,
    *,
    limit: int = LIKED_TOP_LIMIT,
    http_client: httpx.AsyncClient | None = None,
    on_new_liked: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
) -> dict[str, Any]:
    """Diff the top-*limit* native Spotify likes against ``saved_tracks``."""
    if not token:
        return {"ok": False, "reason": "no_token", "added": [], "count": 0}
    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=10.0)
    try:
        try:
            response = await spotify_request_async(
                client,
                "GET",
                f"{SPOTIFY_API_BASE}/me/tracks",
                headers={"Authorization": f"Bearer {token}"},
                params={"limit": max(1, min(int(limit), 50))},
            )
        except httpx.HTTPError as exc:
            return {
                "ok": False,
                "reason": "spotify_unreachable",
                "detail": str(exc)[:180],
                "added": [],
                "count": 0,
            }
        if response.status_code != 200:
            return {
                "ok": False,
                "reason": "spotify_status",
                "status": response.status_code,
                "added": [],
                "count": 0,
            }
        items = (response.json() or {}).get("items") or []

        added: list[dict[str, Any]] = []
        checked = 0
        for entry in items:
            if not isinstance(entry, dict):
                continue
            track = entry.get("track") if isinstance(entry.get("track"), dict) else None
            if not track or not track.get("uri"):
                continue
            checked += 1
            uri = str(track.get("uri"))
            name = str(track.get("name") or "Unknown track")
            artists = track.get("artists") or []
            artist_name = (
                str(artists[0].get("name"))
                if artists and isinstance(artists[0], dict)
                else "Unknown artist"
            )
            artist_uri = (
                str(artists[0].get("uri"))
                if artists and isinstance(artists[0], dict) and artists[0].get("uri")
                else f"spotify:artist:{artist_name.lower().replace(' ', '-')[:64]}"
            )

            row = (
                await db.execute(select(Track).where(Track.spotify_uri == uri).limit(1))
            ).scalar_one_or_none()
            if row is None:
                artist = (
                    await db.execute(
                        select(Artist).where(Artist.spotify_uri == artist_uri).limit(1)
                    )
                ).scalar_one_or_none()
                if artist is None:
                    artist = Artist(spotify_uri=artist_uri, name=artist_name)
                    db.add(artist)
                    await db.flush()
                row = Track(
                    spotify_uri=uri,
                    name=name,
                    artist_id=artist.id,
                    duration_ms=track.get("duration_ms"),
                )
                db.add(row)
                await db.flush()
            saved = (
                await db.execute(
                    select(SavedTrack.id).where(SavedTrack.track_id == row.id).limit(1)
                )
            ).scalar_one_or_none()
            if saved is None:
                db.add(SavedTrack(track_id=row.id, added_at=datetime.now(UTC)))
                item = {
                    "uri": uri,
                    "spotify_id": _spotify_id_from_uri(uri),
                    "name": name,
                    "artist": artist_name,
                }
                added.append(item)
                if on_new_liked is not None:
                    result = on_new_liked(item)
                    if asyncio.iscoroutine(result):
                        await result
        await db.flush()
        return {
            "ok": True,
            "checked": checked,
            "count": len(added),
            "added": added,
        }
    finally:
        if owns_client:
            await client.aclose()


class LikedDiffPoller:
    """Lightweight 15-minute background loop for native Spotify likes."""

    def __init__(self, interval_s: float = LIKED_POLL_INTERVAL_S) -> None:
        self._interval_s = max(60.0, float(interval_s))
        self._task: asyncio.Task[None] | None = None
        self._running = False
        self._last_result: dict[str, Any] | None = None

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._loop(), name="liked-diff-poller")

    async def stop(self) -> None:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError, Exception:  # noqa: BLE001
                pass
            self._task = None

    async def run_once(self) -> dict[str, Any]:
        if os.environ.get("PYTEST_CURRENT_TEST"):
            return {"ok": False, "reason": "test_environment", "added": [], "count": 0}
        try:
            from spotify_ai.ai.handlers.playback_handler import owner_access

            access = await owner_access()
            token = getattr(access, "token", None)
            if not token:
                self._last_result = {
                    "ok": False,
                    "reason": "no_token",
                    "added": [],
                    "count": 0,
                }
                return self._last_result
            async with async_session_factory() as session:
                result = await sync_liked_tracks(session, token)
                await session.commit()
            self._last_result = result
            return result
        except Exception as exc:  # noqa: BLE001 — background loop must not die
            logger.warning("Liked diff poller failed: %s", exc)
            self._last_result = {
                "ok": False,
                "reason": "poller_error",
                "detail": str(exc)[:180],
                "added": [],
                "count": 0,
            }
            return self._last_result

    async def _loop(self) -> None:
        while self._running:
            try:
                await asyncio.sleep(self._interval_s)
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("Liked diff poller loop error: %s", exc)
