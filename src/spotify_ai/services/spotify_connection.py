"""One source of truth for "are we connected, as whom, and is it still alive".

The app stores one Spotify token row per account (``spotify_tokens``, migration
023) and this module is the only place that decides what that table *means*:

* **which row is the connection** — the account named by the app session
  (``api/session.session_spotify_account``), else the newest row.  The fallback
  is what keeps the single-owner deployment working: a password-minted session
  names no account, and every existing reader already takes "the latest row".
* **whether the token still works** — a live ``/v1/me`` call, not an expiry
  arithmetic.  A token can be unexpired and revoked, and a row can claim scopes
  the account has since withdrawn; only Spotify's answer settles it.
* **what it was granted** — the ``scope`` string Spotify returned, measured
  against :data:`spotify_ai.services.spotify_scopes.REQUIRED_SCOPES` so "missing"
  is a measurement with a named scope, never a guess.
* **what is wrong when it is wrong** — ``reason`` is the real one: the HTTP
  status, the broker's 402, the missing refresh token.  A connection that cannot
  be proved is reported as such (``connected`` false, ``verified_at`` null); it
  is never dressed up as healthy.

Token values never leave this module: nothing here logs a token, and
:meth:`ConnectionState.as_dict` is built only from metadata.  That is a hard rule
— the API surface built on it is read by a page and by scripts.

Refreshing happens before expiry, not after a failure: Spotify access tokens
last an hour and a worker that only refreshes on 401 burns a round-trip every
hour against a token it knew was dying.  :data:`REFRESH_SKEW` is the window.
"""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.config.settings import Settings
from spotify_ai.db.models import SpotifyToken
from spotify_ai.services import spotify_scopes

logger = logging.getLogger(__name__)

SPOTIFY_TOKEN_URL = "https://accounts.spotify.com/api/token"
SPOTIFY_API_BASE = "https://api.spotify.com/v1"

#: Refresh this long before the access token actually expires.  Spotify's tokens
#: last 3600s; a five-minute window absorbs clock skew on both sides without
#: spending a request on every call.
REFRESH_SKEW = 300

#: Budget for the live proof (``/v1/me``).  Deliberately short: the connection
#: endpoint is rendered by a page, and "Spotify did not answer in N seconds" is a
#: better answer than a page that hangs.
VERIFY_TIMEOUT = 5.0

#: How often the background refresher wakes up.  Fifteen minutes is comfortably
#: inside Spotify's one-hour token life, so a token is refreshed ~3 times before
#: it would ever expire, and the loop costs four requests an hour when nothing is
#: happening — nothing at all when no account is connected.
REFRESHER_INTERVAL_SECONDS = int(
    os.environ.get("SPOTIFY_CONNECTION_REFRESH_SECONDS", "900") or 900
)


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class SpotifyAuthError(RuntimeError):
    """A Spotify token endpoint refused a request.

    Carries the HTTP status so a caller can tell *revoked* (400/401 — the owner
    must consent again) from *Spotify is down* (5xx — retry later).  The message
    never contains a token: it is Spotify's own ``error`` field plus the status.
    """

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


# ---------------------------------------------------------------------------
# Can a consent round trip even start? (no database, no network)
# ---------------------------------------------------------------------------


