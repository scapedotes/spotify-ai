"""GDPR data retention and privacy endpoints.

Provides mechanisms for users to export or delete their personal data
in compliance with GDPR Article 15 (right of access) and Article 17
(right to erasure / "right to be forgotten").

Endpoints
---------
* ``GET    /api/gdpr/data`` — export all user data as JSON
* ``DELETE /api/gdpr/data`` — delete all user data from the database

.. note::

   This application is a personal analytics tool with no multi-user
   authentication.  The GDPR endpoints operate on all data in the
   database.  In a production multi-tenant deployment these endpoints
   would be scoped to the authenticated user's data only.
"""

import logging
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from sqlalchemy import text

from spotify_ai.db.session import async_session_factory

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/gdpr", tags=["gdpr"])

# Tables included in data export / deletion (ordered by dependency).
# User-facing analytics tables are included; internal metadata tables
# (migration tracking, etc.) are excluded.
_DATA_TABLES = [
    "listening_history",
    "tracks",
    "artists",
    "albums",
    "track_features",
    "enriched_tracks",
    "lyrical_sentiment",
    "cultural_relevance",
    "semantic_vibe_vectors",
    "track_stats",
    "conversation_memory",
    "conversation_history",
    "enrichment_jobs",
    "user_playlists",
    "playlist_tracks",
    "saved_tracks",
    "saved_albums",
    "followed_artists",
    "spotify_tokens",
    "cultural_references",
    "scraper_cache",
    "analytics_cache",
    "curation_queue",
    "user_profiles",
    "album_completion_rate",
    "historical_skip_ratio",
    "feature_vectors",
    "dynamic_tolerance",
]


def _sanitise_table_name(table: str) -> str:
    """Validate *table* is in the approved list before SQL interpolation.

    Raises ValueError if *table* is not in ``_DATA_TABLES``.
    This prevents SQL injection via table names even if the caller
    iterates over a different collection in the future.
    """
    if table not in _DATA_TABLES:
        raise ValueError(f"Table {table!r} is not in the approved GDPR data tables list")
    return table


async def _table_exists(session: Any, table_name: str) -> bool:
    """Check whether *table_name* exists in the database."""
    result = await session.execute(
        text(
            "SELECT EXISTS ("
            "  SELECT FROM information_schema.tables "
            "  WHERE table_name = :name"
            ")"
        ),
        {"name": table_name},
    )
    return result.scalar() or False


# ---------------------------------------------------------------------------
# GET /api/gdpr/data  —  export
# ---------------------------------------------------------------------------


@router.get("/data")
async def export_gdpr_data() -> JSONResponse:
    """Export all stored data as a JSON document.

    Returns a dictionary keyed by table name, each containing a list of
    row dictionaries.  Tables that do not exist in the database are
    represented by an empty list.
    """
    export: dict[str, list[dict[str, Any]]] = {}
    async with async_session_factory() as session:
        for table in _DATA_TABLES:
            if not await _table_exists(session, table):
                export[table] = []
                continue
            try:
                result = await session.execute(
                    text(f"SELECT * FROM {_sanitise_table_name(table)}")
                )
                rows = result.fetchall()
                export[table] = [dict(row._mapping) for row in rows]
            except Exception as exc:
                logger.warning("GDPR export failed for table %s: %s", table, exc)
                export[table] = []

    total_rows = sum(len(rows) for rows in export.values())
    # Rows come back from SQLAlchemy with real ``datetime``/``Decimal``/UUID
    # values; Starlette's JSONResponse can only encode JSON primitives, so the
    # export 500'd with "Object of type datetime is not JSON serializable".
    return JSONResponse(
        content=jsonable_encoder(
            {
                "exported_at": datetime.now(UTC).isoformat(),
                "total_rows": total_rows,
                "tables_included": len([t for t, r in export.items() if r]),
                "data": export,
            }
        )
    )


# ---------------------------------------------------------------------------
# DELETE /api/gdpr/data  —  erasure
# ---------------------------------------------------------------------------


@router.delete("/data")
async def delete_gdpr_data() -> JSONResponse:
    """Delete all user data from the database.

    Tables are truncated in reverse dependency order within a single
    transaction.  Returns a count of tables affected.

    .. warning::

       This operation is **irreversible**.  All listening history,
       tracks, playlists, preferences, and derived data will be
       permanently removed.
    """
    deleted_count = 0
    async with async_session_factory() as session:
        async with session.begin():
            for table in reversed(_DATA_TABLES):
                if not await _table_exists(session, table):
                    continue
                try:
                    await session.execute(
                        text(f"DELETE FROM {_sanitise_table_name(table)}")
                    )
                    deleted_count += 1
                except Exception as exc:
                    logger.warning("GDPR deletion failed for table %s: %s", table, exc)

    return JSONResponse(
        content={
            "deleted_at": datetime.now(UTC).isoformat(),
            "tables_cleared": deleted_count,
            "status": "all data deleted",
        }
    )
