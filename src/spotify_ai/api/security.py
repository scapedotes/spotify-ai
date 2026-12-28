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

import math
import time
from collections import OrderedDict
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
    "/api/hindsight/",  # memory.html & chat — Hindsight background synthesis & status
    "/api/mcp/",  # settings.html — runtime MCP server management
    "/api/learning/",  # settings.html & insights.html — directives, signal toggles, narrative
    "/api/quiz/",  # quiz.html — questions, submit, export
    "/api/compatibility/",  # compatibility.html — compare, blend
    "/api/cultural/",  # cultural.html — references, scrape-now
    "/api/visualizer/",  # visualizer.html — sample tracks
    "/api/enrich",  # dashboard.html — enrichment status/history/trigger
    "/api/export",  # explore.html — CSV export of the current view
    "/api/search",  # insights.html — the library header's one search field (E-9)
    "/api/spotify/playlists",  # recommend & player — playlist list, export, create, add tracks
    # S2 · the live player: player.js polls state, sends commands, fetches
    # the drawer's local audio features and the SDK token.  Page-owned, so a
    # proven same-origin browser call carries no key (a key would be in the HTML).
    "/api/spotify/player/",
    # v4 · one-tap and bulk Liked Songs writes from track rows/cards.
    "/api/spotify/like",
    "/api/spotify/saved",
)


#: Page actions that are not read-only, so they cannot live in
#: ``UI_READONLY_API_PATHS`` (which is GET/HEAD-only by construction).  They are
#: still our own UI's buttons: allowed for a proven same-origin browser call,
#: still key-protected for every other caller.
UI_ACTION_API_PATHS = (
    "/api/system/cache/flush",  # system_status.html — "Flush cache" button
    "/api/system/llm",  # chat.html — save provider/model/key (POST, DELETE)
    "/api/system/llm/test",  # chat.html — probe the chosen rail
    "/api/system/llm/key/clear",  # chat.html — forget a stored key
    # settings.html — "Re-consent on Spotify" is a GET that starts the OAuth
    # dance (302 to the broker/PKCE login).  It is our own button, it changes no
    # state by itself, and a key cannot be carried by a top-level navigation.
    "/api/spotify/connect",
    # settings.html — "Disconnect" forgets the active account's stored token.
    # POST, our own button, reversible by signing in again.
    "/api/spotify/disconnect",
    # memory.html — "Synthesize" pipeline button.
    "/api/hindsight/synthesize",
)


#: Endpoints a browser must be able to reach with no key at all.  The OAuth
#: dance starts with a top-level navigation (``Sec-Fetch-Site: none``, no
#: Referer) and finishes with a cross-site redirect back from Spotify, so
#: neither request can carry an API key and neither looks same-origin.  They are
#: protected by the PKCE ``state`` parameter instead, and the callback is what
#: *stores* the token — a 401 here means the login flow can never complete.
PUBLIC_API_PATHS = (
    "/api/spotify/connect",
    "/api/spotify/login",
    "/api/spotify/callback",
)


#: Endpoints a browser must reach without an API key, but which are **still
#: rate-limited** (unlike ``PUBLIC_API_PATHS``).  The login form is a plain
#: HTML form: it has no way to carry a key, and the password — attempt-limited
#: by the ``login`` category and logged — is what protects it.
UNKEYED_API_PATHS = (
    "/api/session/login",
    "/api/session/logout",
)


