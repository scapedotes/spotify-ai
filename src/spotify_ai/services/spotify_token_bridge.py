"""Bridge between the Appwrite-hosted Spotify broker and the local token table.

The broker at ``auth.lunaclone.me`` owns the Spotify client credentials and the
refresh token; the app's own ``spotify_tokens`` row is what the sync engine,
playlist export and OAuth status endpoints read.  Without a bridge the row stays
empty and every live sync reports ``no_token`` while the broker happily holds a
valid token.

This module keeps the two in step: it mirrors the broker document into
``spotify_tokens``, asks the broker to refresh when the mirrored token is
expiring, and returns ``None`` when no broker is configured so callers can fall
back to their own row-based refresh.
"""

import logging
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from spotify_ai.config.settings import Settings
from spotify_ai.db.models import SpotifyToken
from spotify_ai.services.appwrite_broker import AppwriteSpotifyBroker

logger = logging.getLogger(__name__)


def _parse_expiry(value: Any) -> Optional[datetime]:
    """Parse the broker's ISO expiry string into an aware datetime."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


class SpotifyTokenBridge:
    """Mirror the broker's Spotify token into the app's ``spotify_tokens`` table."""

    @classmethod
    def broker_configured(cls, settings: Settings | None = None) -> bool:
        """Return True when an Appwrite broker endpoint is configured."""
        return AppwriteSpotifyBroker(settings or Settings()).configured

    @classmethod
    def _latest_row(cls, db: Session) -> Optional[SpotifyToken]:
        """Return the newest ``spotify_tokens`` row, if any."""
        stmt = select(SpotifyToken).order_by(SpotifyToken.id.desc()).limit(1)
        return db.execute(stmt).scalar_one_or_none()

    @classmethod
    def mirror(cls, db: Session, document: dict[str, Any]) -> Optional[SpotifyToken]:
        """Upsert a broker token document into ``spotify_tokens``.

        Args:
            db: Sync SQLAlchemy session.
            document: Broker document with ``access_token``/``refresh_token``.

        Returns:
            The persisted row, or ``None`` when the document is unusable.
        """
        access_token = document.get("access_token")
        if not access_token:
            return None

        row = cls._latest_row(db)
        if row is None:
            row = SpotifyToken(
                access_token=access_token,
                refresh_token=document.get("refresh_token") or "",
            )
            db.add(row)
        else:
            row.access_token = access_token
            if document.get("refresh_token"):
                row.refresh_token = document["refresh_token"]

        row.token_type = document.get("token_type") or "Bearer"
        expires_at = _parse_expiry(document.get("expires_at"))
        if expires_at is not None:
            row.expires_at = expires_at

        try:
            db.commit()
        except Exception:  # noqa: BLE001 — mirroring must never break a sync
            db.rollback()
            logger.exception("Failed to mirror the broker token into spotify_tokens")
            return None
        return row

    @classmethod
    def ensure_valid_token(
        cls,
        db: Session,
        settings: Settings | None = None,
        force_refresh: bool = False,
    ) -> Optional[str]:
        """Return a usable access token from the broker, mirrored into the DB.

        Args:
            db: Sync SQLAlchemy session.
            settings: Application settings (defaults to ``Settings()``).
            force_refresh: Refresh through the broker even when not expiring.

        Returns:
            A bearer token string, or ``None`` when no broker is configured or
            the broker has no token — callers then fall back to the DB row.
        """
        settings = settings or Settings()
        broker = AppwriteSpotifyBroker(settings)
        if not broker.configured:
            return None

        token = broker.get_valid_access_token(force_refresh=force_refresh)
        if not token:
            logger.warning("Broker is configured but returned no access token")
            return None

        document = broker.fetch_token_document()
        if document:
            cls.mirror(db, document)
        return token
