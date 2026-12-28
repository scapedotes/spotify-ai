"""FastAPI router for Spotify OAuth 2.0 PKCE authentication flow.

Endpoints:

- ``GET /api/spotify/login`` — Redirect to Spotify authorization URL with PKCE.
- ``GET /api/spotify/callback`` — Exchange the code, store the account's token +
  identity + granted scopes, issue an app session, redirect to the page that asked.
- ``GET /api/spotify/connection`` — The measured connection state (who, which
  scopes, expiry, whether ``/v1/me`` still proves it). ``?verify=1`` is the live probe.
- ``POST /api/spotify/disconnect`` — Forget the active account's stored token.
- ``GET /spotify-connected`` — The post-login confirmation page.
- ``GET /api/spotify/refresh`` — Refresh the stored access token.
- ``GET /api/spotify/me`` — Test endpoint calling Spotify ``/v1/me``.
- ``GET /api/spotify/connect`` — Redirect to the Appwrite broker's login page.
- ``GET /api/spotify/broker-status`` — Report whether the Appwrite broker is wired up,
  with the granted/missing table for the eleven scopes A-11 requires.
- ``GET /api/spotify/scope-probe`` — Live probe: refresh the owner's token when asked,
  call ``/v1/me``, and report the granted scopes that came back.
- ``GET /api/spotify/capabilities`` — Which affordances the measured scopes enable, and
  the stated reason for each one that is hidden.

Requires ``SPOTIFY_CLIENT_ID``, ``SPOTIFY_CLIENT_SECRET``, and
``SPOTIFY_REDIRECT_URI`` to be set in the environment for the built-in flow,
or ``SPOTIFY_BROKER_URL`` + ``APPWRITE_*`` for the Appwrite-brokered flow.
"""

import asyncio
import base64
import hashlib
import logging
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from spotify_ai.api.session import (
    is_spotify_user_allowed,
    issue_spotify_session,
    sanitize_next,
    session_spotify_account,
)
from spotify_ai.config.settings import Settings
from spotify_ai.db.models import ListeningHistory, PkceState, SpotifyToken
from spotify_ai.db.session import get_db
from spotify_ai.services import spotify_connection, spotify_scopes
from spotify_ai.services.appwrite_broker import AppwriteSpotifyBroker
from spotify_ai.services.spotify_scopes import OwnerToken

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/spotify", tags=["spotify"])

# Root-level router for auth.lunaclone.me (no /api/spotify prefix)
root_router = APIRouter(tags=["spotify"])

_settings = Settings()

#: The confirmation page's own template environment (``web/pages.py`` owns the
#: app shell's; this route renders one standalone document).
_TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "web" / "templates"

# ── Spotify API endpoints ────────────────────────────────────────────────
SPOTIFY_AUTH_URL = "https://accounts.spotify.com/authorize"
SPOTIFY_TOKEN_URL = "https://accounts.spotify.com/api/token"
SPOTIFY_API_BASE = "https://api.spotify.com/v1"

# ── PKCE state TTL (seconds) ───────────────────────────────────────────────
# State entries expire after this duration. The login-page clock-skew window
# plus the user's decision time is typically under 10 minutes.
_PKCE_STATE_TTL: int = 600

#: Everything the product now does with the token, in one authorization request
#: (one consent screen, not four).  The read scopes feed analytics and the
#: library pages; the playback pair plus ``user-modify-playback-state`` are what
#: the player's transport and the now-playing strip need; ``streaming`` is the
#: Web Playback SDK's own scope and is spent only by a browser page.
_GRANTED_SCOPES = (
    "user-read-private",
    "user-read-email",
    "user-top-read",
    "user-read-recently-played",
    "user-library-read",
    "user-follow-read",
    "user-read-playback-state",
    "user-read-currently-playing",
    "user-modify-playback-state",
    "streaming",
    "playlist-read-private",
    "playlist-read-collaborative",
    "playlist-modify-public",
    "playlist-modify-private",
    # A-11's write scopes: saving to the library and following an artist are
    # separate grants from reading them, and asking for a subset is how the app
    # ended up with a token that could read everything and write nothing.
    "user-library-modify",
    "user-follow-modify",
)

#: The scope parameter actually sent.  It is the product set above *plus* the
#: eleven ``spotify_scopes`` requires, deduplicated in order of first appearance.
#: The union is not belt-and-braces: ``spotify_scopes.REQUIRED_SCOPES`` is the
#: measurement the settings table reports against, so a scope missing from the
#: request would be reported as "missing" on every token this app ever mints.
#: Deriving the string from both lists is what makes that impossible.
_DEFAULT_SCOPES = " ".join(
    dict.fromkeys((*_GRANTED_SCOPES, *spotify_scopes.REQUIRED_SCOPES))
)

#: Cookie carrying the post-login ``next`` across the Spotify round trip.  The
#: value is sanitized before it is set *and* again when it is read, so a crafted
#: cookie cannot turn the callback into an open redirect.  Ten minutes is the
#: PKCE state's own TTL — a longer-lived next would outlive the state it belongs
#: to and could be replayed against a later login.
NEXT_COOKIE = "spotify_oauth_next"
_NEXT_COOKIE_TTL = _PKCE_STATE_TTL

#: Where a login lands when it was not started from a page that asked for a
#: specific one.  A real page rather than ``/chat``: the shell has no banner slot
#: this lane may write to, and "what was actually granted" is worth one screen —
#: it is the only place the owner sees the scopes Spotify really returned.
CONNECTED_PATH = "/spotify-connected"


# ---------------------------------------------------------------------------
# PKCE helpers
# ---------------------------------------------------------------------------