#: Read-only status endpoints the system-status page displays.  Only GET/HEAD
#: qualify, so the job triggers on the same prefix stay key-protected.
UI_READONLY_API_PATHS = (
    "/api/system/status",
    "/api/system/scheduler",
    "/api/system/learning",
    "/api/system/llm",  # chat.html — the provider registry + active choice
    "/api/system/llm/health",  # chat.html — rail reachability for the header tooltip
    # settings.html — the Spotify scope table reads who is connected and which
    # scopes the token carries.  Read-only by construction (GET), and it is the
    # page's own fetch: withholding it only makes the page lie about its state.
    "/api/spotify/me",
    "/api/spotify/capabilities",
    # settings.html — the connection card: who we are connected as, what the
    # token was granted, when it expires and whether /v1/me still proves it.
    # Metadata only; the token value is never in the answer.
    "/api/spotify/connection",
    # chat.html — available models across providers for model picker
    "/api/models",
    # base.html's "Connect Spotify" anchor, on every page.  A top-level
    # navigation is same-origin but cannot carry a key, so keying it made the
    # button answer 401 in the browser (live-verified 2026-09-30) while the
    # endpoint itself only 302s to the broker's login page — it stores nothing
    # and needs no key.  Cross-origin callers still get the key check.
    "/api/spotify/connect",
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
    forwarded_host = (
        (request.headers.get("x-forwarded-host") or "").split(",")[0].strip().lower()
    )
    allowed_hosts = {h for h in (host, forwarded_host) if h}
    if not allowed_hosts:
        return False
    for header in ("origin", "referer"):
        value = request.headers.get(header)
        if not value:
            continue
        netloc = urlparse(value).netloc.lower()
        if netloc and netloc in allowed_hosts:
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


#: Rate-limit categories.  A category — not a path — owns a budget: two paths
#: in one category share a bucket per client, two categories never do.
CATEGORY_ANALYTICS = "analytics"
CATEGORY_ENRICHMENT = "enrichment"
CATEGORY_CHAT = "chat"
CATEGORY_LOGIN = "login"


def _resolve_category(path: str) -> str:
    """Rate-limit category owning *path*'s budget."""
    if path.startswith("/api/session/login"):
        return CATEGORY_LOGIN
    if path.startswith(("/api/enrich", "/api/cultural")):
        return CATEGORY_ENRICHMENT
    if path.startswith("/api/chat"):
        return CATEGORY_CHAT
    return CATEGORY_ANALYTICS


def _limit_for_category(category: str, settings: Settings) -> int:
    """Tokens per minute for *category*."""
    if category == CATEGORY_LOGIN:
        return settings.rate_limit_login
    if category == CATEGORY_ENRICHMENT:
        return settings.rate_limit_enrichment
    if category == CATEGORY_CHAT:
        return settings.rate_limit_chat
    return settings.rate_limit_analytics


def _resolve_limit(path: str, settings: Settings) -> int:
    return _limit_for_category(_resolve_category(path), settings)


def _client_key(request: Request, trust_forwarded_headers: bool) -> str:
    """The address a request is charged to.

    ``request.client.host`` is the only honest answer when nothing in front of
    the app rewrites the connection, because ``X-Forwarded-For`` is
    caller-supplied: trusting it by default would let any caller mint a fresh
    budget per request.  Behind a platform that does terminate the connection
    (Cloud Run's front end, a reverse proxy) the peer address *is* the proxy, so
    every real client would collapse into one global bucket — there the
    forwarded address has to be used, and it is the leftmost entry, the one the
    platform prepends and appends its own hops after.
    """
    if trust_forwarded_headers:
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            first = forwarded.split(",")[0].strip()
            if first:
                return first
        real_ip = request.headers.get("x-real-ip", "").strip()
        if real_ip:
            return real_ip
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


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

    @property
    def retry_after(self) -> int:
        """Whole seconds until the next token — what ``Retry-After`` should say.

        A fixed 60 over-sleeps a client on a 30/minute budget and under-sleeps
        one on a 1/minute budget; either way it teaches the wrong pacing.
        """
        if self.tokens >= 1.0 or self.refill_rate <= 0:
            return 1
        return max(1, math.ceil((1.0 - self.tokens) / self.refill_rate))


class BucketStore:
    """Bounded LRU map of ``(category, client)`` to :class:`TokenBucket`.

    Unbounded per-client state is a memory-exhaustion vector by itself, and the
    caller chooses the key (its forwarded address, which in the cloud is always
    trusted).  LRU eviction keeps the hot clients and forfeits the dictionary of
    one-shot addresses.
    """

    def __init__(self, max_entries: int = 10_000) -> None:
        self._max_entries = max(1, max_entries)
        self._buckets: OrderedDict[tuple[str, str], TokenBucket] = OrderedDict()
        self.evictions = 0

    def get(self, key: tuple[str, str], limit: int) -> TokenBucket:
        """Bucket for *key*, created or retuned to *limit* tokens per minute."""
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = TokenBucket(capacity=limit, refill_rate=float(limit) / 60.0)
        elif bucket.capacity != limit:
            # Settings changed while running (tests, a config reload).  The key
            # is already per category, so retuning cannot cross categories.
            bucket.capacity = limit
            bucket.refill_rate = float(limit) / 60.0
        self._buckets[key] = bucket
        self._buckets.move_to_end(key)
        while len(self._buckets) > self._max_entries:
            self._buckets.popitem(last=False)
            self.evictions += 1
        return bucket

    def __len__(self) -> int:
        return len(self._buckets)

    def __contains__(self, key: tuple[str, str]) -> bool:
        return key in self._buckets


class AuthRateLimitMiddleware(BaseHTTPMiddleware):
    """Optional API key authentication + per-endpoint token-bucket rate limiting.

    If ``api_key`` is configured in settings, requests to ``/api/*`` must
    include ``X-API-Key`` or ``Authorization: Bearer *** — except same-origin
    browser calls to the page-owned UI surfaces, which carry no key by design.

    All ``/api/*`` requests are rate-limited per **(category, client)** using
    token buckets with category-specific limits (analytics, enrichment, chat):
    one client's chat budget never eats its analytics budget, and two clients
    never share a budget.  The client is the socket peer unless the platform is
    known to terminate the connection (Cloud Run, a reverse proxy), in which
    case the forwarded client address is used — see
    ``settings.rate_limit_trust_forwarded_headers``.  The bucket map is bounded
    (LRU), so distinct client addresses cannot grow it without limit.
    """

    def __init__(self, app: ASGIApp, settings: Settings | None = None) -> None:
        super().__init__(app)
        self._settings = settings or Settings()
        self._api_key = self._settings.api_key
        self._trust_forwarded_headers = (
            self._settings.rate_limit_trust_forwarded_headers
        )
        self._buckets = BucketStore(max_entries=self._settings.rate_limit_max_buckets)

    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        path = request.url.path

        if _is_excluded(path):
            return await call_next(request)

        # An unknown /api/* path is a 404, not a 401: the router's Not Found is
        # the truthful answer to "does this endpoint exist?", and demanding a
        # key for a path that has no handler only makes the API look locked
        # down while probes log 401s for things that never existed.
        from spotify_ai.api.http_compat import path_matches_any_route

        if not path_matches_any_route(request.scope):
            return await call_next(request)

        if path in PUBLIC_API_PATHS:
            return await call_next(request)

        page_request = _is_ui_path(path, request.method) and (
            _is_same_origin_browser(request)
            or getattr(request.state, "session_claims", None) is not None
        )
        if self._api_key and not page_request and path not in UNKEYED_API_PATHS:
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

        category = _resolve_category(path)
        limit = _limit_for_category(category, self._settings)
        client = _client_key(request, self._trust_forwarded_headers)
        bucket = self._buckets.get((category, client), limit)

        if not bucket.consume():
            return Response(
                content='{"detail":"Rate limit exceeded"}',
                status_code=429,
                media_type="application/json",
                headers={
                    "X-RateLimit-Limit": str(limit),
                    "X-RateLimit-Remaining": "0",
                    "X-RateLimit-Category": category,
                    "Retry-After": str(bucket.retry_after),
                },
            )

        response = await call_next(request)
        response.headers["X-RateLimit-Limit"] = str(limit)
        response.headers["X-RateLimit-Remaining"] = str(bucket.remaining)
        response.headers["X-RateLimit-Category"] = category
        return response

    @property
    def tracked_buckets(self) -> int:
        """Live ``(category, client)`` buckets — bounded by the settings cap."""
        return len(self._buckets)
