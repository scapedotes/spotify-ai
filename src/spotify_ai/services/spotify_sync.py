"""Spotify Live Sync Engine & Token Refresh Service.

Provides core functions and class for fetching recently played tracks from the
Spotify Web API, resolving relational entities (Artist, Album, Track), and
ingesting plays into PostgreSQL without duplication via ON CONFLICT DO NOTHING.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import logging
from typing import Any, Dict, List, Optional, Tuple

import httpx
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from spotify_ai.config.settings import Settings
from spotify_ai.db.models import Album, Artist, ListeningHistory, SpotifyToken, Track
from spotify_ai.services.spotify_rate_limit import (
    SpotifyQuotaExceeded,
    endpoint_key,
    is_quota_blocked,
    is_quota_exceeded,
    mark_quota_blocked,
    parse_retry_after,
    record_spotify_call,
    wait_for_sync_slot,
)

logger = logging.getLogger(__name__)

SPOTIFY_TOKEN_URL = "https://accounts.spotify.com/api/token"
SPOTIFY_RECENTLY_PLAYED_URL = "https://api.spotify.com/v1/me/player/recently-played"


@dataclass
class SyncResult:
    """Summary of a recently-played sync execution."""

    fetched_count: int = 0
    inserted_count: int = 0
    duplicate_count: int = 0
    status: str = "success"  # "success", "partial_success", "error", "no_token"
    errors: List[str] = field(default_factory=list)


@dataclass
class SyncStatus:
    """Real-time status of Spotify sync engine and token state."""

    last_sync_at: Optional[datetime] = None
    total_plays: int = 0
    token_valid: bool = False
    token_expires_at: Optional[datetime] = None


class SpotifySyncService:
    """Service class for live Spotify play synchronization and token maintenance."""

    @classmethod
    def get_stored_token(cls, db: Session) -> Optional[SpotifyToken]:
        """Fetch the most recent SpotifyToken from the database."""
        stmt = select(SpotifyToken).order_by(SpotifyToken.id.desc()).limit(1)
        return db.execute(stmt).scalar_one_or_none()

    @classmethod
    def _is_token_expiring(
        cls, expires_at: Optional[datetime], buffer_seconds: int = 60
    ) -> bool:
        """Check if a token expiration timestamp is expired or expiring within buffer_seconds."""
        if not isinstance(expires_at, datetime):
            return False
        now = datetime.now(timezone.utc)
        if expires_at.tzinfo is None:
            exp = expires_at.replace(tzinfo=timezone.utc)
        else:
            exp = expires_at
        return now >= (exp - timedelta(seconds=buffer_seconds))

    @classmethod
    def _refresh_access_token(cls, db: Session, token: SpotifyToken) -> Optional[str]:
        """Refresh an access token using stored refresh_token and update DB row.

        Returns new access_token string if successful, or None on failure.
        """
        if not token.refresh_token:
            logger.error("Cannot refresh token: refresh_token is missing")
            return None

        settings = Settings()
        data = {
            "grant_type": "refresh_token",
            "refresh_token": token.refresh_token,
            "client_id": settings.spotify_client_id,
        }
        auth = None
        if settings.spotify_client_id and settings.spotify_client_secret:
            auth = httpx.BasicAuth(
                settings.spotify_client_id, settings.spotify_client_secret
            )

        try:
            with httpx.Client(timeout=10.0) as client:
                resp = client.post(SPOTIFY_TOKEN_URL, data=data, auth=auth)
                if resp.status_code != 200:
                    logger.error(
                        f"Token refresh failed ({resp.status_code}): {resp.text}"
                    )
                    return None

                token_data = resp.json()
                new_access_token = token_data.get("access_token")
                if not new_access_token:
                    logger.error("Token refresh response missing access_token")
                    return None

                token.access_token = new_access_token
                if "refresh_token" in token_data:
                    token.refresh_token = token_data["refresh_token"]
                expires_in = token_data.get("expires_in")
                if expires_in:
                    now = datetime.now(timezone.utc)
                    token.expires_at = now + timedelta(seconds=int(expires_in))
                if "token_type" in token_data:
                    token.token_type = token_data["token_type"]

                db.add(token)
                db.commit()
                return token.access_token
        except Exception as exc:
            logger.exception(f"Exception during token refresh: {exc}")
            return None

    @classmethod
    def ensure_valid_token(cls, db: Session) -> Optional[str]:
        """Checks latest SpotifyToken in DB.

        The Appwrite broker (when configured) is asked first and its token is
        mirrored into ``spotify_tokens``; otherwise the newest DB row is used,
        refreshing in place when it is expired or expires within 60 seconds.
        Returns access_token str or None.
        """
        from spotify_ai.services.spotify_token_bridge import SpotifyTokenBridge

        broker_token = SpotifyTokenBridge.ensure_valid_token(db)
        if broker_token:
            return broker_token

        token = cls.get_stored_token(db)
        if not token or not token.access_token:
            logger.warning("No stored Spotify token found in database")
            return None

        if cls._is_token_expiring(token.expires_at, buffer_seconds=60):
            logger.info(
                f"Token expired/expiring at {token.expires_at}. Initiating refresh."
            )
            return cls._refresh_access_token(db, token)

        return token.access_token

    @classmethod
    def _fetch_recently_played_api(
        cls, access_token: str, limit: int = 50
    ) -> Dict[str, Any]:
        """Call Spotify Web API /v1/me/player/recently-played.

        Returns JSON payload dict.
        """
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
            "User-Agent": "spotify-ai/1.0",
        }
        params = {"limit": min(limit, 50)}
        if is_quota_blocked() > 0:
            raise SpotifyQuotaExceeded(
                "Spotify Development Mode QUOTA_EXCEEDED breaker is active; "
                "skipping recently-played fetch."
            )

        with httpx.Client(timeout=10.0) as client:
            is_mock = isinstance(
                getattr(client, "_transport", None), httpx.MockTransport
            ) or not callable(getattr(client, "request", None))
            record_spotify_call(endpoint_key(SPOTIFY_RECENTLY_PLAYED_URL))
            if not is_mock:
                wait_for_sync_slot(is_mock=False)
            resp = client.get(
                SPOTIFY_RECENTLY_PLAYED_URL, headers=headers, params=params
            )
            if resp.status_code == 429 and is_quota_exceeded(resp):
                waited = mark_quota_blocked(parse_retry_after(resp, 1))
                logger.error(
                    "Spotify Developer Mode QUOTA_EXCEEDED on recently-played; "
                    "breaker set for %.0fs",
                    waited,
                )
                raise SpotifyQuotaExceeded(
                    "Spotify QUOTA_EXCEEDED on /me/player/recently-played"
                )
            if resp.status_code == 429:
                retry_after = resp.headers.get("Retry-After", "5")
                raise httpx.HTTPStatusError(
                    f"Rate limited by Spotify API (429). Retry after {retry_after}s",
                    request=resp.request,
                    response=resp,
                )
            if resp.status_code != 200:
                raise httpx.HTTPStatusError(
                    f"Spotify API error ({resp.status_code}): {resp.text}",
                    request=resp.request,
                    response=resp,
                )
            return resp.json()

    @classmethod
    def fetch_recently_played(
        cls, access_token: str, limit: int = 50
    ) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        """Call Spotify Web API /v1/me/player/recently-played.

        Returns (items_list, error_message).
        """
        try:
            payload = cls._fetch_recently_played_api(access_token, limit=limit)
            items = payload.get("items", []) if isinstance(payload, dict) else []
            return items, None
        except httpx.HTTPStatusError as exc:
            err_msg = str(exc.args[0]) if exc.args else f"Spotify API error: {exc}"
            logger.error(err_msg)
            return [], err_msg
        except Exception as exc:
            err_msg = f"HTTP request failed: {exc}"
            logger.exception(err_msg)
            return [], err_msg

    @classmethod
    def resolve_entity(cls, db: Session, track_data: Dict[str, Any]) -> Optional[int]:
        """Resolve or insert Artist, Album, and Track records for a Spotify track.

        Returns track.id.
        """
        track_uri = track_data.get("uri")
        if not track_uri:
            return None

        # 1. Existing Track check
        track = db.execute(
            select(Track).where(Track.spotify_uri == track_uri)
        ).scalar_one_or_none()
        if track:
            return track.id

        # 2. Artist resolution
        artist_id = None
        artists_data = track_data.get("artists", [])
        if artists_data:
            primary_artist = artists_data[0]
            artist_uri = primary_artist.get("uri")
            artist_name = primary_artist.get("name", "Unknown Artist")
            if artist_uri:
                artist = db.execute(
                    select(Artist).where(Artist.spotify_uri == artist_uri)
                ).scalar_one_or_none()
                if not artist:
                    try:
                        artist = Artist(spotify_uri=artist_uri, name=artist_name)
                        db.add(artist)
                        db.flush()
                    except IntegrityError:
                        db.rollback()
                        artist = db.execute(
                            select(Artist).where(Artist.spotify_uri == artist_uri)
                        ).scalar_one_or_none()
                artist_id = artist.id

        # 3. Album resolution
        album_id = None
        album_data = track_data.get("album")
        if album_data:
            album_uri = album_data.get("uri")
            album_name = album_data.get("name", "Unknown Album")
            if album_uri:
                album = db.execute(
                    select(Album).where(Album.spotify_uri == album_uri)
                ).scalar_one_or_none()
                if not album:
                    try:
                        album = Album(spotify_uri=album_uri, name=album_name)
                        db.add(album)
                        db.flush()
                    except IntegrityError:
                        db.rollback()
                        album = db.execute(
                            select(Album).where(Album.spotify_uri == album_uri)
                        ).scalar_one_or_none()
                album_id = album.id

        # 4. Create Track
        try:
            track = Track(
                spotify_uri=track_uri,
                name=track_data.get("name", "Unknown Track"),
                artist_id=artist_id,
                album_id=album_id,
                duration_ms=track_data.get("duration_ms"),
            )
            db.add(track)
            db.flush()
        except IntegrityError:
            db.rollback()
            track = db.execute(
                select(Track).where(Track.spotify_uri == track_uri)
            ).scalar_one_or_none()
            if not track:
                return None
        return track.id

    @classmethod
    def sync_recently_played(cls, db: Session, limit: int = 50) -> SyncResult:
        """Fetches plays from Spotify Web API, performs entity resolution,

        inserts plays into listening_history using pg_insert with
        on_conflict_do_nothing, and returns SyncResult.
        """
        result = SyncResult()

        access_token = cls.ensure_valid_token(db)
        if not access_token:
            result.status = "no_token"
            result.errors.append("No valid Spotify OAuth token available")
            return result

        try:
            payload = cls._fetch_recently_played_api(access_token, limit=limit)
            items = payload.get("items", []) if isinstance(payload, dict) else []
        except httpx.HTTPStatusError as exc:
            err_msg = str(exc.args[0]) if exc.args else f"Spotify API error: {exc}"
            logger.error(err_msg)
            result.status = "error"
            result.errors.append(err_msg)
            return result
        except Exception as exc:
            err_msg = f"HTTP request failed: {exc}"
            logger.exception(err_msg)
            result.status = "error"
            result.errors.append(err_msg)
            return result

        result.fetched_count = len(items)
        if not items:
            result.status = "success"
            return result

        lh_rows = []
        for item in items:
            track_data = item.get("track")
            played_at_str = item.get("played_at")
            if not track_data or not played_at_str:
                continue

            try:
                ts = datetime.fromisoformat(played_at_str.replace("Z", "+00:00"))
                track_id = cls.resolve_entity(db, track_data)
                if not track_id:
                    continue

                duration_ms = track_data.get("duration_ms") or 0

                lh_rows.append(
                    {
                        "ts": ts,
                        "platform": "spotify",
                        "ms_played": duration_ms,
                        "track_id": track_id,
                        "data_source": "spotify_api_sync",
                    }
                )
            except Exception as exc:
                logger.warning(f"Failed to process item: {exc}")
                result.errors.append(f"Failed to process play item: {exc}")

        if not lh_rows:
            result.status = "success" if not result.errors else "partial_success"
            return result

        lh_table = ListeningHistory.__table__
        stmt = pg_insert(lh_table).values(lh_rows)
        stmt = stmt.on_conflict_do_nothing(
            index_elements=["ts", "track_id", "ms_played"]
        )
        stmt = stmt.returning(lh_table.c.id)

        try:
            res = db.execute(stmt)
            inserted_rows = res.fetchall()
            result.inserted_count = len(inserted_rows)
            result.duplicate_count = len(lh_rows) - result.inserted_count
            result.status = "success" if not result.errors else "partial_success"
            db.commit()
        except Exception as exc:
            db.rollback()
            err_msg = f"Database batch insertion failed: {exc}"
            logger.exception(err_msg)
            result.status = "error"
            result.errors.append(err_msg)

        return result

    @classmethod
    def get_sync_status(cls, db: Session) -> SyncStatus:
        """Queries total plays count, last play timestamp, and token validity."""
        total_plays = db.execute(select(func.count(ListeningHistory.id))).scalar() or 0

        last_sync_at = db.execute(
            select(func.max(ListeningHistory.ts)).where(
                ListeningHistory.data_source == "spotify_api_sync"
            )
        ).scalar()
        if last_sync_at is None:
            last_sync_at = db.execute(select(func.max(ListeningHistory.ts))).scalar()

        token = cls.get_stored_token(db)
        if token and token.access_token:
            token_valid = not cls._is_token_expiring(token.expires_at, buffer_seconds=0)
            token_expires_at = (
                token.expires_at if isinstance(token.expires_at, datetime) else None
            )
        else:
            token_valid = False
            token_expires_at = None

        return SyncStatus(
            last_sync_at=last_sync_at,
            total_plays=total_plays,
            token_valid=token_valid,
            token_expires_at=token_expires_at,
        )


def ensure_valid_token(db: Session) -> Optional[str]:
    """Module-level function alias for SpotifySyncService.ensure_valid_token."""
    return SpotifySyncService.ensure_valid_token(db)


def sync_recently_played(db: Session, limit: int = 50) -> SyncResult:
    """Module-level function alias for SpotifySyncService.sync_recently_played."""
    return SpotifySyncService.sync_recently_played(db, limit=limit)


def get_sync_status(db: Session) -> SyncStatus:
    """Module-level function alias for SpotifySyncService.get_sync_status."""
    return SpotifySyncService.get_sync_status(db)