def signin_readiness(settings: Settings | None = None) -> dict[str, Any]:
    """The static preconditions for a Spotify login, and the exact blocker.

    The sign-in page renders this so the button can be honest before it is
    pressed.  Everything here is derivable from configuration alone — no
    database read and no network call — because the page must render when both
    are unavailable.  The *live* half (are we connected, as whom) is
    ``GET /api/spotify/connection``, which the page asks for separately.

    ``blocker`` is one of ``None`` (a login can be attempted), ``no_client_id``,
    ``no_redirect_uri`` or ``broker_redirect_uri`` — the last being the state
    this deployment is in: ``SPOTIFY_REDIRECT_URI`` points at the Appwrite
    broker's callback, and a code delivered there cannot be exchanged here.
    """
    settings = settings or Settings()
    redirect = settings.spotify_redirect_uri or ""
    redirect_host = urlsplit(redirect).netloc
    broker_host = urlsplit(settings.spotify_broker_url or "").netloc
    broker_redirect = bool(
        redirect_host and broker_host and redirect_host == broker_host
    )

    blocker: str | None = None
    reason: str | None = None
    if not settings.spotify_client_id:
        blocker = "no_client_id"
        reason = (
            "No Spotify client id is configured, so there is nothing to "
            "authorize against. Set SPOTIFY_CLIENT_ID (and its secret)."
        )
    elif not redirect:
        blocker = "no_redirect_uri"
        reason = (
            "No redirect URI is configured. Set SPOTIFY_REDIRECT_URI to this "
            "app's own /api/spotify/callback and register the same URL in the "
            "Spotify developer dashboard."
        )
    elif broker_redirect:
        blocker = "broker_redirect_uri"
        reason = (
            f"SPOTIFY_REDIRECT_URI points at the Appwrite broker ({redirect_host}), "
            "not at this app, so Spotify's code would be delivered somewhere that "
            "cannot exchange it. Register this app's own /api/spotify/callback in "
            "the Spotify dashboard and point SPOTIFY_REDIRECT_URI at it."
        )
    return {
        "ready": blocker is None,
        "blocker": blocker,
        "reason": reason,
        "client_id_configured": bool(settings.spotify_client_id),
        "redirect_uri": redirect,
        "redirect_host": redirect_host or None,
        "broker_configured": bool(settings.spotify_broker_url),
        "broker_host": broker_host or None,
        "scopes": list(spotify_scopes.REQUIRED_SCOPES),
    }


# ---------------------------------------------------------------------------
# The state a surface reads
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ConnectionState:
    """What the app knows about the Spotify connection *right now*.

    ``connected`` is "we hold a usable token for an account"; ``verified_at`` is
    when that was proved against Spotify, and is ``None`` when it was not.  The
    two are separate on purpose: a stored token that has never been proved is
    connected-but-unverified, and a page must be able to say so.
    """

    connected: bool
    account: dict[str, Any] | None = None
    scopes: dict[str, Any] = field(default_factory=dict)
    expires_at: str | None = None
    expires_in_seconds: int | None = None
    refreshable: bool = False
    verified_at: str | None = None
    needs_reauth: bool = False
    reason: str | None = None
    #: Which row answered — ``database`` today; kept explicit so a future broker
    #: read is distinguishable rather than indistinguishable.
    source: str = "database"

    def as_dict(self) -> dict[str, Any]:
        """JSON-safe view — metadata only, never a token string."""
        return {
            "connected": self.connected,
            "account": self.account,
            "scopes": self.scopes,
            "expires_at": self.expires_at,
            "expires_in_seconds": self.expires_in_seconds,
            "refreshable": self.refreshable,
            "verified_at": self.verified_at,
            "needs_reauth": self.needs_reauth,
            "reason": self.reason,
            "source": self.source,
        }


