"""A-6: the chat turn answers with a real number AND the SQL that produced it.

The deployed half of this item is owned by ``smoke/test_deployed.py``; these
tests own the part that must hold before anything is deployed: over the real
pipeline — intent classification, the NL→SQL engine, Cloud SQL, the SSE event
assembly — a question produces a ``sql`` event that is executable SQL, and a
``text`` event whose number equals what that SQL actually returns.

Only the LLM *rail* is faked: the fake replays a real SQL shape at the
SQL-generation stage and carries the number just read from the real result
rows in the interpretation prompt into its answer, which is exactly what a
real model does with that prompt.  Nothing about the database, the engine,
the router or the endpoint is mocked.
"""

import json
import os
import re
from typing import Any

# Module-level environment pin, before any app import in this file reads
# Settings: the suite pins API_KEY to "" (tests/conftest.py), which makes an
# unauthenticated chat request answer 401 from the API-key gate, and the gate
# reaches Google's OAuth token endpoint (which does not exist, conftest.py:31).
# This module turns the gate off for its own app instances so
# POST /api/chat/query reaches the services it built.
os.environ["API_KEY"] = ""

from collections.abc import Generator  # noqa: E402  (import after the env pin)

import pytest  # noqa: E402  (import after the env pin)
from fastapi.testclient import TestClient  # noqa: E402

pytest.importorskip("google.genai", reason="needs the gcp extra: uv sync --extra gcp")


def _db_reachable() -> bool:
    """True when the app's sync engine can execute a trivial query."""
    from sqlalchemy import text

    from spotify_ai.db.session import sync_engine

    try:
        with sync_engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:  # noqa: BLE001 — unreachable DB is a skip, not a failure
        return False


pytestmark = pytest.mark.skipif(
    not _db_reachable(),
    reason="database unreachable — start the cloud-sql-proxy on 127.0.0.1:5432",
)


# The SQL the fake rail "generates": a real query over a materialised view,
# the same shape the deployed chat has been observed to produce for this
# question (docs/deployment-status.md, "What works in the cloud").
_TOTAL_PLAYS_SQL = "SELECT SUM(plays) AS total_plays FROM daily_listening;"


