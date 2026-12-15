"""Tests for the Appwrite Function ``spotify-oauth`` (spotify-oauth-function/main.py).

The function is deployed standalone (stdlib only), so it is loaded straight
from its path.  Loading it also asserts the module parses, which guards the
tuple form of the ``except`` clause in ``_json_response``.
"""

import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

FUNCTION_PATH = (
    Path(__file__).resolve().parent.parent / "spotify-oauth-function" / "main.py"
)

AW: dict[str, str] = {
    "endpoint": "https://fra.cloud.appwrite.io/v1",
    "project_id": "69e55525003b3a548682",
    "api_key": "test-key",
}

COLLECTION = "spotify_tokens"


def _load() -> Any:
    """Load the function module from disk under a stable module name."""
    spec = importlib.util.spec_from_file_location(
        "spotify_oauth_function", FUNCTION_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _AppwriteStub:
    """Records Appwrite REST calls and returns canned responses."""

    def __init__(
        self, module: Any, patch_status: int = 200, create_status: int = 201
    ) -> None:
        self.calls: list[tuple[str, str, dict | None]] = []
        self.patch_status = patch_status
        self.create_status = create_status
        module._aw_get = self._get
        module._aw_post = self._post
        module._aw_patch = self._patch
        module._aw_delete = self._delete

    def _record(self, method: str, path: str, payload: dict | None) -> tuple[int, dict]:
        self.calls.append((method, path, payload))
        return 200, {}

    def _get(self, config: dict, path: str) -> tuple[int, dict]:
        self.calls.append(("GET", path, None))
        return 200, {"documents": [{"$id": "current"}]}

    def _post(self, config: dict, path: str, payload: dict) -> tuple[int, dict]:
        self.calls.append(("POST", path, payload))
        return self.create_status, {}

    def _patch(self, config: dict, path: str, payload: dict) -> tuple[int, dict]:
        self.calls.append(("PATCH", path, payload))
        return self.patch_status, {}

    def _delete(self, config: dict, path: str) -> tuple[int, dict]:
        self.calls.append(("DELETE", path, None))
        return 204, {}

    @property
    def methods(self) -> list[str]:
        return [c[0] for c in self.calls]

    def find(self, method: str) -> list[tuple[str, str, dict | None]]:
        return [c for c in self.calls if c[0] == method]


class TestModule:
    def test_module_parses_and_exposes_endpoints(self) -> None:
        module = _load()
        assert callable(module.main)
        assert module.DB_ID == "lunaclone"
        assert callable(module._aw_patch)

    def test_json_response_survives_invalid_json(self) -> None:
        module = _load()
        status, payload = module._json_response(500, b"<html>boom</html>")
        assert status == 500
        assert payload == {"raw": "<html>boom</html>"}


class TestSaveToken:
    def test_existing_document_is_patched_not_recreated(self) -> None:
        module = _load()
        stub = _AppwriteStub(module)
        saved = module._save_token(
            AW,
            COLLECTION,
            {
                "access_token": "new-access",
                "refresh_token": "new-refresh",
                "token_type": "Bearer",
                "expires_in": 3600,
                "scope": "user-read-private",
            },
        )
        assert saved is True
        assert "PATCH" in stub.methods
        assert stub.find("POST") == []
        _method, path, payload = stub.find("PATCH")[0]
        assert path.endswith("/documents/current")
        assert payload["data"]["access_token"] == "new-access"
        assert payload["data"]["expires_at"]
        assert payload["data"]["scope"] == "user-read-private"

    def test_creation_is_used_when_the_document_is_missing(self) -> None:
        module = _load()
        stub = _AppwriteStub(module, patch_status=404)
        saved = module._save_token(
            AW, COLLECTION, {"access_token": "a", "refresh_token": "r"}
        )
        assert saved is True
        created = stub.find("POST")
        assert len(created) == 1
        assert created[0][2]["documentId"] == "current"

    def test_persist_failure_is_reported(self) -> None:
        module = _load()
        _AppwriteStub(module, patch_status=404, create_status=409)
        saved = module._save_token(
            AW, COLLECTION, {"access_token": "a", "refresh_token": "r"}
        )
        assert saved is False

    def test_expires_at_is_omitted_without_expires_in(self) -> None:
        module = _load()
        stub = _AppwriteStub(module)
        module._save_token(AW, COLLECTION, {"access_token": "a", "refresh_token": "r"})
        data = stub.find("PATCH")[0][2]["data"]
        assert "expires_at" not in data
        assert data["token_type"] == "Bearer"

    def test_scope_is_not_blanked_when_spotify_omits_it(self) -> None:
        module = _load()
        stub = _AppwriteStub(module)
        module._save_token(AW, COLLECTION, {"access_token": "a", "refresh_token": "r"})
        assert "scope" not in stub.find("PATCH")[0][2]["data"]

    def test_legacy_documents_are_deleted(self) -> None:
        module = _load()
        stub = _AppwriteStub(module)
        legacy = "abc123"

        def _get(config: dict, path: str) -> tuple[int, dict]:
            return 200, {"documents": [{"$id": "current"}, {"$id": legacy}]}

        module._aw_get = _get
        module._save_token(AW, COLLECTION, {"access_token": "a", "refresh_token": "r"})
        deletes = stub.find("DELETE")
        assert len(deletes) == 1
        assert deletes[0][1].endswith(legacy)


class TestRefresh:
    def test_refresh_persists_new_expiry_and_keeps_refresh_token(self) -> None:
        module = _load()
        stub = _AppwriteStub(module)

        def _get(config: dict, path: str) -> tuple[int, dict]:
            if path.endswith("/documents/current"):
                return 200, {
                    "data": {"access_token": "old", "refresh_token": "keep-me"}
                }
            return 200, {"documents": []}

        module._aw_get = _get
        module._spotify_post_form = (
            lambda url, data, client_id=None, client_secret=None: (
                200,
                {"access_token": "fresh", "expires_in": 3600, "token_type": "Bearer"},
            )
        )

        result = module.handle_refresh("cid", "secret", AW, COLLECTION)
        assert result["status"] == "ok"
        data = stub.find("PATCH")[0][2]["data"]
        assert data["access_token"] == "fresh"
        assert data["refresh_token"] == "keep-me"
        assert data["expires_at"]

    def test_refresh_without_stored_refresh_token_errors(self) -> None:
        module = _load()
        _AppwriteStub(module)

        def _get(config: dict, path: str) -> tuple[int, dict]:
            return 200, {"data": {"access_token": "old"}}

        module._aw_get = _get
        result = module.handle_refresh("cid", "secret", AW, COLLECTION)
        assert result["status"] == "error"

    def test_failed_spotify_call_is_surfaced(self) -> None:
        module = _load()
        _AppwriteStub(module)

        def _get(config: dict, path: str) -> tuple[int, dict]:
            return 200, {"data": {"access_token": "old", "refresh_token": "r"}}

        module._aw_get = _get
        module._spotify_post_form = (
            lambda url, data, client_id=None, client_secret=None: (
                400,
                {"error": "invalid_grant"},
            )
        )
        result = module.handle_refresh("cid", "secret", AW, COLLECTION)
        assert result["status"] == "error"
        assert "invalid_grant" in result["detail"]


class TestLogin:
    def test_login_url_carries_pkce_and_registered_redirect(self) -> None:
        module = _load()
        stub = _AppwriteStub(module)
        result = module.handle_login(AW, "pkce_states")
        assert "accounts.spotify.com/authorize" in result["auth_url"]
        assert "code_challenge_method=S256" in result["auth_url"]
        assert "auth.lunaclone.me%2Fcallback" in result["auth_url"]
        assert stub.find("POST"), "PKCE state must be stored before redirecting"

    def test_login_requests_roadmap_write_and_player_scopes(self) -> None:
        from urllib.parse import parse_qs, urlsplit

        module = _load()
        _AppwriteStub(module)
        result = module.handle_login(AW, "pkce_states")
        scopes = set(parse_qs(urlsplit(result["auth_url"]).query)["scope"][0].split())
        assert {
            "user-follow-modify",
            "user-library-modify",
            "user-modify-playback-state",
            "user-read-playback-state",
            "user-read-currently-playing",
            "playlist-modify-private",
            "playlist-modify-public",
            "playlist-read-collaborative",
        } <= scopes

    def test_pkce_state_is_stored_before_redirect(self) -> None:
        module = _load()
        stub = _AppwriteStub(module)
        result = module.handle_login(AW, "pkce_states")
        stored = stub.find("POST")
        assert len(stored) == 1
        assert stored[0][1].endswith("/collections/pkce_states/documents")
        assert stored[0][2]["documentId"] == result["state"]
        assert "code_verifier" in stored[0][2]["data"]


# Permissions that would expose a secret to any anonymous caller (the Appwrite
# project id alone is public in client apps, so `read("any")`/`write("any")` on
# an OAuth collection is equivalent to publishing the secret).
_ANONYMOUS = {
    'read("any")',
    'write("any")',
    'read("role:all")',
    'write("role:all")',
}


class _NotFoundGetStub(_AppwriteStub):
    """Stub whose GET 404s so collection-creation paths are exercised."""

    def _get(self, config: dict, path: str) -> tuple[int, dict]:  # noqa: ARG002
        self.calls.append(("GET", path, None))
        return 404, {"message": "collection not found"}


class TestNoAnonymousPermissions:
    """Regression: token/PKCE data must never be anonymously reachable.

    The deployed collections were created with ``read("any")``/``write("any")``
    and ``documentSecurity=false``, so an unauthenticated GET of
    ``/databases/lunaclone/collections/pkce_states/documents`` returned live
    ``code_verifier`` values.  The function must request no public access.
    """

    def test_tokens_collection_creation_grants_no_anonymous_access(self) -> None:
        module = _load()
        stub = _NotFoundGetStub(module)
        assert module._ensure_tokens_collection(AW) == COLLECTION
        created = stub.find("POST")
        assert created, "collection creation must be attempted"
        payload = created[0][2]
        assert payload is not None
        assert set(payload["permissions"]).isdisjoint(_ANONYMOUS)
        assert payload["documentSecurity"] is False
        assert any(a["key"] == "refresh_token" for a in payload["attributes"])

    def test_pkce_collection_creation_grants_no_anonymous_access(self) -> None:
        module = _load()
        stub = _NotFoundGetStub(module)
        assert module._ensure_pkce_collection(AW) == "pkce_states"
        created = stub.find("POST")
        payload = created[0][2]
        assert payload is not None
        assert set(payload["permissions"]).isdisjoint(_ANONYMOUS)
        assert any(a["key"] == "code_verifier" for a in payload["attributes"])

    def test_stored_token_document_grants_no_anonymous_access(self) -> None:
        module = _load()
        stub = _AppwriteStub(module, patch_status=404)
        module._save_token(AW, COLLECTION, {"access_token": "a", "refresh_token": "r"})
        created = [c for c in stub.find("POST") if c[1].endswith("/documents")]
        assert created, "token creation path must run when PATCH 404s"
        payload = created[0][2]
        assert payload is not None
        assert set(payload.get("permissions") or []).isdisjoint(_ANONYMOUS)

    def test_stored_pkce_document_grants_no_anonymous_access(self) -> None:
        module = _load()
        stub = _AppwriteStub(module)
        module.handle_login(AW, "pkce_states")
        stored = [
            c
            for c in stub.find("POST")
            if c[1].endswith("/collections/pkce_states/documents")
        ]
        assert stored, "login must persist the PKCE state"
        stored_payload = stored[0][2]
        assert stored_payload is not None
        assert set(stored_payload.get("permissions") or []).isdisjoint(_ANONYMOUS)


class TestPkceExpiry:
    """Stored ``expires_at`` must actually be enforced on lookup."""

    def test_expired_state_is_rejected_and_purged(self) -> None:
        module = _load()
        stub = _AppwriteStub(module)
        module._aw_get = lambda config, path: (
            200,
            {"data": {"code_verifier": "v", "expires_at": "2020-01-01T00:00:00+00:00"}},
        )
        assert module._get_pkce_state(AW, "pkce_states", "st") is None
        assert stub.find("DELETE"), "expired state must be purged"

    def test_naive_past_expiry_is_rejected(self) -> None:
        module = _load()
        _AppwriteStub(module)
        module._aw_get = lambda config, path: (
            200,
            {"state": "s", "code_verifier": "v", "expires_at": "2020-01-01T00:00:00"},
        )
        assert module._get_pkce_state(AW, "pkce_states", "s") is None

    def test_state_without_expiry_is_rejected(self) -> None:
        module = _load()
        stub = _AppwriteStub(module)
        module._aw_get = lambda config, path: (200, {"code_verifier": "v"})
        assert module._get_pkce_state(AW, "pkce_states", "s") is None
        assert stub.find("DELETE")

    def test_fresh_state_is_returned(self) -> None:
        module = _load()
        _AppwriteStub(module)
        future = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
        module._aw_get = lambda config, path: (
            200,
            {"data": {"code_verifier": "verifier", "expires_at": future}},
        )
        assert module._get_pkce_state(AW, "pkce_states", "s") == "verifier"

    def test_missing_document_is_none(self) -> None:
        module = _load()
        _AppwriteStub(module)
        module._aw_get = lambda config, path: (404, {})
        assert module._get_pkce_state(AW, "pkce_states", "s") is None
