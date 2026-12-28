"""FastAPI application factory for the Spotify AI Analytics API.

Usage::

    # Run with uvicorn
    uvicorn spotify_ai.api.main:create_app --factory --reload

    # Or mount in an existing ASGI app
    app.mount("/analytics", create_app())
"""

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from starlette.datastructures import Headers, MutableHeaders
from starlette.middleware.gzip import GZipMiddleware
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from spotify_ai.api.security import AuthRateLimitMiddleware
from spotify_ai.api.session import SessionAuthMiddleware
from spotify_ai.api.session import router as session_router
from spotify_ai.ai.routes import router as chat_router
from spotify_ai.api.analytics_routes import router as analytics_router
from spotify_ai.api.compatibility_routes import router as compatibility_router
from spotify_ai.api.cultural_routes import router as cultural_router

from spotify_ai.api.enrich_routes import router as enrich_router
from spotify_ai.api.gdpr_routes import router as gdpr_router
from spotify_ai.api.insight_routes import router as insight_router
from spotify_ai.api.llm_routes import models_router, router as llm_router
from spotify_ai.api.quiz_routes import router as quiz_router
from spotify_ai.api.player_api import router as player_api_router
from spotify_ai.api.recommend_routes import router as recommend_router


from spotify_ai.api.spotify_routes import root_router as spotify_root_router
from spotify_ai.api.mcp_routes import router as mcp_router
from spotify_ai.api.spotify_routes import router as spotify_router
from spotify_ai.api.system_routes import router as system_router
from spotify_ai.api.taste_routes import router as taste_router
from spotify_ai.api.ui_routes import router as ui_router
from spotify_ai.api.learning_routes import router as learning_router
from spotify_ai.api.visualizer_routes import router as visualizer_router

from spotify_ai.db.session import async_engine
from spotify_ai.web.ingest_health_routes import router as ingest_health_router
from spotify_ai.web.lyrics_routes import router as lyrics_router
from spotify_ai.web.pages import router as pages_router
from spotify_ai.web.player_routes import router as player_router
from spotify_ai.web.routes import router as web_router
from spotify_ai.web.setlist_routes import router as setlist_router


#: How long the database probe may take before the app gives up on it and starts
#: degraded (J-4, KI-022).  A wedged pool answers neither "yes" nor "no", and
#: uvicorn does not bind its socket until the lifespan yields — so without a bound
#: a hanging connection means the app never serves at all.
STARTUP_DB_PROBE_TIMEOUT = 10.0

#: Responses smaller than this are not worth the CPU of compressing.
GZIP_MINIMUM_SIZE = 500

#: Paths whose responses are (or may be) ``text/event-stream``.  Compressing a
#: stream buffers it, so the chat tokens would arrive in one lump at the end.
_NEVER_COMPRESS_PATHS = ("/api/chat/stream", "/api/chat/query")

#: ``/static/*`` is fingerprint-free but changes only on deploy; an hour keeps
#: repeat page loads off the network without pinning a stale asset for long.
STATIC_CACHE_CONTROL = "public, max-age=3600"


class SSESafeGZipMiddleware:
    """Starlette's gzip, with a bypass so server-sent events are never buffered.

    ``GZipMiddleware`` already leaves a ``text/event-stream`` *response* alone;
    this wrapper additionally skips the chat endpoints by path and any request
    that asks for an event stream, so a stream is passed through untouched even
    if a handler forgets to set its content type before the first byte.
    """

    def __init__(self, app: ASGIApp, minimum_size: int = GZIP_MINIMUM_SIZE) -> None:
        self.app = app
        self._gzip = GZipMiddleware(app, minimum_size=minimum_size)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        accept = Headers(scope=scope).get("accept", "")
        if path.startswith(_NEVER_COMPRESS_PATHS) or "text/event-stream" in accept:
            await self.app(scope, receive, send)
            return
        await self._gzip(scope, receive, send)


