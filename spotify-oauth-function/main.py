"""Appwrite Function — Spotify OAuth handler (zero external dependencies).

Handles the Spotify PKCE OAuth flow from within Appwrite Cloud.
Uses ONLY Python 3.14 standard library — no third-party packages needed.
Communicates with Appwrite services via direct REST API calls.

Endpoints:
  GET  /login         — redirect to Spotify authorization (302)
  GET  /callback      — exchange code for token (from Spotify redirect)
  GET  /refresh       — refresh stored access token
  GET  /me            — test Spotify /v1/me endpoint
"""

import base64
import hashlib
import json
import os
import secrets
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

# ── Constants ──────────────────────────────────────────────────────────────

SPOTIFY_AUTH_URL = "https://accounts.spotify.com/authorize"
SPOTIFY_TOKEN_URL = "https://accounts.spotify.com/api/token"
SPOTIFY_API_BASE = "https://api.spotify.com/v1"
SCOPES = "user-read-private user-read-email user-top-read user-read-recently-played playlist-read-private playlist-read-collaborative playlist-modify-public playlist-modify-private user-read-playback-state user-read-currently-playing user-modify-playback-state user-library-read user-library-modify user-follow-read user-follow-modify"

DB_ID = "lunaclone"
TOKENS_COLLECTION_ID = "spotify_tokens"
PKCE_COLLECTION_ID = "pkce_states"
REDIRECT_URI = "https://auth.lunaclone.me/callback"


# ── Generic HTTP helper (stdlib only) ──────────────────────────────────────


def _request(
    method: str,
    url: str,
    headers: dict | None = None,
    body: bytes | None = None,
    timeout: int = 15,
) -> tuple[int, bytes | None]:
    """Make an HTTP request, return (status_code, response_bytes)."""
    req = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except urllib.error.URLError as e:
        return 0, str(e.reason).encode()


def _json_response(status: int, data: bytes | None) -> tuple[int, dict]:
    """Parse response bytes as JSON, return (status, dict)."""
    if data:
        try:
            return status, json.loads(data.decode(errors="replace"))
        except json.JSONDecodeError, ValueError:
            return status, {"raw": data.decode(errors="replace")}
    return status, {}


# ── Appwrite REST API helpers ──────────────────────────────────────────────


def _aw_headers(config: dict) -> dict:
    """Build common headers for Appwrite API calls."""
    return {
        "X-Appwrite-Project": config["project_id"],
        "X-Appwrite-Key": config["api_key"],
        "Content-Type": "application/json",
    }


def _aw_get(config: dict, path: str) -> tuple[int, dict]:
    """GET from Appwrite REST API."""
    status, data = _request("GET", f"{config['endpoint']}{path}", _aw_headers(config))
    return _json_response(status, data)


def _aw_post(config: dict, path: str, payload: dict) -> tuple[int, dict]:
    """POST JSON to Appwrite REST API."""
    status, data = _request(
        "POST",
        f"{config['endpoint']}{path}",
        _aw_headers(config),
        json.dumps(payload).encode(),
    )
    return _json_response(status, data)


def _aw_delete(config: dict, path: str) -> tuple[int, dict]:
    """DELETE from Appwrite REST API."""
    status, data = _request(
        "DELETE", f"{config['endpoint']}{path}", _aw_headers(config)
    )
    return _json_response(status, data)


def _aw_patch(config: dict, path: str, payload: dict) -> tuple[int, dict]:
    """PATCH (partial update) an existing Appwrite document."""
    status, data = _request(
        "PATCH",
        f"{config['endpoint']}{path}",
        _aw_headers(config),
        json.dumps(payload).encode(),
    )
    return _json_response(status, data)


# ── Spotify HTTP helpers ───────────────────────────────────────────────────


def _spotify_post_form(
    url: str, data: dict, client_id: str | None = None, client_secret: str | None = None
) -> tuple[int, dict]:
    """POST form-encoded data to Spotify, return (status, parsed_dict)."""
    body = urllib.parse.urlencode(data).encode()
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    if client_id and client_secret:
        auth_str = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
        headers["Authorization"] = f"Basic {auth_str}"
    status, data = _request("POST", url, headers, body)
    return _json_response(status, data)


