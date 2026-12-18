"""Track A · HTTP speed and Spotify rate-limit behaviour.

Covers the four pieces of the backend speed pass:

* gzip compression that is **SSE-safe** — a stream is never buffered;
* ``Cache-Control: public, max-age=3600`` on ``/static/*`` without overriding an
  explicit header;
* the in-process Spotify ``429`` circuit breaker on ``/api/spotify/player/state``
  (HTTP 200 with an honest ``rate_limited`` body instead of a 502 per poll);
* ``/api/spotify/sync-status`` reporting the real ``listening_history`` count.

Nothing here touches the network, a real database or a real Spotify account.
"""

import asyncio
import gzip
import json
from collections.abc import AsyncIterator, Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.testclient import TestClient

from spotify_ai.api import main as api_main
from spotify_ai.api import player_api, spotify_routes
from spotify_ai.api.main import (
    GZIP_MINIMUM_SIZE,
    STATIC_CACHE_CONTROL,
    SSESafeGZipMiddleware,
    StaticCacheControlMiddleware,
    create_app,
)
from spotify_ai.db.session import get_db
from spotify_ai.services import spotify_rate_limit
from spotify_ai.web.player_routes import (
    get_playback_access,
    get_playback_client,
)
from tests.test_player_api import READ_SCOPES, WRITE_SCOPE, access_for
from tests.test_playback_service import FakeDevice

BIG_BODY = "spotify " * 400  # 3200 bytes, well over the 500 byte floor
SMALL_BODY = "tiny"
GZIP = {"Accept-Encoding": "gzip"}
STATE_URL = "/api/spotify/player/state"


# ---------------------------------------------------------------------------
# gzip
# ---------------------------------------------------------------------------


def _gzip_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(SSESafeGZipMiddleware)

    @app.get("/big")
    async def big() -> PlainTextResponse:
        return PlainTextResponse(BIG_BODY)

    @app.get("/small")
    async def small() -> PlainTextResponse:
        return PlainTextResponse(SMALL_BODY)

    @app.get("/big.json")
    async def big_json() -> JSONResponse:
        return JSONResponse({"rows": ["spotify"] * 400})

    async def _events() -> AsyncIterator[str]:
        for index in range(5):
            yield f"data: chunk-{index} {'x' * 200}\n\n"

    @app.get("/events")
    async def events() -> StreamingResponse:
        return StreamingResponse(_events(), media_type="text/event-stream")

    @app.get("/api/chat/stream")
    async def chat_stream_get() -> StreamingResponse:
        return StreamingResponse(_events(), media_type="text/plain")

    @app.post("/api/chat/stream")
    async def chat_stream_post() -> StreamingResponse:
        return StreamingResponse(_events(), media_type="text/plain")

    @app.post("/api/chat/query")
    async def chat_query() -> PlainTextResponse:
        return PlainTextResponse(BIG_BODY)

    return app