class StaticCacheControlMiddleware:
    """Add ``Cache-Control: public, max-age=3600`` to ``/static/*`` responses.

    An explicit ``Cache-Control`` set by the handler is never overridden, and
    only successful (200/304) answers are cached — an error page must not be.
    """

    def __init__(self, app: ASGIApp, value: str = STATIC_CACHE_CONTROL) -> None:
        self.app = app
        self._value = value

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope.get("path", "").startswith("/static/"):
            await self.app(scope, receive, send)
            return

        async def send_with_cache(message: Message) -> None:
            if message["type"] == "http.response.start" and message["status"] in (
                200,
                304,
            ):
                headers = MutableHeaders(scope=message)
                if "cache-control" not in headers:
                    headers["Cache-Control"] = self._value
            await send(message)

        await self.app(scope, receive, send_with_cache)


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Application lifespan — database engine lifecycle + AI services."""
    import logging

    logger = logging.getLogger(__name__)

    # Startup: verify database connectivity — non-fatal, app runs in degraded mode if DB is down.
    app.state.db_available = False
    try:
        # Drop the pool before probing.  This lifespan runs on a fresh event loop
        # for every app the process builds (tests build many), while the engine is
        # module-level: a pooled connection opened in a previous loop raises
        # "attached to a different loop" when it is reused, and the app would come
        # up degraded — rendering the degraded banner on every page — for a
        # database that is perfectly reachable.  Disposing first makes the probe
        # open this loop's own connection.  In production the pool is empty at
        # boot, so this is a no-op.
        #
        # **Bounded** (J-4, KI-022).  This probe used to have no timeout, and a
        # wedged pool — the documented failure mode where a connection is neither
        # accepted nor refused — left it waiting forever: uvicorn binds its socket
        # only after the lifespan yields, so the app never served, and a restart
        # looked like a hang rather than a degraded start.  Measured on this host:
        # a second instance sat in startup for nine minutes without binding while
        # its sibling was mid-ingest.  A timeout turns that into the degraded mode
        # the rest of this function already implements.
        await async_engine.dispose()
        async with asyncio.timeout(STARTUP_DB_PROBE_TIMEOUT):
            async with async_engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        app.state.db_available = True
        logger.info("Database connection verified.")
    except TimeoutError:
        logger.warning(
            "Database did not answer within %ss at startup — running in degraded "
            "mode (a wedged connection is not the same as an absent one).",
            STARTUP_DB_PROBE_TIMEOUT,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Database unreachable at startup (%s) — running in degraded mode.", exc
        )

    # Restore a persisted Spotify QUOTA_EXCEEDED pause.  The in-memory breaker
    # dies with the process, so without this a restart during a multi-hour
    # Retry-After window lets playlist creation start a live POST, create an
    # empty orphan playlist, and hit the exhausted bucket again.
    if app.state.db_available:
        try:
            from spotify_ai.db.models import SyncState
            from spotify_ai.db.session import async_session_factory
            from spotify_ai.services.spotify_rate_limit import mark_quota_blocked

            async with async_session_factory() as db:
                quota_row = await db.get(SyncState, "spotify_quota")
            raw_until = (
                (quota_row.details or {}).get("quota_blocked_until")
                if quota_row is not None and isinstance(quota_row.details, dict)
                else None
            )
            if isinstance(raw_until, str) and raw_until:
                until = datetime.fromisoformat(raw_until.replace("Z", "+00:00"))
                if until.tzinfo is None:
                    until = until.replace(tzinfo=UTC)
                remaining = (until - datetime.now(UTC)).total_seconds()
                if remaining > 0:
                    block_s = mark_quota_blocked(remaining)
                    logger.info(
                        "Spotify quota pause restored from sync_state — %.0fs remaining (until %s).",
                        block_s,
                        until.isoformat(),
                    )
        except Exception as exc:  # noqa: BLE001 — degraded startup keeps working
            logger.warning("Could not restore persisted Spotify quota pause (%s).", exc)

    # Create shared AI chat services (LLM client, router, memory, etc.).
    try:
        from spotify_ai.ai.routes import create_chat_services

        app.state.chat_services = create_chat_services()
    except Exception as exc:  # noqa: BLE001
        logger.warning("AI services unavailable (%s) — chat features disabled.", exc)
        app.state.chat_services = None

    # P5.2 · Runtime MCP registry shared by ChatAgent and /api/mcp CRUD.
    try:
        from spotify_ai.ai.mcp_client import RuntimeMCPRegistry
        from spotify_ai.services import mcp_store

        app.state.mcp_registry = RuntimeMCPRegistry.from_env()
        if not os.environ.get("PYTEST_CURRENT_TEST"):
            try:
                from spotify_ai.db.session import async_session_factory

                async with async_session_factory() as mcp_session:
                    await mcp_store.load_into_registry(
                        mcp_session, app.state.mcp_registry
                    )
            except Exception as exc:  # noqa: BLE001
                logger.debug("Persisted MCP servers not loaded at startup: %s", exc)
        cs_mcp = getattr(app.state, "chat_services", None)
        router_mcp = getattr(cs_mcp, "router", None) if cs_mcp is not None else None
        agent_mcp = (
            getattr(router_mcp, "_agent", None) if router_mcp is not None else None
        )
        if agent_mcp is not None:
            agent_mcp.mcp_registry = app.state.mcp_registry
    except Exception as exc:  # noqa: BLE001
        logger.warning("Runtime MCP registry failed to initialize (%s).", exc)
        app.state.mcp_registry = None

    # Start background enrichment scheduler (disabled by default).
    try:
        from spotify_ai.services.background_scheduler import BackgroundScheduler

        app.state.scheduler = BackgroundScheduler()
        await app.state.scheduler.start()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Background scheduler failed to start (%s).", exc)
        app.state.scheduler = None

    # Start the continuous learning loop (ingest / enrich / taste / snapshots).
    try:
        from spotify_ai.services.learning_scheduler import LearningScheduler

        app.state.learning_scheduler = LearningScheduler()
        await app.state.learning_scheduler.start()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Learning scheduler failed to start (%s).", exc)
        app.state.learning_scheduler = None

    # Attach centralized adaptive Spotify playback poller & live scrobbler (P2).
    try:
        from spotify_ai.services.playback_poller import (
            build_live_poller,
            poller_enabled_by_env,
        )

        app.state.playback_poller = build_live_poller()
        if poller_enabled_by_env():
            await app.state.playback_poller.start()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Adaptive playback poller failed to initialize (%s).", exc)
        app.state.playback_poller = None

    # P3.3 · 15-minute native Liked Songs diff poller (disabled under pytest).
    try:
        from spotify_ai.services.liked_sync import LikedDiffPoller

        app.state.liked_poller = LikedDiffPoller()
        if not os.environ.get("PYTEST_CURRENT_TEST") and os.environ.get(
            "LIKED_SYNC_ENABLED", "true"
        ).lower() not in ("0", "false", "no"):
            await app.state.liked_poller.start()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Liked diff poller failed to initialize (%s).", exc)
        app.state.liked_poller = None

    # A-11: what the owner's Spotify token actually grants, read once at startup
    # from the broker (the path the deployed service uses) with a small budget.
    # Every scope-dependent affordance is hidden unless its scope is *measured*
    # granted, so a broker that is slow, unreachable or not yet re-consented
    # degrades to the hidden state the templates already ship — never to a
    # control that would fail on use.  services/spotify_scopes.py owns the set.
    try:
        from spotify_ai.config.settings import Settings as _ScopeSettings
        from spotify_ai.services import spotify_scopes

        _scope_settings = getattr(app.state, "session_settings", None) or (
            _ScopeSettings()
        )
        report = spotify_scopes.broker_scope_report(
            _scope_settings, timeout=spotify_scopes.READ_TIMEOUT
        )
        app.state.spotify_scope_report = report.as_dict()
        app.state.queue_playback_enabled = report.grants("transport")
        logger.info(
            "Spotify scopes: %d of %d required granted (source=%s, measured=%s).",
            len(report.granted),
            len(spotify_scopes.REQUIRED_SCOPES),
            report.source,
            report.measured,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Spotify scope check failed (%s) — scope-dependent affordances stay hidden.",
            exc,
        )
        app.state.spotify_scope_report = None
        app.state.queue_playback_enabled = False

    yield

    # Shutdown: stop schedulers, then dispose of the connection pool.
    playback_poller = getattr(app.state, "playback_poller", None)
    if playback_poller is not None:
        await playback_poller.stop()
    liked_poller = getattr(app.state, "liked_poller", None)
    if liked_poller is not None:
        await liked_poller.stop()
    learning_scheduler = getattr(app.state, "learning_scheduler", None)
    if learning_scheduler is not None:
        await learning_scheduler.stop()
    if app.state.scheduler is not None:
        await app.state.scheduler.stop()
    await async_engine.dispose()


def create_app() -> FastAPI:
    """Build and return a configured FastAPI application instance.

    Features
    --------
    * Title / version set in OpenAPI metadata.
    * CORS middleware (permissive for development; lock down in production).
    * ``/api/*`` routes from :mod:`spotify_ai.api.analytics_routes`.
    * ``GET /health`` — minimal liveness check.
    """
    app = FastAPI(
        title="Spotify AI Analytics",
        description="REST API for Spotify listening analytics — top artists, "
        "tracks, genre distributions, hourly patterns, daily trends, "
        "and platform breakdowns.",
        version="0.1.0",
        lifespan=_lifespan,
        docs_url="/docs",
        redoc_url="/redoc",
    )

    # ── CORS (development defaults) ──────────────────────────────────────
    # NOTE: allow_credentials=False is required when allow_origins=["*"];
    # browsers reject credentialed requests with wildcard origins per CORS spec.
    # For production, set CORS_ORIGINS env var and set allow_credentials=True.
    _raw_cors = os.getenv("CORS_ORIGINS")
    if _raw_cors:
        _cors_origins = [
            origin.strip().rstrip("/")
            for origin in _raw_cors.split(",")
            if origin.strip()
        ]
    else:
        _cors_origins = ["*"]
    _allow_creds = os.getenv("CORS_ORIGINS") is not None
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins,
        allow_credentials=_allow_creds,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # ── API Security (auth + rate limiting) ─────────────────────────────
    from spotify_ai.config.settings import (
        Settings as _Settings,
        apply_dotenv_precedence,
    )

    if not os.environ.get("PYTEST_CURRENT_TEST"):
        apply_dotenv_precedence()

    _settings = _Settings()
    # A-8: a production (or explicitly strict) environment must refuse to boot
    # when a rail, an endpoint, the data anchor, the storage provider or the
    # database config is broken — naming the variable, before any route exists
    # to render the fault as an answer.  A no-op in development and in tests.
    from spotify_ai.config.validation import validate_startup_config

    validate_startup_config(_settings)
    # The login/logout routes read the same Settings instance the middleware
    # was built with, so one environment is described in one place.
    app.state.session_settings = _settings
    app.add_middleware(AuthRateLimitMiddleware, settings=_settings)
    # Added after the API-key middleware so it is the outermost layer: a
    # request with no session is turned away before it can spend a rate-limit
    # budget or reach a route.  Sessions are the human access path (A-1);
    # with SESSION_SECRET unset this is a pass-through.  See api/session.py.
    app.add_middleware(SessionAuthMiddleware, settings=_settings)
    # HEAD on GET routes (FastAPI builds GET-only routes → 405 for HEAD):
    # converted to GET here, inside the observability layer (so the log keeps
    # the real method) but outside the session/auth gate (so both see GET).
    from spotify_ai.api.http_compat import HeadAsGetMiddleware

    app.add_middleware(HeadAsGetMiddleware)

    # I-5: one place where an error becomes an answer.  Correlation ids are
    # minted (or honoured from the caller) for every request, stamped on the
    # response and written next to the traceback; ConfigError, validation
    # failures and everything unforeseen render as typed, user-safe bodies.
    # Added last so it is the outermost layer and sees every response, including
    # the ones the exception handlers produce.
    from spotify_ai.api.errors import (
        add_correlation_middleware,
        install_correlation_logging,
        register_error_handlers,
    )

    install_correlation_logging()
    register_error_handlers(app)
    add_correlation_middleware(app)

    @app.middleware("http")
    async def _security_headers_middleware(request: Request, call_next) -> Response:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault(
            "Referrer-Policy", "strict-origin-when-cross-origin"
        )
        proto = (
            request.headers.get("x-forwarded-proto") or request.url.scheme or ""
        ).lower()
        if proto == "https":
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
            )
        return response

    # I-13: structured logs, a scrapeable /metrics and a per-request trace.
    # Logging is configured before the app serves anything (LOG_FORMAT=json
    # selects JSON lines; the text default is left exactly as it was), and the
    # observability middleware is added *after* the correlation layer so it is
    # the outermost one — it counts every request, including the ones the
    # session gate turns away, and reads the correlation id off the response
    # header I-5 stamps rather than minting a second one of its own.
    from spotify_ai.observability import (
        add_request_observability,
        configure_structured_logging,
    )
    from spotify_ai.observability.routes import router as observability_router

    configure_structured_logging()
    add_request_observability(app)

    # Outermost: compress anything >= 500 bytes for gzip-capable clients (never
    # an SSE stream) and let browsers cache /static/* for an hour.
    app.add_middleware(StaticCacheControlMiddleware)
    app.add_middleware(SSESafeGZipMiddleware)

    # ── Static files ──────────────────────────────────────────────────────
    _static_dir = Path(__file__).resolve().parent.parent / "web" / "static"
    if _static_dir.is_dir():
        app.mount("/static", StaticFiles(directory=str(_static_dir)), name="static")

    # ── KI-025 · the service worker, served from the root ────────────────
    # A worker's scope defaults to the directory its script is fetched from, so
    # the mount above could only ever give it "/static/" — and every path that
    # matters (network-first HTML, the cached fallback, the offline notice) is
    # a *navigation* outside that scope, so it stayed dormant in production.
    # The same file, served at the root, declares scope "/" and the navigation
    # paths are live.  Service-Worker-Allowed states that scope explicitly
    # rather than leaving it to be inferred from the URL; Cache-Control
    # no-cache is what makes a version bump ship: the browser revalidates
    # sw.js on every visit instead of trusting a cached copy, and a changed
    # body (CACHE_VERSION) installs the new worker, whose activate retires the
    # older cache.  No route is added to web/pages.py for this.
    _sw_file = _static_dir / "sw.js"
    if _sw_file.is_file():

        @app.api_route("/sw.js", methods=["GET", "HEAD"], include_in_schema=False)
        async def service_worker() -> Response:
            """The service worker, at the root so its scope covers navigation.

            Serving the same file from the URL root gives the worker the
            scope ``/`` — the whole origin — without widening its cache policy:
            it still stores allow-listed ``/static/`` assets only, never HTML
            and never ``/api/``.  It is a plain static file, not a rendered
            page: no template, no session, nothing user-specific.

            HEAD is answered as well as GET (L1): update checks and probes
            (``curl -sI /sw.js``, a deploy smoke check) ask for the headers
            without the body, and a 405 there reads as "no worker" to anything
            that trusts the status code.
            """
            return Response(
                content=_sw_file.read_text(encoding="utf-8"),
                media_type="text/javascript",
                headers={
                    "Service-Worker-Allowed": "/",
                    "Cache-Control": "no-cache",
                },
            )

    _manifest_file = _static_dir / "manifest.webmanifest"
    if _manifest_file.is_file():

        @app.api_route(
            "/manifest.webmanifest", methods=["GET", "HEAD"], include_in_schema=False
        )
        async def web_manifest() -> Response:
            """Serve the PWA manifest at the origin root as well as /static/."""
            return Response(
                content=_manifest_file.read_text(encoding="utf-8"),
                media_type="application/manifest+json",
                headers={"Cache-Control": "no-cache"},
            )

    # ── Routers ──────────────────────────────────────────────────────────
    app.include_router(analytics_router)
    app.include_router(chat_router)
    app.include_router(compatibility_router)
    app.include_router(cultural_router)

    app.include_router(enrich_router)
    app.include_router(gdpr_router)
    app.include_router(insight_router)
    app.include_router(quiz_router)
    app.include_router(recommend_router)

    app.include_router(web_router)
    # Server-rendered pages (Jinja2 + HTMX) — mounted before the root-level
    # Spotify OAuth routes so the dashboard owns "/".
    app.include_router(pages_router)
    # G-3 · the Setlist Creator's own router — kept out of ``pages_router``
    # because ``tests/test_tab_nav.py`` asserts that router's page list against
    # the shell's tab mapping, and a one-off tool is neither a tab nor one of
    # E-1's five discovery cards.
    app.include_router(setlist_router)
    app.include_router(ingest_health_router)
    # F-4: the lyrics pane — GET /track/<id>/lyrics (and its fragment and its two
    # actions).  Its own module, like the ingest-health surfaces above.
    app.include_router(lyrics_router)
    # F-3: the now-playing strip — GET /dashboard/now-playing (the fragment the
    # dashboard polls) and POST /dashboard/now-playing/<control>.  Its own
    # module: it owns the strip and the transport, and ``pages.py`` knows only
    # the card.
    app.include_router(player_router)
    # S2: the live player as JSON — GET /api/spotify/player/{state,devices,token,
    # features}, POST /api/spotify/player/command.  Same gate and client as the
    # strip's own routes, which it imports rather than copies.
    app.include_router(player_api_router)
    app.include_router(session_router)
    app.include_router(spotify_router)
    app.include_router(spotify_root_router)
    # I-13: GET /metrics (Prometheus text), GET /api/system/traces and
    # GET /api/system/trace/{correlation_id} — the observability router.
    app.include_router(observability_router)
    app.include_router(system_router)
    # Runtime provider/model selection for the chat surface — the UI persists a
    # choice (and an API key) here instead of a redeploy changing the rail.
    app.include_router(models_router)
    app.include_router(llm_router)
    app.include_router(taste_router)
    app.include_router(ui_router)
    app.include_router(learning_router)
    app.include_router(mcp_router)
    app.include_router(visualizer_router)

    # ── robots.txt ───────────────────────────────────────────────────────
    # A private listening-history app: crawlers get a 200 and a disallow rule
    # instead of a 404 that reads as a broken deploy in every SEO probe.
    @app.get("/robots.txt", include_in_schema=False)
    async def robots_txt() -> Response:
        return Response(content="User-agent: *\nDisallow: /\n", media_type="text/plain")

    # ── Health check ─────────────────────────────────────────────────────
    @app.get("/health", include_in_schema=False)
    async def health(request: Request) -> Response:
        """Liveness probe — reports db_available and ai_available fields."""
        import json

        db_ok = getattr(request.app.state, "db_available", False)
        ai_ok = (
            request.app.state.chat_services is not None
            if hasattr(request.app.state, "chat_services")
            else False
        )
        status_code = 200 if db_ok and ai_ok else 503
        return Response(
            content=json.dumps(
                {
                    "status": "ok" if status_code == 200 else "degraded",
                    "db_available": db_ok,
                    "ai_available": ai_ok,
                }
            ),
            media_type="application/json",
            status_code=status_code,
        )

    return app