def _as_utc(value: datetime | None) -> datetime | None:
    """*value* as an aware UTC datetime (the column hands back either form)."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _now() -> datetime:
    return datetime.now(UTC)


# ---------------------------------------------------------------------------
# HTTP seams (injectable, so tests never reach Spotify)
# ---------------------------------------------------------------------------


def _client_or_new(client: httpx.AsyncClient | None) -> tuple[httpx.AsyncClient, bool]:
    """Return ``(client, owned)`` — *owned* clients are closed by the caller."""
    if client is not None:
        return client, False
    return httpx.AsyncClient(timeout=VERIFY_TIMEOUT), True


async def refresh_access_token(
    refresh_token: str,
    *,
    settings: Settings | None = None,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Exchange a refresh token for a fresh access token.

    The single implementation of the refresh grant: ``api/spotify_routes.py``
    delegates here, so the OAuth module and the connection module cannot drift
    apart on Basic auth, URL or error handling.

    Raises :class:`SpotifyAuthError` on a non-200 (carrying the status).  The
    response body is **not** echoed into the message in full — it can carry a
    fresh access token — only Spotify's ``error`` field.
    """
    settings = settings or Settings()
    if not refresh_token:
        raise SpotifyAuthError("no refresh token is stored for this account")

    data = {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": settings.spotify_client_id,
    }
    auth = httpx.BasicAuth(settings.spotify_client_id, settings.spotify_client_secret)
    holder, owned = _client_or_new(client)
    try:
        response = await holder.post(SPOTIFY_TOKEN_URL, data=data, auth=auth)
    except httpx.HTTPError as exc:
        raise SpotifyAuthError(f"token endpoint unreachable: {exc}") from exc
    finally:
        if owned:
            await holder.aclose()

    if response.status_code != 200:
        detail = "unknown error"
        try:
            payload = response.json()
            if isinstance(payload, dict):
                detail = str(
                    payload.get("error") or payload.get("error_description") or detail
                )
        except ValueError:
            detail = "non-JSON error body"
        raise SpotifyAuthError(
            f"token refresh failed ({response.status_code}): {detail}",
            status_code=response.status_code,
        )
    payload = response.json()
    return payload if isinstance(payload, dict) else {}


async def fetch_profile(
    access_token: str,
    *,
    client: httpx.AsyncClient | None = None,
    timeout: float = VERIFY_TIMEOUT,
) -> tuple[int, dict[str, Any] | None, str | None]:
    """Call ``/v1/me``; return ``(status_code, profile_or_None, error_reason)``.

    Never raises and never returns a token.  A transport failure is reported as
    status ``0`` with the exception text as the reason — the caller must be able
    to say *why* the proof failed.
    """
    holder, owned = _client_or_new(client)
    try:
        response = await holder.get(
            f"{SPOTIFY_API_BASE}/me",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=timeout,
        )
    except httpx.HTTPError as exc:
        return 0, None, f"Spotify /v1/me unreachable: {exc}"
    finally:
        if owned:
            await holder.aclose()

    if response.status_code != 200:
        return (
            response.status_code,
            None,
            f"Spotify /v1/me answered {response.status_code}",
        )
    try:
        payload = response.json()
    except ValueError:
        return response.status_code, None, "Spotify /v1/me returned a non-JSON body"
    return response.status_code, payload if isinstance(payload, dict) else {}, None


def profile_identity(profile: dict[str, Any]) -> dict[str, Any]:
    """The identity fields the row caches, from a ``/v1/me`` payload."""
    images = profile.get("images")
    avatar = None
    if isinstance(images, list):
        for image in images:
            if isinstance(image, dict) and image.get("url"):
                avatar = str(image["url"])
                break
    return {
        "spotify_user_id": profile.get("id"),
        "display_name": profile.get("display_name") or profile.get("id"),
        "avatar_url": avatar,
        "product": profile.get("product"),
    }


# ---------------------------------------------------------------------------
# The row
# ---------------------------------------------------------------------------


async def active_token_row(
    db: AsyncSession, account_id: str | None = None
) -> SpotifyToken | None:
    """The token row that *is* the connection.

    ``account_id`` (from the session) wins when given; otherwise the newest row,
    which is exactly what ``_get_stored_token`` and the sync engine already do,
    so no existing behaviour changes.
    """
    stmt = select(SpotifyToken)
    if account_id:
        stmt = stmt.where(SpotifyToken.spotify_user_id == account_id)
    stmt = stmt.order_by(SpotifyToken.id.desc()).limit(1)
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def _refresh_row(
    db: AsyncSession,
    row: SpotifyToken,
    *,
    settings: Settings | None = None,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any] | None:
    """Refresh *row* in place and commit.  Returns the token payload or ``None``.

    A missing refresh token is not an error to raise: the caller reports
    ``needs_reauth`` with that exact reason, which is the truth a page can act
    on.
    """
    if not row.refresh_token:
        return None
    payload = await refresh_access_token(
        row.refresh_token, settings=settings, client=client
    )
    access_token = payload.get("access_token")
    if not isinstance(access_token, str) or not access_token:
        raise SpotifyAuthError("token refresh answered 200 without an access token")
    row.access_token = access_token
    # Spotify omits refresh_token when the grant is unchanged — do not blank it.
    if isinstance(payload.get("refresh_token"), str) and payload["refresh_token"]:
        row.refresh_token = payload["refresh_token"]
    row.token_type = str(payload.get("token_type") or row.token_type or "Bearer")
    expires_in = payload.get("expires_in")
    if isinstance(expires_in, (int, float)):
        row.expires_at = _now() + timedelta(seconds=float(expires_in))
    # A refresh that carries a scope string is a re-measurement; one that does
    # not leaves the previous measurement standing rather than erasing it.
    if isinstance(payload.get("scope"), str) and payload["scope"]:
        row.scope = payload["scope"]
    await db.flush()
    await db.commit()
    return payload