def _generate_pkce_pair() -> tuple[str, str]:
    """Generate a code_verifier and its S256 code_challenge."""
    code_verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(code_verifier.encode()).digest()
    code_challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    return code_verifier, code_challenge


def _generate_state() -> str:
    """Generate a random state string for CSRF protection."""
    return secrets.token_urlsafe(32)


# ---------------------------------------------------------------------------
# Token helpers
# ---------------------------------------------------------------------------


def _settings_for(request: Request) -> Settings:
    """The settings this app was built with, else the module's.

    Mirrors ``web/pages.py``'s ``_page_settings``: a test (or a second app in one
    process) can pin ``app.state.session_settings`` and this reads it, so the
    session secret used to *read* a cookie is the one used to *mint* it.
    """
    candidate = getattr(request.app.state, "session_settings", None)
    return candidate if candidate is not None else _settings


async def _get_stored_token(db: AsyncSession) -> SpotifyToken | None:
    """Return the most recently stored Spotify token, if any."""
    result = await db.execute(
        select(SpotifyToken).order_by(SpotifyToken.id.desc()).limit(1)
    )
    return result.scalar_one_or_none()


def _callback_uri_for(request: Request) -> str:
    """Redirect URI matching the host the owner is actually using.

    The Spotify app registers both ``spotrecap.com`` and ``spotrecap.cloud``
    callbacks (plus local dev), so the OAuth code must return to the same host
    whose database holds the PKCE state row — otherwise a login started on
    cloud lands on the local deployment with an unknown state.
    """
    settings = _settings_for(request)
    host = (
        (request.headers.get("x-forwarded-host") or request.headers.get("host") or "")
        .split(",")[0]
        .strip()
        .lower()
    )
    if host in {
        "spotrecap.com",
        "www.spotrecap.com",
        "spotrecap.cloud",
        "www.spotrecap.cloud",
    }:
        return f"https://{host}/api/spotify/callback"
    if host in {
        "127.0.0.1:8765",
        "localhost:8765",
        "127.0.0.1:8770",
        "localhost:8770",
    }:
        return f"http://{host}/api/spotify/callback"
    return settings.spotify_redirect_uri


async def _exchange_code(
    code: str, code_verifier: str, redirect_uri: str | None = None
) -> dict:
    """Exchange an authorization code for access/refresh tokens.

    POSTs form-encoded data to the Spotify token endpoint with Basic auth.

    On failure the detail is Spotify's own ``error`` field and the status —
    never the raw body, which on a malformed request can echo the code and on a
    successful-but-unreadable one can carry a token.  The message reaches a
    browser, so it must be safe to show.
    """
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri or _settings.spotify_redirect_uri,
        "client_id": _settings.spotify_client_id,
        "code_verifier": code_verifier,
    }
    auth = httpx.BasicAuth(_settings.spotify_client_id, _settings.spotify_client_secret)
    async with httpx.AsyncClient() as client:
        try:
            resp = await client.post(SPOTIFY_TOKEN_URL, data=data, auth=auth)
        except httpx.HTTPError as exc:
            raise HTTPException(
                status_code=502, detail=f"Token exchange unreachable: {exc}"
            ) from exc
        if resp.status_code != 200:
            raise HTTPException(
                status_code=502,
                detail=(
                    "Token exchange failed "
                    f"({resp.status_code}): {_spotify_error_field(resp)}"
                ),
            )
        return resp.json()


def _spotify_error_field(resp: httpx.Response) -> str:
    """Spotify's ``error``/``error_description`` from *resp*, or a neutral note.

    The body is parsed and only these two documented fields are read: an
    arbitrary body could contain the very token this module must never print.
    """
    try:
        payload = resp.json()
    except ValueError:
        return "non-JSON error body"
    if not isinstance(payload, dict):
        return "unexpected error body"
    return str(
        payload.get("error_description") or payload.get("error") or "unknown error"
    )


async def _refresh_access_token(refresh_token: str) -> dict:
    """Refresh an access token using a stored refresh token.

    Delegates to :func:`spotify_ai.services.spotify_connection.refresh_access_token`
    — the connection module is the one implementation of the refresh grant, so
    this endpoint and the background refresher cannot disagree about Basic auth,
    the form fields or what a failure means.
    """
    try:
        return await spotify_connection.refresh_access_token(
            refresh_token, settings=_settings
        )
    except spotify_connection.SpotifyAuthError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


def _as_utc(value: datetime | None) -> datetime | None:
    """Return ``value`` as a timezone-aware UTC datetime.

    The OAuth rows are *written* as naive UTC (``_compute_expires_at``), but a
    ``TIMESTAMP WITH TIME ZONE`` column hands them back aware.  Comparing the
    two raises ``TypeError: can't compare offset-naive and offset-aware``, which
    surfaced as a 500 on ``/api/spotify/me``.  Normalise before comparing.
    """
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _compute_expires_at(expires_in: int | None) -> datetime | None:
    """Convert Spotify *expires_in* seconds to an absolute UTC datetime."""
    if expires_in is None:
        return None
    return datetime.now(timezone.utc) + timedelta(seconds=expires_in)


# ---------------------------------------------------------------------------
# A-11 · the owner token, its scopes, and what a missing scope hides
# ---------------------------------------------------------------------------

#: Seconds a broker read is allowed to take.  The scope truth must never hold a
#: render or a cold start: a broker that does not answer inside this budget is
#: reported as *not measured*, and the scope-dependent affordances stay hidden.
SCOPE_READ_TIMEOUT = spotify_scopes.READ_TIMEOUT


