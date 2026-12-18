"""S5 · the ingest rail tells the truth about why it cannot ingest.

Three claims are pinned here, offline:

1. Every credential failure maps to a stable ``root_cause`` and a diagnosis
   sentence that names the real thing — the Appwrite broker's HTTP 402 must not
   become a bare ``no_token`` again (roadmap A8).
2. ``POST /ingest-health/sync-now.json`` answers per category
   ``{category, ok, reason}`` plus ``attempted_at``, reading the same sentence
   the runner wrote to ``sync_state``.
3. ``GET /ingest-health/banner`` keeps its old JSON keys and adds
   ``root_cause``; the HTML banner carries a ``why`` line and a ``Read more``.
4. ``POST /api/system/llm/test`` classifies provider failures (timeout, auth,
   unreachable, model-not-found) and never echoes the API key.
"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.ai import runtime_llm
from spotify_ai.api import llm_routes
from spotify_ai.config.settings import Settings
from spotify_ai.db.models import SyncState
from spotify_ai.services import ingest_health
from spotify_ai.services import ingest_service
from spotify_ai.services.appwrite_broker import (
    ROOT_CAUSE_BROKER_HTTP_402,
    ROOT_CAUSE_BROKER_NO_TOKEN,
    ROOT_CAUSE_BROKER_UNCONFIGURED,
    ROOT_CAUSE_RATE_LIMITED,
    ROOT_CAUSE_SCOPE_MISSING,
    ROOT_CAUSE_SPOTIFY_ERROR,
    ROOT_CAUSE_TOKEN_REJECTED,
    BrokerError,
)
from spotify_ai.services.ingest_service import SOURCE_INTERVALS
from spotify_ai.web import ingest_health_routes

TEMPLATES = (
    Path(__file__).resolve().parents[1] / "src" / "spotify_ai" / "web" / "templates"
)

# ── The root-cause vocabulary ───────────────────────────────────────────────


def test_broker_402_diagnosis_quotes_the_status():
    """The sentence a human reads names HTTP 402 — the fact A8 was hiding."""
    diagnosis = ingest_service.broker_diagnosis(
        BrokerError(
            ROOT_CAUSE_BROKER_HTTP_402,
            'Appwrite broker answered HTTP 402: {"type":"team_read_only"}',
            status_code=402,
        )
    )
    assert diagnosis.root_cause == ROOT_CAUSE_BROKER_HTTP_402
    assert "HTTP 402" in diagnosis.reason
    assert "read-only" in diagnosis.reason
    assert "no_token" not in diagnosis.reason


def test_unconfigured_broker_names_the_variables():
    diagnosis = ingest_service.broker_diagnosis(
        BrokerError(ROOT_CAUSE_BROKER_UNCONFIGURED, "not configured")
    )
    assert diagnosis.root_cause == ROOT_CAUSE_BROKER_UNCONFIGURED
    assert "APPWRITE_ENDPOINT" in diagnosis.reason


def test_broker_without_a_token_document_says_so():
    diagnosis = ingest_service.broker_diagnosis(
        BrokerError(ROOT_CAUSE_BROKER_NO_TOKEN, "no access_token")
    )
    assert diagnosis.root_cause == ROOT_CAUSE_BROKER_NO_TOKEN
    assert "access_token" in diagnosis.reason


@pytest.mark.parametrize(
    ("message", "cause"),
    [
        (
            "Spotify 403 on /me/top/artists: insufficient client scope",
            ROOT_CAUSE_SCOPE_MISSING,
        ),
        ("Spotify rate limit — 429 retry-after 4", ROOT_CAUSE_RATE_LIMITED),
        (
            "Spotify 401 on /me/player/recently-played: token expired",
            ROOT_CAUSE_TOKEN_REJECTED,
        ),
        ("something unexpected happened", ROOT_CAUSE_SPOTIFY_ERROR),
    ],
)
def test_api_failures_are_classified(message, cause):
    assert ingest_service.classify_failure(message).root_cause == cause


def test_unrecognised_failure_keeps_its_own_message():
    """A cause that is not known must not be invented."""
    diagnosis = ingest_service.classify_failure("disk on fire")
    assert diagnosis.root_cause == ROOT_CAUSE_SPOTIFY_ERROR
    assert diagnosis.reason == "disk on fire"


def test_broker_error_is_typed_and_token_free():
    error = BrokerError(ROOT_CAUSE_BROKER_HTTP_402, "broker says 402", status_code=402)
    assert isinstance(error, Exception)
    assert error.status_code == 402
    assert error.code == ROOT_CAUSE_BROKER_HTTP_402
    assert error.detail == "broker says 402"
    assert str(error) == "broker says 402"


# ── sync_state recording ────────────────────────────────────────────────────


class FakeDB:
    """The handful of session calls the ingest touches on the no-token path."""

    def __init__(self, rows=None) -> None:
        self.rows = {row.source: row for row in (rows or [])}
        self.commits = 0
        self.added = []

    def get(self, _model, key):
        return self.rows.get(key)

    def add(self, obj) -> None:
        self.added.append(obj)
        self.rows[obj.source] = obj

    def flush(self) -> None:
        return None

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        return None


def test_no_token_writes_the_diagnosis_to_sync_state(monkeypatch):
    monkeypatch.setattr(
        ingest_service.SpotifyIngestService,
        "last_token_diagnosis",
        classmethod(
            lambda cls: ingest_service.TokenDiagnosis(
                ROOT_CAUSE_BROKER_HTTP_402,
                ingest_service.BROKER_REASONS[ROOT_CAUSE_BROKER_HTTP_402],
            )
        ),
    )
    db = FakeDB()
    result = ingest_service.SpotifyIngestService._no_token(db, "liked_songs")

    assert result["status"] == "no_token"
    assert "HTTP 402" in result["reason"]
    assert result["root_cause"] == ROOT_CAUSE_BROKER_HTTP_402
    row = db.rows["liked_songs"]
    assert row.last_status == "error"
    assert "HTTP 402" in row.last_error
    assert row.details["root_cause"] == ROOT_CAUSE_BROKER_HTTP_402
    assert "HTTP 402" in row.details["reason"]
    assert db.commits == 1


def test_no_token_without_a_session_keeps_the_legacy_shape():
    """``db=None`` is the unit-test shape and must stay byte-for-byte."""
    assert ingest_service.SpotifyIngestService._no_token(None, "liked_songs") == {
        "status": "no_token"
    }


def test_finish_state_classifies_a_scope_failure():
    row = SyncState(source="top_items", items_total=0, details={})
    ingest_service.SpotifyIngestService._finish_state(
        row, "error", error="Spotify 403 on /me/top/artists: insufficient client scope"
    )
    assert row.details["root_cause"] == ROOT_CAUSE_SCOPE_MISSING
    assert "scope" in row.last_error.lower()


# ── The routes ──────────────────────────────────────────────────────────────


def _row(
    source: str, *, age_seconds: int = 60, status="success", error=None, details=None
):
    return SyncState(
        source=source,
        last_run_at=datetime.now(UTC) - timedelta(seconds=age_seconds),
        last_status=status,
        last_error=error,
        details=details,
    )


class _FakeScalars:
    def __init__(self, rows) -> None:
        self._rows = rows

    def all(self):
        return list(self._rows)


class _FakeResult:
    def __init__(self, rows) -> None:
        self._rows = rows

    def scalars(self):
        return _FakeScalars(self._rows)


class FakeSession:
    def __init__(self, rows) -> None:
        self._rows = rows

    async def execute(self, statement):  # noqa: ARG002 — the rows are the answer
        return _FakeResult(self._rows)


def _client(rows, runner=None) -> TestClient:
    app = FastAPI()
    app.state.db_available = True
    app.include_router(ingest_health_routes.router)
    app.dependency_overrides[ingest_health_routes.get_db] = lambda: FakeSession(rows)
    if runner is not None:
        app.dependency_overrides[ingest_health_routes.get_sync_runner] = lambda: runner
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture(autouse=True)
def isolated_gate():
    ingest_health.manual_sync_gate = ingest_health.ManualSyncGate()
    yield
    ingest_health.manual_sync_gate = ingest_health.ManualSyncGate()


def test_sync_now_json_reports_each_category_with_the_real_reason():
    reason = ingest_service.BROKER_REASONS[ROOT_CAUSE_BROKER_HTTP_402]
    outcome = {
        "ran": ["liked_songs", "playlists"],
        "skipped": [],
        "results": {
            "liked_songs": {
                "status": "no_token",
                "reason": reason,
                "root_cause": ROOT_CAUSE_BROKER_HTTP_402,
            },
            "playlists": {"status": "success", "inserted": 3},
        },
    }
    response = _client([], runner=lambda: outcome).post("/ingest-health/sync-now.json")
    assert response.status_code == 200
    payload = response.json()

    assert payload["status"] == "completed"
    attempted = datetime.fromisoformat(payload["attempted_at"])
    assert attempted.tzinfo is not None
    rows = {row["category"]: row for row in payload["results"]}
    assert set(rows["liked_songs"]) == {"category", "ok", "reason", "status"}
    assert rows["liked_songs"]["ok"] is False
    assert "HTTP 402" in rows["liked_songs"]["reason"]
    assert rows["playlists"]["ok"] is True
    assert rows["playlists"]["reason"] is None


def test_sync_now_json_says_when_a_run_is_already_in_flight():
    gate = ingest_health.manual_sync_gate
    assert gate.acquire() is True
    try:
        response = _client([], runner=lambda: {"ran": [], "results": {}}).post(
            "/ingest-health/sync-now.json"
        )
    finally:
        gate.release()
    assert response.status_code == 200
    assert response.json()["status"] == "already_running"
    assert response.json()["results"] == []


def test_banner_json_keeps_old_keys_and_adds_root_cause():
    reason = ingest_service.BROKER_REASONS[ROOT_CAUSE_BROKER_HTTP_402]
    rows = [
        _row(
            source,
            age_seconds=30,
            status="error",
            error=reason,
            details={"root_cause": ROOT_CAUSE_BROKER_HTTP_402, "reason": reason},
        )
        for source in SOURCE_INTERVALS
    ]
    payload = _client(rows).get("/ingest-health/banner?format=json").json()

    assert payload["count"] == len(SOURCE_INTERVALS)
    assert payload["root_cause"] == ROOT_CAUSE_BROKER_HTTP_402
    entry = payload["stale"][0]
    for key in ("source", "label", "overdue_label", "last_error"):
        assert key in entry
    assert entry["root_cause"] == ROOT_CAUSE_BROKER_HTTP_402
    assert "HTTP 402" in entry["reason"]
    assert entry["remediation"]


def test_banner_html_carries_a_why_line_and_a_read_more():
    reason = ingest_service.BROKER_REASONS[ROOT_CAUSE_BROKER_HTTP_402]
    rows = [
        _row(
            source,
            age_seconds=30,
            status="error",
            error=reason,
            details={"root_cause": ROOT_CAUSE_BROKER_HTTP_402, "reason": reason},
        )
        for source in SOURCE_INTERVALS
    ]
    body = _client(rows).get("/ingest-health/banner").text
    assert 'data-root-cause="broker_http_402"' in body
    assert "Why: Appwrite broker answered HTTP 402" in body
    assert "Read more" in body


# ── POST /api/system/llm/test ───────────────────────────────────────────────


@pytest.fixture()
def llm_client(tmp_path, monkeypatch):
    settings = Settings(
        runtime_dir=str(tmp_path),
        llm_provider="proxy",
        llm_model="spotify-chat",
        gcp_vertexai_project_id="test-project",
        gcp_vertexai_location="us-central1",
    )
    selection = runtime_llm.RuntimeSelection(
        provider="litellm", model="gemini-test", base_url="http://litellm.test/v1"
    )
    monkeypatch.setattr(runtime_llm, "get_selection", lambda _settings: selection)
    monkeypatch.setattr(
        runtime_llm, "provider_key", lambda _s, _p: "sk-secret-abcdef123456"
    )

    app = FastAPI()
    app.state.session_settings = settings
    app.include_router(llm_routes.router)
    return TestClient(app, raise_server_exceptions=False)


def _fail_with(monkeypatch, exc):
    async def boom(_settings):
        raise exc

    monkeypatch.setattr(llm_routes, "_invoke_probe", boom)


def test_llm_probe_reports_a_timeout(llm_client, monkeypatch):
    _fail_with(monkeypatch, httpx.ReadTimeout("read timed out"))
    body = llm_client.post("/api/system/llm/test").json()
    assert body["ok"] is False
    assert body["error_kind"] == "timeout"
    assert "never answered" in body["error"]
    assert body["hint"]


def test_llm_probe_reports_an_unreachable_endpoint(llm_client, monkeypatch):
    _fail_with(monkeypatch, httpx.ConnectError("name resolution failed"))
    body = llm_client.post("/api/system/llm/test").json()
    assert body["error_kind"] == "unreachable"
    assert "litellm.test" in body["error"]


def test_llm_probe_never_echoes_the_api_key(llm_client, monkeypatch):
    """A 401 body that quotes the submitted key must come back redacted."""

    class ApiKeyRejected(Exception):
        status_code = 401

    _fail_with(
        monkeypatch,
        ApiKeyRejected("Incorrect API key provided: sk-secret-abcdef123456"),
    )
    body = llm_client.post("/api/system/llm/test").json()
    assert body["error_kind"] == "auth"
    serialised = json.dumps(body)
    assert "sk-secret-abcdef123456" not in serialised
    assert "[redacted]" in body["detail"]


def test_llm_probe_reports_a_missing_model(llm_client, monkeypatch):
    class NotFound(Exception):
        status_code = 404

    _fail_with(monkeypatch, NotFound("model gemini-test does not exist"))
    body = llm_client.post("/api/system/llm/test").json()
    assert body["error_kind"] == "model_not_found"
    assert "gemini-test" in body["error"]


def test_llm_probe_success_reports_provider_and_model(llm_client, monkeypatch):
    class StubClient:
        _active_provider = "litellm"
        _active_model = "gemini-test"

    async def ok(_settings):
        return "OK", StubClient()

    monkeypatch.setattr(llm_routes, "_invoke_probe", ok)
    body = llm_client.post("/api/system/llm/test").json()
    assert body["ok"] is True
    assert body["model"] == "gemini-test"
    assert body["reply"] == "OK"
    assert "latency_ms" in body


# ── Discover mood-queue chips ───────────────────────────────────────────────


class _RowsResult:
    def __init__(self, rows) -> None:
        self._rows = rows

    def all(self):
        return list(self._rows)


class RowsSession:
    """A session whose ``execute(...).all()`` returns fixed rows."""

    def __init__(self, rows) -> None:
        self._rows = rows

    async def execute(self, statement):  # noqa: ARG002 — the rows are the answer
        return _RowsResult(self._rows)


def test_mood_queue_is_honest_when_the_catalogue_has_no_features():
    app = FastAPI()
    app.include_router(ingest_health_routes.router)
    app.dependency_overrides[ingest_health_routes.get_db] = lambda: RowsSession([])
    body = TestClient(app).get("/discover/mood-queue/gym").json()
    assert body["tracks"] == []
    assert "audio features" in body["reason"]


def test_mood_queue_returns_uris_for_a_known_mood():
    app = FastAPI()
    app.include_router(ingest_health_routes.router)
    app.dependency_overrides[ingest_health_routes.get_db] = lambda: RowsSession(
        [("spotify:track:1", "One", "Artist"), ("spotify:track:2", "Two", "Artist")]
    )
    body = TestClient(app).get("/discover/mood-queue/gym").json()
    assert body["reason"] is None
    assert [track["uri"] for track in body["tracks"]] == [
        "spotify:track:1",
        "spotify:track:2",
    ]


def test_mood_queue_rejects_an_unknown_mood():
    app = FastAPI()
    app.include_router(ingest_health_routes.router)
    app.dependency_overrides[ingest_health_routes.get_db] = lambda: RowsSession([])
    response = TestClient(app).get("/discover/mood-queue/nope")
    assert response.status_code == 404
    assert response.json()["reason"] == "unknown mood"


def test_mood_rail_renders_four_chips_disabled_until_the_player_answers():
    from jinja2 import Environment, FileSystemLoader

    env = Environment(loader=FileSystemLoader(str(TEMPLATES)))
    html = env.get_template("partials/_mood_queue_rail.html").render()
    for label in ("Late night", "Focus", "Commute", "Gym"):
        assert f">{label}</button>" in html
    assert html.count("Connect Spotify to queue a mood") >= 4
    assert html.count(" disabled") >= 4
    assert "/static/js/mood-queue.js" in html