async def record_granted_scopes(
    db: AsyncSession,
    scope_string: str | None,
    *,
    account_id: str | None = None,
) -> spotify_scopes.ScopeReport:
    """Store *scope_string* on the active row and return its measured report.

    ``None`` stores nothing and returns an *unmeasured* report — the honest
    answer when Spotify did not say (its refresh response omits ``scope`` when
    the grant is unchanged).  The report's ``missing`` list is the only place the
    UI learns which of the eleven required scopes this token does not carry.
    """
    if scope_string:
        row = await active_token_row(db, account_id)
        if row is not None:
            row.scope = scope_string
            await db.flush()
            await db.commit()
    return spotify_scopes.build_report(
        scope_string, source=spotify_scopes.DATABASE_SOURCE
    )


def _scopes_payload(report: spotify_scopes.ScopeReport) -> dict[str, Any]:
    """The ``scopes`` block of :class:`ConnectionState` (metadata only)."""
    return {
        "granted": sorted(report.granted),
        "missing": list(report.missing),
        "raw": sorted(report.raw),
        "measured": report.measured,
        "required": list(spotify_scopes.REQUIRED_SCOPES),
    }


def _state_from_row(
    row: SpotifyToken,
    report: spotify_scopes.ScopeReport,
    *,
    now: datetime,
    verified_at: datetime | None,
    connected: bool,
    reason: str | None,
    needs_reauth: bool,
) -> ConnectionState:
    """Assemble the state for *row* without any HTTP."""
    expires_at = _as_utc(row.expires_at)
    expires_in = int((expires_at - now).total_seconds()) if expires_at else None
    account = None
    if row.spotify_user_id or row.display_name:
        account = {
            "id": row.spotify_user_id,
            "display_name": row.display_name,
            "avatar_url": row.avatar_url,
            "product": row.product,
        }
    return ConnectionState(
        connected=connected,
        account=account,
        scopes=_scopes_payload(report),
        expires_at=expires_at.isoformat() if expires_at else None,
        expires_in_seconds=expires_in,
        refreshable=bool(row.refresh_token),
        verified_at=verified_at.isoformat() if verified_at else None,
        needs_reauth=needs_reauth,
        reason=reason,
        source=spotify_scopes.DATABASE_SOURCE,
    )


def _empty_state(reason: str, *, needs_reauth: bool = True) -> ConnectionState:
    """The state for "no account is connected", with *reason* said out loud."""
    return ConnectionState(
        connected=False,
        account=None,
        scopes=_scopes_payload(spotify_scopes.build_report(None)),
        expires_at=None,
        expires_in_seconds=None,
        refreshable=False,
        verified_at=None,
        needs_reauth=needs_reauth,
        reason=reason,
        source=spotify_scopes.DATABASE_SOURCE,
    )


# ---------------------------------------------------------------------------
# verify — the live proof
# ---------------------------------------------------------------------------