async def _fetch_spotify_profile(access_token: str) -> httpx.Response:
    """Call Spotify ``/v1/me`` with *access_token* and return the raw response.

    Read-only, and the single call site for the profile: ``/me`` and the scope
    probe both go through it, so a probe cannot assert something ``/me`` would
    not have seen.
    """
    async with httpx.AsyncClient() as client:
        return await client.get(
            f"{SPOTIFY_API_BASE}/me",
            headers={"Authorization": f"Bearer {access_token}"},
        )


def _profile_or_502(response: httpx.Response) -> dict:
    """The profile in *response*, or the 502 this endpoint has always raised."""
    if response.status_code != 200:
        raise HTTPException(
            status_code=502,
            detail=f"Spotify API error ({response.status_code}): {response.text}",
        )
    payload = response.json()
    return payload if isinstance(payload, dict) else {"profile": payload}


async def _database_owner_token(db: AsyncSession) -> OwnerToken:
    """The Postgres PKCE token, refreshed when expired — the local/dev fallback.

    Carries the row's ``scope`` string when the login path recorded one (the
    column exists since migration 023): that is a real measurement of what
    Spotify granted, so a report built from it is measured.  Rows mirrored from
    the broker have no scope string, and those stay *not measured* rather than
    falsely complete.
    """
    stored = await _get_stored_token(db)
    if stored is None or not stored.access_token:
        return OwnerToken(token=None, scope=None, source=spotify_scopes.DATABASE_SOURCE)

    refreshed = False
    now = datetime.now(timezone.utc)
    expires_at = _as_utc(stored.expires_at)
    if expires_at and now >= expires_at:
        if not stored.refresh_token:
            return OwnerToken(
                token=None,
                scope=None,
                source=spotify_scopes.DATABASE_SOURCE,
                error="the stored token is expired and carries no refresh token",
            )
        token_data = await _refresh_access_token(stored.refresh_token)
        stored.access_token = token_data.get("access_token", stored.access_token)
        stored.refresh_token = token_data.get("refresh_token", stored.refresh_token)
        stored.expires_at = _compute_expires_at(token_data.get("expires_in"))
        stored.token_type = token_data.get("token_type", stored.token_type)
        await db.flush()
        await db.commit()
        refreshed = True

    return OwnerToken(
        token=stored.access_token,
        scope=stored.scope,
        source=spotify_scopes.DATABASE_SOURCE,
        refreshed=refreshed,
        expires_at=stored.expires_at.isoformat() if stored.expires_at else None,
    )


async def _owner_token(db: AsyncSession, *, force_refresh: bool = False) -> OwnerToken:
    """The token to use: the Appwrite broker first, then the stored PKCE row.

    The broker is the deployed path — it owns the Spotify client secret and the
    token pair — and its token document is the only place the granted scopes are
    recorded, which is why A-11's table is read from here.
    """
    owner = await run_in_threadpool(
        spotify_scopes.load_owner_token,
        _settings,
        force_refresh=force_refresh,
        timeout=SCOPE_READ_TIMEOUT,
    )
    if owner.token:
        return owner

    stored = await _database_owner_token(db)
    if stored.token:
        return OwnerToken(
            token=stored.token,
            scope=stored.scope,
            source=stored.source,
            refreshed=stored.refreshed,
            expires_at=stored.expires_at,
            error=owner.error,
        )
    return OwnerToken(
        token=None,
        scope=owner.scope,
        source=owner.source or stored.source,
        refreshed=owner.refreshed,
        refresh_persisted=owner.refresh_persisted,
        expires_at=owner.expires_at,
        error=stored.error or owner.error,
    )


async def _scope_report(db: AsyncSession) -> spotify_scopes.ScopeReport:
    """The current scope report — the broker's document, no live Spotify call."""
    return spotify_scopes.token_report(await _owner_token(db))


async def _run_scope_probe(
    db: AsyncSession, *, refresh: bool = False
) -> tuple[spotify_scopes.ProbeSummary, spotify_scopes.ScopeReport]:
    """Probe the owner's token once; return the probe and the report it supports.

    The probe is what makes the scope table a *machine check* instead of a
    hand-written claim: it calls ``/v1/me`` with the token the deployed service
    would use, refreshes once when asked to (or when Spotify rejects the stored
    token), and reports the scopes that came back.  Read-only throughout.
    """
    probed_at = datetime.now(timezone.utc)
    owner = await _owner_token(db, force_refresh=refresh)
    token = owner.token
    if not token:
        probe = spotify_scopes.ProbeSummary(
            ok=False,
            source=owner.source,
            refreshed=owner.refreshed,
            refresh_persisted=owner.refresh_persisted,
            error=owner.error
            or "no Spotify token available (broker unconfigured, no stored token)",
            probed_at=probed_at,
        )
        return probe, spotify_scopes.token_report(
            owner, probe=probe, checked_at=probed_at
        )

    response = await _fetch_spotify_profile(token)
    if response.status_code == 401 and not owner.refreshed and not refresh:
        # The stored token was rejected: refresh once and retry.  This is the
        # token-refresh path A-11's acceptance asks a test to assert.
        retried = await _owner_token(db, force_refresh=True)
        if retried.token:
            owner = retried
            token = retried.token
            response = await _fetch_spotify_profile(token)

    ok = response.status_code == 200
    profile: dict = {}
    if ok:
        payload = response.json()
        profile = payload if isinstance(payload, dict) else {}
    probe = spotify_scopes.ProbeSummary(
        ok=ok,
        source=owner.source,
        refreshed=owner.refreshed,
        refresh_persisted=owner.refresh_persisted,
        status_code=response.status_code,
        display_name=profile.get("display_name"),
        product=profile.get("product"),
        scopes_seen=owner.scope,
        error=None if ok else f"Spotify /v1/me answered {response.status_code}",
        probed_at=probed_at,
    )
    return probe, spotify_scopes.token_report(owner, probe=probe, checked_at=probed_at)


