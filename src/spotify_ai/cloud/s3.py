"""Universal cloud storage facade for exporting and backing up Spotify AI data.

Usage::

    client = CloudStorageFacade(provider="aws", config={"bucket_name": "my-bucket", "region": "us-east-1"})
    client.upload_json({"key": "value"}, "exports/data.json")
    exports = client.list_exports()
"""

import csv
import io
import logging
from datetime import UTC, datetime
from typing import Any, Dict, List, Optional, Union
from io import BytesIO

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.cloud.abstract.interfaces import CloudStorageClient
from spotify_ai.cloud.abstract.service import UniversalCloudStorageService
from spotify_ai.config.settings import Settings

logger = logging.getLogger(__name__)


class CloudStorageFacade(CloudStorageClient):
    """A universal cloud storage facade that works with multiple providers.

    Supports AWS S3, Oracle Object Storage, Alibaba Cloud OSS, Azure Blob Storage,
    and Google Cloud Storage.

    By default reads provider and config from ``Settings``, so most callers can
    simply write::

        client = CloudStorageFacade()
    """

    def __init__(
        self,
        config: dict[str, Any] | None = None,
        *,
        provider: str | None = None,
    ) -> None:
        """Initialize the cloud storage facade.

        Args:
            config: Provider-specific configuration dict.  When ``None``, reads
                from ``Settings.get_storage_config()``.
            provider: Cloud provider (``"aws"``, ``"oracle"``, ``"alibaba"``,
                ``"azure"``, ``"google"``).  When ``None``, reads from
                ``Settings.resolved_storage_provider``.
        """
        _settings = Settings()
        self._provider = provider or _settings.resolved_storage_provider
        self._config = config if config is not None else _settings.get_storage_config()
        self._service = UniversalCloudStorageService(self._provider, self._config)

    # ------------------------------------------------------------------
    # Compatibility layer for existing S3Client API
    # ------------------------------------------------------------------

    @property
    def _bucket(self) -> str:
        """Backward compatibility property for bucket name."""
        return self._config.get("bucket_name", "")

    @property
    def _prefix(self) -> str:
        """Backward compatibility property for prefix."""
        return self._config.get("prefix", "spotify-ai/").rstrip("/") + "/"

    def _full_key(self, key: str) -> str:
        """Prepend the configured prefix to *key* (backward compatibility)."""
        return self._prefix + key.lstrip("/")

    # ------------------------------------------------------------------
    # Public API (maintains backward compatibility with S3Client)
    # ------------------------------------------------------------------

    def upload_fileobj(self, file_obj: Any, key: str) -> None:
        """Upload a file-like object to cloud storage under *key*.

        The key is automatically prefixed with the configured prefix.
        """
        self._service.upload_fileobj(file_obj, key)

    def upload_json(self, data: Union[Dict[str, Any], List[Any]], key: str) -> None:
        """Serialize *data* as JSON and upload it to cloud storage.

        The key is automatically prefixed with the configured prefix.
        ``datetime`` and other non-serialisable types are coerced via
        ``json.dumps(..., default=str)``.
        """
        self._service.upload_json(data, key)

    # ------------------------------------------------------------------
    # ABC required methods
    # ------------------------------------------------------------------

    def list_objects(self, prefix: Optional[str] = None) -> List[Dict[str, Any]]:
        """List objects in cloud storage with optional prefix filtering."""
        return self._service.list_objects(prefix)

    def delete_object(self, key: str) -> bool:
        """Delete an object from cloud storage."""
        return self._service.delete_object(key)

    def download_json(self, key: str) -> Any:
        """Download a JSON object from cloud storage and deserialize it.

        The key is automatically prefixed with the configured prefix.
        """
        return self._service.download_json(key)

    def download_fileobj(self, key: str) -> BytesIO:
        """Download a file-like object from cloud storage.

        Not yet implemented by the facade; raises NotImplementedError.
        """
        raise NotImplementedError(
            "download_fileobj is not implemented by CloudStorageFacade"
        )

    def exists(self, key: str) -> bool:
        """Check if an object exists in cloud storage.

        Not yet implemented by the facade; raises NotImplementedError.
        """
        raise NotImplementedError("exists is not implemented by CloudStorageFacade")

    def head_object(self, key: str) -> Dict[str, Any]:
        """Retrieve metadata for an object without downloading it.

        Not yet implemented by the facade; raises NotImplementedError.
        """
        raise NotImplementedError(
            "head_object is not implemented by CloudStorageFacade"
        )

    def signed_download_url(self, key: str, ttl_minutes: int = 15) -> str:
        """A time-limited credential-free URL for *key*.

        Export buckets enforce public access prevention, so this — not a public
        object — is how a file leaves the project: it works from any machine or
        browser, needs no session or key, and expires by itself.
        """
        return self._service.signed_download_url(key, ttl_minutes=ttl_minutes)

    def list_exports(self) -> List[Dict[str, Any]]:
        """List all objects under the configured cloud storage prefix.

        Returns a list of dicts with keys ``key``, ``size``, and
        ``last_modified``.  Returns an empty list when no objects exist
        or the bucket / prefix is empty.
        """
        objects = self._service.list_objects()
        return [
            {
                "key": obj["key"],
                "size": obj["size"],
                "last_modified": obj["last_modified"],
            }
            for obj in objects
        ]

    async def export_analytics_csv(self, session: AsyncSession) -> Dict[str, str]:
        """Export listening history as CSV and analytics summary as JSON to cloud storage.

        Two files are uploaded:
          * ``exports/listening_history_<timestamp>.csv`` — raw listening events
            joined with track and artist names.
          * ``exports/analytics_summary_<timestamp>.json`` — aggregate stats,
            top artists/tracks, genre distribution, etc.

        Parameters
        ----------
        session:
            An async SQLAlchemy session connected to the Spotify analytics
            database.

        Returns
        -------
        Dict[str, str]
            A mapping of description → cloud storage key for each uploaded file.
            Example::

                {
                    "listening_history": "spotify-ai/exports/listening_history_20260716T120000.csv",
                    "analytics_summary": "spotify-ai/exports/analytics_summary_20260716T120000.json",
                }
        """
        ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
        csv_key = f"exports/listening_history_{ts}.csv"
        json_key = f"exports/analytics_summary_{ts}.json"

        # ── 1. Export listening history as CSV ───────────────────────────
        stmt = text("""
            SELECT
                lh.ts,
                lh.ms_played,
                lh.platform,
                lh.skipped,
                lh.reason_start,
                lh.reason_end,
                lh.conn_country,
                lh.shuffle,
                lh.offline,
                t.name      AS track_name,
                a.name      AS artist_name
            FROM listening_history lh
            LEFT JOIN tracks t  ON t.id = lh.track_id
            LEFT JOIN artists a ON a.id = t.artist_id
            ORDER BY lh.ts
        """)

        result = await session.execute(stmt)
        rows = result.fetchall()
        columns = list(result.keys())

        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(columns)
        writer.writerows(rows)
        buf.seek(0)

        self.upload_fileobj(io.BytesIO(buf.getvalue().encode("utf-8")), csv_key)

        # Log message adapted for different providers
        if self._provider == "aws":
            logger.info(
                "Uploaded listening history CSV (%d rows) to s3://%s/%s",
                len(rows),
                self._bucket,
                self._full_key(csv_key),
            )
        else:
            logger.info(
                "Uploaded listening history CSV (%d rows) to %s storage at %s",
                len(rows),
                self._provider,
                self._full_key(csv_key),
            )

        # ── 2. Export analytics summary as JSON ──────────────────────────
        from spotify_ai.analytics.service import AnalyticsService
        from spotify_ai.config import Settings

        _settings = Settings()
        svc = AnalyticsService(
            session, data_anchor_date=_settings.effective_data_anchor_date()
        )

        summary: Dict[str, Any] = {
            "exported_at": ts,
            "total_stats": (await svc.total_stats()).model_dump(mode="json"),
            "monthly_trend": [
                r.model_dump(mode="json") for r in await svc.monthly_trend()
            ],
            "day_of_week": [
                r.model_dump(mode="json") for r in await svc.day_of_week_breakdown()
            ],
            "platform_breakdown": [
                r.model_dump(mode="json") for r in await svc.platform_breakdown()
            ],
            "top_artists_all_time": [
                r.model_dump(mode="json")
                for r in await svc.top_artists(period_days=3650, limit=50)
            ],
            "top_tracks_all_time": [
                r.model_dump(mode="json")
                for r in await svc.top_tracks(period_days=3650, limit=50)
            ],
            "genre_distribution": [
                r.model_dump(mode="json")
                for r in await svc.genre_distribution(period_days=3650)
            ],
            "hourly_patterns": [
                r.model_dump(mode="json") for r in await svc.hourly_patterns()
            ],
            "overall_skip_rate": await svc.overall_skip_rate(),
        }

        self.upload_json(summary, json_key)

        # Log message adapted for different providers
        if self._provider == "aws":
            logger.info(
                "Uploaded analytics summary to s3://%s/%s",
                self._bucket,
                self._full_key(json_key),
            )
        else:
            logger.info(
                "Uploaded analytics summary to %s storage at %s",
                self._provider,
                self._full_key(json_key),
            )

        return {
            "listening_history": self._full_key(csv_key),
            "analytics_summary": self._full_key(json_key),
        }

    def health_check(self) -> bool:
        """Check if the cloud storage connection is healthy."""
        return self._service.health_check()

    def get_provider_info(self) -> Dict[str, str]:
        """Return information about the current cloud storage provider."""
        return self._service.get_provider_info()