async def verify(
    db: AsyncSession,
    *,
    account_id: str | None = None,
    settings: Settings | None = None,
    client: httpx.AsyncClient | None = None,
) -> ConnectionState:
    """Refresh when needed, prove the token with ``/v1/me``, cache the identity.

    Four steps, in this order, because each one changes what the next may say:

    1. read the active row — no row is ``connected: false`` with the reason;
    2. refresh when it expires inside :data:`REFRESH_SKEW` (or already has);
    3. call ``/v1/me`` — a 401 triggers *one* refresh-and-retry, because a token
       the app believes is fresh can still have been revoked;
    4. store the identity columns the profile returned and return the state,
       with ``verified_at`` set only when step 3 actually succeeded.

    A failure never raises out of here: the caller is a page, and "Spotify said
    401, re-consent" is an answer, not an exception.
    """
    now = _now()
    row = await active_token_row(db, account_id)
    if row is None or not row.access_token:
        return _empty_state(
            "no Spotify account is connected — sign in with Spotify to store a token"
        )

    refreshed = False
    refresh_error: str | None = None
    expires_at = _as_utc(row.expires_at)
    expiring = (
        expires_at is not None and (expires_at - now).total_seconds() <= REFRESH_SKEW
    )
    if expiring:
        try:
            payload = await _refresh_row(db, row, settings=settings, client=client)
            refreshed = payload is not None
            if payload is None:
                refresh_error = (
                    "the stored token is expiring and carries no refresh token"
                )
        except SpotifyAuthError as exc:
            refresh_error = str(exc)

    report = spotify_scopes.build_report(
        row.scope, source=spotify_scopes.DATABASE_SOURCE, checked_at=now
    )

    status, profile, profile_error = await fetch_profile(
        row.access_token, client=client
    )
    if status == 401 and not refreshed and row.refresh_token:
        # Revoked or rotated out from under us: one refresh, one retry.
        try:
            payload = await _refresh_row(db, row, settings=settings, client=client)
        except SpotifyAuthError as exc:
            payload = None
            refresh_error = str(exc)
        if payload is not None:
            refreshed = True
            status, profile, profile_error = await fetch_profile(
                row.access_token, client=client
            )

    if status != 200 or profile is None:
        needs_reauth = status in (400, 401, 403) or not row.refresh_token
        reason = profile_error or "Spotify did not confirm the token"
        if refresh_error:
            reason = f"{reason}; refresh: {refresh_error}"
        return _state_from_row(
            row,
            report,
            now=now,
            verified_at=None,
            connected=False,
            reason=reason,
            needs_reauth=needs_reauth,
        )

    identity = profile_identity(profile)
    if identity["spotify_user_id"]:
        row.spotify_user_id = str(identity["spotify_user_id"])
    if identity["display_name"]:
        row.display_name = str(identity["display_name"])
    if identity["avatar_url"]:
        row.avatar_url = str(identity["avatar_url"])
    if identity["product"]:
        row.product = str(identity["product"])
    try:
        await db.flush()
        await db.commit()
    except Exception:  # noqa: BLE001 — a cache write must not fail the proof
        await db.rollback()
        logger.warning("Could not cache the Spotify identity on the token row")

    return _state_from_row(
        row,
        report,
        now=now,
        verified_at=now,
        connected=True,
        reason=None
        if not refresh_error
        else f"refreshed with a warning: {refresh_error}",
        needs_reauth=False,
    )


async def refresh_if_needed(
    db: AsyncSession,
    *,
    account_id: str | None = None,
    settings: Settings | None = None,
    client: httpx.AsyncClient | None = None,
) -> ConnectionState:
    """The heartbeat path: refresh a near-expiry token, no ``/v1/me`` call.

    Cheaper than :func:`verify` on purpose — the background loop wakes every
    :data:`REFRESHER_INTERVAL_SECONDS` and must not spend a Web API request on
    every tick.  The state it returns is built from the row, so ``verified_at``
    is ``None`` here: nothing was proved, and saying otherwise would be a lie the
    connection card would repeat.
    """
    now = _now()
    row = await active_token_row(db, account_id)
    if row is None or not row.access_token:
        return _empty_state(
            "no Spotify account is connected — sign in with Spotify to store a token"
        )

    report = spotify_scopes.build_report(
        row.scope, source=spotify_scopes.DATABASE_SOURCE, checked_at=now
    )
    expires_at = _as_utc(row.expires_at)
    expiring = (
        expires_at is not None and (expires_at - now).total_seconds() <= REFRESH_SKEW
    )
    reason: str | None = None
    needs_reauth = False
    if expiring:
        try:
            payload = await _refresh_row(db, row, settings=settings, client=client)
            if payload is None:
                needs_reauth = True
                reason = (
                    "the access token is expiring and the row carries no refresh "
                    "token — sign in again"
                )
        except SpotifyAuthError as exc:
            needs_reauth = exc.status_code in (400, 401, 403)
            reason = str(exc)

    return _state_from_row(
        row,
        report,
        now=_now(),
        verified_at=None,
        connected=not needs_reauth,
        reason=reason,
        needs_reauth=needs_reauth,
    )