# ---------------------------------------------------------------------------
# GET /api/spotify/connect — Appwrite-brokered Spotify connection
# ---------------------------------------------------------------------------


@router.get("/connect", summary="Connect Spotify via the Appwrite broker or PKCE")
async def spotify_connect(
    next: str | None = Query(
        None, description="Same-site path to land on after a successful login"
    ),
) -> RedirectResponse:
    """Redirect to the Appwrite broker when healthy, else built-in PKCE.

    The broker (``SPOTIFY_BROKER_URL``) owns Spotify credentials when it is
    healthy, but an over-quota broker (Appwrite HTTP 402) must not brick the
    connect button: verify the broker's database is actually accepting reads
    (not just that ``/login`` returns a redirect) and fall back cleanly to
    ``/api/spotify/login`` (built-in PKCE backed by Postgres) when it is not.
    """
    login_target = "/api/spotify/login"
    if next:
        login_target = f"{login_target}?{urlencode({'next': next})}"

    broker = AppwriteSpotifyBroker(_settings, timeout=4.0)
    try:
        if not broker.configured:
            return RedirectResponse(url=login_target, status_code=302)
        # Check Appwrite DB health first: auth.lunaclone.me/login can return 302
        # even when Appwrite's DB is over quota (HTTP 402), which would break
        # the callback.  If Appwrite is returning 402 or errors, use local PKCE.
        doc = await asyncio.to_thread(broker.fetch_token_document)
        err = broker.last_error
        if err is not None and err.status_code in (401, 402, 403, 429, 500, 502, 503):
            logger.warning(
                "Spotify Appwrite broker unhealthy (%s); using built-in PKCE",
                err.code,
            )
            return RedirectResponse(url=login_target, status_code=302)
        if doc is None and err is not None:
            logger.warning(
                "Spotify Appwrite broker unavailable (%s); using built-in PKCE",
                err.code,
            )
            return RedirectResponse(url=login_target, status_code=302)
    finally:
        broker.close()

    try:
        async with httpx.AsyncClient(timeout=4.0, follow_redirects=False) as client:
            probe = await client.get(broker.login_url)
        if probe.status_code < 400:
            return RedirectResponse(url=broker.login_url, status_code=302)
        logger.warning(
            "Spotify broker login unavailable (HTTP %s); using built-in PKCE",
            probe.status_code,
        )
    except httpx.HTTPError as exc:
        logger.warning(
            "Spotify broker login unreachable (%s); using built-in PKCE", exc
        )
    return RedirectResponse(url=login_target, status_code=302)


