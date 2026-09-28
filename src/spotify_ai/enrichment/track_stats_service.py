"""Track stats backfill service — computes album_completion_rate and historical_skip_ratio.

Uses bulk SQL UPDATE statements for performance on large datasets.

Album completion rate: tracks from the same album played >30s / total tracks in album.
Historical skip ratio: COUNT(reason_end='fwdbtn') / COUNT(total_plays).
"""

import logging

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.caching import invalidate_on_write
from spotify_ai.config.settings import Settings

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_ALBUM_COMPLETION_SQL = text("""
    WITH album_played AS (
        SELECT t.album_id, COUNT(DISTINCT lh.track_id)::int AS played_30s
        FROM listening_history lh
        JOIN tracks t ON t.id = lh.track_id
        WHERE lh.ms_played > 30000
          AND t.album_id IS NOT NULL
        GROUP BY t.album_id
    ),
    album_total AS (
        SELECT album_id, COUNT(*)::int AS total_tracks
        FROM tracks
        WHERE album_id IS NOT NULL
        GROUP BY album_id
    )
    UPDATE tracks t
    SET album_completion_rate =
        CASE WHEN at.total_tracks > 0
        THEN LEAST(COALESCE(ap.played_30s, 0)::float / at.total_tracks, 1.0)
        ELSE NULL
        END
    FROM album_total at
    LEFT JOIN album_played ap ON at.album_id = ap.album_id
    WHERE t.album_id = at.album_id
      AND t.album_completion_rate IS NULL
""")

_SKIP_RATIO_SQL = text("""
    WITH skip_stats AS (
        SELECT
            track_id,
            COUNT(*)::int AS total_plays,
            COUNT(*) FILTER (WHERE reason_end = 'fwdbtn')::int AS skip_count
        FROM listening_history
        WHERE track_id IS NOT NULL
        GROUP BY track_id
    )
    UPDATE tracks t
    SET historical_skip_ratio =
        CASE WHEN skip_stats.total_plays > 0
        THEN skip_stats.skip_count::float / skip_stats.total_plays
        ELSE 0.0
        END
    FROM skip_stats
    WHERE t.id = skip_stats.track_id
      AND t.historical_skip_ratio IS NULL
""")


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


class TrackStatsService:
    """Compute and backfill album_completion_rate and historical_skip_ratio.

    Operates in bulk SQL for performance — handles all 52040 rows at once.
    """

    def __init__(
        self,
        settings: Settings | None = None,
    ) -> None:
        """Initialize the track stats service.

        Args:
            settings: App settings (defaults to ``Settings()``).
        """
        self.settings = settings or Settings()

    async def backfill(self, session: AsyncSession) -> int:
        """Compute and update ``album_completion_rate`` and ``historical_skip_ratio``.

        Uses two bulk ``UPDATE`` statements. Each operation is error-isolated
        so one failure does not block the other.

        Args:
            session: An active async SQLAlchemy session.

        Returns:
            Total number of rows updated across both operations.
        """
        total_updated = 0

        # ── album_completion_rate ────────────────────────────────────────
        try:
            result = await session.execute(_ALBUM_COMPLETION_SQL)
            album_updated = result.rowcount
            logger.info("album_completion_rate: %d rows updated", album_updated)
            total_updated += album_updated
        except Exception:
            logger.exception("Failed to backfill album_completion_rate")
            album_updated = 0

        # ── historical_skip_ratio ────────────────────────────────────────
        try:
            result = await session.execute(_SKIP_RATIO_SQL)
            skip_updated = result.rowcount
            logger.info("historical_skip_ratio: %d rows updated", skip_updated)
            total_updated += skip_updated
        except Exception:
            logger.exception("Failed to backfill historical_skip_ratio")
            skip_updated = 0

        await session.commit()
        if total_updated:
            # I-10: tracks.album_completion_rate / historical_skip_ratio moved.
            # Guarded so a run that found nothing to update clears nothing.
            invalidate_on_write("enrichment.track_stats")
        logger.info(
            "Track stats backfill complete: %d total rows updated "
            "(%d album_completion_rate, %d historical_skip_ratio)",
            total_updated,
            album_updated,
            skip_updated,
        )
        return total_updated
