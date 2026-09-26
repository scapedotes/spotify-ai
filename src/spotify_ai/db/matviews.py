"""Refresh the analytics materialised views.

The analytics layer splits its sources: lifetime totals and unique-artist/track
counts read the raw tables, while daily totals, hourly patterns, platform usage
and artist affinity read materialised views.  PostgreSQL only repopulates a
materialised view on an explicit ``REFRESH``, so any write path that touches
``listening_history`` must call :func:`refresh_matviews` when it finishes —
otherwise the API reports zero plays for ranges that plainly contain data and
the dashboard's trend, platform and heatmap widgets sit empty.

CLI::

    uv run python -m spotify_ai.db.matviews
"""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

MATERIALIZED_VIEWS: tuple[str, ...] = (
    "daily_listening",
    "artist_affinity",
    "hourly_patterns",
    "platform_usage",
)


def refresh_matviews(
    connection: Connection,
    views: Sequence[str] = MATERIALIZED_VIEWS,
    *,
    concurrently: bool = True,
) -> dict[str, int]:
    """Repopulate *views* and return their row counts.

    ``REFRESH MATERIALIZED VIEW CONCURRENTLY`` keeps concurrent readers
    unblocked but needs a unique index on the view, so the refresh falls back to
    the locking variant when that precondition is unmet.  The attempt runs in a
    savepoint so a failure cannot abort the caller's transaction.
    """
    counts: dict[str, int] = {}
    for view in views:
        if concurrently:
            nested = connection.begin_nested()
            try:
                connection.execute(
                    text(f"REFRESH MATERIALIZED VIEW CONCURRENTLY {view}")
                )
                nested.commit()
            except SQLAlchemyError:
                nested.rollback()
                connection.execute(text(f"REFRESH MATERIALIZED VIEW {view}"))
        else:
            connection.execute(text(f"REFRESH MATERIALIZED VIEW {view}"))
        counts[view] = (
            connection.execute(text(f"SELECT count(*) FROM {view}")).scalar() or 0
        )
    return counts


def main() -> None:
    """Refresh every analytics materialised view and report its row count."""
    from spotify_ai.db.session import sync_engine

    with sync_engine.begin() as connection:
        counts = refresh_matviews(connection)

    for view, rows in counts.items():
        print(f"  {view:18} {rows:>9,} rows")
    print(f"refreshed {len(counts)} materialised views")


if __name__ == "__main__":
    main()
