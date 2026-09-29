"""A-11 · the machine check: endpoints, app wiring, and the doc refresh.

What is under test, endpoint by endpoint:

* ``/api/spotify/broker-status`` carries the granted/missing table for all eleven
  scopes, read from the broker's token document — and reports *not measured*,
  never *granted*, when there is no broker to read;
* ``/api/spotify/scope-probe`` probes the owner's token, reports the display name
  the live ``/v1/me`` returned, and **refreshes once** when Spotify rejects a
  stale token: the token-refresh path A-11's acceptance asks for by name;
* ``/api/spotify/capabilities`` gives every hidden affordance a stated reason;
* ``/api/spotify/me`` answers with the owner's display name through the same
  token path, broker first and the stored PKCE row second;
* a Spotify write (``POST /api/spotify/playlists/export``) is refused with that
  reason when the token is *measured* missing ``playlist-modify-*`` — and is not
  refused when nothing has been measured, so a local PKCE setup keeps working;
* the app's startup read wires the report into ``app.state`` — the hook the B-6
  macro documents — so the queue action is hidden unless transport was measured
  granted;
* ``scripts/spotify_scope_status.py`` renders the eleven rows from a service's
  own report and rewrites only its marked block in ``docs/deployment-status.md``.

No test in this module talks to Appwrite, Spotify or the database: the broker,
the profile call and the session are all fakes, and the one network call made
(the script's unreachable-host case) is to a closed local port.
"""

import importlib.util
import sys
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from spotify_ai.api import spotify_routes
from spotify_ai.api.main import create_app
from spotify_ai.db.models import SpotifyToken
from spotify_ai.db.session import get_db
from spotify_ai.services import spotify_scopes
from spotify_ai.services.spotify_scopes import OwnerToken

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = ROOT / "scripts" / "spotify_scope_status.py"
DOC_PATH = ROOT / "docs" / "deployment-status.md"

READ_ONLY_SCOPES = (
    "user-read-private",
    "user-read-email",
    "user-top-read",
    "user-read-recently-played",
    "user-read-playback-state",
    "user-read-currently-playing",
    "playlist-read-private",
    "playlist-read-collaborative",
)
WRITE_SCOPES = (
    "user-modify-playback-state",
    "user-library-modify",
    "user-follow-modify",
    "playlist-modify-public",
    "playlist-modify-private",
)
FULL_SCOPES = spotify_scopes.REQUIRED_SCOPES
READ_ONLY_TOKEN = " ".join(READ_ONLY_SCOPES)
FULL_TOKEN = " ".join(FULL_SCOPES)

OWNER_PROFILE = {
    "display_name": "Luna Owner",
    "id": "luna",
    "email": "owner@example.com",
    "country": "SE",
    "product": "premium",
}


# ── fakes ────────────────────────────────────────────────────────────────────


class _FakeBroker:
    """The Appwrite broker's contract, in memory: no network, no token values."""

    def __init__(self, document: dict[str, Any] | None = None, configured: bool = True):
        self.document = document
        self.configured = configured
        self.login_url = "https://auth.lunaclone.me/login"
        self.refreshes = 0
        self.closed = False

    def fetch_token_document(self) -> dict[str, Any] | None:
        return self.document

    def is_expiring(self, document: dict[str, Any]) -> bool:
        return False

    def refresh(self) -> bool:
        self.refreshes += 1
        return True

    def close(self) -> None:
        self.closed = True


class _FakeResult:
    def __init__(self, value: Any) -> None:
        self._value = value

    def scalar_one_or_none(self) -> Any:
        return self._value


class _FakeSession:
    """The little of an ``AsyncSession`` these routes use."""

    def __init__(self, token: Any = None) -> None:
        self.token = token
        self.commits = 0

    async def execute(self, *args: Any, **kwargs: Any) -> _FakeResult:
        return _FakeResult(self.token)

    async def flush(self) -> None:
        return None

    async def commit(self) -> None:
        self.commits += 1

    async def run_sync(self, fn: Any) -> Any:
        return fn(None)


