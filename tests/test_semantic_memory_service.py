"""F-6: dual-credential auth, read/write, and a dead service falling back to F-5."""

import asyncio
import base64
import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from spotify_ai.ai.memory import service
from spotify_ai.ai.memory.remote import RemoteMemoryStore

#: The wire contract the client and service agree on. Asserted against the
#: module constant below so the two cannot drift.
SECRET_HEADER = "X-Memory-Token"

ROWS = [{"id": 7, "memory_type": "preference", "memory_text": "I like jazz"}]


def test_secret_header_constant_matches_wire_contract():
    from spotify_ai.ai.memory.remote import SECRET_HEADER as module_constant

    assert module_constant == SECRET_HEADER


def _jwt(exp: float | None = None) -> str:
    """A structurally valid (unsigned) JWT, optionally carrying ``exp``."""

    def segment(claims: dict) -> str:
        raw = json.dumps(claims).encode()
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    claims = {"aud": "https://memory.example"} if exp is None else {"exp": exp}
    return f"{segment({'alg': 'none'})}.{segment(claims)}.signature"


def _install_transport(monkeypatch, handler) -> None:
    """Route the store's httpx client through a MockTransport handler."""
    real_client = httpx.AsyncClient

    def factory(**kwargs):
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)


class Local:
    """F-5 stand-in; counts how often the fallback is actually consulted."""

    def __init__(self) -> None:
        self.calls = 0

    async def recall_hybrid(self, **kwargs):
        self.calls += 1
        return [{"id": 9, "memory_type": "preference", "memory_text": "from F-5"}]


# --- service: the shared secret lives in X-Memory-Token, never Authorization ---


def test_service_requires_token(monkeypatch):
    monkeypatch.setenv("SEMANTIC_MEMORY_TOKEN", "test-token")
    with TestClient(service.app) as client:
        recall = {"session_id": "s", "query_text": "jazz"}
        write = {"session_id": "s", "memory_type": "preference", "content": "jazz"}
        assert client.post("/recall", json=recall).status_code == 401
        assert client.post("/write", json=write).status_code == 401
        assert (
            client.post("/recall", headers={SECRET_HEADER: ""}, json=recall).status_code
            == 401
        )
        assert (
            client.post(
                "/recall", headers={SECRET_HEADER: "wrong-token"}, json=recall
            ).status_code
            == 401
        )
        # The Google ID token Cloud Run consumes is not the shared secret.
        assert (
            client.post(
                "/recall",
                headers={"Authorization": "Bearer test-token"},
                json=recall,
            ).status_code
            == 401
        )
        # With the right secret the request is past auth, so the body is judged.
        assert (
            client.post(
                "/recall",
                headers={SECRET_HEADER: "test-token"},
                json={"session_id": "s", "query_text": ""},
            ).status_code
            == 422
        )


def test_service_read_and_write(monkeypatch):
    monkeypatch.setenv("SEMANTIC_MEMORY_TOKEN", "test-token")
    rows = [{"id": 7, "memory_type": "preference", "memory_text": "I like jazz"}]

    class Retriever:
        async def recall(self, *_args, **kwargs):
            assert kwargs["query_vector"] is None
            return rows

    class Factory:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

    class Writer:
        async def from_chat_turn(self, *args, **kwargs):
            assert args == ("s", "preference", "I like jazz")
            return 7

    monkeypatch.setattr(service, "HybridRetriever", Retriever)
    monkeypatch.setattr(service, "async_session_factory", Factory)
    monkeypatch.setattr(service, "MemoryWriteBack", lambda *_: Writer())
    with TestClient(service.app) as client:
        headers = {SECRET_HEADER: "test-token"}
        assert (
            client.post(
                "/recall",
                headers=headers,
                json={"session_id": "s", "query_text": "jazz"},
            ).json()
            == rows
        )
        assert client.post(
            "/write",
            headers=headers,
            json={
                "session_id": "s",
                "memory_type": "preference",
                "content": "I like jazz",
            },
        ).json() == {"id": 7}


# --- client: secret in the dedicated header, Google ID token in Authorization ---


def test_remote_sends_secret_header_and_identity_token(monkeypatch):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=ROWS, request=request)

    _install_transport(monkeypatch, handler)
    store = RemoteMemoryStore(
        Local(),
        "https://memory.example",
        "test-token",
        id_token_provider=lambda _audience: _jwt(),
    )
    assert asyncio.run(store.recall_hybrid(session_id="s", query_text="jazz")) == ROWS
    assert len(seen) == 1
    request = seen[0]
    assert request.url.path == "/recall"
    assert request.headers[SECRET_HEADER] == "test-token"
    assert request.headers["Authorization"].startswith("Bearer ")
    assert request.headers["Authorization"] != "Bearer test-token"