class TestGzipMiddleware:
    def test_large_response_is_compressed_for_gzip_clients(self) -> None:
        response = TestClient(_gzip_app()).get("/big", headers=GZIP)
        assert response.status_code == 200
        assert response.headers["content-encoding"] == "gzip"
        assert "accept-encoding" in response.headers["vary"].lower()
        assert response.text == BIG_BODY  # httpx transparently decoded it
        assert int(response.headers["content-length"]) < len(BIG_BODY)

    def test_compressed_bytes_are_valid_gzip(self) -> None:
        with TestClient(_gzip_app()).stream("GET", "/big", headers=GZIP) as stream:
            payload = b"".join(stream.iter_raw())
        assert gzip.decompress(payload).decode() == BIG_BODY

    def test_json_is_compressed(self) -> None:
        response = TestClient(_gzip_app()).get("/big.json", headers=GZIP)
        assert response.headers["content-encoding"] == "gzip"
        assert response.json() == {"rows": ["spotify"] * 400}

    def test_small_response_is_left_alone(self) -> None:
        assert len(SMALL_BODY) < GZIP_MINIMUM_SIZE
        response = TestClient(_gzip_app()).get("/small", headers=GZIP)
        assert "content-encoding" not in response.headers
        assert response.text == SMALL_BODY

    def test_minimum_size_is_500_bytes(self) -> None:
        assert GZIP_MINIMUM_SIZE == 500

    def test_client_without_gzip_gets_identity(self) -> None:
        response = TestClient(_gzip_app()).get(
            "/big", headers={"Accept-Encoding": "identity"}
        )
        assert "content-encoding" not in response.headers
        assert response.text == BIG_BODY

    def test_event_stream_content_type_is_never_compressed(self) -> None:
        response = TestClient(_gzip_app()).get("/events", headers=GZIP)
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert "content-encoding" not in response.headers
        assert response.text.count("data: chunk-") == 5

    def test_event_stream_accept_header_is_never_compressed(self) -> None:
        response = TestClient(_gzip_app()).get(
            "/big", headers={**GZIP, "Accept": "text/event-stream"}
        )
        assert "content-encoding" not in response.headers

    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("get", "/api/chat/stream"),
            ("post", "/api/chat/stream"),
            ("post", "/api/chat/query"),
        ],
    )
    def test_chat_endpoints_are_never_compressed(self, method: str, path: str) -> None:
        response = getattr(TestClient(_gzip_app()), method)(path, headers=GZIP)
        assert response.status_code == 200
        assert "content-encoding" not in response.headers

    def test_event_stream_chunks_are_not_buffered(self) -> None:
        """Each SSE chunk reaches the client as its own body message."""
        app = _gzip_app()
        sent: list[dict[str, Any]] = []

        requested = asyncio.Event()
        never = asyncio.Event()

        async def receive() -> dict[str, Any]:
            if not requested.is_set():
                requested.set()
                return {"type": "http.request", "body": b"", "more_body": False}
            await never.wait()  # the client stays connected until the stream ends
            return {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            sent.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/events",
            "raw_path": b"/events",
            "query_string": b"",
            "headers": [(b"accept-encoding", b"gzip")],
            "server": ("testserver", 80),
            "client": ("testclient", 5000),
        }
        asyncio.run(app(scope, receive, send))
        bodies = [m for m in sent if m["type"] == "http.response.body" and m["body"]]
        assert len(bodies) == 5
        assert all(b"data: chunk-" in m["body"] for m in bodies)


# ---------------------------------------------------------------------------
# /static cache headers
# ---------------------------------------------------------------------------


def _static_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(StaticCacheControlMiddleware)

    @app.get("/static/app.css")
    async def asset() -> PlainTextResponse:
        return PlainTextResponse("body{}", media_type="text/css")

    @app.get("/static/explicit.js")
    async def explicit() -> PlainTextResponse:
        return PlainTextResponse(
            "x", media_type="text/javascript", headers={"Cache-Control": "no-store"}
        )

    @app.get("/static/missing-asset")
    async def broken() -> PlainTextResponse:
        return PlainTextResponse("nope", status_code=404)

    @app.get("/sw.js")
    async def service_worker() -> PlainTextResponse:
        return PlainTextResponse(
            "sw", media_type="text/javascript", headers={"Cache-Control": "no-cache"}
        )

    @app.get("/page")
    async def page() -> PlainTextResponse:
        return PlainTextResponse("page")

    return app


class TestStaticCacheHeaders:
    def test_static_assets_get_one_hour_public_cache(self) -> None:
        response = TestClient(_static_app()).get("/static/app.css")
        assert response.headers["cache-control"] == "public, max-age=3600"
        assert STATIC_CACHE_CONTROL == "public, max-age=3600"

    def test_explicit_cache_control_is_not_overridden(self) -> None:
        response = TestClient(_static_app()).get("/static/explicit.js")
        assert response.headers["cache-control"] == "no-store"

    def test_service_worker_keeps_no_cache(self) -> None:
        response = TestClient(_static_app()).get("/sw.js")
        assert response.headers["cache-control"] == "no-cache"

    def test_non_static_paths_are_untouched(self) -> None:
        response = TestClient(_static_app()).get("/page")
        assert "cache-control" not in response.headers

    def test_error_responses_are_not_cached(self) -> None:
        response = TestClient(_static_app()).get("/static/missing-asset")
        assert response.status_code == 404
        assert "cache-control" not in response.headers


