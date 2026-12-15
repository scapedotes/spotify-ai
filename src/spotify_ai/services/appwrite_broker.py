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
import time as _time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from spotify_ai.config.settings import Settings

logger = logging.getLogger(__name__)

# Refresh this many seconds before the token is actually considered expired.
REFRESH_BUFFER_SECONDS = 120

#: The root causes the ingest rail reports.  These strings are the contract the
#: ingest-health surfaces (banner ``data-root-cause``, table, sync-now JSON)
#: print, so they are stable identifiers, not prose: ``broker_http_402`` is what
#: a reader sees when Appwrite is over quota.
ROOT_CAUSE_BROKER_UNCONFIGURED = "broker_not_configured"
ROOT_CAUSE_BROKER_UNREACHABLE = "broker_unreachable"
ROOT_CAUSE_BROKER_HTTP_402 = "broker_http_402"
ROOT_CAUSE_BROKER_HTTP_ERROR = "broker_http_error"
ROOT_CAUSE_BROKER_NO_TOKEN = "broker_no_token"
ROOT_CAUSE_BROKER_BAD_RESPONSE = "broker_bad_response"
ROOT_CAUSE_TOKEN_EXPIRED = "token_expired"
ROOT_CAUSE_TOKEN_REJECTED = "token_rejected"
ROOT_CAUSE_SCOPE_MISSING = "scope_missing"
ROOT_CAUSE_RATE_LIMITED = "rate_limited"
ROOT_CAUSE_NO_TOKEN_ROW = "no_token_row"
ROOT_CAUSE_SPOTIFY_ERROR = "spotify_error"


class BrokerError(Exception):
    """A typed, token-free failure from the Appwrite broker.

    ``status_code`` is the HTTP status the broker (or the Appwrite API) answered
    with, or ``None`` when the call never reached it.  ``code`` is one of the
    ``ROOT_CAUSE_*`` identifiers above; ``detail`` is the sentence a human reads,
    and it never contains a token value — only the status and a short body.
    """

    def __init__(self, code: str, detail: str, status_code: int | None = None) -> None:
        self.code = code
        self.detail = detail
        self.status_code = status_code
        super().__init__(detail)

    def __str__(self) -> str:
        """The diagnosis sentence, without the exception type prefix."""
        return self.detail


@dataclass(frozen=True)
class BrokerTokenResult:
    """What one resolve attempt yielded: a token, or the reason there is none."""

    token: str | None = None
    error: BrokerError | None = None
    document: dict[str, Any] | None = None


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


