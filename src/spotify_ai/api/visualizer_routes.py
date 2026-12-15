"""FastAPI router for Audio Visualizer & Audio Feature Playground endpoints.

Endpoints:
- `GET /api/visualizer/sample-tracks` — Fetch sample tracks with audio features & preview URLs.
- `GET /api/visualizer/track-features/{track_id}` — Fetch specific track audio features & preview info.
"""

import logging
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, Query
from sqlalchemy import and_, desc, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from spotify_ai.db.models import Artist, ListeningHistory, Track, TrackFeatures
from spotify_ai.db.session import get_db

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/visualizer", tags=["visualizer"])


@router.get("/sample-tracks", summary="Fetch sample tracks for audio visualizer")
async def get_sample_tracks(
    limit: int = Query(10, ge=1, le=50),
    artist: Optional[str] = Query(
        None, description="Filter by artist name (partial match)"
    ),
    genre: Optional[str] = Query(
        None, description="Filter by genre (partial match on track.genre)"
    ),
    period_days: Optional[int] = Query(
        None, ge=1, le=3650, description="Only tracks added within this many days"
    ),
    db: AsyncSession = Depends(get_db),
) -> List[Dict[str, Any]]:
    """Fetch sample tracks with audio features and preview metadata.

    Supports optional filtering by artist name, genre, and time period.
    Falls back to hardcoded samples if the database is unavailable.
    """
    tracks = []
    try:
        filters = [Track.spotify_uri.like("spotify:track:%")]
        play_counts = (
            select(
                ListeningHistory.track_id.label("track_id"),
                func.count(ListeningHistory.id).label("plays"),
            )
            .group_by(ListeningHistory.track_id)
            .subquery()
        )
        stmt = (
            select(Track, TrackFeatures)
            .outerjoin(TrackFeatures, Track.id == TrackFeatures.track_id)
            .outerjoin(play_counts, Track.id == play_counts.c.track_id)
            .join(Track.artist)
            # artist.name is read below; an un-loaded relationship raises
            # MissingGreenlet in async context, which the except block below
            # used to misreport as "database unavailable".
            .options(joinedload(Track.artist))
            .order_by(desc(func.coalesce(play_counts.c.plays, 0)), Track.id)
        )

        if artist:
            filters.append(Artist.name.ilike(f"%{artist}%"))
        if genre:
            filters.append(Track.genre.ilike(f"%{genre}%"))
        if period_days:
            filters.append(
                text(f"tracks.created_at >= NOW() - INTERVAL '1 day' * {period_days}")
            )

        if filters:
            stmt = stmt.where(and_(*filters))

        stmt = stmt.limit(limit)
        res = await db.execute(stmt)
        rows = res.all()

        for track, features in rows:
            artist_name = track.artist.name if track.artist else "Unknown Artist"
            tracks.append(
                {
                    "track_id": track.id,
                    "track_name": track.name,
                    "artist_name": artist_name,
                    "spotify_uri": track.spotify_uri,
                    # tracks has no preview_url column; previews would need a
                    # Spotify API call, so the field is reported as unknown.
                    "preview_url": None,
                    "duration_ms": track.duration_ms,
                    "audio_features": {
                        "danceability": features.danceability if features else 0.65,
                        "energy": features.energy if features else 0.75,
                        "valence": features.valence if features else 0.60,
                        "tempo": features.tempo if features else 120.0,
                        "acousticness": features.acousticness if features else 0.20,
                        "instrumentalness": features.instrumentalness
                        if features
                        else 0.05,
                        "speechiness": features.speechiness if features else 0.08,
                    },
                }
            )
    except Exception as exc:
        logger.warning(
            "Database unavailable for sample-tracks (%s) — returning fallback sample data.",
            exc,
        )

    if not tracks:
        # Fallback sample data if database is empty or unavailable
        tracks = [
            {
                "track_id": 1,
                "track_name": "Midnight City",
                "artist_name": "M83",
                "spotify_uri": "spotify:track:1",
                "preview_url": None,
                "duration_ms": 243000,
                "audio_features": {
                    "danceability": 0.72,
                    "energy": 0.88,
                    "valence": 0.65,
                    "tempo": 125.0,
                    "acousticness": 0.05,
                    "instrumentalness": 0.12,
                    "speechiness": 0.04,
                },
            },
            {
                "track_id": 2,
                "track_name": "Starboy",
                "artist_name": "The Weeknd",
                "spotify_uri": "spotify:track:2",
                "preview_url": None,
                "duration_ms": 230000,
                "audio_features": {
                    "danceability": 0.80,
                    "energy": 0.82,
                    "valence": 0.70,
                    "tempo": 120.0,
                    "acousticness": 0.10,
                    "instrumentalness": 0.00,
                    "speechiness": 0.07,
                },
            },
        ]

    return tracks


@router.get("/track-features/{track_id}", summary="Get audio features for visualizer")
async def get_track_visualizer_features(
    track_id: int,
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Fetch audio feature vector and preview metadata for a single track."""
    row = None
    try:
        stmt = (
            select(Track, TrackFeatures)
            .outerjoin(TrackFeatures, Track.id == TrackFeatures.track_id)
            .where(Track.id == track_id)
            # The artist is read below; without eager loading, the relationship
            # triggers a lazy load inside async context and raises
            # MissingGreenlet (every real-data request used to 500 here).
            .options(joinedload(Track.artist))
        )
        res = await db.execute(stmt)
        row = res.first()
    except Exception as exc:
        logger.warning(
            "Database unavailable for track-features (%s) — returning fallback data.",
            exc,
        )

    if not row:
        return {
            "track_id": track_id,
            "track_name": f"Sample Track #{track_id}",
            "artist_name": "Spotify AI Artist",
            "preview_url": None,
            "audio_features": {
                "danceability": 0.70,
                "energy": 0.75,
                "valence": 0.60,
                "tempo": 120.0,
                "acousticness": 0.20,
                "instrumentalness": 0.10,
                "speechiness": 0.05,
            },
        }

    track, features = row
    artist_name = track.artist.name if track.artist else "Unknown Artist"
    return {
        "track_id": track.id,
        "track_name": track.name,
        "artist_name": artist_name,
        "spotify_uri": track.spotify_uri,
        # No preview_url column exists on tracks; see sample-tracks above.
        "preview_url": None,
        "audio_features": {
            "danceability": features.danceability if features else 0.65,
            "energy": features.energy if features else 0.75,
            "valence": features.valence if features else 0.60,
            "tempo": features.tempo if features else 120.0,
            "acousticness": features.acousticness if features else 0.20,
            "instrumentalness": features.instrumentalness if features else 0.05,
            "speechiness": features.speechiness if features else 0.08,
        },
    }
