"""Continuous Spotify ingest — keeps the database current with the account.

Seven independent sources, each idempotent and each recording its own cursor in
``sync_state`` so the scheduler can ask "what is due?" and run only that:

==========================  ==================================================
recently_played             new plays into ``listening_history``
liked_songs                 Liked Songs into ``saved_tracks`` (+ a ``save`` taste signal)
playlists                   playlists and their memberships
followed_artists            followed artists
top_items                   Spotify's top artists and tracks for a time range
artist_genres               Spotify genres + popularity per artist, by play volume
new_releases                each followed artist's newest albums and singles (E-6)
==========================  ==================================================

The *second* genre source (roadmap F-13) is deliberately not one of the seven: it
is a bounded, rate-limited backfill for the artists Spotify answered with
nothing, and it runs as its own one-shot pass (``spotify-ai second-genres``, or
``GenreProvenanceService``) rather than on the ingest tick.  See
:mod:`spotify_ai.services.genre_provenance_service`.

Everything runs on synchronous sessions in a worker thread — the scheduler owns
the event loop, and a slow Spotify page must never stall a request.  Tokens come
from the Appwrite broker through :class:`SpotifySyncService`, so a rotation in the
broker is picked up on the next run without touching the app.
"""

import logging
import time
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from spotify_ai.caching import invalidate_on_write
from spotify_ai.db.models import (
    Album,
    AppFeedback,
    Artist,
    FollowedArtist,
    LearningRun,
    ListeningHistory,
    PlaylistTrack,
    SavedTrack,
    SyncState,
    Track,
    UserPlaylist,
)
from spotify_ai.services import releases as releases_service
from spotify_ai.services.spotify_sync import SpotifySyncService

logger = logging.getLogger(__name__)

SPOTIFY_API = "https://api.spotify.com/v1"
PAGE_SLEEP_SECONDS = 0.2
MAX_LIKED_ITEMS = 5000

# Seconds between runs per source.  ``run_due`` compares these against the last
# recorded run in ``sync_state``; the scheduler ticks more often than the
# shortest interval so a due source is picked up promptly.
SOURCE_INTERVALS: dict[str, int] = {
    "recently_played": 900,
    "liked_songs": 1800,
    "playlists": 21600,
    "followed_artists": 21600,
    "top_items": 86400,
    "artist_genres": 21600,
    # E-6 · the release rail.  The key and the interval are the releases module's
    # own constants rather than a second spelling of them here: the surface reads
    # this category's ``sync_state`` row by that key, and the freshness it reports
    # is judged against this interval (``ingest_health.assess``).
    releases_service.SOURCE: releases_service.SOURCE_INTERVAL_SECONDS,
}


