"""Single-owner session login — one long-lived, signed cookie.

Why this exists
---------------
KI-003: the deployed service had no human access path at all — an anonymous
request gets 403 (empty Cloud Run IAM policy), and nothing in this codebase
authenticated a browser: ``API_KEY`` only ever gated ``/api/*`` for non-browser
callers.  This module is the access path: a login page, a signed cookie, and a
middleware that closes the app behind it.

Design decisions, and what they buy
-----------------------------------
* **Stateless.**  The cookie is ``base64url(claims).hmac_sha256(signature)``.
  The server keeps no session table, so a session survives a deploy, an
  instance restart, scale-to-zero and a database failover — every request is
  verified from the cookie alone, on whichever instance answers it, with no
  database round-trip.  (That is also why a stale session still works when the
  database does not.)
* **Long, and rolled forward.**  ``SESSION_TTL_DAYS`` (default 90) from issue,
  re-issued on every authenticated request.  The requirement it answers is
  verbatim "a session that's long, without logging out".
* **Two ways to end a session.**  ``/api/session/logout`` clears the cookie in
  *this* browser.  A cookie already copied elsewhere cannot be recalled without
  server state, so "sign out everywhere" is a version bump:
  ``SESSION_TOKEN_VERSION`` travels in the signed payload and is compared on
  every request — raise it and every cookie ever issued stops verifying.
  Rotating ``SESSION_SECRET`` is the **nuclear option** and is worse than it
  looks: it invalidates all sessions *and* every in-flight login, and being the
  HMAC key it makes existing cookies undecodable as well as unverifiable.
  Prefer the version bump.
* **The gate is off until it is configured.**  With no ``SESSION_SECRET`` and
  ``SESSION_PASSWORD`` every request passes, exactly as before this module
  existed — the gate is opt-in per environment, so local dev and the test suite
  are unaffected.  **Both** variables are required to enable it, because
  ``SESSION_SECRET`` is a name other tools on this host already set (see
  :func:`session_gate_enabled`): a lone secret must not be able to slam the door
  on the owner's own local app.  A half-set pair logs a warning naming the
  missing variable, and ``A-8``'s startup validation is where a production
  environment should refuse to boot with one.

The login path is ``/signin``, not ``/login``: ``/login`` is already the root
Spotify OAuth redirect (``api/spotify_routes.py``) and the two must not collide.
"""

import base64
import binascii
import hashlib
import hmac
import json
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from jinja2 import Environment, FileSystemLoader
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.types import ASGIApp

from spotify_ai.api.security import _client_key as client_key
from spotify_ai.config.settings import Settings

log = logging.getLogger(__name__)

_TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "web" / "templates"

#: Environment built here rather than via ``Jinja2Templates(directory=...)``:
#: starlette's wrapper no longer forwards Environment options (same reason as
#: ``web/pages.py``), and this page needs no extensions at all.
_templates = Jinja2Templates(
    env=Environment(loader=FileSystemLoader(str(_TEMPLATES_DIR)), autoescape=True)
)

SESSION_COOKIE_NAME = "spotify_ai_session"

#: Paths that answer with no session at all.  ``/health`` is here because the
#: uptime check (``A-9``) must never need an interactive login, and ``/static/``
#: because the login page cannot render without its own stylesheet.
#: ``/sw.js`` is here because the service worker must be fetchable while the
#: owner's session is expired: a worker script request that comes back 302 to
#: the login form fails ``register()``, and the *old* worker then keeps serving
#: its old cached stylesheet forever — the browser cannot ask the server for a
#: new one without a session, which is exactly how the redesign shipped
#: half-styled to a phone while the desktop still looked right.  Asserted
#: **exactly** by ``tests/test_session_auth.py``: widening this set fails there,
#: and no data surface may ever be added to it.
SESSION_EXEMPT_PATHS = frozenset({"/health", "/sw.js", "/manifest.webmanifest"})
SESSION_EXEMPT_PREFIXES = ("/static/",)

#: The login machinery itself.  Not "exempt" in the sense above — these cannot
#: require a session, because they are how you get one — but they are the only
#: other paths a request without a session may reach, they expose no data, and
#: the test suite asserts that exact list.
LOGIN_PATH = "/signin"
LOGIN_API_PATH = "/api/session/login"
LOGOUT_API_PATH = "/api/session/logout"
SESSION_AUTH_PATHS = frozenset({LOGIN_PATH, LOGIN_API_PATH, LOGOUT_API_PATH})

