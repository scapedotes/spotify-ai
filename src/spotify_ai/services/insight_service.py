"""Insight analyses over the listening history.

Four questions the dashboards could not answer before, each computed from the
stored plays rather than from an LLM's recollection:

* **mood journey** — how the valence/energy mix moved month by month;
* **listening sessions** — real sessions (plays grouped by a gap threshold),
  with their length distribution and the tracks that tend to open them;
* **vibe search** — free-text search over the 128-d semantic vibe space, so
  "rainy night drive" can find tracks that were never tagged with those words;
* **taste drift** — the per-period drift series the learning engine already
  computes, with the genre and artist moves that explain it.

Every helper takes a sync session because the queries are plain SQL; the route
layer runs them in a worker thread.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any, Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

#: A pause longer than this ends one session and starts the next.
SESSION_GAP_MINUTES = 30

#: The four quadrants used by the taste profile's mood mix.
MOODS = ("happy", "calm", "intense", "melancholy")


def _share(value: Any, total: float) -> float:
    """Return ``value/total`` as a rounded share, or 0.0 when total is zero."""
    if not total or value is None:
        return 0.0
    return round(float(value) / total, 4)


def _dominant(record: dict[str, Any]) -> Optional[str]:
    """Return the quadrant with the largest share in *record*."""
    shares = {mood: record.get(mood) or 0.0 for mood in MOODS}
    if not any(shares.values()):
        return None
    return max(shares, key=lambda key: shares[key])


def summarise_sessions(
    sessions: list[dict[str, Any]], *, gap_minutes: int = SESSION_GAP_MINUTES
) -> dict[str, Any]:
    """Aggregate raw session rows into the numbers the UI reports.

    Args:
        sessions: Rows of ``{started_at, ended_at, tracks, minutes}``.
        gap_minutes: The threshold that defined the sessions (echoed back).

    Returns:
        Counts, averages, the longest session and the busiest starting hour.
    """
    if not sessions:
        return {
            "sessions": 0,
            "gap_minutes": gap_minutes,
            "avg_minutes": 0.0,
            "avg_tracks": 0.0,
            "longest": None,
            "busiest_hour": None,
            "by_hour": {},
        }

    minutes = [float(s.get("minutes") or 0.0) for s in sessions]
    tracks = [int(s.get("tracks") or 0) for s in sessions]
    by_hour: dict[int, int] = {}
    for session in sessions:
        started = session.get("started_at")
        if started is None:
            continue
        hour = started.hour
        by_hour[hour] = by_hour.get(hour, 0) + 1

    longest = max(sessions, key=lambda s: float(s.get("minutes") or 0.0))
    longest_start = longest.get("started_at")
    return {
        "sessions": len(sessions),
        "gap_minutes": gap_minutes,
        "avg_minutes": round(sum(minutes) / len(minutes), 1),
        "avg_tracks": round(sum(tracks) / len(tracks), 1),
        "total_hours": round(sum(minutes) / 60.0, 1),
        "longest": {
            "started_at": longest_start.isoformat() if longest_start else None,
            "minutes": round(float(longest.get("minutes") or 0.0), 1),
            "tracks": int(longest.get("tracks") or 0),
        },
        "busiest_hour": max(by_hour, key=lambda hour: by_hour[hour])
        if by_hour
        else None,
        "by_hour": {str(hour): count for hour, count in sorted(by_hour.items())},
    }


class InsightService:
    """Read-only analyses that feed the insight pages and the chat."""

    # ── Mood journey ──────────────────────────────────────────────────────

    @classmethod
    def mood_journey(cls, db: Session, months: int = 18) -> list[dict[str, Any]]:
        """Return the per-month valence/energy mix, oldest first.

        Shares are computed over plays (not weighted by recency) so a month
        reads as what was actually on, and months with no feature coverage are
        skipped instead of reported as empty.
        """
        rows = (
            db.execute(
                text(
                    """
                    SELECT DATE_TRUNC('month', lh.ts) AS month,
                           COUNT(*) AS plays,
                           COUNT(*) FILTER (WHERE tf.valence >= 0.5 AND tf.energy >= 0.5) AS happy,
                           COUNT(*) FILTER (WHERE tf.valence >= 0.5 AND tf.energy < 0.5) AS calm,
                           COUNT(*) FILTER (WHERE tf.valence < 0.5 AND tf.energy >= 0.5) AS intense,
                           COUNT(*) FILTER (WHERE tf.valence < 0.5 AND tf.energy < 0.5) AS melancholy
                    FROM listening_history lh
                    JOIN track_features tf ON tf.track_id = lh.track_id
                    WHERE lh.ts >= NOW() - (:months * INTERVAL '1 month')
                      AND tf.valence IS NOT NULL
                      AND tf.energy IS NOT NULL
                    GROUP BY 1
                    ORDER BY 1
                    """
                ),
                {"months": months},
            )
            .mappings()
            .all()
        )
        journey: list[dict[str, Any]] = []
        for row in rows:
            total = float(row["plays"] or 0)
            record: dict[str, Any] = {
                "month": row["month"].date().isoformat() if row["month"] else None,
                "plays": int(row["plays"] or 0),
            }
            for mood in MOODS:
                record[mood] = _share(row[mood], total)
            record["dominant"] = _dominant(record)
            journey.append(record)
        return journey

    # ── Sessions ──────────────────────────────────────────────────────────

    @classmethod
    def sessions(
        cls, db: Session, days: int = 90, gap_minutes: int = SESSION_GAP_MINUTES
    ) -> dict[str, Any]:
        """Return session analytics for the last *days* of listening."""
        rows = (
            db.execute(
                text(
                    """
                    WITH ordered AS (
                        SELECT ts, LAG(ts) OVER (ORDER BY ts) AS prev_ts
                        FROM listening_history
                        WHERE ts >= NOW() - (:days * INTERVAL '1 day')
                    ),
                    flagged AS (
                        SELECT ts,
                               CASE WHEN prev_ts IS NULL
                                      OR ts - prev_ts > (:gap_minutes * INTERVAL '1 minute')
                                    THEN 1 ELSE 0 END AS starts
                        FROM ordered
                    ),
                    numbered AS (
                        SELECT ts, SUM(starts) OVER (ORDER BY ts) AS session_id
                        FROM flagged
                    )
                    SELECT session_id, MIN(ts) AS started_at, MAX(ts) AS ended_at,
                           COUNT(*) AS tracks,
                           EXTRACT(EPOCH FROM (MAX(ts) - MIN(ts))) / 60.0 AS minutes
                    FROM numbered
                    GROUP BY session_id
                    ORDER BY started_at
                    """
                ),
                {"days": days, "gap_minutes": gap_minutes},
            )
            .mappings()
            .all()
        )
        summary = summarise_sessions(
            [dict(row) for row in rows], gap_minutes=gap_minutes
        )
        summary["days"] = days
        summary["openers"] = cls.session_openers(db, days=days, gap_minutes=gap_minutes)
        return summary

    @classmethod
    def session_openers(
        cls,
        db: Session,
        days: int = 90,
        gap_minutes: int = SESSION_GAP_MINUTES,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        """Return the tracks that most often start a listening session."""
        rows = (
            db.execute(
                text(
                    """
                    WITH ordered AS (
                        SELECT ts, track_id, LAG(ts) OVER (ORDER BY ts) AS prev_ts
                        FROM listening_history
                        WHERE ts >= NOW() - (:days * INTERVAL '1 day')
                    ),
                    starts AS (
                        SELECT ts, track_id
                        FROM ordered
                        WHERE prev_ts IS NULL
                           OR ts - prev_ts > (:gap_minutes * INTERVAL '1 minute')
                    )
                    SELECT t.name AS track, ar.name AS artist,
                           COUNT(*) AS openings
                    FROM starts s
                    JOIN tracks t ON t.id = s.track_id
                    LEFT JOIN artists ar ON ar.id = t.artist_id
                    GROUP BY t.name, ar.name
                    ORDER BY COUNT(*) DESC, t.name
                    LIMIT :limit
                    """
                ),
                {"days": days, "gap_minutes": gap_minutes, "limit": limit},
            )
            .mappings()
            .all()
        )
        return [
            {
                "track": row["track"],
                "artist": row["artist"],
                "openings": int(row["openings"] or 0),
            }
            for row in rows
        ]

    # ── Drift ─────────────────────────────────────────────────────────────

    @classmethod
    def drift_series(cls, db: Session, limit: int = 24) -> dict[str, Any]:
        """Return the stored per-period drift series with its biggest movers."""
        rows = (
            db.execute(
                text(
                    """
                    SELECT period_start, period_end, plays, hours, distinct_artists,
                           top_genres, top_artists, drift_score, narrative
                    FROM taste_snapshots
                    ORDER BY period_start DESC
                    LIMIT :limit
                    """
                ),
                {"limit": limit},
            )
            .mappings()
            .all()
        )
        series: list[dict[str, Any]] = []
        for row in rows:
            series.append(
                {
                    "period_start": row["period_start"].isoformat()
                    if row["period_start"]
                    else None,
                    "plays": int(row["plays"] or 0),
                    "hours": round(float(row["hours"] or 0.0), 1),
                    "distinct_artists": int(row["distinct_artists"] or 0),
                    "drift": round(float(row["drift_score"] or 0.0), 4),
                    "top_genres": (row["top_genres"] or [])[:3],
                    "top_artists": (row["top_artists"] or [])[:3],
                }
            )
        series.reverse()
        drifts = [item["drift"] for item in series]
        return {
            "periods": len(series),
            "series": series,
            "mean_drift": round(sum(drifts) / len(drifts), 4) if drifts else None,
            "peak": max(series, key=lambda item: item["drift"]) if series else None,
        }

    # ── Vibe search ───────────────────────────────────────────────────────

    @classmethod
    async def vibe_search(
        cls, db: Any, query: str, limit: int = 10, min_similarity: float = 0.0
    ) -> dict[str, Any]:
        """Search the semantic vibe space with free text.

        The query is embedded into the same 128-d space the tracks live in (the
        background rail), then ordered by cosine distance, so the search finds
        tracks that *feel* like the query without sharing a single word with it.
        """
        from spotify_ai.enrichment.vibe_vector_service import VibeVectorService

        service = VibeVectorService()
        vector = await service._generate_vector(f"Vibe description: {query}")
        if vector is None:
            return {
                "query": query,
                "status": "embedding_failed",
                "items": [],
                "detail": "Could not embed the query — the background LLM rail is unavailable.",
            }
        vector_str = "[" + ",".join(f"{value:.6f}" for value in vector) + "]"
        rows = (
            (
                await db.execute(
                    text(
                        """
                    SELECT t.name AS track, t.spotify_uri, ar.name AS artist,
                           t.lyrical_sentiment_score,
                           1 - (svv.semantic_vibe_vector <=> CAST(:vec AS vector(128))) AS similarity
                    FROM semantic_vibe_vectors svv
                    JOIN tracks t ON t.id = svv.track_id
                    LEFT JOIN artists ar ON ar.id = t.artist_id
                    WHERE 1 - (svv.semantic_vibe_vector <=> CAST(:vec AS vector(128))) >= :min_similarity
                    ORDER BY svv.semantic_vibe_vector <=> CAST(:vec AS vector(128))
                    LIMIT :limit
                    """
                    ),
                    {
                        "vec": vector_str,
                        "limit": limit,
                        "min_similarity": min_similarity,
                    },
                )
            )
            .mappings()
            .all()
        )
        return {
            "query": query,
            "status": "ok",
            "generated_at": datetime.now(UTC).isoformat(),
            "items": [
                {
                    "track": row["track"],
                    "artist": row["artist"],
                    "spotify_uri": row["spotify_uri"],
                    "sentiment": row["lyrical_sentiment_score"],
                    "similarity": round(float(row["similarity"] or 0.0), 4),
                }
                for row in rows
            ],
        }