def _stored_token(expires_in_hours: int = 1, **overrides: Any) -> SpotifyToken:
    token = SpotifyToken(
        id=1,
        access_token="stored-token",
        refresh_token="stored-refresh",
        token_type="Bearer",
        expires_at=datetime.now(timezone.utc).replace(tzinfo=None)
        + timedelta(hours=expires_in_hours),
    )
    for name, value in overrides.items():
        setattr(token, name, value)
    return token


def _override_db(app: Any, session: _FakeSession) -> None:
    async def _get_db():
        yield session

    app.dependency_overrides[get_db] = _get_db


@pytest.fixture
def app() -> Any:
    return create_app()


@pytest.fixture
def client(app: Any) -> TestClient:
    """A client whose database session is a fake returning no stored token."""
    _override_db(app, _FakeSession(token=None))
    return TestClient(app)


@pytest.fixture(autouse=True)
def _no_real_broker(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test here starts from "no broker configured", like the suite default."""
    monkeypatch.setattr(
        spotify_routes,
        "AppwriteSpotifyBroker",
        lambda *a, **k: _FakeBroker(None, False),
    )


def _patch_owner_token(
    monkeypatch: pytest.MonkeyPatch, *tokens: OwnerToken
) -> list[bool]:
    """Serve *tokens* in order; return the list of ``force_refresh`` flags seen."""
    calls: list[bool] = []
    queue = list(tokens)

    def _load(
        settings: Any = None, *, force_refresh: bool = False, timeout: float = 15.0
    ):
        calls.append(force_refresh)
        return queue.pop(0) if queue else tokens[-1]

    monkeypatch.setattr(spotify_scopes, "load_owner_token", _load)
    return calls


def _patch_profile(monkeypatch: pytest.MonkeyPatch, *responses: int) -> list[str]:
    """Answer ``/v1/me`` with *responses* in order; return the tokens presented."""
    seen: list[str] = []
    codes = list(responses)

    async def _fetch(access_token: str) -> httpx.Response:
        seen.append(access_token)
        code = codes.pop(0) if codes else 200
        if code == 200:
            return httpx.Response(200, json=OWNER_PROFILE)
        return httpx.Response(
            code, text="revoked", request=httpx.Request("GET", "/v1/me")
        )

    monkeypatch.setattr(spotify_routes, "_fetch_spotify_profile", _fetch)
    return seen


# ── /api/spotify/broker-status ───────────────────────────────────────────────


class TestBrokerStatus:
    """The granted/missing table, from the token document, or not measured."""

    def test_without_a_broker_everything_is_not_measured(
        self, client: TestClient
    ) -> None:
        body = client.get("/api/spotify/broker-status").json()

        assert body["broker_configured"] is False
        assert body["probe_endpoint"] == "/api/spotify/scope-probe"
        report = body["scope_report"]
        assert report["measured"] is False
        assert report["source"] == spotify_scopes.NO_SOURCE
        assert [row["scope"] for row in report["scope_rows"]] == list(FULL_SCOPES)
        assert {row["state"] for row in report["scope_rows"]} == {"not measured"}
        assert all(
            state["enabled"] is False for state in report["capabilities"].values()
        )
        assert all(
            state["state"] == "not_measured"
            for state in report["capabilities"].values()
        )

    def test_the_table_comes_from_the_brokers_token_document(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        document = {
            "access_token": "document-token",
            "scope": READ_ONLY_TOKEN,
            "expires_at": "2026-09-28T14:00:00Z",
        }
        monkeypatch.setattr(
            spotify_routes,
            "AppwriteSpotifyBroker",
            lambda *a, **k: _FakeBroker(document),
        )

        body = client.get("/api/spotify/broker-status").json()

        assert body["broker_configured"] is True
        assert body["token_present"] is True
        assert body["token_scopes"] == READ_ONLY_TOKEN
        report = body["scope_report"]
        assert report["measured"] is True
        assert report["source"] == spotify_scopes.BROKER_SOURCE
        assert sorted(report["granted_scopes"]) == sorted(
            scope for scope in READ_ONLY_SCOPES if scope in FULL_SCOPES
        )
        assert report["missing_scopes"] == list(WRITE_SCOPES)
        assert report["capabilities"]["playlist_write"]["enabled"] is False
        assert report["capabilities"]["playlist_write"]["state"] == "hidden"
        assert (
            "playlist-modify-public"
            in report["capabilities"]["playlist_write"]["reason"]
        )
        assert report["degrade"]["d9_write_affordances"] == "hidden"
        assert report["degrade"]["g2_archive_automations"] == "blocked"
        # the token value itself is never in an answer
        assert "document-token" not in client.get("/api/spotify/broker-status").text

    def test_probe_true_runs_the_live_probe_and_refreshes_the_table(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _patch_owner_token(
            monkeypatch,
            OwnerToken(token="live-token", scope=FULL_TOKEN, source="broker"),
        )
        _patch_profile(monkeypatch, 200)

        report = client.get(
            "/api/spotify/broker-status", params={"probe": "true"}
        ).json()["scope_report"]

        assert report["measured"] is True
        assert report["missing_scopes"] == []
        assert report["probe"]["ok"] is True
        assert report["probe"]["display_name"] == "Luna Owner"
        assert report["degrade"]["g2_archive_automations"] == "available"


# ── /api/spotify/scope-probe ─────────────────────────────────────────────────


class TestScopeProbe:
    """The live check: refresh when it must, report what came back."""

    def test_reports_the_display_name_and_every_missing_scope(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _patch_owner_token(
            monkeypatch,
            OwnerToken(token="broker-token", scope=READ_ONLY_TOKEN, source="broker"),
        )
        seen = _patch_profile(monkeypatch, 200)

        body = client.get("/api/spotify/scope-probe").json()

        assert seen == ["broker-token"]
        assert body["probe"]["ok"] is True
        assert body["probe"]["status_code"] == 200
        assert body["probe"]["display_name"] == "Luna Owner"
        assert body["probe"]["product"] == "premium"
        assert body["probe"]["source"] == "broker"
        assert body["probe"]["refreshed"] is False
        assert body["scope_report"]["missing_scopes"] == list(WRITE_SCOPES)
        assert body["scope_report"]["degrade"]["reconsent"]["state"] == "pending"
        assert "broker-token" not in client.get("/api/spotify/scope-probe").text

    def test_refreshes_once_when_spotify_rejects_the_stored_token(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls = _patch_owner_token(
            monkeypatch,
            OwnerToken(token="stale-token", scope=READ_ONLY_TOKEN, source="broker"),
            OwnerToken(
                token="fresh-token",
                scope=FULL_TOKEN,
                source="broker",
                refreshed=True,
                refresh_persisted=True,
            ),
        )
        seen = _patch_profile(monkeypatch, 401, 200)

        body = client.get("/api/spotify/scope-probe").json()

        # the stale token was presented, the refresh was asked for, the fresh one won
        assert seen == ["stale-token", "fresh-token"]
        assert calls == [False, True]
        assert body["probe"]["ok"] is True
        assert body["probe"]["refreshed"] is True
        assert body["probe"]["refresh_persisted"] is True
        assert body["probe"]["display_name"] == "Luna Owner"
        assert body["scope_report"]["missing_scopes"] == []

    def test_refresh_true_refreshes_before_the_first_call(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls = _patch_owner_token(
            monkeypatch,
            OwnerToken(
                token="fresh-token",
                scope=FULL_TOKEN,
                source="broker",
                refreshed=True,
                refresh_persisted=True,
            ),
        )
        seen = _patch_profile(monkeypatch, 200)

        body = client.get("/api/spotify/scope-probe", params={"refresh": "true"}).json()

        assert calls == [True]
        assert seen == ["fresh-token"]
        assert body["probe"]["refreshed"] is True
        assert body["scope_report"]["granted_scopes"] == list(
            sorted(spotify_scopes.REQUIRED_SCOPES)
        )

    def test_a_rejected_token_that_cannot_be_refreshed_is_reported_not_raised(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _patch_owner_token(
            monkeypatch,
            OwnerToken(token="stale-token", scope=READ_ONLY_TOKEN, source="broker"),
            OwnerToken(
                token=None,
                scope=None,
                source="broker",
                error="the broker's stored token document carries no access token",
            ),
        )
        _patch_profile(monkeypatch, 401)

        response = client.get("/api/spotify/scope-probe")

        assert response.status_code == 200
        body = response.json()
        assert body["probe"]["ok"] is False
        assert body["probe"]["status_code"] == 401
        assert "answered 401" in body["probe"]["error"]
        assert body["scope_report"]["measured"] is True
        assert body["scope_report"]["missing_scopes"] == list(WRITE_SCOPES)

    def test_without_any_token_it_says_so(self, client: TestClient, app: Any) -> None:
        _override_db(app, _FakeSession(token=None))

        body = client.get("/api/spotify/scope-probe").json()

        assert body["probe"]["ok"] is False
        assert body["probe"]["source"] == spotify_scopes.NO_SOURCE
        assert "no Spotify token available" in body["probe"]["error"]
        assert body["scope_report"]["measured"] is False
        assert body["scope_report"]["degrade"]["g2_archive_automations"] == "blocked"


# ── /api/spotify/capabilities ────────────────────────────────────────────────


class TestCapabilities:
    """Every hidden affordance carries the reason it is hidden."""

    def test_the_read_only_token_hides_three_affordances_with_reasons(
        self, client: TestClient, app: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _override_db(app, _FakeSession(token=None))
        _patch_owner_token(
            monkeypatch,
            OwnerToken(token="broker-token", scope=READ_ONLY_TOKEN, source="broker"),
        )

        body = client.get("/api/spotify/capabilities").json()

        assert body["measured"] is True
        assert body["missing_scopes"] == list(WRITE_SCOPES)
        assert body["capabilities"]["transport"]["enabled"] is False
        assert body["capabilities"]["transport"]["state"] == "hidden"
        assert (
            "user-modify-playback-state" in body["capabilities"]["transport"]["reason"]
        )
        assert body["capabilities"]["transport"]["blocked"] == []
        assert body["capabilities"]["profile"]["enabled"] is True
        assert body["capabilities"]["profile"]["reason"] is None
        assert body["degrade"]["items"]["D-9"]["state"] == "hidden"
        assert body["degrade"]["items"]["G-2"]["state"] == "blocked"

    def test_a_full_token_enables_every_affordance(
        self, client: TestClient, app: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _override_db(app, _FakeSession(token=None))
        _patch_owner_token(
            monkeypatch,
            OwnerToken(token="broker-token", scope=FULL_TOKEN, source="broker"),
        )

        body = client.get("/api/spotify/capabilities").json()

        assert body["granted_scopes"] == list(sorted(FULL_SCOPES))
        assert all(state["enabled"] for state in body["capabilities"].values())
        assert body["degrade"]["reconsent"]["state"] == "granted"

    def test_unmeasured_says_not_measured_rather_than_missing(
        self, client: TestClient, app: Any
    ) -> None:
        _override_db(app, _FakeSession(token=None))

        body = client.get("/api/spotify/capabilities").json()

        assert body["measured"] is False
        assert body["capabilities"]["transport"]["state"] == "not_measured"
        assert (
            body["capabilities"]["transport"]["reason"]
            == spotify_scopes.UNMEASURED_REASON
        )


# ── /api/spotify/me ──────────────────────────────────────────────────────────


class TestMe:
    """The owner's display name, through the token path the deployment uses."""

    def test_returns_the_display_name_from_the_broker_token(
        self, client: TestClient, app: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _override_db(app, _FakeSession(token=None))
        _patch_owner_token(
            monkeypatch,
            OwnerToken(token="broker-token", scope=FULL_TOKEN, source="broker"),
        )
        seen = _patch_profile(monkeypatch, 200)

        response = client.get("/api/spotify/me")

        assert response.status_code == 200
        body = response.json()
        assert body["display_name"] == "Luna Owner"
        assert body["product"] == "premium"
        assert body["source"] == spotify_scopes.BROKER_SOURCE
        assert seen == ["broker-token"]

    def test_falls_back_to_the_stored_pkce_row_without_a_broker(
        self, client: TestClient, app: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _override_db(app, _FakeSession(token=_stored_token()))
        seen = _patch_profile(monkeypatch, 200)

        body = client.get("/api/spotify/me").json()

        assert body["display_name"] == "Luna Owner"
        assert body["source"] == spotify_scopes.DATABASE_SOURCE
        assert seen == ["stored-token"]

    def test_an_expired_stored_row_is_refreshed_before_the_call(
        self, client: TestClient, app: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        expired = _stored_token(
            expires_at=datetime.now(timezone.utc).replace(tzinfo=None)
            - timedelta(hours=1)
        )
        _override_db(app, _FakeSession(token=expired))
        seen = _patch_profile(monkeypatch, 200)

        async def _refresh(refresh_token: str) -> dict[str, Any]:
            assert refresh_token == "stored-refresh"
            return {"access_token": "refreshed-token", "expires_in": 3600}

        monkeypatch.setattr(spotify_routes, "_refresh_access_token", _refresh)

        body = client.get("/api/spotify/me").json()

        assert body["source"] == spotify_scopes.DATABASE_SOURCE
        assert seen == ["refreshed-token"]
        assert expired.access_token == "refreshed-token"

    def test_without_any_token_anywhere_it_is_401(
        self, client: TestClient, app: Any
    ) -> None:
        _override_db(app, _FakeSession(token=None))

        response = client.get("/api/spotify/me")

        assert response.status_code == 401
        assert "Not authenticated" in response.json()["detail"]

    def test_spotify_rejecting_the_token_is_the_documented_502(
        self, client: TestClient, app: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _override_db(app, _FakeSession(token=None))
        _patch_owner_token(
            monkeypatch,
            OwnerToken(token="broker-token", scope=FULL_TOKEN, source="broker"),
        )
        _patch_profile(monkeypatch, 403)

        response = client.get("/api/spotify/me")

        assert response.status_code == 502
        assert "Spotify API error (403)" in response.json()["detail"]


# ── the write affordance ─────────────────────────────────────────────────────


class TestThePlaylistWrite:
    """D-9's write, hidden with a reason when the scope is measured missing."""

    def test_refused_with_the_stated_reason_when_the_scopes_are_missing(
        self, client: TestClient, app: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _override_db(app, _FakeSession(token=None))
        _patch_owner_token(
            monkeypatch,
            OwnerToken(token="broker-token", scope=READ_ONLY_TOKEN, source="broker"),
        )

        response = client.post(
            "/api/spotify/playlists/export",
            json={"name": "A-11", "tracks": [{"name": "x", "artist": "y"}]},
        )

        assert response.status_code == 403
        detail = response.json()["detail"]
        assert "playlist-modify-public" in detail
        assert "D-9" in detail
        assert "/api/export" in detail

    def test_not_refused_when_nothing_has_been_measured(
        self, client: TestClient, app: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from spotify_ai.services.spotify_service import (
            PlaylistExportResult,
            SpotifyService,
        )

        _override_db(app, _FakeSession(token=_stored_token()))
        monkeypatch.setattr(
            SpotifyService,
            "export_playlist",
            classmethod(
                lambda cls, **kwargs: PlaylistExportResult(
                    success=True, playlist_name="A-11", tracks_count=1
                )
            ),
        )

        response = client.post(
            "/api/spotify/playlists/export",
            json={"name": "A-11", "tracks": [{"name": "x", "artist": "y"}]},
        )

        assert response.status_code == 200
        assert response.json()["success"] is True

    def test_a_granted_write_scope_proceeds(
        self, client: TestClient, app: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from spotify_ai.services.spotify_service import (
            PlaylistExportResult,
            SpotifyService,
        )

        _override_db(app, _FakeSession(token=None))
        _patch_owner_token(
            monkeypatch,
            OwnerToken(token="broker-token", scope=FULL_TOKEN, source="broker"),
        )
        monkeypatch.setattr(
            SpotifyService,
            "export_playlist",
            classmethod(
                lambda cls, **kwargs: PlaylistExportResult(
                    success=True, playlist_name="A-11", tracks_count=1
                )
            ),
        )

        response = client.post(
            "/api/spotify/playlists/export",
            json={"name": "A-11", "tracks": [{"name": "x", "artist": "y"}]},
        )

        assert response.status_code == 200


# ── the app's startup read ───────────────────────────────────────────────────


class TestTheStartupWiring:
    """``app.state.queue_playback_enabled`` — the hook the B-6 macro reads."""

    def test_hidden_when_nothing_was_measured(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        app = create_app()
        with TestClient(app):
            assert app.state.queue_playback_enabled is False
            assert app.state.spotify_scope_report["measured"] is False

    def test_enabled_when_the_token_was_measured_granting_transport(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _patch_owner_token(
            monkeypatch,
            OwnerToken(token="broker-token", scope=FULL_TOKEN, source="broker"),
        )
        app = create_app()
        with TestClient(app):
            assert app.state.queue_playback_enabled is True
            assert (
                app.state.spotify_scope_report["capabilities"]["transport"]["enabled"]
                is True
            )

    def test_a_broker_fault_hides_rather_than_raises(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _explode(*args: Any, **kwargs: Any):
            raise RuntimeError("broker unreachable")

        monkeypatch.setattr(spotify_scopes, "load_owner_token", _explode)
        app = create_app()
        with TestClient(app) as client:
            assert app.state.queue_playback_enabled is False
            assert client.get("/health").status_code == 200


# ── the machine check itself ─────────────────────────────────────────────────


def _load_script() -> Any:
    spec = importlib.util.spec_from_file_location(
        "scope_status_under_test", SCRIPT_PATH
    )
    assert spec is not None and spec.loader is not None, "cannot load the script"
    module = importlib.util.module_from_spec(spec)
    sys.modules["scope_status_under_test"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def script() -> Any:
    return _load_script()


def _measurement(
    script: Any, scope_string: str, *, measured: bool = True
) -> dict[str, Any]:
    report = spotify_scopes.build_report(
        scope_string if measured else None,
        source=spotify_scopes.BROKER_SOURCE if measured else spotify_scopes.NO_SOURCE,
        checked_at=datetime(2026, 9, 28, 12, 0, tzinfo=UTC),
    )
    return {
        "url": "http://127.0.0.1:8765",
        "broker_status_code": 200,
        "probe_status_code": 200,
        "broker_status": {},
        "probe": {
            "ok": measured,
            "status_code": 200,
            "display_name": "Luna Owner",
            "product": "premium",
            "refreshed": False,
            "error": None,
        },
        "scope_report": report.as_dict(),
    }


class TestTheMachineCheck:
    """The script renders the table from the service's own report."""

    def test_render_writes_all_eleven_rows_and_names_what_is_missing(
        self, script: Any
    ) -> None:
        block = script.render(_measurement(script, READ_ONLY_TOKEN))

        assert block.startswith(script.START_MARKER)
        assert block.endswith(script.END_MARKER)
        assert block.count("| `") == 11
        for scope in FULL_SCOPES:
            assert f"`{scope}`" in block
        assert "**6 of 11 required scopes granted**" in block
        summary = block.split("**6 of 11 required scopes granted**")[1]
        for scope in WRITE_SCOPES:
            assert f"`{scope}`" in summary
        assert "D-9 write affordances hidden" in block
        assert "G-2 blocked" in block
        assert "one re-consent pending" in block
        assert "Luna Owner" in block

    def test_render_says_not_measured_instead_of_inventing_a_table(
        self, script: Any
    ) -> None:
        block = script.render(_measurement(script, "", measured=False))

        assert "**0 of 11 required scopes granted**" in block
        assert "scope string measured: no" in block
        assert block.count("| `") == 11

    def test_render_without_a_report_says_no_measurement_was_returned(
        self, script: Any
    ) -> None:
        block = script.render({"url": "http://x", "probe": {}, "scope_report": {}})

        assert "_no measurement was returned_" in block
        assert "**0 of 0 required scopes granted**" in block

    def test_refresh_document_replaces_only_the_marked_block(
        self, script: Any, tmp_path: Path
    ) -> None:
        document = tmp_path / "deployment-status.md"
        document.write_text(
            "# Status\n\nbefore\n\n"
            + script.START_MARKER
            + "\nold table\n"
            + script.END_MARKER
            + "\n\nafter\n"
        )

        outcome = script.refresh_document(
            document, script.render(_measurement(script, READ_ONLY_TOKEN))
        )

        assert outcome == "written"
        text = document.read_text()
        assert text.startswith("# Status\n\nbefore\n\n")
        assert text.endswith("\n\nafter\n")
        assert "old table" not in text
        assert "**6 of 11 required scopes granted**" in text

    def test_refresh_document_refuses_a_document_without_the_markers(
        self, script: Any, tmp_path: Path
    ) -> None:
        document = tmp_path / "deployment-status.md"
        document.write_text("# Status\n")

        assert script.refresh_document(document, "block") == "unmarked"
        assert document.read_text() == "# Status\n"

    def test_the_committed_document_carries_the_marker_block(self, script: Any) -> None:
        text = DOC_PATH.read_text()

        assert script.START_MARKER in text
        assert script.END_MARKER in text
        block = text.partition(script.START_MARKER)[2].partition(script.END_MARKER)[0]
        assert "scope" in block.lower()

    def test_an_unreachable_service_measures_nothing_and_changes_nothing(
        self, script: Any, tmp_path: Path
    ) -> None:
        document = tmp_path / "deployment-status.md"
        document.write_text(script.START_MARKER + "\nold\n" + script.END_MARKER + "\n")

        assert script.main(["--url", "http://127.0.0.1:1", "--doc", str(document)]) == 2
        assert document.read_text() == (
            script.START_MARKER + "\nold\n" + script.END_MARKER + "\n"
        )

    def test_no_write_measures_without_touching_the_document(
        self, script: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        document = tmp_path / "deployment-status.md"
        document.write_text(script.START_MARKER + "\nold\n" + script.END_MARKER + "\n")
        monkeypatch.setattr(
            script,
            "measure",
            lambda url, **kwargs: _measurement(script, READ_ONLY_TOKEN),
        )

        code = script.main(
            ["--url", "http://api.test", "--doc", str(document), "--no-write"]
        )

        assert code == 0
        assert "old" in document.read_text()

    def test_main_writes_the_table_when_the_service_answers(
        self, script: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        document = tmp_path / "deployment-status.md"
        document.write_text(script.START_MARKER + "\nold\n" + script.END_MARKER + "\n")
        monkeypatch.setattr(
            script,
            "measure",
            lambda url, **kwargs: _measurement(script, FULL_TOKEN),
        )

        code = script.main(["--url", "http://api.test", "--doc", str(document)])

        assert code == 0
        text = document.read_text()
        assert "old" not in text
        assert "**11 of 11 required scopes granted**" in text
        assert "G-2 available" in text
