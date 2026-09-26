"""API security middleware — optional API key auth + token-bucket rate limiting.

Usage
-----
Added to the FastAPI app in ``main.py`` via ``app.add_middleware()``.
Excluded paths: ``/health``, ``/static/*``, ``/docs``, ``/redoc``,
``/openapi.json``, and all web frontend routes (no prefix).
"""

import time
from collections import defaultdict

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
    include ``X-API-Key`` or ``Authorization: Bearer <key>``.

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

        if self._api_key:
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