class TestCreateAppWiring:
    def test_create_app_installs_both_middlewares(self) -> None:
        installed = {m.cls for m in create_app().user_middleware}
        assert SSESafeGZipMiddleware in installed
        assert StaticCacheControlMiddleware in installed

    def test_real_static_mount_is_cacheable_and_sw_is_not(self) -> None:
        client = TestClient(create_app())
        sw = client.get("/sw.js")
        if sw.status_code == 200:
            assert sw.headers["cache-control"] == "no-cache"
        asset = client.get("/static/css/design-tokens.css", headers=GZIP)
        if asset.status_code == 200:
            assert asset.headers["cache-control"] == "public, max-age=3600"

    def test_module_exposes_the_middleware_classes(self) -> None:
        assert api_main.SSESafeGZipMiddleware is SSESafeGZipMiddleware


# ---------------------------------------------------------------------------
# Spotify 429 circuit breaker
# ---------------------------------------------------------------------------


@pytest.fixture
def player_app(monkeypatch: pytest.MonkeyPatch) -> Iterator[FastAPI]:
    monkeypatch.setattr(spotify_rate_limit, "_quota_blocked_until", 0.0)
    monkeypatch.setattr(spotify_rate_limit, "_write_quota_blocked_until", 0.0)
    app = FastAPI()
    app.include_router(player_api.router)
    yield app
    app.dependency_overrides.clear()


def _player_client(app: FastAPI, fake: FakeDevice) -> TestClient:
    app.dependency_overrides[get_playback_access] = lambda: access_for(
        *READ_SCOPES, WRITE_SCOPE
    )
    app.dependency_overrides[get_playback_client] = fake.client
    return TestClient(app)


def _state_reads(fake: FakeDevice) -> int:
    return len([r for r in fake.requests if r[0] == "GET"])


