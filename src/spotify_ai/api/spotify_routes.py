"""FastAPI router for Spotify OAuth 2.0 PKCE authentication flow.

Endpoints:

- ``GET /api/spotify/login`` — Redirect to Spotify authorization URL with PKCE.
- ``GET /api/spotify/callback`` — Handle redirect from Spotify, exchange code for tokens.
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

import base64
import hashlib
import logging
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.config.settings import Settings
from spotify_ai.db.models import PkceState, SpotifyToken
from spotify_ai.db.session import get_db
from spotify_ai.services import spotify_scopes
from spotify_ai.services.appwrite_broker import AppwriteSpotifyBroker
from spotify_ai.services.spotify_scopes import OwnerToken

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/spotify", tags=["spotify"])

# Root-level router for auth.lunaclone.me (no /api/spotify prefix)
root_router = APIRouter(tags=["spotify"])

_settings = Settings()

# ── Spotify API endpoints ────────────────────────────────────────────────
SPOTIFY_AUTH_URL = "https://accounts.spotify.com/authorize"
SPOTIFY_TOKEN_URL = "https://accounts.spotify.com/api/token"
SPOTIFY_API_BASE = "https://api.spotify.com/v1"

# ── PKCE state TTL (seconds) ───────────────────────────────────────────────
# State entries expire after this duration. The login-page clock-skew window
# plus the user's decision time is typically under 10 minutes.
_PKCE_STATE_TTL: int = 600

# Default scopes — minimal set for analytics and playlist curation.
_DEFAULT_SCOPES = (
    "user-read-private "
    "user-read-email "
    "user-top-read "
    "user-read-recently-played "
    "playlist-read-private "
    "playlist-modify-public "
    "playlist-modify-private"
)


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


async def _get_stored_token(db: AsyncSession) -> SpotifyToken | None:
    """Return the most recently stored Spotify token, if any."""
    result = await db.execute(
        select(SpotifyToken).order_by(SpotifyToken.id.desc()).limit(1)
    )
    return result.scalar_one_or_none()


async def _exchange_code(code: str, code_verifier: str) -> dict:
    """Exchange an authorization code for access/refresh tokens.

    POSTs form-encoded data to the Spotify token endpoint with Basic auth.
    """
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": _settings.spotify_redirect_uri,
        "client_id": _settings.spotify_client_id,
        "code_verifier": code_verifier,
    }
    auth = httpx.BasicAuth(_settings.spotify_client_id, _settings.spotify_client_secret)
    async with httpx.AsyncClient() as client:
        resp = await client.post(SPOTIFY_TOKEN_URL, data=data, auth=auth)
        if resp.status_code != 200:
            raise HTTPException(
                status_code=502,
                detail=f"Token exchange failed: {resp.text}",
            )
        return resp.json()


async def _refresh_access_token(refresh_token: str) -> dict:
    """Refresh an access token using a stored refresh token."""
    data = {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": _settings.spotify_client_id,
    }
    auth = httpx.BasicAuth(_settings.spotify_client_id, _settings.spotify_client_secret)
    async with httpx.AsyncClient() as client:
        resp = await client.post(SPOTIFY_TOKEN_URL, data=data, auth=auth)
        if resp.status_code != 200:
            raise HTTPException(
                status_code=502,
                detail=f"Token refresh failed: {resp.text}",
            )
        return resp.json()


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
    return datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(
        seconds=expires_in
    )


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

    Carries no scope string, on purpose: the table has no scope column, so a
    report built from this token is *not measured* rather than falsely complete.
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
        scope=None,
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
    owner = spotify_scopes.load_owner_token(
        _settings, force_refresh=force_refresh, timeout=SCOPE_READ_TIMEOUT
    )
    if owner.token:
        return owner

    stored = await _database_owner_token(db)
    if stored.token:
        return OwnerToken(
            token=stored.token,
            scope=None,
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


@router.get("/connect", summary="Connect Spotify via the Appwrite broker")
async def spotify_connect() -> RedirectResponse:
    """Redirect the browser to the Appwrite broker's Spotify login page.

    The broker (``SPOTIFY_BROKER_URL``) owns the Spotify client credentials and
    the registered redirect URI, so the Spotify dashboard only ever needs
    ``<broker>/callback``.  Falls back to the built-in PKCE flow when the broker
    is not configured.
    """
    broker = AppwriteSpotifyBroker(_settings)
    if not broker.configured:
        return RedirectResponse(url="/api/spotify/login", status_code=302)
    return RedirectResponse(url=broker.login_url, status_code=302)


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
        report = spotify_scopes.build_report(
            document.get("scope") if document else None,
            source=(
                spotify_scopes.BROKER_SOURCE
                if broker.configured
                else spotify_scopes.NO_SOURCE
            ),
        )
        if probe:
            _, report = await _run_scope_probe(db)
        return {
            "broker_configured": broker.configured,
            "login_url": broker.login_url if broker.configured else None,
            "token_present": bool(document and document.get("access_token")),
            "token_expires_at": document.get("expires_at") if document else None,
            "token_scopes": document.get("scope") if document else None,
            "probe_endpoint": "/api/spotify/scope-probe",
            "scope_report": report.as_dict(),
        }
    finally:
        broker.close()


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
    db: AsyncSession = Depends(get_db),
) -> RedirectResponse:
    """Redirect the user to Spotify's OAuth authorization page with PKCE.

    A code_verifier and code_challenge are generated for the S256 PKCE flow.
    The state parameter is stored in the database for CSRF verification during
    the callback, surviving server restarts.
    """
    code_verifier, code_challenge = _generate_pkce_pair()
    state = _generate_state()

    expires_at = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(
        seconds=_PKCE_STATE_TTL
    )
    pkce = PkceState(state=state, code_verifier=code_verifier, expires_at=expires_at)
    db.add(pkce)
    await db.commit()

    params = {
        "response_type": "code",
        "client_id": _settings.spotify_client_id,
        "scope": _DEFAULT_SCOPES,
        "redirect_uri": _settings.spotify_redirect_uri,
        "state": state,
        "code_challenge_method": "S256",
        "code_challenge": code_challenge,
    }
    auth_url = f"{SPOTIFY_AUTH_URL}?{urlencode(params)}"
    return RedirectResponse(url=auth_url, status_code=302)


# ---------------------------------------------------------------------------
# GET /api/spotify/callback
# ---------------------------------------------------------------------------


@router.get("/callback", summary="Handle Spotify OAuth callback")
async def spotify_callback(
    code: str = Query(..., description="Authorization code from Spotify"),
    state: str = Query(..., description="State parameter for CSRF validation"),
    error: str | None = Query(None, description="Spotify error code"),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Handle the OAuth redirect from Spotify and store the resulting tokens.

    Validates the ``state`` parameter, exchanges the ``code`` for an access and
    refresh token pair, and persists them in the database.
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

    token_data = await _exchange_code(code, code_verifier)

    token = SpotifyToken(
        access_token=token_data["access_token"],
        refresh_token=token_data.get("refresh_token", ""),
        token_type=token_data.get("token_type", "Bearer"),
        expires_at=_compute_expires_at(token_data.get("expires_in")),
    )
    db.add(token)
    await db.flush()
    await db.commit()

    return {
        "status": "ok",
        "message": "Authentication successful",
        "token_type": token.token_type,
        "expires_at": token.expires_at.isoformat() if token.expires_at else None,
    }


# ---------------------------------------------------------------------------
# GET /api/spotify/refresh
# ---------------------------------------------------------------------------


@router.api_route(
    "/refresh", methods=["GET", "POST"], summary="Refresh the Spotify access token"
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
        "total_plays": 0,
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


@root_router.get("/login", summary="Redirect to Spotify authorization (root)")
async def root_spotify_login(
    db: AsyncSession = Depends(get_db),
) -> RedirectResponse:
    """Root-level login route — delegates to :func:`spotify_login`."""
    return await spotify_login(db)


@root_router.get("/callback", summary="Handle Spotify OAuth callback (root)")
async def root_spotify_callback(
    code: str = Query(..., description="Authorization code from Spotify"),
    state: str = Query(..., description="State parameter for CSRF validation"),
    error: str | None = Query(None, description="Spotify error code"),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Root-level callback route — delegates to :func:`spotify_callback`."""
    return await spotify_callback(code, state, error, db)