#: The Spotify OAuth handshake, reachable with no session for the same reason
#: the password form is: it is *how* a browser gets one.  Kept separate from
#: :data:`SESSION_AUTH_PATHS` on purpose — that set is the owner-password
#: machinery and its exact contents are asserted by ``tests/test_session_auth``;
#: these three are the out-of-band login and expose no data (the callback needs a
#: single-use PKCE state this app minted, and its only side effect is the cookie
#: that :func:`issue_spotify_session` mints after Spotify has proved the account).
SESSION_PUBLIC_OAUTH_PATHS = frozenset(
    {"/api/spotify/login", "/api/spotify/callback", "/callback"}
)

_SECONDS_PER_DAY = 86_400


@dataclass(frozen=True)
class SessionClaims:
    """The verified payload of a session cookie.

    ``spotify_user_id`` is the one optional claim: a session minted by the
    Spotify login (``issue_spotify_session``) carries the Spotify account it was
    issued for, which is how the app decides which stored token row is *the*
    connection.  Password minted sessions carry ``None`` — the owner fallback
    must keep behaving exactly as it did before this field existed.
    """

    token_version: int
    issued_at: int
    expires_at: int
    spotify_user_id: str | None = None


def _b64encode(raw: bytes) -> str:
    """URL-safe base64 without padding (cookie-value friendly)."""
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64decode(text: str) -> bytes:
    """Inverse of :func:`_b64encode`; raises ``binascii.Error`` on bad input."""
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _signature(payload: str, secret: str) -> str:
    digest = hmac.new(secret.encode("utf-8"), payload.encode("ascii"), hashlib.sha256)
    return _b64encode(digest.digest())


