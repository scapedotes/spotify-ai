"""API security middleware — optional API key auth + token-bucket rate limiting.

Usage
-----
Added to the FastAPI app in ``main.py`` via ``app.add_middleware()``.
Excluded paths: ``/health``, ``/static/*``, ``/docs``, ``/redoc``,
``/openapi.json``, and all web frontend routes (no prefix).

The pages themselves are rendered server-side and need no key, but the browser
JavaScript they ship calls ``/api/*``.  Those calls cannot carry a key (the key
never reaches the browser), so a *proven same-origin page request* to the
read-and-write surfaces the UI owns skips the key check: the browser's own
``Sec-Fetch-Site: same-origin`` (which page JavaScript cannot forge) or a
matching ``Origin``/``Referer`` host.  Every other ``/api/*`` caller — curl,
scripts, other origins — still needs the key.
"""

import time
from collections import defaultdict
from urllib.parse import urlparse

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.types import ASGIApp

from spotify_ai.config.settings import Settings

EXCLUDED_PATHS = {
    "/health",
    "/docs",
    "/redoc",
    "/openapi.json",
}


#: Same-origin page surfaces — served to the browser by our own templates.
#: Every entry names the page whose JavaScript calls it.  A surface that is
#: missing here is invisible to the UI: the page's own fetch gets a 401 and the
#: feature looks broken (that is how ``/chat`` shipped dead — see
#: ``tests/test_api_security.py::TestEveryPageCallIsAllowed``, which scans the
#: templates and fails when a page starts calling an endpoint that is not here).
UI_API_PREFIXES = (
    "/api/ui/",  # recommend, oembed — shared UI helpers
    "/api/chat/",  # chat.js + recommend.html — NL→SQL query, recommend, history
    "/api/recommend/",  # recommend.html — picks and the feedback loop
    "/api/taste/",  # recommend.html, insights.html — taste profile
    "/api/feedback/",  # recommend.html — thumbs up/down
    "/api/insights/",  # insights.html — mood journey, sessions, vibe search
    "/api/memory",  # memory.html — RAG memory browser
    "/api/quiz/",  # quiz.html — questions, submit, export
    "/api/compatibility/",  # compatibility.html — compare, blend
    "/api/cultural/",  # cultural.html — references, scrape-now
    "/api/visualizer/",  # visualizer.html — sample tracks
    "/api/enrich",  # dashboard.html — enrichment status/history/trigger
    "/api/export",  # explore.html — CSV export of the current view
    "/api/spotify/playlists/",  # recommend.html — playlist export and sync
)


#: Page actions that are not read-only, so they cannot live in
#: ``UI_READONLY_API_PATHS`` (which is GET/HEAD-only by construction).  They are
#: still our own UI's buttons: allowed for a proven same-origin browser call,
#: still key-protected for every other caller.
UI_ACTION_API_PATHS = (
    "/api/system/cache/flush",  # system_status.html — "Flush cache" button
)


#: Endpoints a browser must be able to reach with no key at all.  The OAuth
#: dance starts with a top-level navigation (``Sec-Fetch-Site: none``, no
#: Referer) and finishes with a cross-site redirect back from Spotify, so
#: neither request can carry an API key and neither looks same-origin.  They are
#: protected by the PKCE ``state`` parameter instead, and the callback is what
#: *stores* the token — a 401 here means the login flow can never complete.
PUBLIC_API_PATHS = (
    "/api/spotify/login",
    "/api/spotify/callback",
)


#: Read-only status endpoints the system-status page displays.  Only GET/HEAD
#: qualify, so the job triggers on the same prefix stay key-protected.
UI_READONLY_API_PATHS = (
    "/api/system/status",
    "/api/system/scheduler",
    "/api/system/learning",
)


def _is_ui_path(path: str, method: str = "GET") -> bool:
    """True when *path* belongs to a surface our own pages call."""
    if path.startswith(UI_API_PREFIXES):
        return True
    if path in UI_ACTION_API_PATHS:
        return True
    return method.upper() in {"GET", "HEAD"} and path in UI_READONLY_API_PATHS


def is_page_surface(path: str, method: str = "GET") -> bool:
    """Public form of :func:`_is_ui_path` — used by the page-call guard test."""
    return _is_ui_path(path, method)