def _spotify_get(url: str, bearer_token: str) -> tuple[int, dict]:
    """GET JSON from Spotify with Bearer auth, return (status, parsed_dict)."""
    headers = {"Authorization": f"Bearer {bearer_token}"}
    status, data = _request("GET", url, headers)
    return _json_response(status, data)


# ── PKCE ───────────────────────────────────────────────────────────────────


def _generate_pkce_pair() -> tuple[str, str]:
    """Generate code_verifier and S256 code_challenge."""
    code_verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(code_verifier.encode()).digest()
    code_challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    return code_verifier, code_challenge


# ── Collection management ──────────────────────────────────────────────────


def _ensure_collection(
    aw: dict, collection_id: str, name: str, attributes: list[dict]
) -> str | None:
    """Create an Appwrite collection with attributes if it doesn't exist.

    Collections hold OAuth secrets (refresh tokens, PKCE code_verifiers), so
    they are created with NO public permissions: only the project API key
    (used by this function and by the web app's broker client) may read or
    write them.  ``documentSecurity`` stays off so documents inherit the
    collection's (empty) permission set rather than granting their own.

    Returns the collection ID on success, ``None`` on failure.
    """
    # Try to get existing collection first
    status, data = _aw_get(aw, f"/databases/{DB_ID}/collections/{collection_id}")
    if status == 200:
        return collection_id

    # Create collection with attributes inline
    status, data = _aw_post(
        aw,
        f"/databases/{DB_ID}/collections",
        {
            "collectionId": collection_id,
            "name": name,
            # Never grant anonymous access to token/PKCE collections.
            "permissions": [],
            "documentSecurity": False,
            "enabled": True,
            "attributes": attributes,
        },
    )

    if status in (200, 201, 409):
        return collection_id

    print(f"Failed to create collection {collection_id}: {status} {data}")
    return None


def _ensure_tokens_collection(aw: dict) -> str | None:
    """Create the spotify_tokens collection if it doesn't exist."""
    return _ensure_collection(
        aw,
        TOKENS_COLLECTION_ID,
        "Spotify Tokens",
        [
            {"key": "access_token", "type": "string", "size": 4096, "required": True},
            {"key": "refresh_token", "type": "string", "size": 4096, "required": True},
            {"key": "token_type", "type": "string", "size": 32, "required": True},
            {"key": "expires_at", "type": "datetime", "required": False},
            {"key": "scope", "type": "string", "size": 1024, "required": False},
        ],
    )


def _ensure_pkce_collection(aw: dict) -> str | None:
    """Create the pkce_states collection if it doesn't exist."""
    return _ensure_collection(
        aw,
        PKCE_COLLECTION_ID,
        "PKCE States",
        [
            {"key": "state", "type": "string", "size": 256, "required": True},
            {"key": "code_verifier", "type": "string", "size": 512, "required": True},
            {"key": "expires_at", "type": "datetime", "required": False},
        ],
    )


# ── PKCE state management ─────────────────────────────────────────────────


