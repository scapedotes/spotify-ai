"""HTTP method compatibility: HEAD on every GET route.

FastAPI builds Starlette routes from ``@router.get`` without adding the implicit
``HEAD`` the HTTP spec expects of every ``GET`` resource.  A ``HEAD /`` (link
preview, uptime probe, ``curl -I``) therefore answered **405 Method Not
Allowed** — which reads as "this page does not exist" to anything that trusts
the status code, and shows up as a 405 in the access log for a page that is
live.

:class:`HeadAsGetMiddleware` turns a ``HEAD`` request into the ``GET`` the
router already knows, and drops the body on the way out while keeping the
headers (``Content-Length``, ``Content-Type``) intact — exactly what a HEAD
response is.  It is pure ASGI so it costs nothing on the normal path and does
not disturb the body-free framing of streaming responses.
"""

from __future__ import annotations

from starlette.routing import Match
from starlette.types import ASGIApp, Message, Receive, Scope, Send


class HeadAsGetMiddleware:
    """Answer ``HEAD`` on routes that only declare ``GET``."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("method") != "HEAD":
            await self.app(scope, receive, send)
            return

        rewritten: Scope = dict(scope)
        rewritten["method"] = "GET"

        async def send_headers_only(message: Message) -> None:
            if message["type"] == "http.response.body":
                message = {**message, "body": b""}
            await send(message)

        await self.app(rewritten, receive, send_headers_only)


def path_matches_any_route(scope: Scope) -> bool:
    """True when some route on the app can serve *scope*'s path and method.

    Used by the auth middleware so an unknown ``/api/...`` path answers 404
    (the router's Not Found) instead of 401 — a caller holding no key has not
    proved anything about a resource that does not exist, and the correct
    answer to "is there an endpoint here?" is "no".
    """
    router = scope.get("app")
    routes = getattr(getattr(router, "router", None), "routes", None)
    if not routes:
        return True
    for route in routes:
        try:
            match, _ = route.matches(scope)
        except Exception:  # pragma: no cover - defensive: malformed route
            continue
        if match in (Match.FULL, Match.PARTIAL):
            return True
    return False
