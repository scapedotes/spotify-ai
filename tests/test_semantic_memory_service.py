"""F-6: auth, read/write, and a dead service falling back to F-5."""

import asyncio

import httpx
from fastapi.testclient import TestClient

from spotify_ai.ai.memory import service
from spotify_ai.ai.memory.remote import RemoteMemoryStore


def test_service_requires_token(monkeypatch):
    monkeypatch.setenv("SEMANTIC_MEMORY_TOKEN", "test-token")
    with TestClient(service.app) as client:
        assert (
            client.post(
                "/recall", json={"session_id": "s", "query_text": "jazz"}
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/write",
                json={
                    "session_id": "s",
                    "memory_type": "preference",
                    "content": "jazz",
                },
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/recall",
                headers={"Authorization": "Bearer test-token"},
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
        headers = {"Authorization": "Bearer test-token"}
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


def test_remote_failure_uses_local_hybrid(monkeypatch):
    class Local:
        async def recall_hybrid(self, **kwargs):
            assert kwargs["session_id"] == "s"
            return [{"id": 9, "memory_type": "preference", "memory_text": "from F-5"}]

    def unavailable(request):
        raise httpx.ConnectError("service down", request=request)

    original_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **_: original_client(transport=httpx.MockTransport(unavailable)),
    )
    remote = RemoteMemoryStore(Local(), "https://memory.example", "test-token")
    assert (
        asyncio.run(remote.recall_hybrid(session_id="s", query_text="jazz"))[0]["id"]
        == 9
    )
