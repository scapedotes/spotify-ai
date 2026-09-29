"""Taste-signal capture.

Every explicit (like/dislike/save) and implicit (skip/play/repeat) signal lands in
``app_feedback`` with a signed weight, so the learning engine recomputes taste from
evidence instead of trusting a single mutable counter.  ``tracks.historical_skip_ratio``
stays in sync as a derived, cheap signal for the recommender's tolerance logic.
"""

import logging
from datetime import UTC, datetime
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.db.models import AppFeedback, Artist, Track

logger = logging.getLogger(__name__)

#: The one signal that is not a weight but a hard exclusion.  "Don't show me
#: again" (roadmap ``E-8``) has to keep meaning *again*: the taste engine reads
#: this signal with **no date window**, so a dismissed track stays out of every
#: later ranking rather than returning when the feedback window rolls over.
DISMISS_SIGNAL = "dont_show"

# Signed strength per signal. Positive raises a track's weight in the taste model,
# negative lowers it; ``save`` is the strongest positive because it is deliberate,
# and ``dont_show`` the strongest negative because it is a refusal.
SIGNAL_WEIGHTS: dict[str, float] = {
    "like": 1.0,
    "save": 1.5,
    "repeat": 1.0,
    "queue_add": 0.75,
    "play": 0.25,
    "mood": 0.5,
    "skip": -0.5,
    "dislike": -1.0,
    "unsave": -1.0,
    "remove": -0.75,
    DISMISS_SIGNAL: -2.0,
}


class FeedbackService:
    """Persist and summarise taste signals."""

    @classmethod
    async def record(
        cls,
        db: AsyncSession,
        signal: str,
        *,
        track_id: Optional[int] = None,
        artist_id: Optional[int] = None,
        track_uri: Optional[str] = None,
        playlist_id: Optional[int] = None,
        weight: Optional[float] = None,
        source: str = "ui",
        context: Optional[dict] = None,
        note: Optional[str] = None,
        user_id: str = "default",
    ) -> dict[str, Any]:
        """Insert one feedback row, resolving the track by URI when given.

        Args:
            db: Async session.
            signal: One of :data:`SIGNAL_WEIGHTS` (unknown signals are accepted
                with a neutral weight so new UI affordances never fail to record).
            track_id / track_uri: Track reference; ``track_uri`` is resolved when
                ``track_id`` is absent.
            artist_id: Artist reference (falls back to the track's artist).
            weight: Overrides the signal's default strength.
            source: Emitting surface — ui | chat | recommend | quiz | spotify_sync.
            context: Free-form JSONB (hour, platform, session id, seed track, query).

        Returns:
            ``{"ok": bool, "id": int | None, "signal": str, "weight": float}``.
        """
        if track_id is None and track_uri:
            result = await db.execute(
                select(Track).where(Track.spotify_uri == track_uri)
            )
            track = result.scalar_one_or_none()
            if track is None:
                return {"ok": False, "id": None, "signal": signal, "weight": 0.0}
            track_id = track.id
            artist_id = artist_id or track.artist_id

        if artist_id is None and track_id is not None:
            result = await db.execute(
                select(Track.artist_id).where(Track.id == track_id)
            )
            artist_id = result.scalar_one_or_none()

        effective_weight = (
            float(weight) if weight is not None else SIGNAL_WEIGHTS.get(signal, 0.0)
        )
        row = AppFeedback(
            user_id=user_id,
            signal=signal,
            track_id=track_id,
            artist_id=artist_id,
            playlist_id=playlist_id,
            weight=effective_weight,
            source=source,
            context=context or {},
            note=note,
        )
        db.add(row)
        await db.commit()
        return {"ok": True, "id": row.id, "signal": signal, "weight": effective_weight}

    @classmethod
    async def recent(cls, db: AsyncSession, limit: int = 50) -> list[dict[str, Any]]:
        """Return the newest signals with track/artist names for display."""
        stmt = (
            select(AppFeedback, Track.name, Artist.name)
            .outerjoin(Track, Track.id == AppFeedback.track_id)
            .outerjoin(Artist, Artist.id == AppFeedback.artist_id)
            .order_by(AppFeedback.created_at.desc())
            .limit(limit)
        )
        rows = (await db.execute(stmt)).all()
        return [
            {
                "id": feedback.id,
                "signal": feedback.signal,
                "weight": feedback.weight,
                "source": feedback.source,
                "track": track_name,
                "artist": artist_name,
                "context": feedback.context,
                "created_at": feedback.created_at.isoformat()
                if feedback.created_at
                else None,
            }
            for feedback, track_name, artist_name in rows
        ]

    @classmethod
    async def summary(cls, db: AsyncSession, days: int = 90) -> dict[str, Any]:
        """Aggregate recent signals: per-signal counts and strongest tracks/artists."""
        since = datetime.now(UTC).timestamp() - days * 86400
        window = AppFeedback.created_at >= func.to_timestamp(since)

        per_signal = (
            await db.execute(
                select(AppFeedback.signal, func.count(AppFeedback.id))
                .where(window)
                .group_by(AppFeedback.signal)
            )
        ).all()
        top_tracks = (
            await db.execute(
                select(
                    Track.name, Artist.name, func.sum(AppFeedback.weight).label("score")
                )
                .join(Track, Track.id == AppFeedback.track_id)
                .outerjoin(Artist, Artist.id == AppFeedback.artist_id)
                .where(window, AppFeedback.track_id.is_not(None))
                .group_by(Track.name, Artist.name)
                .order_by(func.sum(AppFeedback.weight).desc())
                .limit(10)
            )
        ).all()
        top_artists = (
            await db.execute(
                select(Artist.name, func.sum(AppFeedback.weight).label("score"))
                .join(Artist, Artist.id == AppFeedback.artist_id)
                .where(window, AppFeedback.artist_id.is_not(None))
                .group_by(Artist.name)
                .order_by(func.sum(AppFeedback.weight).desc())
                .limit(10)
            )
        ).all()
        return {
            "days": days,
            "per_signal": {signal: int(count) for signal, count in per_signal},
            "total": int(sum(count for _, count in per_signal)),
            "top_tracks": [
                {"track": name, "artist": artist, "score": round(float(score), 3)}
                for name, artist, score in top_tracks
            ],
            "top_artists": [
                {"artist": name, "score": round(float(score), 3)}
                for name, score in top_artists
            ],
        }