class TestSpotify429CircuitBreaker:
    def test_429_answers_200_with_an_honest_rate_limited_body(
        self, player_app: FastAPI
    ) -> None:
        fake = FakeDevice()
        fake.read_status = 429
        response = _player_client(player_app, fake).get(STATE_URL)
        assert response.status_code == 200
        body = response.json()
        assert body["connected"] is True
        assert body["playing"] is False
        assert body["available"] is False
        assert body["is_playing"] is False
        assert body["reason"] == "rate_limited"
        assert isinstance(body["retry_after_seconds"], int)
        assert 1 <= body["retry_after_seconds"] <= 120
        assert body["track"] is None

    def test_cooldown_skips_spotify_on_subsequent_polls(
        self, player_app: FastAPI
    ) -> None:
        fake = FakeDevice()
        fake.read_status = 429
        client = _player_client(player_app, fake)
        first = client.get(STATE_URL)
        reads_after_first = _state_reads(fake)
        assert reads_after_first >= 1
        for _ in range(3):
            again = client.get(STATE_URL, headers={"If-None-Match": ""})
            assert again.status_code == 200
            assert again.json()["reason"] == "rate_limited"
        assert _state_reads(fake) == reads_after_first
        assert first.json()["reason"] == "rate_limited"

    def test_fresh_bypass_still_respects_the_cooldown(
        self, player_app: FastAPI
    ) -> None:
        fake = FakeDevice()
        fake.read_status = 429
        client = _player_client(player_app, fake)
        client.get(STATE_URL)
        reads = _state_reads(fake)
        response = client.get(STATE_URL, params={"fresh": "1"})
        assert response.status_code == 200
        assert response.json()["reason"] == "rate_limited"
        assert _state_reads(fake) == reads

    def test_retry_after_counts_down_and_is_capped(
        self, player_app: FastAPI, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake = FakeDevice()
        fake.read_status = 429
        monkeypatch.setattr(
            spotify_rate_limit, "is_quota_blocked", lambda scope="read": 86400.0
        )
        response = _player_client(player_app, fake).get(STATE_URL)
        assert response.status_code == 200
        assert response.json()["retry_after_seconds"] == 120

    def test_cooldown_expires_and_spotify_is_probed_again(
        self, player_app: FastAPI, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake = FakeDevice()
        fake.read_status = 429
        clock = {"now": 1000.0}
        monkeypatch.setattr(player_api._time, "monotonic", lambda: clock["now"])
        client = _player_client(player_app, fake)
        client.get(STATE_URL)
        reads = _state_reads(fake)
        clock["now"] += player_api._RATE_LIMIT_MAX_COOLDOWN_S + 1
        client.get(STATE_URL)
        assert _state_reads(fake) > reads

    def test_a_healthy_read_is_unaffected(self, player_app: FastAPI) -> None:
        response = _player_client(player_app, FakeDevice()).get(STATE_URL)
        assert response.status_code == 200
        assert response.json().get("reason") != "rate_limited"

    def test_a_server_error_is_still_a_502(self, player_app: FastAPI) -> None:
        fake = FakeDevice()
        fake.read_status = 500
        response = _player_client(player_app, fake).get(STATE_URL)
        assert response.status_code == 502
        assert response.json()["reason"] == "read_failed"

    def test_breaker_is_per_app_not_global(self, player_app: FastAPI) -> None:
        fake = FakeDevice()
        fake.read_status = 429
        _player_client(player_app, fake).get(STATE_URL)
        other = FastAPI()
        other.include_router(player_api.router)
        healthy = _player_client(other, FakeDevice()).get(STATE_URL)
        assert healthy.json().get("reason") != "rate_limited"

    @pytest.mark.parametrize(
        ("error", "expected"),
        [
            ("HTTP 429 Retry-After: 45", 45.0),
            ("429 too many requests, retry_after=7", 7.0),
            ("429 too many requests", player_api._RATE_LIMIT_DEFAULT_COOLDOWN_S),
            (None, player_api._RATE_LIMIT_DEFAULT_COOLDOWN_S),
        ],
    )
    def test_retry_after_hint_parsing(self, error: object, expected: float) -> None:
        assert player_api._retry_after_hint(error) == expected

    def test_rate_limited_payload_keeps_the_state_schema(self) -> None:
        payload = player_api._rate_limited_payload(30)
        for key in (
            "available",
            "is_playing",
            "progress_ms",
            "duration_ms",
            "device",
            "devices",
            "track",
            "controls",
            "read_at",
            "detail",
            "error",
        ):
            assert key in payload
        assert payload["retry_after_seconds"] == 30
        assert json.dumps(payload)


# ---------------------------------------------------------------------------
# /api/spotify/sync-status
# ---------------------------------------------------------------------------


class _CountingDb:
    """Answers the token lookup (no token) and the ``COUNT(*)``."""

    def __init__(self, total: int | None, *, fail_count: bool = False) -> None:
        self.total = total
        self.fail_count = fail_count
        self.statements: list[str] = []

    async def execute(self, statement: Any) -> Any:
        sql = str(statement).lower()
        self.statements.append(sql)
        if "count(" in sql:
            if self.fail_count:
                raise RuntimeError("database unavailable")
            return SimpleNamespace(scalar=lambda: self.total)
        return SimpleNamespace(
            scalar_one_or_none=lambda: None,
            scalars=lambda: SimpleNamespace(first=lambda: None),
        )


def _sync_status(db: _CountingDb) -> dict[str, Any]:
    app = FastAPI()
    app.include_router(spotify_routes.router)

    async def _override() -> AsyncIterator[Any]:
        yield db

    app.dependency_overrides[get_db] = _override
    response = TestClient(app).get("/api/spotify/sync-status")
    assert response.status_code == 200, response.text
    return response.json()


class TestSyncStatusTotalPlays:
    def test_total_plays_is_the_listening_history_count(self) -> None:
        db = _CountingDb(total=12345)
        data = _sync_status(db)
        assert data["total_plays"] == 12345
        assert data["status"] == "ok"
        assert any(
            "count(" in sql and "listening_history" in sql for sql in db.statements
        )

    def test_empty_history_is_zero(self) -> None:
        assert _sync_status(_CountingDb(total=0))["total_plays"] == 0

    def test_database_failure_falls_back_to_zero(self) -> None:
        data = _sync_status(_CountingDb(total=5, fail_count=True))
        assert data["total_plays"] == 0
        assert data["status"] == "ok"

    def test_non_integer_count_falls_back_to_zero(self) -> None:
        assert _sync_status(_CountingDb(total=None))["total_plays"] == 0
