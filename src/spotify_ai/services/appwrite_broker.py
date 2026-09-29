"""Appwrite-hosted Spotify OAuth broker client.

The Spotify OAuth flow for this project is brokered by an Appwrite Function
(`spotify-oauth`) that lives behind ``https://auth.lunaclone.me``.  That broker
owns the PKCE dance, holds the Spotify client id/secret, and persists the
resulting token pair as a single document in the Appwrite database
(``lunaclone/spotify_tokens/current``).

This module is the read side of that broker: it hands the app a usable Spotify
access token without the app ever owning a Spotify client secret or running its
own callback.

Configuration (all optional — when unset the app falls back to its own
Postgres-backed PKCE flow in ``api/spotify_routes.py``):

    APPWRITE_ENDPOINT              e.g. https://fra.cloud.appwrite.io/v1
    APPWRITE_PROJECT_ID            Appwrite project id
    APPWRITE_API_KEY               project API key with documents.read
    APPWRITE_DATABASE_ID           default: lunaclone
    APPWRITE_TOKENS_COLLECTION_ID  default: spotify_tokens
    SPOTIFY_BROKER_URL             default: https://auth.lunaclone.me

Never log or return token values; only presence/expiry metadata.
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from spotify_ai.config.settings import Settings

logger = logging.getLogger(__name__)

# Refresh this many seconds before the token is actually considered expired.
REFRESH_BUFFER_SECONDS = 120


def _parse_expiry(value: Any) -> datetime | None:
    """Parse an Appwrite datetime string into an aware UTC datetime."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _unwrap_document(payload: dict[str, Any]) -> dict[str, Any]:
    """Return the flat token document from either Appwrite response shape.

    Older Appwrite releases return the token fields at the top level; newer
    releases (row/table API) nest them under ``data``.
    """
    inner = payload.get("data")
    if isinstance(inner, dict):
        return inner
    return payload


class AppwriteSpotifyBroker:
    """Client for the Appwrite Spotify OAuth broker."""

    def __init__(self, settings: Settings | None = None, timeout: float = 15.0) -> None:
        self._settings = settings or Settings()
        self._client: httpx.Client | None = None
        #: Seconds before an Appwrite/broker call gives up.  A-11's startup probe
        #: passes a small budget: a cold start must not wait on a broker that is
        #: slow to answer, because the app can serve with the scopes hidden.
        self._timeout = timeout

    # ── Configuration ────────────────────────────────────────────────────

    @property
    def configured(self) -> bool:
        """True when enough of the broker config is present to use it."""
        s = self._settings
        return bool(
            s.appwrite_endpoint
            and s.appwrite_project_id
            and s.appwrite_api_key
            and s.spotify_broker_url
        )

    @property
    def document_url(self) -> str:
        """URL of the stored token document."""
        s = self._settings
        return (
            f"{s.appwrite_endpoint.rstrip('/')}/databases/{s.appwrite_database_id}"
            f"/collections/{s.appwrite_tokens_collection_id}/documents/current"
        )

    @property
    def refresh_url(self) -> str:
        """URL of the broker's refresh endpoint."""
        return f"{self._settings.spotify_broker_url.rstrip('/')}/refresh"

    @property
    def login_url(self) -> str:
        """URL a browser should be sent to in order to connect Spotify."""
        return f"{self._settings.spotify_broker_url.rstrip('/')}/login"

    @property
    def me_url(self) -> str:
        """URL of the broker's Spotify profile probe."""
        return f"{self._settings.spotify_broker_url.rstrip('/')}/me"

    def _headers(self) -> dict[str, str]:
        return {
            "X-Appwrite-Project": self._settings.appwrite_project_id,
            "X-Appwrite-Key": self._settings.appwrite_api_key,
            "X-Appwrite-Response-Format": "1.7.0",
        }

    def _http(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(timeout=self._timeout)
        return self._client

    def close(self) -> None:
        """Close the underlying HTTP client."""
        if self._client is not None:
            self._client.close()
            self._client = None

    # ── Broker operations ────────────────────────────────────────────────

    def fetch_token_document(self) -> dict[str, Any] | None:
        """Return the stored token document, or None when missing/unreachable."""
        if not self.configured:
            return None
        try:
            resp = self._http().get(self.document_url, headers=self._headers())
        except httpx.HTTPError as exc:
            logger.warning("Appwrite token fetch failed (%s).", exc)
            return None
        if resp.status_code != 200:
            logger.warning("Appwrite token fetch returned HTTP %s.", resp.status_code)
            return None
        try:
            payload = resp.json()
        except ValueError:
            return None
        return _unwrap_document(payload if isinstance(payload, dict) else {})

    def refresh(self) -> bool:
        """Ask the broker to refresh the stored token pair.

        The broker holds the Spotify refresh token and client credentials, so a
        successful call means the document now holds a fresh access token.
        """
        if not self.configured:
            return False
        try:
            resp = self._http().post(self.refresh_url)
        except httpx.HTTPError as exc:
            logger.warning("Broker refresh failed (%s).", exc)
            return False
        if resp.status_code != 200:
            logger.warning("Broker refresh returned HTTP %s.", resp.status_code)
            return False
        return True

    def is_expiring(self, document: dict[str, Any]) -> bool:
        """True when the document's token is expired or about to expire."""
        expires_at = _parse_expiry(document.get("expires_at"))
        if expires_at is None:
            # No expiry recorded: treat as expired so the broker refreshes.
            return True
        now = datetime.now(UTC)
        return now >= (expires_at - timedelta(seconds=REFRESH_BUFFER_SECONDS))

    def get_valid_access_token(self, force_refresh: bool = False) -> str | None:
        """Return a usable Spotify access token from the broker.

        Refreshes once when the stored token is expired, then re-reads the
        document.  Returns None when the broker is unconfigured or unreachable.
        """
        if not self.configured:
            return None

        document = self.fetch_token_document()
        if document is None:
            return None

        needs_refresh = force_refresh or self.is_expiring(document)
        if needs_refresh:
            stale_token = document.get("access_token")
            if not self.refresh():
                logger.warning("Broker refresh unsuccessful; using stored token.")
            else:
                refreshed = self.fetch_token_document()
                if refreshed is not None:
                    document = refreshed
                if document.get("access_token") == stale_token and not force_refresh:
                    # The broker reported success but the stored token did not
                    # move: its persist step failed (Appwrite returns 409 when
                    # re-creating the fixed 'current' document).  The token
                    # returned here may still be expired.
                    logger.warning(
                        "Broker refreshed but the stored token is unchanged; "
                        "the broker could not persist the new token."
                    )

        token = document.get("access_token")
        if not isinstance(token, str) or not token:
            return None
        return token

    def token_expiry(self) -> datetime | None:
        """Return the stored token's expiry (metadata only, never the token)."""
        document = self.fetch_token_document()
        if document is None:
            return None
        return _parse_expiry(document.get("expires_at"))

    def profile(self) -> dict[str, Any] | None:
        """Fetch the Spotify profile through the broker's ``/me`` endpoint."""
        if not self.configured:
            return None
        try:
            resp = self._http().get(self.me_url)
        except httpx.HTTPError as exc:
            logger.warning("Broker /me failed (%s).", exc)
            return None
        if resp.status_code != 200:
            return None
        payload = resp.json()
        if isinstance(payload, dict):
            data = payload.get("data")
            if isinstance(data, dict):
                return data
            return payload
        return None


def get_broker_token() -> str | None:
    """Module-level convenience wrapper used by the Spotify services."""
    broker = AppwriteSpotifyBroker()
    try:
        return broker.get_valid_access_token()
    finally:
        broker.close()