class _FakeRail:
    """The slice of ``UniversalLLMService`` the chat turn touches.

    Replies are keyed by the prompt's own stage markers, not by call order,
    so the fake stays correct no matter how many calls a turn makes.
    """

    def __init__(self) -> None:
        self.system_prompts: list[str] = []
        self.user_prompts: list[str] = []

    async def invoke(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> str:
        self.system_prompts.append(system_prompt)
        prompt = next(
            (
                m.get("content", "")
                for m in reversed(messages)
                if m.get("role") == "user"
            ),
            "",
        )
        self.user_prompts.append(prompt)
        if "Generate a PostgreSQL query" in prompt:
            return _TOTAL_PLAYS_SQL
        # The interpretation prompt carries the executed rows; the "model"
        # reads the number out of them, exactly as a real one would.
        if "The query returned these results" in prompt:
            tail = prompt.split("The query returned these results", 1)[1]
            number = re.search(r"\d{4,}", tail)
            if not number:
                return "The query returned no usable total."
            return f"You have a total of {int(number.group()):,} plays."
        # Memory-extraction and any other call: nothing noteworthy.
        return "null"

    async def stream(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> Any:
        text = await self.invoke(system_prompt, messages, max_tokens, **kwargs)
        for i in range(0, len(text), 24):
            yield text[i : i + 24]

    async def invoke_with_tools(self, *args: Any, **kwargs: Any) -> Any:
        from spotify_ai.ai.abstract.interfaces import LLMResponse

        return LLMResponse(text="")

    async def health_check(self) -> bool:
        return True


@pytest.fixture
def fake_rail(monkeypatch: pytest.MonkeyPatch) -> _FakeRail:
    """Replace the chat rail's service construction with the fake."""
    rail = _FakeRail()
    monkeypatch.setattr(
        "spotify_ai.ai.client.UniversalLLMService",
        lambda provider, config: rail,
    )
    return rail


@pytest.fixture
def client(
    fake_rail: _FakeRail, monkeypatch: pytest.MonkeyPatch
) -> Generator[TestClient, None, None]:
    """The real app under its real lifespan, with only the rail faked.

    The lifespan is what wires ``app.state.chat_services`` (api/main.py:72),
    which otherwise answers 503 — so it is entered for real here.  Its
    schedulers stay quiet: this environment's LEARNING_SCHEDULER_ENABLED and
    the enricher's flag are already false (tests/conftest.py pins the
    scheduler for the whole suite), and api/main.py:82 handles the disabled
    case.  The post-turn MemoryExtractor is stubbed to a no-op AsyncMock: the
    real one reaches the background rail and then the external failover
    endpoint when that is down — a network call, not a computation.  Its own
    behaviour is covered by tests/test_memory_extractor.py.
    """
    from spotify_ai.api.main import create_app
    from spotify_ai.ai.embedding import EmbeddingService

    # EmbeddingService loads the ONNX weights per instance (~70 s each), and
    # every fixture here builds a fresh one through create_chat_services.
    # Share one loaded model across this module's instances: the embedding
    # computation itself stays real; only the weights are loaded once.
    shared: dict[str, Any] = {}

    def _ensure_model_once(self: EmbeddingService) -> None:
        if self._model is None:
            from fastembed import TextEmbedding

            model = shared.get(self._model_name)
            if model is None:
                model = TextEmbedding(self._model_name)
                shared[self._model_name] = model
            self._model = model

    monkeypatch.setattr(EmbeddingService, "_ensure_model", _ensure_model_once)

    # Patch at the class, before the lifespan builds the services: every
    # instance this module creates carries the no-op.
    async def _no_extract(self: Any, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return []

    monkeypatch.setattr(
        "spotify_ai.ai.memory.extractor.MemoryExtractor.extract",
        _no_extract,
        raising=False,
    )

    app = create_app()
    with TestClient(app) as tc:
        yield tc


def _events(response_text: str) -> list[dict[str, Any]]:
    return [
        json.loads(line[6:])
        for line in response_text.splitlines()
        if line.startswith("data: ")
    ]


def _sql_executes_and_returns(sql: str) -> int | None:
    """Execute the emitted SQL through the app's own sync engine."""
    from sqlalchemy import text

    from spotify_ai.db.session import sync_engine

    with sync_engine.connect() as conn:
        return conn.execute(text(sql)).scalar()


class TestChatAnswerCarriesSqlAndNumber:
    """One question → one turn of the real pipeline → the A-6 triad."""

    def test_answer_has_a_real_number_plus_the_sql(
        self, client: TestClient, fake_rail: _FakeRail
    ) -> None:
        resp = client.post(
            "/api/chat/query",
            json={
                "question": "How many plays do I have in total?",
                "session_id": "a6-e2e",
                "show_sql": True,
            },
        )
        assert resp.status_code == 200, resp.text[:400]
        events = _events(resp.text)
        types = [event["type"] for event in events]
        assert types == ["intent", "sql", "text", "done"], types
        assert events[0]["content"] == "query_db"

        # 1. The SQL event: executable, read-only SQL that names its source.
        sql_text = events[1]["content"]
        assert sql_text.strip().upper().startswith(("SELECT", "WITH"))
        assert " FROM " in sql_text.upper()
        assert _sql_executes_and_returns(sql_text) is not None, sql_text

        # 2. The number: the answer carries the number the SQL returned.
        live_total = _sql_executes_and_returns(sql_text)
        assert live_total is not None and live_total >= 100_000
        answer = events[2]["content"]
        assert str(live_total) in answer.replace(",", ""), (
            f"answer {answer!r} does not carry the SQL's number {live_total}"
        )

        # 3. No rail error text anywhere in the stream — every event, not
        #    just the text payload.
        for event in events:
            serialized = json.dumps(event)
            for needle in ("boto3", "NotImplementedError", "Traceback"):
                assert needle not in serialized, (needle, serialized[:200])

    def test_no_sql_event_when_show_sql_is_false(
        self, client: TestClient, fake_rail: _FakeRail
    ) -> None:
        resp = client.post(
            "/api/chat/query",
            json={
                "question": "How many plays do I have in total?",
                "session_id": "a6-e2e-nosql",
                "show_sql": False,
            },
        )
        assert resp.status_code == 200
        types = [event["type"] for event in _events(resp.text)]
        assert "sql" not in types
        assert "text" in types


class TestSqlGenerationStageUsesTheInstructionSlot:
    """The SQL stage must send its prompt as the system instruction.

    (The role-normalisation and tool-call-id halves of the adapter contract
    are asserted in tests/test_vertex_rail_shaping.py; this is the one
    shaping fact visible end to end.)
    """

    def test_sql_stage_prompt_travels_as_the_system_instruction(
        self, client: TestClient, fake_rail: _FakeRail
    ) -> None:
        resp = client.post(
            "/api/chat/query",
            json={
                "question": "How many plays do I have in total?",
                "session_id": "a6-e2e-sysprompt",
                "show_sql": True,
            },
        )
        assert resp.status_code == 200
        sql_stage = fake_rail.system_prompts[0]
        assert "PostgreSQL query generator" in sql_stage
        # The schema travels with it — the stage that "cannot see the schema"
        # cannot produce a valid query at all.
        assert "daily_listening" in sql_stage