# ---------------------------------------------------------------------------
# Stay-connected: the background refresher
# ---------------------------------------------------------------------------


class ConnectionRefresher:
    """Refresh the active token on an interval and record the outcome.

    The outcome is written where the rest of the app already looks: the row's
    ``updated_at`` (SQLAlchemy's ``onupdate``) moves on every successful refresh,
    so "when did this last run" is answerable without a second table.  A failed
    run logs the reason — metadata only, never a token.
    """

    def __init__(
        self,
        *,
        interval_seconds: int = REFRESHER_INTERVAL_SECONDS,
        settings: Settings | None = None,
    ) -> None:
        self._interval = max(60, int(interval_seconds))
        self._settings = settings or Settings()
        self._task: asyncio.Task[None] | None = None
        self._running = False
        self._run_count = 0
        self._last_run: datetime | None = None
        self._last_error: str | None = None
        self._last_connected: bool | None = None

    @property
    def interval_seconds(self) -> int:
        return self._interval

    @property
    def running(self) -> bool:
        return self._running

    def start(self) -> asyncio.Task[None]:
        """Create the loop task.  Idempotent; needs a running event loop."""
        if self._task is not None and not self._task.done():
            return self._task
        self._running = True
        self._task = asyncio.create_task(self._loop())
        logger.info(
            "Spotify connection refresher started — interval=%ds", self._interval
        )
        return self._task

    async def stop(self) -> None:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    def status(self) -> dict[str, Any]:
        return {
            "running": self._running,
            "interval_seconds": self._interval,
            "run_count": self._run_count,
            "last_run": self._last_run.isoformat() if self._last_run else None,
            "last_connected": self._last_connected,
            "last_error": self._last_error,
        }

    async def run_once(self) -> ConnectionState | None:
        """One tick: open a session, refresh if needed, record the verdict."""
        from spotify_ai.db.session import async_session_factory

        self._last_run = _now()
        self._run_count += 1
        try:
            async with async_session_factory() as session:
                state = await refresh_if_needed(session, settings=self._settings)
        except Exception as exc:  # noqa: BLE001 — a tick must never kill the loop
            self._last_error = str(exc)
            logger.warning("Spotify connection refresh failed: %s", exc)
            return None
        self._last_connected = state.connected
        self._last_error = None if state.connected else state.reason
        return state

    async def _loop(self) -> None:
        while self._running:
            await asyncio.sleep(self._interval)
            if not self._running:
                break
            await self.run_once()


def ensure_refresher(app: Any) -> ConnectionRefresher:
    """Start the app-wide refresher once, and return it.

    Called from the connection endpoints so the loop exists as soon as anything
    asks about the connection, without this lane editing ``api/main.py``'s
    lifespan (owned elsewhere while the mesh runs).  Idempotent: the instance
    lives on ``app.state``, exactly like the enrichment scheduler's.
    """
    refresher = getattr(app.state, "spotify_connection_refresher", None)
    if refresher is None:
        refresher = ConnectionRefresher()
        app.state.spotify_connection_refresher = refresher
        try:
            refresher.start()
        except RuntimeError:  # no running loop (a test client without lifespan)
            logger.debug("Connection refresher not started: no running event loop")
    return refresher