def _is_same_origin_browser(request: Request) -> bool:
    """True when the request provably came from a page of our own origin.

    ``Sec-Fetch-Site`` is set by the browser and is a forbidden header for page
    JavaScript, so it cannot be spoofed by a script; the ``Origin``/``Referer``
    host comparison is the fallback for older browsers.  A non-browser client
    sends neither header, so it never qualifies.
    """
    site = (request.headers.get("sec-fetch-site") or "").lower()
    if site in {"same-origin", "same-site"}:
        return True
    host = (request.headers.get("host") or "").lower()
    if not host:
        return False
    for header in ("origin", "referer"):
        value = request.headers.get(header)
        if not value:
            continue
        netloc = urlparse(value).netloc.lower()
        if netloc and netloc == host:
            return True
    return False


def _is_excluded(path: str) -> bool:
    if path in EXCLUDED_PATHS:
        return True
    if path.startswith("/static/"):
        return True
    if not path.startswith("/api/"):
        return True
    return False


def _resolve_limit(path: str, settings: Settings) -> int:
    if path.startswith(("/api/enrich", "/api/cultural")):
        return settings.rate_limit_enrichment
    if path.startswith("/api/chat"):
        return settings.rate_limit_chat
    return settings.rate_limit_analytics


class TokenBucket:
    """Per-key token bucket for rate limiting."""

    def __init__(self, capacity: int, refill_rate: float) -> None:
        self.capacity = capacity
        self.refill_rate = refill_rate
        self.tokens = float(capacity)
        self.last_refill = time.monotonic()

    def consume(self) -> bool:
        now = time.monotonic()
        elapsed = now - self.last_refill
        self.tokens = min(self.capacity, self.tokens + elapsed * self.refill_rate)
        self.last_refill = now
        if self.tokens >= 1.0:
            self.tokens -= 1.0
            return True
        return False

    @property
    def remaining(self) -> int:
        return int(self.tokens)


class AuthRateLimitMiddleware(BaseHTTPMiddleware):
    """Optional API key authentication + per-endpoint token-bucket rate limiting.

    If ``api_key`` is configured in settings, requests to ``/api/*`` must
    include ``X-API-Key`` or ``Authorization: Bearer *** — except same-origin
    browser calls to the page-owned UI surfaces, which carry no key by design.

    All ``/api/*`` requests are rate-limited per IP using token buckets
    with category-specific limits (analytics, enrichment, chat).
    """

    def __init__(self, app: ASGIApp, settings: Settings | None = None) -> None:
        super().__init__(app)
        self._settings = settings or Settings()
        self._api_key = self._settings.api_key
        self._buckets: defaultdict[str, TokenBucket] = defaultdict(
            lambda: TokenBucket(capacity=60, refill_rate=1.0)
        )

    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        path = request.url.path

        if _is_excluded(path):
            return await call_next(request)

        if path in PUBLIC_API_PATHS:
            return await call_next(request)

        page_request = _is_ui_path(path, request.method) and _is_same_origin_browser(
            request
        )
        if self._api_key and not page_request:
            auth_header = request.headers.get("Authorization", "")
            api_key_header = request.headers.get("X-API-Key", "")
            provided = ""
            if api_key_header:
                provided = api_key_header
            elif auth_header.startswith("Bearer "):
                provided = auth_header[len("Bearer ") :]
            if provided != self._api_key:
                return Response(
                    content='{"detail":"Unauthorized"}',
                    status_code=401,
                    media_type="application/json",
                    headers={"WWW-Authenticate": "Bearer"},
                )

        limit = _resolve_limit(path, self._settings)
        client_ip = request.client.host if request.client else "unknown"
        bucket = self._buckets[client_ip]
        if bucket.capacity != limit:
            bucket.capacity = limit
            bucket.refill_rate = float(limit) / 60.0

        if not bucket.consume():
            return Response(
                content='{"detail":"Rate limit exceeded"}',
                status_code=429,
                media_type="application/json",
                headers={
                    "X-RateLimit-Limit": str(limit),
                    "X-RateLimit-Remaining": "0",
                    "Retry-After": "60",
                },
            )

        response = await call_next(request)
        response.headers["X-RateLimit-Limit"] = str(limit)
        response.headers["X-RateLimit-Remaining"] = str(bucket.remaining)
        return response