class SpotifyIngestService:
    """Pull new listening evidence from Spotify into the analytics database."""

    # ── Plumbing ────────────────────────────────────────────────────────────

    @classmethod
    def token(cls, db: Session) -> str | None:
        """Return a usable Spotify bearer token, or None when unavailable."""
        return SpotifySyncService.ensure_valid_token(db)

    @staticmethod
    def _headers(token: str) -> dict[str, str]:
        """Build the Spotify request headers for *token*."""
        return {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": "spotify-ai/1.0",
        }

    @staticmethod
    def _get(
        client: httpx.Client, url: str, token: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """GET a Spotify URL, honouring one Retry-After on HTTP 429."""
        headers = SpotifyIngestService._headers(token)
        response = client.get(url, headers=headers, params=params)
        if response.status_code == 429:
            retry_after = float(response.headers.get("Retry-After", "2") or 2)
            logger.warning(
                "Spotify rate limit on %s — sleeping %.1fs", url, retry_after
            )
            time.sleep(min(retry_after, 30.0))
            response = client.get(url, headers=headers, params=params)
        if response.status_code >= 400:
            msg = f"Spotify {response.status_code} on {url}: {response.text[:200]}"
            raise RuntimeError(msg)
        return response.json()

    @classmethod
    def _paged(
        cls,
        client: httpx.Client,
        url: str,
        token: str,
        params: dict[str, Any] | None,
        max_items: int = 0,
    ) -> list[dict[str, Any]]:
        """Follow ``next`` links collecting items, up to *max_items* (0 = all)."""
        collected: list[dict[str, Any]] = []
        payload = cls._get(client, url, token, params)
        while True:
            collected.extend(payload.get("items") or [])
            if max_items and len(collected) >= max_items:
                return collected[:max_items]
            next_url = payload.get("next")
            if not next_url:
                return collected
            time.sleep(PAGE_SLEEP_SECONDS)
            payload = cls._get(client, next_url, token, None)

    @staticmethod
    def _state(db: Session, source: str) -> SyncState:
        """Fetch or create the ``sync_state`` row for *source*."""
        row = db.get(SyncState, source)
        if row is None:
            row = SyncState(source=source, items_total=0, details={})
            db.add(row)
            db.flush()
        return row

    @staticmethod
    def _finish_state(
        row: SyncState,
        status: str,
        items_total: int | None = None,
        cursor: str | None = None,
        details: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        """Record the outcome of a source run."""
        row.last_run_at = datetime.now(UTC)
        row.last_status = status
        row.last_error = error
        if items_total is not None:
            row.items_total = items_total
        if cursor is not None:
            row.cursor = cursor
        if details is not None:
            row.details = details

    @staticmethod
    def _learning_run(
        db: Session,
        kind: str,
        status: str,
        processed: int,
        created: int,
        details: dict[str, Any],
    ) -> None:
        """Write one audit row for the job."""
        db.add(
            LearningRun(
                kind=kind,
                status=status,
                started_at=datetime.now(UTC),
                finished_at=datetime.now(UTC),
                items_processed=processed,
                items_created=created,
                details=details,
            )
        )

    @staticmethod
    def _known_artist_id(db: Session, uri: str, name: str | None = None) -> int | None:
        """Resolve an artist by Spotify URI, creating the row when unknown."""
        artist_id = db.execute(
            select(Artist.id).where(Artist.spotify_uri == uri)
        ).scalar_one_or_none()
        if artist_id is not None:
            return int(artist_id)
        artist = Artist(spotify_uri=uri, name=name or "Unknown Artist")
        db.add(artist)
        db.flush()
        return int(artist.id)

    @staticmethod
    def _known_album_id(db: Session, uri: str, name: str | None = None) -> int | None:
        """Resolve an album by Spotify URI, creating the row when unknown."""
        album_id = db.execute(
            select(Album.id).where(Album.spotify_uri == uri)
        ).scalar_one_or_none()
        if album_id is not None:
            return int(album_id)
        album = Album(spotify_uri=uri, name=name or "Unknown Album")
        db.add(album)
        db.flush()
        return int(album.id)

    @classmethod
    def _resolve_track(cls, db: Session, track_data: dict[str, Any]) -> int | None:
        """Return the local ``tracks.id`` for a Spotify track payload.

        Resolves artist and album too, so tracks discovered through the API carry
        the relationships the analytics queries join on.
        """
        uri = track_data.get("uri")
        if not uri:
            return None
        existing = db.execute(
            select(Track.id).where(Track.spotify_uri == uri)
        ).scalar_one_or_none()
        if existing:
            return int(existing)

        artist_id = None
        artists = track_data.get("artists") or []
        if artists and artists[0].get("uri"):
            artist_id = cls._known_artist_id(
                db, artists[0]["uri"], artists[0].get("name")
            )

        album_id = None
        album_data = track_data.get("album") or {}
        if album_data.get("uri"):
            album_id = cls._known_album_id(
                db, album_data["uri"], album_data.get("name")
            )

        track = Track(
            spotify_uri=uri,
            name=track_data.get("name", "Unknown Track"),
            artist_id=artist_id,
            album_id=album_id,
            duration_ms=track_data.get("duration_ms"),
        )
        db.add(track)
        db.flush()
        return int(track.id)

    @staticmethod
    def _spotify_id_from_uri(uri: str | None) -> str | None:
        """Return a real Spotify artist ID from a URI, or None when synthetic.

        Imported history identifies artists with ``local:artist:<hash>`` URIs that
        no Spotify endpoint accepts, so those are resolved by name instead.
        """
        if not uri:
            return None
        if uri.startswith("spotify:artist:"):
            return uri.split(":")[-1]
        if uri.isalnum() and len(uri) == 22:
            return uri
        if "/artist/" in uri:
            return uri.rsplit("/artist/", 1)[-1].split("?")[0]
        return None

    @classmethod
    def resolve_artist_id(
        cls, client: httpx.Client, token: str, artist: Artist
    ) -> str | None:
        """Return the real Spotify ID for *artist*, searching by name if needed.

        The resolved ID is cached on the row, so an artist is searched at most
        once no matter how often the genre sync runs.
        """
        if artist.spotify_id:
            return artist.spotify_id

        direct = cls._spotify_id_from_uri(artist.spotify_uri)
        if direct:
            artist.spotify_id = direct
            return direct

        name = (artist.name or "").strip()
        if not name:
            return None
        try:
            payload = cls._get(
                client,
                f"{SPOTIFY_API}/search",
                token,
                {"q": f'artist:"{name}"', "type": "artist", "limit": 1},
            )
        except Exception as exc:  # noqa: BLE001 — unresolved artists retry later
            logger.warning("Artist search failed for %r: %s", name, exc)
            return None
        items = ((payload.get("artists") or {}).get("items")) or []
        if not items:
            return None
        artist.spotify_id = items[0].get("id")
        return artist.spotify_id

    @staticmethod
    def _parse_ts(value: Any) -> datetime | None:
        """Parse a Spotify ISO-8601 timestamp, returning None on bad input."""
        if not isinstance(value, str) or not value:
            return None
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None

    # ── Sources ─────────────────────────────────────────────────────────────

    @classmethod
    def sync_liked_songs(cls, db: Session, limit: int = 0) -> dict[str, Any]:
        """Import Liked Songs into ``saved_tracks`` and record save signals.

        Args:
            db: Sync session.
            limit: Maximum tracks to read (0 = all, capped at 5,000).

        Returns:
            Summary dict with fetched/inserted/skipped counts.
        """
        token = cls.token(db)
        if not token:
            return {"status": "no_token"}

        max_items = min(limit, MAX_LIKED_ITEMS) if limit else MAX_LIKED_ITEMS
        try:
            with httpx.Client(timeout=20.0) as client:
                fetched = cls._paged(
                    client,
                    f"{SPOTIFY_API}/me/tracks",
                    token,
                    {"limit": 50},
                    max_items=max_items,
                )
        except Exception as exc:  # noqa: BLE001 — reported, not raised
            state = cls._state(db, "liked_songs")
            cls._finish_state(state, "error", error=str(exc)[:500])
            cls._learning_run(
                db, "ingest.liked", "error", 0, 0, {"error": str(exc)[:500]}
            )
            db.commit()
            return {"status": "error", "error": str(exc)[:500]}

        inserted = 0
        skipped = 0
        for position, item in enumerate(fetched):
            track_data = item.get("track") or item
            track_id = cls._resolve_track(db, track_data)
            if track_id is None:
                skipped += 1
                continue
            exists = db.execute(
                select(SavedTrack.id).where(SavedTrack.track_id == track_id)
            ).scalar_one_or_none()
            if exists:
                skipped += 1
                continue
            artist_id = db.execute(
                select(Track.artist_id).where(Track.id == track_id)
            ).scalar_one_or_none()
            db.add(
                SavedTrack(
                    track_id=track_id,
                    added_at=cls._parse_ts(item.get("added_at")),
                    position=position,
                )
            )
            db.add(
                AppFeedback(
                    signal="save",
                    track_id=track_id,
                    artist_id=artist_id,
                    weight=1.5,
                    source="spotify_sync",
                    context={"source": "liked_songs"},
                )
            )
            inserted += 1

        state = cls._state(db, "liked_songs")
        cls._finish_state(
            state,
            "success",
            items_total=db.execute(select(func.count(SavedTrack.id))).scalar() or 0,
            details={
                "last_fetched": len(fetched),
                "inserted": inserted,
                "skipped": skipped,
            },
        )
        cls._learning_run(
            db, "ingest.liked", "success", len(fetched), inserted, {"skipped": skipped}
        )
        db.commit()
        if inserted:
            # I-10: saved_tracks/app_feedback changed, so the aggregates that
            # read them are wrong now.  Guarded: an idle re-sync polls this
            # method every few hours and must not clear a warm cache (A-13).
            invalidate_on_write("ingest.liked_songs")
        return {
            "status": "success",
            "fetched": len(fetched),
            "inserted": inserted,
            "skipped": skipped,
        }

    @classmethod
    def sync_playlists(cls, db: Session, limit: int = 0) -> dict[str, Any]:
        """Sync the account's playlists and their memberships."""
        token = cls.token(db)
        if not token:
            return {"status": "no_token"}

        playlist_count = 0
        membership_count = 0
        try:
            with httpx.Client(timeout=20.0) as client:
                playlists = cls._paged(
                    client,
                    f"{SPOTIFY_API}/me/playlists",
                    token,
                    {"limit": 50},
                    max_items=limit,
                )
                for playlist in playlists:
                    spotify_id = playlist.get("uri") or playlist.get("id")
                    if not spotify_id:
                        continue
                    row = db.execute(
                        select(UserPlaylist).where(
                            UserPlaylist.spotify_id == spotify_id
                        )
                    ).scalar_one_or_none()
                    if row is None:
                        row = UserPlaylist(
                            spotify_id=spotify_id,
                            name=playlist.get("name") or "Untitled",
                        )
                        db.add(row)
                        db.flush()
                    row.name = playlist.get("name") or row.name
                    row.description = playlist.get("description") or row.description
                    row.track_count = (playlist.get("tracks") or {}).get(
                        "total"
                    ) or row.track_count
                    playlist_count += 1

                    playlist_id = playlist.get("id")
                    if not playlist_id:
                        continue
                    existing_positions = set(
                        db.execute(
                            select(PlaylistTrack.position).where(
                                PlaylistTrack.playlist_id == row.id
                            )
                        ).scalars()
                    )
                    offset = 0
                    while True:
                        page = cls._get(
                            client,
                            f"{SPOTIFY_API}/playlists/{playlist_id}/tracks",
                            token,
                            {"limit": 100, "offset": offset},
                        )
                        items = page.get("items") or []
                        for offset_item, item in enumerate(items):
                            position = offset + offset_item
                            if position in existing_positions:
                                continue
                            track_data = item.get("track") or {}
                            if not track_data.get("uri"):
                                continue
                            track_id = cls._resolve_track(db, track_data)
                            if track_id is None:
                                continue
                            db.add(
                                PlaylistTrack(
                                    playlist_id=row.id,
                                    track_id=track_id,
                                    position=position,
                                    added_at=cls._parse_ts(item.get("added_at")),
                                    added_by=(item.get("added_by") or {}).get("id"),
                                )
                            )
                            membership_count += 1
                        if not page.get("next") or not items:
                            break
                        offset += len(items)
                        time.sleep(PAGE_SLEEP_SECONDS)
        except Exception as exc:  # noqa: BLE001 — reported, not raised
            state = cls._state(db, "playlists")
            cls._finish_state(state, "error", error=str(exc)[:500])
            cls._learning_run(
                db,
                "ingest.playlists",
                "error",
                playlist_count,
                membership_count,
                {"error": str(exc)[:500]},
            )
            db.commit()
            return {
                "status": "error",
                "error": str(exc)[:500],
                "playlists": playlist_count,
            }

        state = cls._state(db, "playlists")
        cls._finish_state(
            state,
            "success",
            items_total=playlist_count,
            details={"memberships_added": membership_count},
        )
        cls._learning_run(
            db, "ingest.playlists", "success", playlist_count, membership_count, {}
        )
        db.commit()
        if playlist_count or membership_count:
            # I-10: playlists/memberships moved; anything counting library rows
            # is stale.  Guarded — an unchanged sync clears nothing.
            invalidate_on_write("ingest.playlists")
        return {
            "status": "success",
            "playlists": playlist_count,
            "memberships_added": membership_count,
        }

    @classmethod
    def sync_followed_artists(cls, db: Session) -> dict[str, Any]:
        """Sync followed artists into ``followed_artists``."""
        token = cls.token(db)
        if not token:
            return {"status": "no_token"}

        try:
            with httpx.Client(timeout=20.0) as client:
                payload = cls._get(
                    client,
                    f"{SPOTIFY_API}/me/following",
                    token,
                    {"type": "artist", "limit": 50},
                )
                artists = ((payload.get("artists") or {}).get("items")) or []
        except Exception as exc:  # noqa: BLE001
            state = cls._state(db, "followed_artists")
            cls._finish_state(state, "error", error=str(exc)[:500])
            cls._learning_run(
                db, "ingest.followed", "error", 0, 0, {"error": str(exc)[:500]}
            )
            db.commit()
            return {"status": "error", "error": str(exc)[:500]}

        added = 0
        for item in artists:
            uri = item.get("uri")
            if not uri:
                continue
            artist_id = cls._known_artist_id(db, uri, item.get("name"))
            exists = db.execute(
                select(FollowedArtist.id).where(FollowedArtist.artist_id == artist_id)
            ).scalar_one_or_none()
            if exists:
                continue
            db.add(FollowedArtist(artist_id=artist_id))
            added += 1

        state = cls._state(db, "followed_artists")
        cls._finish_state(
            state,
            "success",
            items_total=db.execute(select(func.count(FollowedArtist.id))).scalar() or 0,
            details={"fetched": len(artists), "added": added},
        )
        cls._learning_run(db, "ingest.followed", "success", len(artists), added, {})
        db.commit()
        if added:
            # I-10: followed_artists changed.
            invalidate_on_write("ingest.followed_artists")
        return {"status": "success", "fetched": len(artists), "added": added}

    @classmethod
    def sync_top_items(
        cls, db: Session, time_range: str = "medium_term"
    ) -> dict[str, Any]:
        """Store Spotify's ranked top artists and tracks for *time_range*."""
        token = cls.token(db)
        if not token:
            return {"status": "no_token"}

        try:
            with httpx.Client(timeout=20.0) as client:
                artist_items = (
                    cls._get(
                        client,
                        f"{SPOTIFY_API}/me/top/artists",
                        token,
                        {"time_range": time_range, "limit": 50},
                    ).get("items")
                    or []
                )
                track_items = (
                    cls._get(
                        client,
                        f"{SPOTIFY_API}/me/top/tracks",
                        token,
                        {"time_range": time_range, "limit": 50},
                    ).get("items")
                    or []
                )
        except Exception as exc:  # noqa: BLE001
            state = cls._state(db, "top_items")
            cls._finish_state(state, "error", error=str(exc)[:500])
            cls._learning_run(
                db, "ingest.top", "error", 0, 0, {"error": str(exc)[:500]}
            )
            db.commit()
            return {"status": "error", "error": str(exc)[:500]}

        details = {
            "time_range": time_range,
            "artists": [
                {"rank": rank, "name": a.get("name"), "id": a.get("id")}
                for rank, a in enumerate(artist_items, start=1)
            ],
            "tracks": [
                {
                    "rank": rank,
                    "name": t.get("name"),
                    "artist": (t.get("artists") or [{}])[0].get("name"),
                    "id": t.get("id"),
                }
                for rank, t in enumerate(track_items, start=1)
            ],
            "fetched_at": datetime.now(UTC).isoformat(),
        }
        state = cls._state(db, "top_items")
        cls._finish_state(
            state,
            "success",
            items_total=len(artist_items) + len(track_items),
            details=details,
        )
        cls._learning_run(
            db,
            "ingest.top",
            "success",
            len(artist_items) + len(track_items),
            0,
            details,
        )
        db.commit()
        return {
            "status": "success",
            "artists": len(artist_items),
            "tracks": len(track_items),
        }

    @staticmethod
    def _play_counts_subquery(min_plays: int) -> Any:
        """Per-artist play counts, restricted to artists at or above *min_plays*.

        Counted from ``listening_history``: an artist heard ninety times off one
        imported album is a real listening target, while five unplayed rows in
        ``tracks`` are not.
        """
        return (
            select(
                Track.artist_id.label("artist_id"),
                func.count(ListeningHistory.id).label("plays"),
            )
            .join(ListeningHistory, ListeningHistory.track_id == Track.id)
            .where(Track.artist_id.is_not(None))
            .group_by(Track.artist_id)
            .having(func.count(ListeningHistory.id) >= min_plays)
            .subquery()
        )

    @classmethod
    def _genre_pending_statement(cls, min_plays: int, max_artists: int = 0) -> Any:
        """Artists still missing genres, most-played first.

        An artist the *second* genre source has already answered is skipped: an
        empty answer from Spotify is exactly what sent it to the second source,
        and asking Spotify again would overwrite the genres that source found
        with the same empty list (roadmap F-13).
        """
        from spotify_ai.db.models import ArtistGenreSource

        play_counts = cls._play_counts_subquery(min_plays)
        answered_elsewhere = select(ArtistGenreSource.artist_id).where(
            ArtistGenreSource.source != "spotify"
        )
        stmt = (
            select(Artist)
            .join(play_counts, play_counts.c.artist_id == Artist.id)
            .where(Artist.genre_synced_at.is_(None))
            .where(Artist.id.not_in(answered_elsewhere))
            .order_by(play_counts.c.plays.desc())
        )
        if max_artists:
            stmt = stmt.limit(max_artists)
        return stmt

    @classmethod
    def sync_artist_genres(
        cls,
        db: Session,
        batch_size: int = 50,
        max_artists: int = 0,
        min_plays: int = 5,
    ) -> dict[str, Any]:
        """Fetch Spotify genres and popularity for artists still missing them.

        Only artists with at least *min_plays* plays are considered — the long
        tail of one-play artists would cost thousands of searches for a genre
        distribution it barely changes.  Plays are counted from
        ``listening_history``, not from the size of the local library: an artist
        heard ninety times off a single imported album matters more than one
        with five unplayed rows in ``tracks``.  Artists are processed in play-volume
        order so the most-listened names get genres first.  Imported rows carry
        synthetic ``local:artist:<hash>`` URIs, so a real ID is resolved by name
        once and cached; artists that cannot be resolved are marked synced so no
        run ever loops over them again.
        """
        token = cls.token(db)
        if not token:
            return {"status": "no_token"}

        play_counts = cls._play_counts_subquery(min_plays)
        stmt = cls._genre_pending_statement(min_plays, max_artists)
        pending = db.execute(stmt).scalars().all()
        if not pending:
            state = cls._state(db, "artist_genres")
            cls._finish_state(state, "success", details={"pending": 0})
            cls._learning_run(db, "ingest.genres", "success", 0, 0, {"pending": 0})
            db.commit()
            return {"status": "success", "artists_updated": 0, "pending": 0}

        updated = 0
        unresolved = 0
        try:
            with httpx.Client(timeout=20.0) as client:
                resolved: dict[str, Artist] = {}
                for artist in pending:
                    spotify_id = cls.resolve_artist_id(client, token, artist)
                    if not spotify_id:
                        artist.genre_synced_at = datetime.now(UTC)
                        unresolved += 1
                        continue
                    resolved[spotify_id] = artist

                ids = list(resolved)
                for start in range(0, len(ids), batch_size):
                    batch = ids[start : start + batch_size]
                    payload = cls._get(
                        client,
                        f"{SPOTIFY_API}/artists",
                        token,
                        {"ids": ",".join(batch[:50])},
                    )
                    by_id = {
                        item.get("id"): item
                        for item in (payload.get("artists") or [])
                        if item
                    }
                    for spotify_id in batch:
                        artist = resolved[spotify_id]
                        item = by_id.get(spotify_id)
                        artist.genre_synced_at = datetime.now(UTC)
                        if not item:
                            unresolved += 1
                            continue
                        artist.genres = list(item.get("genres") or [])
                        artist.popularity = item.get("popularity")
                        if item.get("name"):
                            artist.name = item["name"]
                        updated += 1
                    time.sleep(PAGE_SLEEP_SECONDS)
        except Exception as exc:  # noqa: BLE001 — partial progress is kept
            db.commit()
            state = cls._state(db, "artist_genres")
            cls._finish_state(
                state, "error", error=str(exc)[:500], details={"updated": updated}
            )
            cls._learning_run(
                db,
                "ingest.genres",
                "error",
                len(pending),
                updated,
                {"error": str(exc)[:500]},
            )
            db.commit()
            if updated:
                # I-10: genres written before the failure are still new genres.
                invalidate_on_write("ingest.artist_genres")
            return {
                "status": "error",
                "error": str(exc)[:500],
                "artists_updated": updated,
            }

        remaining = (
            db.execute(
                select(func.count(Artist.id))
                .join(play_counts, play_counts.c.artist_id == Artist.id)
                .where(Artist.genre_synced_at.is_(None))
            ).scalar()
            or 0
        )
        state = cls._state(db, "artist_genres")
        cls._finish_state(
            state,
            "success",
            items_total=updated,
            details={"pending": int(remaining), "unresolved": unresolved},
        )
        cls._learning_run(
            db,
            "ingest.genres",
            "success",
            len(pending),
            updated,
            {"pending": int(remaining), "unresolved": unresolved},
        )
        db.commit()
        if updated:
            # I-10: artists.genres is exactly what genre_distribution selects.
            invalidate_on_write("ingest.artist_genres")
        return {
            "status": "success",
            "artists_updated": updated,
            "unresolved": unresolved,
            "pending": int(remaining),
        }

    @classmethod
    def sync_recently_played(cls, db: Session, limit: int = 50) -> dict[str, Any]:
        """Delegate to the play-history sync and record its outcome."""
        token = cls.token(db)
        if not token:
            return {"status": "no_token"}

        result = SpotifySyncService.sync_recently_played(db, limit=limit)
        summary = {
            "status": result.status,
            "fetched": result.fetched_count,
            "inserted": result.inserted_count,
            "duplicates": result.duplicate_count,
            "errors": result.errors[:3],
        }
        state = cls._state(db, "recently_played")
        cls._finish_state(state, result.status, items_total=None, details=summary)
        cls._learning_run(
            db,
            "ingest.recent",
            result.status,
            result.fetched_count,
            result.inserted_count,
            summary,
        )
        db.commit()
        if result.inserted_count:
            # I-10: this is the writer that feeds every listening aggregate, and
            # the data anchor itself.  A poll that found no new plays inserted
            # nothing and leaves the cache warm (A-13).
            invalidate_on_write("ingest.recently_played")
        return summary

    @classmethod
    def sync_new_releases(cls, db: Session) -> dict[str, Any]:
        """E-6 · store each followed artist's newest albums and singles.

        The fetching and the parsing live in :mod:`spotify_ai.services.releases`
        — one ``/artists/{id}/albums`` call per followed artist (85 today), with
        the per-artist failures collected rather than raised — because the surface
        that renders the result and the run that fills it have to agree on the
        record's keys.  This method is the rail's half: it hands the module the
        rail's own ``_get`` (so rate limiting and error handling are one
        implementation), then records the outcome in ``sync_state`` under the
        category's own ``SOURCE``, which is the row the stale-ingest banner reads.

        No backfill lives here.  The run asks only for each artist's newest page
        and stores at most ``MAX_STORED_RELEASES`` records; it deliberately does
        **not** walk the 44,581 albums this catalogue already holds to fill in
        release dates — that is the "N API calls" the roadmap forbids, and it is
        why ``db.queries.ALBUM_RELEASE_DATE_AVAILABLE`` is an explicit flag rather
        than a silent COALESCE.
        """
        token = cls.token(db)
        if not token:
            return {"status": "no_token"}

        try:
            with httpx.Client(timeout=20.0) as client:

                def fetch(url: str, params: dict[str, Any]) -> dict[str, Any]:
                    return cls._get(client, url, token, params)

                summary = releases_service.sync(db, token, fetch)
        except Exception as exc:  # noqa: BLE001 — the rail records, never crashes
            state = cls._state(db, releases_service.SOURCE)
            cls._finish_state(state, "error", error=str(exc)[:500])
            cls._learning_run(
                db, "ingest.releases", "error", 0, 0, {"error": str(exc)[:500]}
            )
            db.commit()
            return {"status": "error", "error": str(exc)[:500]}

        state = cls._state(db, releases_service.SOURCE)
        cls._finish_state(
            state,
            summary["status"],
            items_total=summary["stored"],
            details=summary["details"],
        )
        cls._learning_run(
            db,
            "ingest.releases",
            summary["status"],
            summary["fetched"],
            summary["stored"],
            {"artists": summary["artists"], "errors": summary["errors"]},
        )
        db.commit()
        return summary

    # ── Orchestration ───────────────────────────────────────────────────────

    @classmethod
    def due_sources(cls, db: Session, now: datetime | None = None) -> list[str]:
        """Return the sources whose interval has elapsed."""
        now = now or datetime.now(UTC)
        due: list[str] = []
        for source, interval in SOURCE_INTERVALS.items():
            row = db.get(SyncState, source)
            if row is None or row.last_run_at is None:
                due.append(source)
                continue
            last = row.last_run_at
            if last.tzinfo is None:
                last = last.replace(tzinfo=UTC)
            if (now - last).total_seconds() >= interval:
                due.append(source)
        return due

    @classmethod
    def source_handlers(cls, db: Session) -> dict[str, Any]:
        """Every category's run, keyed by the ``sync_state`` source it writes.

        One mapping, read by ``run_due`` and by the test that pins the two tables
        together: a source added to :data:`SOURCE_INTERVALS` without a handler
        here would be "due" on every tick and fail inside the loop, which is a
        silent stall of exactly the kind the ingest-health surface exists to
        catch.  E-6's release category is the seventh entry, and the pin covers it
        like the six before it.
        """
        return {
            "recently_played": lambda: cls.sync_recently_played(db),
            "liked_songs": lambda: cls.sync_liked_songs(db),
            "playlists": lambda: cls.sync_playlists(db),
            "followed_artists": lambda: cls.sync_followed_artists(db),
            "top_items": lambda: cls.sync_top_items(db),
            "artist_genres": lambda: cls.sync_artist_genres(db),
            releases_service.SOURCE: lambda: cls.sync_new_releases(db),
        }

    @classmethod
    def run_due(cls, db: Session, now: datetime | None = None) -> dict[str, Any]:
        """Run every source that is due, then refresh materialized views once.

        Args:
            db: Sync session.
            now: Override for "now" (tests).

        Returns:
            ``{"ran": [...], "skipped": [...], "results": {...}}``.
        """
        due = cls.due_sources(db, now=now)
        skipped = [source for source in SOURCE_INTERVALS if source not in due]

        handlers = cls.source_handlers(db)

        results: dict[str, Any] = {}
        touched_plays = False
        for source in due:
            try:
                results[source] = handlers[source]()
            except Exception as exc:  # noqa: BLE001 — one source must not stop the rest
                logger.exception("Ingest source %s failed", source)
                results[source] = {"status": "error", "error": str(exc)[:500]}
            if source == "recently_played" and results[source].get("inserted"):
                touched_plays = True

        if touched_plays:
            try:
                from spotify_ai.db.matviews import refresh_matviews
                from spotify_ai.db.session import sync_engine

                with sync_engine.begin() as conn:
                    refresh_matviews(conn)
                results["_matviews_refreshed"] = True
            except Exception as exc:  # noqa: BLE001 — the ingest itself succeeded
                logger.warning("Materialized view refresh failed: %s", exc)
                results["_matviews_refreshed"] = False

        return {"ran": due, "skipped": skipped, "results": results}