_BROKER_402_COOLDOWN_SECONDS = 180.0
_BROKER_402_CACHE: dict[str, tuple[float, str]] = {}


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
        #: The last typed failure this client saw, or ``None``.  Callers that
        #: want the reason (the ingest rail does) read it after a failed call
        #: instead of re-probing the broker and logging a second warning.
        self.last_error: BrokerError | None = None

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

    def _fail(self, exc: BrokerError) -> BrokerError:
        """Record *exc* as this client's last failure and hand it back."""
        self.last_error = exc
        return exc

    def _document_or_raise(self) -> dict[str, Any]:
        """Read the token document, or raise :class:`BrokerError` with the reason.

        One warning per non-200 answer: a diagnosis that logs the same status
        from three call sites is noise, and the sentence this raises already
        carries the status and endpoint, so no token value is ever needed.
        """
        if not self.configured:
            raise self._fail(
                BrokerError(
                    ROOT_CAUSE_BROKER_UNCONFIGURED,
                    "Appwrite broker is not configured (APPWRITE_ENDPOINT, "
                    "APPWRITE_PROJECT_ID, APPWRITE_API_KEY and SPOTIFY_BROKER_URL "
                    "must all be set) — no Spotify credential can be read.",
                )
            )
        use_cooldown = self._client is None
        if use_cooldown:
            cached_402 = _BROKER_402_CACHE.get(self.document_url)
            if (
                cached_402 is not None
                and (_time.monotonic() - cached_402[0]) < _BROKER_402_COOLDOWN_SECONDS
            ):
                raise self._fail(
                    BrokerError(
                        ROOT_CAUSE_BROKER_HTTP_402,
                        cached_402[1],
                        status_code=402,
                    )
                )
        try:
            resp = self._http().get(self.document_url, headers=self._headers())
        except httpx.HTTPError as exc:
            raise self._fail(
                BrokerError(
                    ROOT_CAUSE_BROKER_UNREACHABLE,
                    f"Appwrite broker is unreachable ({type(exc).__name__}) — "
                    f"check the network path to {self.document_url}.",
                )
            ) from exc
        if resp.status_code != 200:
            code = (
                ROOT_CAUSE_BROKER_HTTP_402
                if resp.status_code == 402
                else ROOT_CAUSE_BROKER_HTTP_ERROR
            )
            body = (resp.text or "").strip()[:200]
            detail = (
                f"Appwrite broker answered HTTP {resp.status_code} for "
                f"{self.document_url}" + (f": {body}" if body else "")
            )
            if resp.status_code == 402 and use_cooldown:
                _BROKER_402_CACHE[self.document_url] = (_time.monotonic(), detail)
            logger.warning("Appwrite token fetch returned HTTP %s.", resp.status_code)
            raise self._fail(
                BrokerError(
                    code,
                    detail,
                    status_code=resp.status_code,
                )
            )
        try:
            payload = resp.json()
        except ValueError as exc:
            raise self._fail(
                BrokerError(
                    ROOT_CAUSE_BROKER_BAD_RESPONSE,
                    "Appwrite broker answered HTTP 200 with a body that is not JSON.",
                    status_code=resp.status_code,
                )
            ) from exc
        return _unwrap_document(payload if isinstance(payload, dict) else {})

    def fetch_token_document(self) -> dict[str, Any] | None:
        """Return the stored token document, or None when missing/unreachable.

        The legacy, non-raising shape: the reason is kept on
        :attr:`last_error` for a caller that wants it.
        """
        try:
            return self._document_or_raise()
        except BrokerError:
            return None

    def _refresh_or_raise(self) -> None:
        """Ask the broker to refresh, or raise :class:`BrokerError`."""
        if not self.configured:
            raise self._fail(
                BrokerError(
                    ROOT_CAUSE_BROKER_UNCONFIGURED,
                    "Appwrite broker is not configured, so it cannot refresh the token.",
                )
            )
        try:
            resp = self._http().post(self.refresh_url)
        except httpx.HTTPError as exc:
            raise self._fail(
                BrokerError(
                    ROOT_CAUSE_BROKER_UNREACHABLE,
                    f"Appwrite broker refresh is unreachable ({type(exc).__name__}) "
                    f"— check the network path to {self.refresh_url}.",
                )
            ) from exc
        if resp.status_code != 200:
            code = (
                ROOT_CAUSE_BROKER_HTTP_402
                if resp.status_code == 402
                else ROOT_CAUSE_BROKER_HTTP_ERROR
            )
            body = (resp.text or "").strip()[:200]
            logger.warning("Broker refresh returned HTTP %s.", resp.status_code)
            raise self._fail(
                BrokerError(
                    code,
                    f"Appwrite broker refresh answered HTTP {resp.status_code} for "
                    f"{self.refresh_url}" + (f": {body}" if body else ""),
                    status_code=resp.status_code,
                )
            )

    def refresh(self) -> bool:
        """Ask the broker to refresh the stored token pair.

        The broker holds the Spotify refresh token and client credentials, so a
        successful call means the document now holds a fresh access token.
        """
        try:
            self._refresh_or_raise()
        except BrokerError:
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

    def resolve(self, force_refresh: bool = False) -> BrokerTokenResult:
        """Resolve a usable token, and say why when there is none.

        This is the entry point the ingest rail uses: unlike
        :meth:`get_valid_access_token` it never hides the failure, so a 402 from
        Appwrite reaches ``sync_state.last_error`` instead of becoming a bare
        ``no_token``.  A refresh that fails does not discard an unexpired token
        the broker already holds — it is still worth trying.
        """
        self.last_error = None
        try:
            document = self._document_or_raise()
        except BrokerError as exc:
            return BrokerTokenResult(error=exc)

        refresh_error: BrokerError | None = None
        if force_refresh or self.is_expiring(document):
            stale_token = document.get("access_token")
            try:
                self._refresh_or_raise()
            except BrokerError as exc:
                refresh_error = exc
                logger.warning(
                    "Broker refresh unsuccessful; using the stored token if it is still valid."
                )
            else:
                refreshed = self.fetch_token_document()
                if refreshed is not None:
                    document = refreshed
                if document.get("access_token") == stale_token and not force_refresh:
                    logger.warning(
                        "Broker refreshed but the stored token is unchanged; "
                        "the broker could not persist the new token."
                    )

        token = document.get("access_token")
        if not isinstance(token, str) or not token:
            error = refresh_error or BrokerError(
                ROOT_CAUSE_BROKER_NO_TOKEN,
                "The Appwrite broker answered with a token document that holds "
                "no access_token — re-run the broker login to store one.",
            )
            self.last_error = error
            return BrokerTokenResult(error=error, document=document)
        return BrokerTokenResult(token=token, document=document)

    def get_valid_access_token(self, force_refresh: bool = False) -> str | None:
        """Return a usable Spotify access token from the broker, or None.

        Kept for the callers that only need the string; :meth:`resolve` is the
        shape that carries the diagnosis.
        """
        return self.resolve(force_refresh=force_refresh).token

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


def probe_broker_token(settings: Settings | None = None) -> BrokerTokenResult:
    """Probe the broker once and return the token or the typed reason.

    The ingest-health surfaces call this when ``sync_state`` has no recorded
    error — a category that never ran still deserves the real cause, and that
    cause lives upstream of the worker.
    """
    broker = AppwriteSpotifyBroker(settings, timeout=3.0)
    try:
        return broker.resolve()
    finally:
        broker.close()