def test_remote_identity_token_audience_is_service_url(monkeypatch):
    audiences: list[str] = []
    _install_transport(
        monkeypatch,
        lambda request: httpx.Response(200, json=ROWS, request=request),
    )
    store = RemoteMemoryStore(
        Local(),
        "https://memory.example/",
        "test-token",
        id_token_provider=lambda audience: audiences.append(audience) or _jwt(),
    )
    asyncio.run(store.recall_hybrid(session_id="s", query_text="jazz"))
    assert audiences == ["https://memory.example"]


def test_remote_local_mode_omits_authorization(monkeypatch):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=ROWS, request=request)

    def no_token(_audience: str) -> str:
        raise AssertionError("local mode must not mint an ID token")

    _install_transport(monkeypatch, handler)
    store = RemoteMemoryStore(
        Local(),
        "https://memory.example",
        "test-token",
        google_id_token=False,
        id_token_provider=no_token,
    )
    assert asyncio.run(store.recall_hybrid(session_id="s", query_text="jazz")) == ROWS
    assert seen[0].headers[SECRET_HEADER] == "test-token"
    assert "Authorization" not in seen[0].headers


def test_remote_caches_identity_token_until_near_expiry(monkeypatch):
    _install_transport(
        monkeypatch,
        lambda request: httpx.Response(200, json=ROWS, request=request),
    )
    calls: list[str] = []

    def provider(audience: str) -> str:
        calls.append(audience)
        return _jwt(exp=time.time() + 3600)

    store = RemoteMemoryStore(
        Local(), "https://memory.example", "test-token", id_token_provider=provider
    )
    asyncio.run(store.recall_hybrid(session_id="s", query_text="jazz"))
    asyncio.run(store.recall_hybrid(session_id="s", query_text="jazz"))
    assert calls == ["https://memory.example"]

    # A token already inside the refresh skew is minted again on the next call.
    near: list[str] = []

    def near_expiry(audience: str) -> str:
        near.append(audience)
        return _jwt(exp=time.time() + 60)

    store = RemoteMemoryStore(
        Local(),
        "https://memory.example",
        "test-token",
        id_token_provider=near_expiry,
    )
    asyncio.run(store.recall_hybrid(session_id="s", query_text="jazz"))
    asyncio.run(store.recall_hybrid(session_id="s", query_text="jazz"))
    assert len(near) == 2


# --- every failure mode still lands on F-5 ---


@pytest.mark.parametrize("status", [401, 403, 503])
def test_remote_falls_back_on_service_error(monkeypatch, status):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, request=request)

    _install_transport(monkeypatch, handler)
    local = Local()
    store = RemoteMemoryStore(
        local,
        "https://memory.example",
        "test-token",
        id_token_provider=lambda _audience: _jwt(),
    )
    assert (
        asyncio.run(store.recall_hybrid(session_id="s", query_text="jazz"))[0]["id"]
        == 9
    )
    assert local.calls == 1
    assert seen[0].headers[SECRET_HEADER] == "test-token"


def test_remote_falls_back_when_id_token_unavailable(monkeypatch):
    from spotify_ai.ai.memory.remote import IdTokenUnavailableError

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no call may go out without an ID token")

    def unavailable(_audience: str) -> str:
        raise IdTokenUnavailableError("no ambient credentials")

    _install_transport(monkeypatch, handler)
    local = Local()
    store = RemoteMemoryStore(
        local, "https://memory.example", "test-token", id_token_provider=unavailable
    )
    assert (
        asyncio.run(store.recall_hybrid(session_id="s", query_text="jazz"))[0]["id"]
        == 9
    )
    assert local.calls == 1


def test_remote_normalizes_foreign_id_token_failure(monkeypatch):
    _install_transport(
        monkeypatch,
        lambda request: httpx.Response(200, json=ROWS, request=request),
    )

    def boom(_audience: str) -> str:
        raise RuntimeError("metadata server unreachable")

    local = Local()
    store = RemoteMemoryStore(
        local, "https://memory.example", "test-token", id_token_provider=boom
    )
    assert (
        asyncio.run(store.recall_hybrid(session_id="s", query_text="jazz"))[0]["id"]
        == 9
    )
    assert local.calls == 1


def test_remote_failure_uses_local_hybrid(monkeypatch):
    def unavailable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("service down", request=request)

    _install_transport(monkeypatch, unavailable)
    remote = RemoteMemoryStore(
        Local(), "https://memory.example", "test-token", google_id_token=False
    )
    assert (
        asyncio.run(remote.recall_hybrid(session_id="s", query_text="jazz"))[0]["id"]
        == 9
    )


def test_remote_rejects_insecure_url_and_empty_token():
    local = Local()
    with pytest.raises(ValueError):
        RemoteMemoryStore(local, "http://memory.example", "test-token")
    with pytest.raises(ValueError):
        RemoteMemoryStore(local, "https://memory.example", "")
