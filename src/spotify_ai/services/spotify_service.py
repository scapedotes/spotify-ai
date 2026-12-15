"""Spotify Playlist Export & Auto-Sync Service.

Provides core functions and service class for creating, updating, and syncing
AI-curated playlists directly to a user's Spotify account via the Spotify Web API.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
import logging
from typing import Any, Dict, List, Optional
import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from spotify_ai.db.models import (
    ListeningHistory,
    Track,
    UserPlaylist,
)
from spotify_ai.services.appwrite_broker import AppwriteSpotifyBroker
from spotify_ai.services.spotify_rate_limit import (
    get_cached_me,
    get_cached_search,
    set_cached_me,
    set_cached_search,
    spotify_request_sync,
)
from spotify_ai.services.spotify_sync import SpotifySyncService

logger = logging.getLogger(__name__)

SPOTIFY_API_BASE = "https://api.spotify.com/v1"


@dataclass
class PlaylistExportResult:
    """Summary of a playlist export / sync operation."""

    success: bool = False
    playlist_id: Optional[str] = None
    spotify_url: Optional[str] = None
    playlist_name: str = ""
    tracks_count: int = 0
    resolved_uris_count: int = 0
    message: str = ""
    errors: List[str] = field(default_factory=list)


class SpotifyService:
    """Service for interacting with Spotify Web API playlist endpoints."""

    @classmethod
    def get_valid_access_token(cls, db: Session) -> Optional[str]:
        """Fetch a valid Spotify access token, broker first, then the database.

        The Appwrite broker (``auth.lunaclone.me``) owns the Spotify client
        secret and the OAuth callback, so when it is configured its stored
        token is authoritative.  The Postgres token row remains the fallback
        for local development and for deployments that run their own PKCE flow.

        Returns valid access token string, or None if no valid token / credentials.
        """
        broker = AppwriteSpotifyBroker()
        try:
            if broker.configured:
                token = broker.get_valid_access_token()
                if token:
                    document = broker.fetch_token_document()
                    if document:
                        from spotify_ai.services.spotify_token_bridge import (
                            SpotifyTokenBridge,
                        )

                        SpotifyTokenBridge.mirror(db, document)
                    return token
                logger.info(
                    "Appwrite broker configured but returned no token; "
                    "falling back to the database token."
                )
        finally:
            broker.close()

        token = SpotifySyncService.get_stored_token(db)
        if not token or not token.access_token:
            return None

        if SpotifySyncService._is_token_expiring(token.expires_at):
            logger.info("Spotify access token expiring; executing refresh...")
            refreshed = SpotifySyncService._refresh_access_token(db, token)
            if refreshed:
                return refreshed
            return None

        return token.access_token

    @classmethod
    def get_current_user_profile(cls, access_token: str) -> Optional[Dict[str, Any]]:
        """Fetch current user's profile from Spotify /v1/me (cached & rate-limit safe)."""
        cached = get_cached_me(access_token)
        if cached and cached.get("id"):
            return cached
        headers = {"Authorization": f"Bearer {access_token}"}
        try:
            with httpx.Client(timeout=15.0) as client:
                resp = spotify_request_sync(
                    client, "GET", f"{SPOTIFY_API_BASE}/me", headers=headers
                )
                if resp.status_code == 200:
                    data = resp.json()
                    if isinstance(data, dict) and data.get("id"):
                        set_cached_me(access_token, data)
                    return data
                logger.error(
                    f"Failed to fetch Spotify profile: {resp.status_code} {resp.text}"
                )
                return None
        except Exception as exc:
            logger.error(f"Error fetching Spotify profile: {exc}")
            return None

    @classmethod
    def search_track_uri(
        cls, access_token: str, track_name: str, artist_name: Optional[str] = None
    ) -> Optional[str]:
        """Search Spotify API for a track's URI using track name and optional artist."""
        q = f"track:{track_name}"
        if artist_name:
            q += f" artist:{artist_name}"
        cache_key = f"sync_track_uri:{q.strip().lower()}"
        cached = get_cached_search(cache_key)
        if isinstance(cached, str) and cached:
            return cached

        headers = {"Authorization": f"Bearer {access_token}"}
        params = {"q": q, "type": "track", "limit": 1}
        try:
            with httpx.Client(timeout=15.0) as client:
                resp = spotify_request_sync(
                    client,
                    "GET",
                    f"{SPOTIFY_API_BASE}/search",
                    headers=headers,
                    params=params,
                )
                if resp.status_code == 200:
                    items = resp.json().get("tracks", {}).get("items", [])
                    if items and "uri" in items[0]:
                        uri = items[0]["uri"]
                        set_cached_search(cache_key, uri)
                        return uri
                return None
        except Exception as exc:
            logger.error(f"Error searching track URI for '{track_name}': {exc}")
            return None

    @classmethod
    def create_playlist(
        cls,
        access_token: str,
        user_id: str,
        name: str,
        description: str = "Curated by Spotify AI Analytics",
        is_public: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """Create a new playlist on Spotify for the user (rate-limit safe)."""
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        }
        body = {
            "name": name,
            "description": description,
            "public": is_public,
        }
        url = f"{SPOTIFY_API_BASE}/users/{user_id}/playlists"
        try:
            with httpx.Client(timeout=15.0) as client:
                resp = spotify_request_sync(
                    client, "POST", url, headers=headers, json=body
                )
                if resp.status_code in (200, 201):
                    return resp.json()
                logger.error(
                    f"Failed to create playlist: {resp.status_code} {resp.text}"
                )
                return None
        except Exception as exc:
            logger.error(f"Error creating playlist: {exc}")
            return None

    @classmethod
    def add_tracks_to_playlist(
        cls, access_token: str, playlist_id: str, track_uris: List[str]
    ) -> bool:
        """Add a list of Spotify track URIs to a Spotify playlist (in chunks of 100, paced)."""
        if not track_uris:
            return True

        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        }
        url = f"{SPOTIFY_API_BASE}/playlists/{playlist_id}/tracks"

        # Chunk into 100 URIs per request as specified by Spotify Web API
        chunk_size = 100
        with httpx.Client(timeout=20.0) as client:
            for i in range(0, len(track_uris), chunk_size):
                chunk = track_uris[i : i + chunk_size]
                try:
                    resp = spotify_request_sync(
                        client, "POST", url, headers=headers, json={"uris": chunk}
                    )
                    if resp.status_code not in (200, 201):
                        logger.error(
                            f"Failed to add tracks to playlist: {resp.status_code} {resp.text}"
                        )
                        return False
                except Exception as exc:
                    logger.error(f"Error adding tracks to playlist: {exc}")
                    return False
        return True

    @classmethod
    def export_playlist(
        cls,
        db: Session,
        playlist_name: str,
        tracks: List[Dict[str, str]],
        description: str = "Created by Spotify AI Analytics",
        is_public: bool = False,
    ) -> PlaylistExportResult:
        """Export a list of track objects to Spotify.

        `tracks` is a list of dicts: `[{"track_name": "...", "artist_name": "...", "spotify_uri": "..."}, ...]`
        """
        access_token = cls.get_valid_access_token(db)
        if not access_token:
            return PlaylistExportResult(
                success=False,
                playlist_name=playlist_name,
                message="No valid Spotify authorization found. Please authenticate via Spotify OAuth.",
                errors=["Missing or expired Spotify token"],
            )

        profile = cls.get_current_user_profile(access_token)
        if not profile or "id" not in profile:
            return PlaylistExportResult(
                success=False,
                playlist_name=playlist_name,
                message="Could not fetch user Spotify profile.",
                errors=["Failed to retrieve user ID"],
            )

        user_id = profile["id"]
        playlist_data = cls.create_playlist(
            access_token=access_token,
            user_id=user_id,
            name=playlist_name,
            description=description,
            is_public=is_public,
        )

        if not playlist_data or "id" not in playlist_data:
            return PlaylistExportResult(
                success=False,
                playlist_name=playlist_name,
                message="Spotify Web API playlist creation failed.",
                errors=["API creation error"],
            )

        spotify_playlist_id = playlist_data["id"]
        spotify_url = playlist_data.get("external_urls", {}).get(
            "spotify", f"https://open.spotify.com/playlist/{spotify_playlist_id}"
        )

        resolved_uris: List[str] = []
        for item in tracks:
            uri = item.get("spotify_uri") or item.get("uri")
            if not uri or not uri.startswith("spotify:track:"):
                track_name = item.get("track_name") or item.get("name", "")
                artist_name = item.get("artist_name") or item.get("artist", "")
                if track_name:
                    uri = cls.search_track_uri(access_token, track_name, artist_name)

            if uri and uri.startswith("spotify:track:"):
                resolved_uris.append(uri)

        if resolved_uris:
            cls.add_tracks_to_playlist(access_token, spotify_playlist_id, resolved_uris)

        # Save record in local user_playlists table
        try:
            local_playlist = UserPlaylist(
                name=playlist_name,
                description=description,
                spotify_uri=f"spotify:playlist:{spotify_playlist_id}",
                track_count=len(resolved_uris),
                is_ai_generated=True,
            )
            db.add(local_playlist)
            db.commit()
        except Exception as exc:
            db.rollback()
            logger.warning(f"Could not persist playlist to local DB: {exc}")

        return PlaylistExportResult(
            success=True,
            playlist_id=spotify_playlist_id,
            spotify_url=spotify_url,
            playlist_name=playlist_name,
            tracks_count=len(tracks),
            resolved_uris_count=len(resolved_uris),
            message=f"Successfully created playlist '{playlist_name}' on Spotify with {len(resolved_uris)} tracks.",
        )

    @classmethod
    def run_scheduled_auto_sync(
        cls,
        db: Session,
        dry_run: bool = False,
        vibe_query: str = "Daily AI Vibe - Curated Discoveries",
    ) -> Dict[str, Any]:
        """Execute scheduled auto-sync for dynamic RAG playlists."""
        # Query top active tracks from DB to form auto-sync candidate tracks
        stmt = (
            select(Track)
            .join(ListeningHistory, Track.id == ListeningHistory.track_id)
            .group_by(Track.id)
            .limit(20)
        )

        tracks_res = db.execute(stmt).scalars().all()

        candidate_tracks = []
        for tr in tracks_res:
            candidate_tracks.append(
                {
                    "track_name": tr.name,
                    "artist_name": tr.artist.name if tr.artist else "Unknown Artist",
                    "spotify_uri": tr.spotify_uri or f"spotify:track:{tr.id}",
                }
            )

        if not candidate_tracks:
            # Fallback tracks if DB is empty
            candidate_tracks = [
                {"track_name": "Midnight City", "artist_name": "M83"},
                {"track_name": "Starboy", "artist_name": "The Weeknd"},
                {"track_name": "Blinding Lights", "artist_name": "The Weeknd"},
            ]

        playlist_name = f"Spotify AI: {vibe_query}"
        description = f"Auto-synced dynamic playlist generated on {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}"

        if dry_run:
            return {
                "dry_run": True,
                "playlist_name": playlist_name,
                "candidate_tracks_count": len(candidate_tracks),
                "tracks": candidate_tracks,
                "status": "success",
                "message": f"[DRY RUN] Would create playlist '{playlist_name}' with {len(candidate_tracks)} tracks.",
            }

        result = cls.export_playlist(
            db=db,
            playlist_name=playlist_name,
            tracks=candidate_tracks,
            description=description,
            is_public=False,
        )

        return {
            "dry_run": False,
            "success": result.success,
            "playlist_id": result.playlist_id,
            "spotify_url": result.spotify_url,
            "playlist_name": result.playlist_name,
            "resolved_uris_count": result.resolved_uris_count,
            "message": result.message,
            "errors": result.errors,
        }