def issue_session_token(
    secret: str,
    *,
    ttl_days: int,
    token_version: int,
    now: float | None = None,
    spotify_user_id: str | None = None,
) -> str:
    """Mint a signed session token — ``<payload>.<signature>``.

    ``now`` exists so tests can mint a token that is 89 days old without
    waiting 89 days.  ``spotify_user_id`` is omitted from the payload when it is
    ``None``, so a password-minted cookie is byte-for-byte what it always was
    (and an older cookie without the claim still verifies).
    """
    issued_at = int(time.time() if now is None else now)
    claims: dict[str, object] = {
        "v": token_version,
        "iat": issued_at,
        "exp": issued_at + ttl_days * _SECONDS_PER_DAY,
    }
    if spotify_user_id:
        claims["sid"] = spotify_user_id
    payload = _b64encode(
        json.dumps(claims, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    return f"{payload}.{_signature(payload, secret)}"


def verify_session_token(
    token: str,
    secret: str,
    *,
    token_version: int,
    now: float | None = None,
) -> SessionClaims | None:
    """Decode and validate *token*, or return ``None``.

    Four ways to fail, all deliberately quiet — the caller decides what an
    unauthenticated request means (a 401 for ``/api/*``, a login redirect for a
    page): the signature does not match the secret, the payload is not the JSON
    this module mints, the token version is not the configured one ("sign out
    everywhere"), or the token has expired.
    """
    if not secret or not token:
        return None
    payload, separator, signature = token.partition(".")
    if not separator or not payload or not signature:
        return None
    if not hmac.compare_digest(_signature(payload, secret), signature):
        return None
    try:
        raw = json.loads(_b64decode(payload))
    except ValueError, binascii.Error:
        return None
    if not isinstance(raw, dict):
        return None
    version = raw.get("v")
    issued_at = raw.get("iat")
    expires_at = raw.get("exp")
    if not isinstance(version, int):
        return None
    if not isinstance(issued_at, int) or not isinstance(expires_at, int):
        return None
    if version != token_version:
        return None
    age_limit = int(time.time() if now is None else now)
    if expires_at <= age_limit:
        return None
    subject = raw.get("sid")
    return SessionClaims(
        token_version=version,
        issued_at=issued_at,
        expires_at=expires_at,
        spotify_user_id=subject if isinstance(subject, str) and subject else None,
    )


def is_session_exempt(path: str) -> bool:
    """True when *path* answers without a session (uptime check, app assets)."""
    return path in SESSION_EXEMPT_PATHS or path.startswith(SESSION_EXEMPT_PREFIXES)


def sanitize_next(target: str) -> str:
    """A same-site path taken from an untrusted ``next`` value, else ``"/"``.

    ``//evil.example`` and ``https://evil.example`` are both rejected: the
    redirect must never leave this origin.
    """
    if target.startswith("/") and not target.startswith("//"):
        return target
    return "/"


def login_url(next_path: str) -> str:
    """The login page, carrying *next_path* so the owner lands where they aimed."""
    target = sanitize_next(next_path)
    if target == "/":
        return LOGIN_PATH
    return f"{LOGIN_PATH}?next={quote(target, safe='/')}"


def set_session_cookie(
    response: Response,
    secret: str,
    *,
    ttl_days: int,
    token_version: int,
    now: float | None = None,
    spotify_user_id: str | None = None,
) -> None:
    """Attach the session cookie — ``HttpOnly``, ``Secure``, ``SameSite=Lax``.

    ``secure=True`` unconditionally: every real environment terminates TLS
    (Cloud Run) and modern browsers treat ``http://localhost`` as a secure
    context.  There is deliberately no knob to turn it off.

    ``Max-Age`` and ``Expires`` are both sent and say the same thing: the first
    is what every current browser obeys, the second is the legacy form.  They
    are computed from one clock reading, so they can never disagree.
    """
    issued_at = time.time() if now is None else now
    response.set_cookie(
        SESSION_COOKIE_NAME,
        issue_session_token(
            secret,
            ttl_days=ttl_days,
            token_version=token_version,
            now=issued_at,
            spotify_user_id=spotify_user_id,
        ),
        max_age=ttl_days * _SECONDS_PER_DAY,
        expires=datetime.fromtimestamp(issued_at, UTC) + timedelta(days=ttl_days),
        httponly=True,
        secure=True,
        samesite="lax",
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    """Expire the session cookie in this browser."""
    response.delete_cookie(
        SESSION_COOKIE_NAME, path="/", httponly=True, secure=True, samesite="lax"
    )


def issue_spotify_session(
    response: Response,
    settings: Settings,
    *,
    spotify_user_id: str | None = None,
    now: float | None = None,
) -> bool:
    """Attach an app session after a *verified* Spotify login.

    This is the one seam between the Spotify OAuth flow and the session gate:
    the callback has already proved the account (a token it exchanged, a
    ``/v1/me`` it read), so the cookie is minted here with the same signing
    helper the password form uses — there is no second session format.

    ``spotify_user_id`` travels in the signed payload so later requests can name
    the account whose stored token is *the* connection (see
    :func:`session_spotify_account`).  It is the only thing this adds: the gate's
    semantics, the TTL, the cookie flags and the password path are untouched, and
    a deployment with no ``SESSION_SECRET``/``SESSION_PASSWORD`` gets no cookie
    at all (there is no gate to satisfy) — the login still stores the token.

    Returns ``True`` when a cookie was written.
    """
    if not session_gate_enabled(settings):
        return False
    set_session_cookie(
        response,
        settings.session_secret,
        ttl_days=settings.session_ttl_days,
        token_version=settings.session_token_version,
        now=now,
        spotify_user_id=spotify_user_id,
    )
    response.headers["Cache-Control"] = "no-store"
    return True


def session_spotify_account(request: Request, settings: Settings) -> str | None:
    """The Spotify account this browser's session was issued for, if any.

    ``None`` means the session (if any) did not come from a Spotify login — the
    owner-password cookie, an API-key caller or no session at all.  Callers must
    fall back to "the newest stored token", which is what every pre-existing
    reader does.
    """
    claims = active_claims(request, settings)
    return claims.spotify_user_id if claims is not None else None


def active_claims(request: Request, settings: Settings) -> SessionClaims | None:
    """Claims carried by the request's session cookie, or ``None``."""
    return verify_session_token(
        request.cookies.get(SESSION_COOKIE_NAME, ""),
        settings.session_secret,
        token_version=settings.session_token_version,
    )


def _configured_owner_secrets(settings: Settings) -> tuple[str, ...]:
    """Return all configured owner login credentials (password and/or PIN)."""
    creds: list[str] = []
    if settings.session_password:
        creds.append(settings.session_password)
    if settings.owner_access_pin:
        creds.append(settings.owner_access_pin)
    return tuple(creds)


def is_spotify_user_allowed(spotify_user_id: str | None, settings: Settings) -> bool:
    """Return True if *spotify_user_id* is allowed by ``OWNER_SPOTIFY_USER_ID``.

    When ``owner_spotify_user_id`` is unset, any Spotify account is permitted
    (preserving local dev and test behaviour).  When set, the authenticated
    Spotify profile must match (case-insensitively).
    """
    allowed = (settings.owner_spotify_user_id or "").strip().lower()
    if not allowed:
        return True
    actual = (spotify_user_id or "").strip().lower()
    return bool(actual) and hmac.compare_digest(actual, allowed)


def is_request_authenticated(request: Request, settings: Settings) -> bool:
    """Return True if *request* carries a valid session cookie or API key."""
    if active_claims(request, settings) is not None:
        return True
    api_key = settings.api_key
    if not api_key:
        return False
    provided = request.headers.get("x-api-key", "")
    if not provided:
        authorization = request.headers.get("authorization", "")
        if authorization.startswith("Bearer "):
            provided = authorization[len("Bearer ") :]
    return bool(provided) and hmac.compare_digest(provided, api_key)


def redact_internal_url(url: str, *, authenticated: bool) -> str:
    """Mask loopback gateway URLs (127.0.0.1 / localhost) for unauthenticated callers."""
    if authenticated or not url:
        return url
    lowered = url.lower()
    if "127.0.0.1" in lowered or "localhost" in lowered or "[::1]" in lowered:
        return "[local-gateway]"
    return url


def session_gate_enabled(settings: Settings) -> bool:
    """Whether the session gate is active: a signing secret **and** a password or PIN.

    Both halves are required on purpose.  ``SESSION_SECRET`` is a name other
    tools on this host already use (it is set in ``~/.config/ai/unified.env``),
    so a secret alone must never close the app: it would lock the owner out of
    their own local app with a credential that is not theirs.  A half-set pair
    therefore leaves the app exactly as open as it was before this feature, logs
    a warning naming the missing variable, and is the first thing ``A-8``'s
    startup validation should refuse to boot with in production.
    """
    return bool(settings.session_secret) and bool(_configured_owner_secrets(settings))


def gate_misconfiguration(settings: Settings) -> str | None:
    """A description of a half-configured gate, or ``None`` when it is fine."""
    has_cred = bool(_configured_owner_secrets(settings))
    if settings.session_secret and not has_cred:
        return (
            "SESSION_SECRET is set but SESSION_PASSWORD is not (nor OWNER_ACCESS_PIN) — "
            "the session gate stays OFF and every request is served as before. Set both."
        )
    if has_cred and not settings.session_secret:
        return (
            "SESSION_PASSWORD is set (or OWNER_ACCESS_PIN) but SESSION_SECRET is not — "
            "the session gate stays OFF and every request is served as before. Set both."
        )
    return None


class SessionAuthMiddleware(BaseHTTPMiddleware):
    """Close the app behind a valid session cookie.

    Registered in ``api/main.py`` *after* ``AuthRateLimitMiddleware``, which
    makes it the outermost layer: an unauthenticated request is turned away
    before it can consume a rate-limit budget or reach a route handler.

    A request is let through when any of these holds:

    * the gate is disabled (see :func:`session_gate_enabled`),
    * its path is exempt (:func:`is_session_exempt`) or is the login machinery,
    * its cookie verifies — and then its expiry is rolled forward, or
    * it carries a valid ``X-API-Key``/bearer token, whose behaviour is
      deliberately unchanged (scripts, smoke tests and the CLI keep working).

    Otherwise ``/api/*`` answers **401 and never data**, and every other path
    (a page) is redirected to the login form with ``next`` pointing back.
    """

    def __init__(self, app: ASGIApp, settings: Settings | None = None) -> None:
        super().__init__(app)
        self._settings = settings or Settings()
        self._enabled = session_gate_enabled(self._settings)
        self._api_key = self._settings.api_key
        misconfiguration = gate_misconfiguration(self._settings)
        if misconfiguration:
            log.warning("%s", misconfiguration)

    @property
    def enabled(self) -> bool:
        """Whether the gate is active — i.e. a signing secret is configured."""
        return self._enabled

    def _has_valid_key(self, request: Request) -> bool:
        """Whether the request carries the configured API key (unchanged path)."""
        if not self._api_key:
            return False
        provided = request.headers.get("x-api-key", "")
        if not provided:
            authorization = request.headers.get("authorization", "")
            if authorization.startswith("Bearer "):
                provided = authorization[len("Bearer ") :]
        return bool(provided) and hmac.compare_digest(provided, self._api_key)

    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        if not self._enabled:
            return await call_next(request)

        path = request.url.path
        if (
            is_session_exempt(path)
            or path in SESSION_AUTH_PATHS
            or path in SESSION_PUBLIC_OAUTH_PATHS
        ):
            return await call_next(request)

        claims = active_claims(request, self._settings)
        if claims is None and not self._has_valid_key(request):
            return self._refusal(request, path)
        if claims is not None:
            request.state.session_claims = claims

        response = await call_next(request)
        if claims is not None:
            # The rolling half of the TTL: every authenticated request re-mints
            # the cookie with a full lifetime, so a phone that opens the app
            # every few weeks never sees the login form again.  The account
            # claim rides along, otherwise the roll-forward would quietly
            # forget which Spotify account the session was issued for.
            set_session_cookie(
                response,
                self._settings.session_secret,
                ttl_days=self._settings.session_ttl_days,
                token_version=self._settings.session_token_version,
                spotify_user_id=claims.spotify_user_id,
            )
        return response

    def _refusal(self, request: Request, path: str) -> Response:
        """The response for a request that is neither signed in nor keyed."""
        if path.startswith("/api/") or path == "/mcp" or path.startswith("/mcp/"):
            return Response(
                content='{"detail":"Unauthorized"}',
                status_code=401,
                media_type="application/json",
                headers={"Cache-Control": "no-store"},
            )
        return RedirectResponse(
            url=login_url(path),
            status_code=302,
            headers={"Cache-Control": "no-store"},
        )


router = APIRouter(tags=["session"])


def get_session_settings(request: Request) -> Settings:
    """The settings the app was built with — the same ones the gate uses."""
    settings = getattr(request.app.state, "session_settings", None)
    return settings if settings is not None else Settings()


def _render_login(
    request: Request,
    next_path: str,
    *,
    error: str | None = None,
    status_code: int = 200,
    settings: Settings | None = None,
) -> HTMLResponse:
    """Render the sign-in page, Spotify-first.

    ``spotify`` is the *static* readiness of a Spotify login
    (:func:`spotify_connection.signin_readiness`) — configuration only, no
    database and no network, so the page renders even when both are down.  The
    live connection state is fetched by the page itself.
    """
    from spotify_ai.services.spotify_connection import signin_readiness

    response = _templates.TemplateResponse(
        request,
        "login.html",
        {
            "next": next_path,
            "error": error,
            "spotify": signin_readiness(settings or Settings()),
        },
        status_code=status_code,
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get(LOGIN_PATH, include_in_schema=False, response_class=HTMLResponse)
async def login_page(
    request: Request,
    settings: Settings = Depends(get_session_settings),
    next: str = "/",
) -> Response:
    """The login form — the only page served without a session."""
    target = sanitize_next(next)
    if active_claims(request, settings) is not None:
        # Already signed in: asking again would be noise.
        return RedirectResponse(target, status_code=303)
    return _render_login(request, target, settings=settings)


@router.post(LOGIN_API_PATH, include_in_schema=False)
async def session_login(
    request: Request,
    settings: Settings = Depends(get_session_settings),
    password: str = Form(""),
    next: str = Form("/"),
) -> Response:
    """Check the owner password and set the session cookie.

    Rate limiting is *not* reimplemented here: the ``login`` category in
    :mod:`spotify_ai.api.security` owns this path's budget, so attempts — right
    and wrong alike — are counted by the same machinery as every other surface.
    """
    target = sanitize_next(next)
    client = client_key(request, settings.rate_limit_trust_forwarded_headers)

    if not session_gate_enabled(settings):
        # No gate in this environment, so there is nothing to sign in to.  A
        # half-configured pair warns about itself in the middleware.
        return RedirectResponse("/", status_code=303)

    provided_bytes = password.encode("utf-8")
    matched = any(
        hmac.compare_digest(provided_bytes, secret.encode("utf-8"))
        for secret in _configured_owner_secrets(settings)
    )
    if not matched:
        # Logged: a run of these is the only visible signal that someone is
        # guessing, and the category budget is what stops the guess.
        log.warning("Login failed from %s", client)
        return _render_login(
            request,
            target,
            error="Wrong password.",
            status_code=401,
            settings=settings,
        )

    log.info("Login succeeded from %s", client)
    response = RedirectResponse(target, status_code=303)
    set_session_cookie(
        response,
        settings.session_secret,
        ttl_days=settings.session_ttl_days,
        token_version=settings.session_token_version,
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post(LOGOUT_API_PATH, include_in_schema=False)
async def session_logout() -> Response:
    """Clear the cookie in this browser and return to the login form.

    Cookies already copied elsewhere keep verifying until their expiry — that
    is what ``SESSION_TOKEN_VERSION`` is for (see the module docstring).
    """
    response = RedirectResponse(LOGIN_PATH, status_code=303)
    clear_session_cookie(response)
    response.headers["Cache-Control"] = "no-store"
    return response