@router.get(
    "/broker-status", summary="Report Appwrite Spotify broker status and A-11 scopes"
)
async def spotify_broker_status(
    probe: bool = Query(
        False,
        description="Also run the live /v1/me probe (A-11) and refresh the table",
    ),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Report whether the Appwrite broker is configured and reachable.

    Returns metadata only — never token values.  A-11 adds the machine-checked
    half: the granted/missing table for the eleven scopes later phases need,
    which affordance each one enables, and the explicit degrade while one is
    missing.  ``?probe=true`` runs the live ``/v1/me`` probe (the same one
    ``/api/spotify/scope-probe`` runs) so one request refreshes the whole table.
    """
    broker = AppwriteSpotifyBroker(_settings, timeout=SCOPE_READ_TIMEOUT)
    try:
        document = broker.fetch_token_document() if broker.configured else None
        if document and document.get("access_token"):
            report = spotify_scopes.build_report(
                document.get("scope"),
                source=spotify_scopes.BROKER_SOURCE,
            )
            token_present = True
            token_expires_at = document.get("expires_at")
            token_scopes = document.get("scope")
            token_source = spotify_scopes.BROKER_SOURCE
        else:
            # Fall back to the local Postgres PKCE token when Appwrite is over
            # quota (HTTP 402) or empty, so Settings reports the real state.
            owner = await _owner_token(db)
            report = spotify_scopes.token_report(owner)
            token_present = bool(owner.token)
            token_expires_at = owner.expires_at
            token_scopes = owner.scope
            token_source = owner.source

        if probe:
            _, report = await _run_scope_probe(db)
        return {
            "broker_configured": broker.configured,
            "login_url": "/api/spotify/connect",
            "token_present": token_present,
            "token_source": token_source,
            "token_expires_at": token_expires_at,
            "token_scopes": token_scopes,
            "probe_endpoint": "/api/spotify/scope-probe",
            "scope_report": report.as_dict(),
        }
    finally:
        broker.close()


@router.post(
    "/playlists/sync-local/{playlist_id:path}",
    summary="Push a locally saved curated playlist to Spotify",
)
async def sync_local_playlist_to_spotify(
    playlist_id: str,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Sync a ``local:curated:*`` playlist from Postgres to the user's Spotify account."""
    from sqlalchemy import text as _text

    from spotify_ai.services import playlist_creation
    from spotify_ai.services.spotify_rate_limit import is_quota_blocked

    quota_wait = is_quota_blocked("write")
    if quota_wait > 0:
        return {
            "ok": False,
            "reason": "quota_exceeded",
            "retry_after_s": round(quota_wait, 1),
            "detail": f"Spotify Development Mode daily write quota resets in ~{round(quota_wait / 3600.0, 1)}h.",
        }

    owner = await _owner_token(db)
    if not owner.token:
        return {
            "ok": False,
            "reason": "no_token",
            "detail": "Connect Spotify first on Settings.",
        }

    pl_row = (
        (
            await db.execute(
                _text(
                    "SELECT id, spotify_id, name, description FROM user_playlists WHERE spotify_id = :sid LIMIT 1"
                ),
                {"sid": playlist_id},
            )
        )
        .mappings()
        .first()
    )
    if pl_row is None:
        raise HTTPException(status_code=404, detail="Local playlist not found")

    track_rows = (
        await db.execute(
            _text(
                """
                SELECT t.spotify_uri
                FROM playlist_tracks pt
                JOIN tracks t ON t.id = pt.track_id
                WHERE pt.playlist_id = :pid AND t.spotify_uri LIKE 'spotify:track:%'
                ORDER BY pt.position ASC
                """
            ),
            {"pid": pl_row["id"]},
        )
    ).fetchall()
    uris = [str(r[0]) for r in track_rows if r[0]]
    created = await playlist_creation.create_playlist(
        owner.token,
        name=str(pl_row["name"] or "SpotRecap Mix"),
        description=str(pl_row["description"] or ""),
        track_uris=uris,
        is_public=False,
    )
    if not created.get("ok"):
        return created

    new_spotify_uri = str(created.get("uri") or f"spotify:playlist:{created.get('id')}")
    await db.execute(
        _text("UPDATE user_playlists SET spotify_id = :new_sid WHERE id = :pid"),
        {"new_sid": new_spotify_uri, "pid": pl_row["id"]},
    )
    await db.commit()
    return {
        "ok": True,
        "id": created.get("id"),
        "uri": new_spotify_uri,
        "url": created.get("url"),
        "track_count": len(uris),
    }


@router.get(
    "/scope-probe",
    summary="Probe the owner's token: refresh, /v1/me, granted scopes (A-11)",
)
async def spotify_scope_probe(
    refresh: bool = Query(
        False, description="Refresh the token first (the A-11 token-refresh path)"
    ),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Probe the owner's Spotify token and report what it actually grants.

    Read-only: reads the token the deployed service uses (the broker's, or the
    stored PKCE row locally), refreshes it when asked or once when Spotify
    rejects it, calls ``/v1/me``, and compares the token's scope string against
    the eleven required scopes.  ``ok`` is false — with the status and the
    reason — when the call did not succeed; the report is still returned, because
    "not measured" is the answer a machine check must be able to read.
    """
    probe_summary, report = await _run_scope_probe(db, refresh=refresh)
    return {
        "probe": probe_summary.as_dict(),
        "scope_report": report.as_dict(),
    }


@router.get(
    "/capabilities",
    summary="Which affordances the measured scopes enable, and why not (A-11)",
)
async def spotify_capabilities(db: AsyncSession = Depends(get_db)) -> dict:
    """Which scope-dependent affordances are live, with the reason for the rest.

    The surface every later item reads instead of guessing: ``enabled`` is true
    only when the capability's scopes were *measured* and are present, every
    hidden one carries the stated ``reason``, and ``degrade`` records what stays
    hidden or blocked in the plan (``D-9`` write affordances, ``G-2``).
    """
    report = await _scope_report(db)
    return {
        "measured": report.measured,
        "source": report.source,
        "checked_at": report.checked_at.isoformat(),
        "required_scopes": list(spotify_scopes.REQUIRED_SCOPES),
        "granted_scopes": sorted(report.granted),
        "missing_scopes": list(report.missing),
        "capabilities": {state.key: state.as_dict() for state in report.capabilities()},
        "degrade": report.degrade(),
    }


# ---------------------------------------------------------------------------
# GET /api/spotify/login
# ---------------------------------------------------------------------------


@router.get("/login", summary="Redirect to Spotify authorization URL")
async def spotify_login(
    request: Request,
    next: str | None = Query(
        None, description="Same-site path to land on after a successful login"
    ),
    show_dialog: bool = Query(
        False,
        description=(
            "Force Spotify's consent screen even when the scopes were already "
            "granted — how a re-consent asks for the scopes a token lacks"
        ),
    ),
    db: AsyncSession = Depends(get_db),
) -> RedirectResponse:
    """Redirect the user to Spotify's OAuth authorization page with PKCE.

    A code_verifier and code_challenge are generated for the S256 PKCE flow.
    The state parameter is stored in the database for CSRF verification during
    the callback, surviving server restarts.

    ``next`` is sanitized *here* and stashed in a short-lived HttpOnly cookie
    rather than in ``state``: the state is a single-use database key and must
    stay opaque, and the cookie travels with the same browser that is about to
    consent.  A callback with no cookie lands on ``/chat``.
    """
    code_verifier, code_challenge = _generate_pkce_pair()
    state = _generate_state()

    expires_at = datetime.now(timezone.utc) + timedelta(seconds=_PKCE_STATE_TTL)
    pkce = PkceState(state=state, code_verifier=code_verifier, expires_at=expires_at)
    db.add(pkce)
    await db.commit()

    callback_uri = _callback_uri_for(request)
    params = {
        "response_type": "code",
        "client_id": _settings.spotify_client_id,
        "scope": _DEFAULT_SCOPES,
        "redirect_uri": callback_uri,
        "state": state,
        "code_challenge_method": "S256",
        "code_challenge": code_challenge,
    }
    if show_dialog:
        params["show_dialog"] = "true"
    auth_url = f"{SPOTIFY_AUTH_URL}?{urlencode(params)}"

    response = RedirectResponse(url=auth_url, status_code=302)
    if next:
        response.set_cookie(
            NEXT_COOKIE,
            sanitize_next(next),
            max_age=_NEXT_COOKIE_TTL,
            path="/",
            httponly=True,
            samesite="lax",
            secure=callback_uri.startswith("https://"),
        )
    return response


def _with_connected_banner(target: str) -> str:
    """*target* with ``spotify=connected`` appended — the one-line success banner.

    A query parameter rather than a flash cookie: the landing page already reads
    its own query string, and the value says only *that* the login worked.  If
    the target already carries a ``spotify=`` (a re-login from the card), it is
    replaced rather than duplicated.
    """
    parsed = urlsplit(target)
    query = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if key != "spotify"
    ]
    query.append(("spotify", "connected"))
    return urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path, urlencode(query), parsed.fragment)
    )


# ---------------------------------------------------------------------------
# GET /api/spotify/callback
# ---------------------------------------------------------------------------


@router.get("/callback", summary="Handle Spotify OAuth callback")
async def spotify_callback(
    request: Request,
    code: str = Query(..., description="Authorization code from Spotify"),
    state: str = Query(..., description="State parameter for CSRF validation"),
    error: str | None = Query(None, description="Spotify error code"),
    db: AsyncSession = Depends(get_db),
) -> RedirectResponse:
    """Handle the OAuth redirect from Spotify and store the resulting tokens.

    Validates the ``state`` parameter, exchanges the ``code`` for an access and
    refresh token pair, reads the granted scopes and the account identity from
    ``/v1/me``, persists them on the account's row, then issues an app session
    (a successful Spotify login *is* a logged-in app) and redirects to the page
    that asked for the login.

    Every failure is a JSON error, not a redirect: a state mismatch or a refused
    exchange is a bug or an expired attempt, and showing it as a page would hide
    which one it was.  Success is a 302, so the browser lands where it started.
    """
    if error:
        raise HTTPException(
            status_code=400, detail=f"Spotify returned an error: {error}"
        )

    # Retrieve and delete the PKCE state from the database
    result = await db.execute(select(PkceState).where(PkceState.state == state))
    pkce_row = result.scalar_one_or_none()
    if pkce_row is None:
        raise HTTPException(
            status_code=400,
            detail="Invalid or expired state parameter. "
            "Please start the login flow again at /api/spotify/login",
        )

    # Enforce expiration
    now = datetime.now(timezone.utc)
    pkce_expires = _as_utc(pkce_row.expires_at)
    if pkce_expires and now >= pkce_expires:
        await db.delete(pkce_row)
        await db.commit()
        raise HTTPException(
            status_code=400,
            detail="State parameter has expired. "
            "Please start the login flow again at /api/spotify/login",
        )

    code_verifier = pkce_row.code_verifier
    await db.delete(pkce_row)
    await db.commit()

    token_data = await _exchange_code(
        code, code_verifier, redirect_uri=_callback_uri_for(request)
    )
    access_token = str(token_data.get("access_token") or "")
    if not access_token:
        # A 200 with no token is not a login; never store a row that cannot work.
        raise HTTPException(
            status_code=502,
            detail="Token exchange succeeded but returned no access token",
        )
    granted_scope = token_data.get("scope")
    granted_scope = granted_scope if isinstance(granted_scope, str) else None

    # Who is this?  ``/v1/me`` is the only honest answer, and it is also the
    # proof the token works at all.  A failure here does not abort the login:
    # the token is still storable (and the connection card will report it
    # unverified with the real reason) — but no identity is invented.
    status, profile, profile_error = await spotify_connection.fetch_profile(
        access_token
    )
    identity = (
        spotify_connection.profile_identity(profile)
        if status == 200 and profile is not None
        else {}
    )
    spotify_user_id = identity.get("spotify_user_id")
    if not spotify_user_id:
        logger.warning(
            "Spotify login completed without an account identity (%s)",
            profile_error or "no id in the profile",
        )
    if not is_spotify_user_allowed(spotify_user_id, _settings):
        logger.warning(
            "Rejected Spotify OAuth callback for non-owner account '%s'",
            spotify_user_id or "<unknown>",
        )
        raise HTTPException(
            status_code=403,
            detail="This Spotify account is not authorized to access this instance.",
        )

    token = None
    if spotify_user_id:
        existing = await db.execute(
            select(SpotifyToken).where(SpotifyToken.spotify_user_id == spotify_user_id)
        )
        token = existing.scalar_one_or_none()
    if token is None:
        token = SpotifyToken(
            access_token=access_token,
            refresh_token=str(token_data.get("refresh_token") or ""),
            token_type=str(token_data.get("token_type") or "Bearer"),
            expires_at=_compute_expires_at(token_data.get("expires_in")),
        )
        db.add(token)
    else:
        # Re-consent of an account we already hold: one row per account (023's
        # partial unique index makes any other shape impossible).
        token.access_token = access_token
        if token_data.get("refresh_token"):
            token.refresh_token = str(token_data["refresh_token"])
        token.token_type = str(token_data.get("token_type") or token.token_type)
        token.expires_at = _compute_expires_at(token_data.get("expires_in"))
    if spotify_user_id:
        token.spotify_user_id = str(spotify_user_id)
    if granted_scope:
        token.scope = granted_scope
    if identity:
        token.display_name = identity.get("display_name") or token.display_name
        token.avatar_url = identity.get("avatar_url") or token.avatar_url
        token.product = identity.get("product") or token.product

    await db.flush()
    await db.commit()

    # The rest of the app reads "the newest row" (``_get_stored_token``,
    # ``SpotifyTokenBridge.ensure_valid_token``); this row is that row for the
    # account that just consented, so no second copy is written.
    target = sanitize_next(request.cookies.get(NEXT_COOKIE, "") or CONNECTED_PATH)
    response = RedirectResponse(url=_with_connected_banner(target), status_code=302)
    response.delete_cookie(NEXT_COOKIE, path="/")
    if not issue_spotify_session(
        response, _settings, spotify_user_id=token.spotify_user_id
    ):
        logger.info(
            "Spotify login stored the token; no app session was issued because "
            "the session gate is not configured"
        )
    return response


# ---------------------------------------------------------------------------
# GET /api/spotify/connection · POST /api/spotify/disconnect
# ---------------------------------------------------------------------------


@router.get("/connection", summary="The Spotify connection's measured state")
async def spotify_connection_state(
    request: Request,
    verify: int = Query(
        0,
        ge=0,
        le=1,
        description=(
            "1 performs a live /v1/me proof (the card's 'Re-verify'); 0 answers "
            "from the stored row, refreshing it first if it is about to expire"
        ),
    ),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Who the app is connected as, what the token was granted, and whether it lives.

    The account is the one this browser's session was issued for
    (:func:`session_spotify_account`), falling back to the newest stored row —
    the single-owner behaviour every other reader already has.  ``verify=1`` is
    the only path that spends a Spotify request; the default path is a database
    read plus, at most, one refresh.

    The answer is :meth:`ConnectionState.as_dict` — metadata only.  No token
    value can appear here: nothing in the state carries one, and this endpoint
    never reads ``access_token`` into a response.
    """
    settings = _settings_for(request)
    account_id = session_spotify_account(request, settings)
    spotify_connection.ensure_refresher(request.app)
    if verify:
        state = await spotify_connection.verify(
            db, account_id=account_id, settings=settings
        )
    else:
        state = await spotify_connection.refresh_if_needed(
            db, account_id=account_id, settings=settings
        )
    payload = state.as_dict()
    refresher = getattr(request.app.state, "spotify_connection_refresher", None)
    # The loop's own health, so the card can say "checking every 15 min, last
    # run 2 min ago" instead of implying a heartbeat it cannot see.
    payload["refresher"] = refresher.status() if refresher is not None else None
    return payload


@router.post("/disconnect", summary="Forget the active account's stored token")
async def spotify_disconnect(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Delete the active account's token row and report the resulting state.

    The *active* account only: a session that names an account deletes that
    account's rows; with no claim the newest row goes, which is the one every
    reader was using.  Other accounts' rows are untouched — disconnecting one
    Spotify login must not log the other one out.

    The app session is deliberately kept: it is the browser's login to *this*
    app, and a stored Spotify token is not what made it valid.  The next
    connection read therefore answers ``connected: false`` with the account
    named as absent, which is the truth.
    """
    settings = _settings_for(request)
    account_id = session_spotify_account(request, settings)
    row = await spotify_connection.active_token_row(db, account_id)
    removed = 0
    if row is not None:
        if row.spotify_user_id:
            result = await db.execute(
                select(SpotifyToken).where(
                    SpotifyToken.spotify_user_id == row.spotify_user_id
                )
            )
            for doomed in result.scalars().all():
                await db.delete(doomed)
                removed += 1
        else:
            await db.delete(row)
            removed = 1
        await db.commit()
    state = await spotify_connection.refresh_if_needed(db, settings=settings)
    payload = state.as_dict()
    payload["removed_rows"] = removed
    logger.info("Spotify disconnect removed %d stored token row(s)", removed)
    return payload


# ---------------------------------------------------------------------------
# GET /api/spotify/refresh
# ---------------------------------------------------------------------------


@router.get(
    "/refresh",
    operation_id="spotify_refresh_get",
    summary="Refresh the Spotify access token",
)
@router.post(
    "/refresh",
    operation_id="spotify_refresh_post",
    summary="Refresh the Spotify access token",
)
async def spotify_refresh(
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Refresh the stored access token using the saved refresh token.

    Fetches the most recent token record, calls Spotify's token endpoint with
    ``grant_type=refresh_token``, and updates the row in place.
    """
    stored = await _get_stored_token(db)
    if stored is None or not stored.refresh_token:
        raise HTTPException(
            status_code=401,
            detail="No refresh token available. "
            "Authenticate first via /api/spotify/login",
        )

    token_data = await _refresh_access_token(stored.refresh_token)

    stored.access_token = token_data.get("access_token", stored.access_token)
    stored.refresh_token = token_data.get("refresh_token", stored.refresh_token)
    stored.expires_at = _compute_expires_at(token_data.get("expires_in"))
    stored.token_type = token_data.get("token_type", stored.token_type)
    await db.flush()
    await db.commit()

    return {
        "status": "ok",
        "message": "Token refreshed",
        "fetched": 0,
        "inserted": 0,
        "expires_at": stored.expires_at.isoformat() if stored.expires_at else None,
    }


# ---------------------------------------------------------------------------
# GET /api/spotify/me
# ---------------------------------------------------------------------------


@router.get("/me", summary="Call Spotify /v1/me with the owner's token")
async def spotify_me(
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Fetch the current Spotify user profile via the Web API.

    Uses the token the deployed service uses — the Appwrite broker's, refreshed
    when it is expiring — and falls back to the stored PKCE row for local
    development.  Returns the raw JSON from ``/v1/me``, which carries the owner's
    ``display_name``, plus ``source``: the token path that answered.
    """
    owner = await _owner_token(db)
    if not owner.token:
        detail = "Not authenticated. Authenticate first via /api/spotify/login"
        if owner.error:
            detail = f"{detail} ({owner.error})"
        raise HTTPException(status_code=401, detail=detail)

    profile = _profile_or_502(await _fetch_spotify_profile(owner.token))
    profile["source"] = owner.source
    return profile


# ---------------------------------------------------------------------------
# POST /api/spotify/playlists/export & Auto-Sync endpoints
# ---------------------------------------------------------------------------


class ExportPlaylistRequest(BaseModel):
    name: str
    tracks: list[dict[str, str]]
    description: str = "Created by Spotify AI Analytics"
    is_public: bool = False


@router.post(
    "/playlists/export", summary="Export a curated playlist to Spotify account"
)
async def export_playlist_endpoint(
    req: ExportPlaylistRequest,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Export an AI-curated playlist directly to the user's connected Spotify account.

    The write is gated by the measured scopes (A-11): when the owner's token is
    *known* to lack ``playlist-modify-public`` / ``playlist-modify-private`` this
    refuses with the stated reason instead of attempting a write Spotify would
    reject — D-9's write affordances are hidden for the same reason.  When the
    scopes have not been measured (no broker configured, e.g. a local PKCE
    setup) the call proceeds as before: an absent measurement is not a refusal.
    """
    state = (await _scope_report(db)).capability("playlist_write")
    if state.measured and not state.enabled:
        raise HTTPException(
            status_code=403,
            detail=(
                f"Spotify write-back refused — {state.reason}. The local export "
                "path (/api/export) is unaffected."
            ),
        )

    # Convert async session for sync service call if needed or use run_sync
    def _export_sync(session):
        from spotify_ai.services.spotify_service import SpotifyService

        return SpotifyService.export_playlist(
            db=session,
            playlist_name=req.name,
            tracks=req.tracks,
            description=req.description,
            is_public=req.is_public,
        )

    res = await db.run_sync(_export_sync)
    return {
        "success": res.success,
        "playlist_id": res.playlist_id,
        "spotify_url": res.spotify_url,
        "playlist_name": res.playlist_name,
        "tracks_count": res.tracks_count,
        "resolved_uris_count": res.resolved_uris_count,
        "message": res.message,
        "errors": res.errors,
    }


async def _count_listening_history(db: AsyncSession) -> int:
    """``COUNT(*)`` of ``listening_history``; 0 when the database cannot answer."""
    try:
        result = await db.execute(select(func.count()).select_from(ListeningHistory))
        total = result.scalar()
    except Exception as exc:  # noqa: BLE001 — the status page must still render
        logger.warning("sync-status could not count listening_history (%s).", exc)
        return 0
    return total if isinstance(total, int) else 0


@router.get("/sync-status", summary="Get Spotify sync status")
@router.get("/playlists/sync-status", summary="Get scheduled auto-sync status")
async def get_playlist_sync_status(
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Return status of playlist auto-sync engine and token validity."""
    from spotify_ai.services.spotify_sync import SpotifySyncService

    token = await _get_stored_token(db)
    has_token = token is not None and bool(token.access_token)
    token_valid = has_token and not SpotifySyncService._is_token_expiring(
        token.expires_at
    )

    return {
        "status": "ok",
        "total_plays": await _count_listening_history(db),
        "auto_sync_enabled": True,
        "sync_frequency": "daily",
        "has_token": has_token,
        "token_valid": token_valid,
        "last_sync_at": datetime.now(timezone.utc).isoformat(),
        "target_playlist": "Spotify AI: Daily AI Vibe - Curated Discoveries",
    }


@router.post("/playlists/trigger-sync", summary="Trigger immediate playlist auto-sync")
async def trigger_playlist_sync(
    dry_run: bool = Query(
        False, description="Run in dry-run mode without pushing to Spotify"
    ),
    vibe_query: str = Query(
        "Daily AI Vibe - Curated Discoveries", description="Target vibe or memory theme"
    ),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Trigger immediate execution of the dynamic playlist auto-sync engine."""

    def _sync_exec(session):
        from spotify_ai.services.spotify_service import SpotifyService

        return SpotifyService.run_scheduled_auto_sync(
            db=session,
            dry_run=dry_run,
            vibe_query=vibe_query,
        )

    return await db.run_sync(_sync_exec)


# ---------------------------------------------------------------------------
# Root-level routes for auth.lunaclone.me (no /api/spotify prefix)
# ---------------------------------------------------------------------------


@root_router.get(CONNECTED_PATH, response_class=HTMLResponse, include_in_schema=False)
async def spotify_connected_page(request: Request) -> HTMLResponse:
    """The post-login confirmation page.

    Static on purpose: it renders from the template with no database read, and
    the numbers (account, product, expiry, granted/missing scopes) are filled in
    by the page's own ``/api/spotify/connection?verify=1`` call, which is the
    live proof.  A page that printed state it had not just read would be a page
    that could be wrong after a reload.
    """
    response = Jinja2Templates(directory=str(_TEMPLATES_DIR)).TemplateResponse(
        request, "spotify-connected.html", {}
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@root_router.get("/login", summary="Redirect to Spotify authorization (root)")
async def root_spotify_login(
    request: Request,
    next: str | None = Query(
        None, description="Same-site path to land on after a successful login"
    ),
    show_dialog: bool = Query(False, description="Force Spotify's consent screen"),
    db: AsyncSession = Depends(get_db),
) -> RedirectResponse:
    """Root-level login route — delegates to :func:`spotify_login`."""
    return await spotify_login(
        request=request, next=next, show_dialog=show_dialog, db=db
    )


@root_router.get("/callback", summary="Handle Spotify OAuth callback (root)")
async def root_spotify_callback(
    request: Request,
    code: str = Query(..., description="Authorization code from Spotify"),
    state: str = Query(..., description="State parameter for CSRF validation"),
    error: str | None = Query(None, description="Spotify error code"),
    db: AsyncSession = Depends(get_db),
) -> RedirectResponse:
    """Root-level callback route — delegates to :func:`spotify_callback`."""
    return await spotify_callback(request, code, state, error, db)