def _parse_datetime(value: object) -> datetime | None:
    """Parse an Appwrite datetime string (``Z`` or offset) into aware UTC."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _save_pkce_state(aw: dict, col_id: str, state: str, code_verifier: str) -> None:
    """Store PKCE state → code_verifier mapping in the database.

    Uses the state itself as the document ID so it can be retrieved
    directly by ID (the list-documents endpoint omits custom attribute
    data, making client-side filtering unreliable).

    Entries expire after 10 minutes to prevent replay attacks.

    No ``permissions`` are set: the document inherits the collection's
    (empty) permission set, so the code_verifier is never anonymously
    readable or writable.  This function reads it back with the project
    API key, which bypasses document permissions.
    """
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=10)
    _aw_post(
        aw,
        f"/databases/{DB_ID}/collections/{col_id}/documents",
        {
            "documentId": state,
            "data": {
                "state": state,
                "code_verifier": code_verifier,
                "expires_at": expires_at.isoformat(),
            },
        },
    )


def _get_pkce_state(aw: dict, col_id: str, state: str) -> str | None:
    """Look up code_verifier by state, fetching the document directly by ID.

    Appwrite's list-documents endpoint does not return the custom
    attribute data nested under ``data`` — only the single-document
    endpoint does.  By using the state as the document ID we avoid
    needing to list-and-filter entirely.

    Expired entries are deleted and rejected: the stored ``expires_at`` is
    enforced here so a leaked/replayed state cannot be redeemed after the
    documented 10-minute window.
    """
    status, data = _aw_get(
        aw,
        f"/databases/{DB_ID}/collections/{col_id}/documents/{state}",
    )
    if status != 200:
        return None

    inner = data.get("data") or {}
    expires_at = _parse_datetime(data.get("expires_at") or inner.get("expires_at"))
    if expires_at is None or datetime.now(timezone.utc) >= expires_at:
        _delete_pkce_state(aw, col_id, state)
        return None

    return data.get("code_verifier") or inner.get("code_verifier") or None


def _delete_pkce_state(aw: dict, col_id: str, state: str) -> None:
    """Delete PKCE state entry by document ID (state itself)."""
    status, _ = _aw_delete(
        aw,
        f"/databases/{DB_ID}/collections/{col_id}/documents/{state}",
    )


# ── Token storage via Appwrite REST API ────────────────────────────────────


def _save_token(aw: dict, col_id: str, token_data: dict) -> bool:
    """Persist the token pair into the fixed ``current`` document.

    The document is PATCHed when it already exists.  Re-creating it with
    ``documentId="current"`` returns 409 (document_already_exists) and the
    refreshed token is silently dropped — consumers then keep reading the
    stale access token until the document is replaced.  Only create the
    document when the update reports it is missing.

    Returns True when the token was persisted.
    """
    # Delete legacy documents (created with random IDs before the fix)
    status, data = _aw_get(aw, f"/databases/{DB_ID}/collections/{col_id}/documents")
    if status == 200:
        for doc in data.get("documents", []):
            if doc["$id"] != "current":
                _aw_delete(
                    aw,
                    f"/databases/{DB_ID}/collections/{col_id}/documents/{doc['$id']}",
                )

    fields: dict = {
        "access_token": token_data.get("access_token", ""),
        "refresh_token": token_data.get("refresh_token", ""),
        "token_type": token_data.get("token_type", "Bearer"),
    }
    expires_in = token_data.get("expires_in")
    if expires_in:
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=int(expires_in))
        fields["expires_at"] = expires_at.isoformat()
    if token_data.get("scope"):
        fields["scope"] = token_data["scope"]

    doc_path = f"/databases/{DB_ID}/collections/{col_id}/documents/current"
    patch_status, patch_data = _aw_patch(aw, doc_path, {"data": fields})
    if patch_status == 200:
        return True

    create_status, create_data = _aw_post(
        aw,
        f"/databases/{DB_ID}/collections/{col_id}/documents",
        {
            "documentId": "current",
            "data": fields,
        },
    )
    if create_status not in (200, 201):
        # Surface the failure instead of pretending the token was stored.
        print(
            f"token persist failed: patch={patch_status} {patch_data} "
            f"create={create_status} {create_data}"
        )
        return False
    return True


def _get_token(aw: dict, col_id: str) -> dict | None:
    """Return the stored token, or None.

    Uses a fixed document ID (``current``) so the nested ``data`` fields
    are returned by the single-document endpoint (the list-documents
    endpoint omits custom attribute data).
    """
    status, data = _aw_get(
        aw,
        f"/databases/{DB_ID}/collections/{col_id}/documents/current",
    )
    if status == 200:
        inner = data.get("data") or {}
        return {
            "access_token": data.get("access_token", "")
            or inner.get("access_token", ""),
            "refresh_token": data.get("refresh_token", "")
            or inner.get("refresh_token", ""),
            "expires_at": data.get("expires_at") or inner.get("expires_at"),
            "token_type": data.get("token_type", "Bearer")
            or inner.get("token_type", "Bearer"),
        }
    return None


# ── Handlers ───────────────────────────────────────────────────────────────


def handle_login(aw: dict, pkce_col_id: str) -> dict:
    """Generate PKCE params, store state in DB, return auth URL."""
    code_verifier, code_challenge = _generate_pkce_pair()
    state = secrets.token_urlsafe(24)  # 32 chars — fits Appwrite's 36-char doc ID limit
    client_id = os.environ.get("SPOTIFY_CLIENT_ID", "")

    # Store state → code_verifier in Appwrite DB so the callback can look it up
    _save_pkce_state(aw, pkce_col_id, state, code_verifier)

    params = {
        "response_type": "code",
        "client_id": client_id,
        "scope": SCOPES,
        "redirect_uri": REDIRECT_URI,
        "state": state,
        "code_challenge_method": "S256",
        "code_challenge": code_challenge,
    }
    auth_url = f"{SPOTIFY_AUTH_URL}?{urllib.parse.urlencode(params)}"

    return {"status": "redirect", "auth_url": auth_url, "state": state}


def handle_callback(
    client_id: str,
    client_secret: str,
    aw: dict,
    col_id: str,
    pkce_col_id: str,
    params: dict,
) -> dict:
    """Exchange authorization code for tokens and store them.

    The code_verifier is looked up from the Appwrite DB using the ``state``
    parameter that Spotify returns in the redirect.
    """
    code = params.get("code")
    error = params.get("error")
    state = params.get("state", "")

    if error:
        return {"status": "error", "detail": f"Spotify error: {error}"}

    if not code:
        return {"status": "error", "detail": "No authorization code provided"}

    if not state:
        return {"status": "error", "detail": "No state parameter provided"}

    # Look up the code_verifier from the PKCE state store
    code_verifier = _get_pkce_state(aw, pkce_col_id, state)
    if not code_verifier:
        return {
            "status": "error",
            "detail": "Invalid or expired state parameter. Please start the login flow again.",
        }

    # Delete the PKCE state entry — single-use only
    _delete_pkce_state(aw, pkce_col_id, state)

    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": REDIRECT_URI,
        "client_id": client_id,
        "code_verifier": code_verifier,
    }

    status_code, token_data = _spotify_post_form(
        SPOTIFY_TOKEN_URL, data, client_id=client_id, client_secret=client_secret
    )

    if status_code != 200:
        return {
            "status": "error",
            "detail": f"Token exchange failed: {status_code} {token_data}",
        }

    _save_token(aw, col_id, token_data)

    return {
        "status": "ok",
        "message": "Authentication successful",
        "expires_in": token_data.get("expires_in"),
    }


def handle_refresh(client_id: str, client_secret: str, aw: dict, col_id: str) -> dict:
    """Refresh the stored access token."""
    token = _get_token(aw, col_id)
    if not token or not token.get("refresh_token"):
        return {
            "status": "error",
            "detail": "No refresh token available. Authenticate first.",
        }

    data = {
        "grant_type": "refresh_token",
        "refresh_token": token["refresh_token"],
        "client_id": client_id,
    }

    status_code, token_data = _spotify_post_form(
        SPOTIFY_TOKEN_URL, data, client_id=client_id, client_secret=client_secret
    )

    if status_code != 200:
        return {
            "status": "error",
            "detail": f"Token refresh failed: {status_code} {token_data}",
        }

    if "refresh_token" not in token_data or not token_data["refresh_token"]:
        token_data["refresh_token"] = token["refresh_token"]

    _save_token(aw, col_id, token_data)

    return {
        "status": "ok",
        "message": "Token refreshed",
    }


def handle_me(client_id: str, client_secret: str, aw: dict, col_id: str) -> dict:
    """Call Spotify /v1/me with the stored token."""
    token = _get_token(aw, col_id)
    if not token or not token.get("access_token"):
        return {
            "status": "error",
            "detail": "Not authenticated. Authenticate first.",
        }

    # Check expiry and auto-refresh if needed
    expires_at_str = token.get("expires_at")
    if expires_at_str:
        try:
            expires_at = datetime.fromisoformat(expires_at_str.rstrip("Z"))
            if datetime.now(timezone.utc) >= expires_at.replace(tzinfo=timezone.utc):
                if token.get("refresh_token"):
                    data = {
                        "grant_type": "refresh_token",
                        "refresh_token": token["refresh_token"],
                        "client_id": client_id,
                    }
                    status_code, td = _spotify_post_form(
                        SPOTIFY_TOKEN_URL,
                        data,
                        client_id=client_id,
                        client_secret=client_secret,
                    )
                    if status_code == 200:
                        if "refresh_token" not in td or not td["refresh_token"]:
                            td["refresh_token"] = token["refresh_token"]
                        _save_token(aw, col_id, td)
                        token["access_token"] = td.get(
                            "access_token", token["access_token"]
                        )
                else:
                    return {
                        "status": "error",
                        "detail": "Token expired, no refresh token",
                    }
        except Exception:
            pass

    status_code, data = _spotify_get(f"{SPOTIFY_API_BASE}/me", token["access_token"])

    if status_code != 200:
        return {
            "status": "error",
            "detail": f"Spotify API error: {status_code} {data}",
        }

    return {"status": "ok", "data": data}


# ── Main entrypoint ────────────────────────────────────────────────────────


def main(context) -> None:
    """Appwrite Function entry point.

    IMPORTANT: All response methods MUST be returned:
      return context.res.json(data, status)
      return context.res.send(body, status, headers)
      return context.res.redirect(url, status)
    """
    try:
        context.log(
            f"Request: {context.req.method} {context.req.path}"
            f" query={context.req.query}"
        )

        # Load config from environment (function vars are injected as OS env vars)
        client_id = os.environ.get("SPOTIFY_CLIENT_ID", "")
        client_secret = os.environ.get("SPOTIFY_CLIENT_SECRET", "")
        aw_api_key = os.environ.get("APPWRITE_API_KEY", "")
        aw_project_id = os.environ.get("APPWRITE_PROJECT_ID", "69e55525003b3a548682")

        if not client_id or not client_secret:
            return context.res.json(
                {"error": "Spotify credentials not configured"}, 500
            )

        if not aw_api_key:
            return context.res.json({"error": "Appwrite API key not configured"}, 500)

        # Appwrite config for REST API calls
        aw = {
            "endpoint": "https://fra.cloud.appwrite.io/v1",
            "project_id": aw_project_id,
            "api_key": aw_api_key,
        }

        # Ensure both collections exist
        tokens_col_id = _ensure_tokens_collection(aw)
        pkce_col_id = _ensure_pkce_collection(aw)

        if tokens_col_id is None:
            return context.res.json(
                {"error": "Failed to setup database collection"}, 500
            )

        path = context.req.path
        query = context.req.query or {}

        if path in ("/login", "/api/spotify/login"):
            if pkce_col_id is None:
                return context.res.json(
                    {"error": "Failed to setup PKCE state collection"}, 500
                )
            result = handle_login(aw, pkce_col_id)
            # Return a proper 302 redirect so the browser goes to Spotify
            return context.res.redirect(result["auth_url"])

        elif path in ("/callback", "/api/spotify/callback"):
            params: dict[str, str] = {}
            params.update(query)
            try:
                if context.req.body:
                    body = context.req.body
                    if isinstance(body, str):
                        params.update(json.loads(body))
                    elif isinstance(body, dict):
                        params.update(body)
            except Exception:
                pass

            if pkce_col_id is None:
                return context.res.json(
                    {"error": "Failed to setup PKCE state collection"}, 500
                )
            result = handle_callback(
                client_id, client_secret, aw, tokens_col_id, pkce_col_id, params
            )
            status = 200 if result["status"] == "ok" else 400
            return context.res.json(result, status)

        elif path in ("/refresh", "/api/spotify/refresh"):
            result = handle_refresh(client_id, client_secret, aw, tokens_col_id)
            status = 200 if result["status"] == "ok" else 400
            return context.res.json(result, status)

        elif path in ("/me", "/api/spotify/me"):
            result = handle_me(client_id, client_secret, aw, tokens_col_id)
            status = 200 if result["status"] == "ok" else 400
            return context.res.json(result, status)

        elif path in ("/", ""):
            return context.res.json(
                {
                    "service": "Spotify OAuth",
                    "endpoints": ["/login", "/callback", "/refresh", "/me"],
                    "status": "running",
                }
            )

        else:
            return context.res.json({"error": f"Not found: {path}"}, 404)

    except Exception as e:
        context.log(f"FATAL: {e}")
        return context.res.json(
            {"error": "Internal server error", "detail": str(e)}, 500
        )
