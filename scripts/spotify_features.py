#!/usr/bin/env python3
"""Spotify audio features — playlist creation + feature fetch + DB upsert.

Usage:
    1. Set SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET in .env
    2. Visit http://localhost:8765/api/spotify/login in your browser
    3. uv run python3 scripts/spotify_features.py playlist   # create the playlist
    4. uv run python3 scripts/spotify_features.py fetch      # fetch features → DB
    5. uv run python3 scripts/spotify_features.py status     # check coverage
"""

import argparse
import base64
import hashlib
import http.server
import json
import os
import secrets
import sys
import time
import threading
import urllib.parse
import webbrowser
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from spotify_ai.db.session import sync_engine
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert as pg_insert

# ── Config ──────────────────────────────────────────────────────────────────
SPOTIFY_AUTH_URL = "https://accounts.spotify.com/authorize"
SPOTIFY_TOKEN_URL = "https://accounts.spotify.com/api/token"
SPOTIFY_API = "https://api.spotify.com/v1"
REDIRECT_URI = "http://localhost:8765/api/spotify/callback"
SCOPES = "playlist-modify-private playlist-modify-public playlist-read-private"
BATCH_SIZE = 100  # Spotify limit per playlist add-and-remove call

logger = print  # small helper


# ── Helpers ─────────────────────────────────────────────────────────────────


def _get_client_creds() -> tuple[str, str]:
    """Read SPOTIFY_CLIENT_ID and _SECRET from .env or environment."""
    env_path = Path(__file__).resolve().parent.parent / ".env"
    if env_path.exists():
        for line in env_path.read_text().splitlines():
            line = line.strip()
            if "=" not in line or line.startswith("#"):
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())

    cid = os.environ.get("SPOTIFY_CLIENT_ID", "").strip()
    sec = os.environ.get("SPOTIFY_CLIENT_SECRET", "").strip()

    if not cid or not sec:
        logger("❌ SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET must be set in .env")
        logger("   Get credentials at https://developer.spotify.com/dashboard")
        sys.exit(1)

    return cid, sec


def _create_tokens_table(conn) -> None:
    """Create the spotify_tokens table if it doesn't exist."""
    conn.execute(
        text("""
        CREATE TABLE IF NOT EXISTS spotify_tokens (
            id SERIAL PRIMARY KEY,
            access_token TEXT NOT NULL,
            refresh_token TEXT NOT NULL DEFAULT '',
            token_type VARCHAR(32) NOT NULL DEFAULT 'Bearer',
            expires_at TIMESTAMP WITH TIME ZONE,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
        )
        """)
    )
    conn.commit()


def _get_stored_token(conn) -> tuple[str, str, datetime | None]:
    """Get (access_token, refresh_token, expires_at) from DB."""
    r = conn.execute(
        text(
            "SELECT access_token, refresh_token, expires_at "
            "FROM spotify_tokens ORDER BY id DESC LIMIT 1"
        )
    )
    row = r.fetchone()
    if row is None:
        return ("", "", None)
    return row


def _save_token(
    conn, access_token: str, refresh_token: str, expires_at: datetime | None
) -> None:
    """Persist token pair to the DB."""
    conn.execute(
        text("""
            INSERT INTO spotify_tokens (access_token, refresh_token, expires_at)
            VALUES (:at, :rt, :ea)
        """),
        {"at": access_token, "rt": refresh_token, "ea": expires_at},
    )
    conn.commit()


def _refresh_access_token(
    client_id: str, client_secret: str, refresh_token: str
) -> dict[str, Any]:
    """Refresh an expired access token."""
    data = {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": client_id,
    }
    auth = httpx.BasicAuth(client_id, client_secret)
    resp = httpx.post(SPOTIFY_TOKEN_URL, data=data, auth=auth)
    resp.raise_for_status()
    return resp.json()


def _get_valid_token(client_id: str, client_secret: str, conn) -> str:
    """Return a valid access token, refreshing if needed."""
    access_token, refresh_token, expires_at = _get_stored_token(conn)

    if not access_token:
        logger("❌ No token stored. Authenticate via the web app:")
        logger(
            "   1. Start the server: uv run uvicorn spotify_ai.api.main:create_app --factory --port 8765"
        )
        logger("   2. Visit http://localhost:8765/api/spotify/login")
        logger("   3. Re-run this script after authenticating")
        sys.exit(1)

    needs_refresh = (
        expires_at and datetime.now(timezone.utc).replace(tzinfo=None) >= expires_at
    )
    if needs_refresh and refresh_token:
        logger("↻ Token expired — refreshing...")
        data = _refresh_access_token(client_id, client_secret, refresh_token)
        access_token = data.get("access_token", access_token)
        new_refresh = data.get("refresh_token", refresh_token)
        expires_in = data.get("expires_in")
        if expires_in:
            expires_at = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(
                seconds=int(expires_in)
            )
        else:
            expires_at = None
        _save_token(conn, access_token, new_refresh, expires_at)
        logger("✓ Token refreshed")

    return access_token


# ── Status ──────────────────────────────────────────────────────────────────


def cmd_status() -> None:
    """Show audio-features coverage stats."""
    with sync_engine.connect() as conn:
        r = conn.execute(
            text("""
            SELECT
              COUNT(*) AS total_tracks,
              COUNT(tf.track_id) AS with_features,
              COUNT(*) - COUNT(tf.track_id) AS missing
            FROM tracks t
            LEFT JOIN track_features tf ON tf.track_id = t.id
        """)
        )
        row = r.fetchone()
        logger(
            f"Tracks: {row.total_tracks} total, "
            f"{row.with_features} with features, "
            f"{row.missing} missing"
        )

        r = conn.execute(
            text("""
            SELECT COUNT(DISTINCT t.id) FROM tracks t
            JOIN listening_history lh ON lh.track_id = t.id
            LEFT JOIN track_features tf ON tf.track_id = t.id
            WHERE tf.track_id IS NULL
              AND t.spotify_uri LIKE 'spotify:track:%'
        """)
        )
        played_missing = r.scalar()
        logger(f"Played tracks missing features: {played_missing}")

        r = conn.execute(
            text("""
            SELECT COUNT(*) FROM information_schema.tables
            WHERE table_name = 'spotify_tokens'
        """)
        )
        has_tokens = r.scalar() > 0
        if has_tokens:
            r = conn.execute(text("SELECT count(*) FROM spotify_tokens"))
            logger(f"Stored tokens: {r.scalar()}")
        else:
            logger("No spotify_tokens table (authenticate via /api/spotify/login)")


# ── Playlist Creation ───────────────────────────────────────────────────────


def cmd_playlist() -> None:
    """Create a private Spotify playlist with all tracks missing features."""
    client_id, client_secret = _get_client_creds()

    with sync_engine.connect() as conn:
        _create_tokens_table(conn)
        token = _get_valid_token(client_id, client_secret, conn)

        # Get all played tracks missing features
        r = conn.execute(
            text("""
            SELECT DISTINCT t.spotify_uri, t.name AS track_name,
                   a.name AS artist_name
            FROM tracks t
            JOIN listening_history lh ON lh.track_id = t.id
            JOIN artists a ON a.id = t.artist_id
            LEFT JOIN track_features tf ON tf.track_id = t.id
            WHERE tf.track_id IS NULL
              AND t.spotify_uri LIKE 'spotify:track:%'
            ORDER BY t.spotify_uri
        """)
        )
        rows = r.fetchall()
        track_uris = [row.spotify_uri for row in rows]

        if not track_uris:
            logger("✓ All played tracks already have audio features!")
            return

        logger(f"Found {len(track_uris)} tracks missing features")

    # ── Create playlist via Spotify API ──────────────────────────────────
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    logger("Creating playlist 'Audio Features Needed'...")
    resp = httpx.post(
        f"{SPOTIFY_API}/me/playlists",
        headers=headers,
        json={
            "name": f"Audio Features Needed ({now_str})",
            "description": f"{len(track_uris)} tracks missing audio features — "
            f"generated by Spotify AI Analytics {now_str}",
            "public": False,
        },
    )
    if resp.status_code != 201:
        logger(f"❌ Failed to create playlist: {resp.status_code} {resp.text}")
        sys.exit(1)

    playlist_id = resp.json()["id"]
    playlist_url = resp.json()["external_urls"]["spotify"]
    logger(f"✓ Playlist created: {playlist_url}")
    logger(f"  ID: {playlist_id}")

    # ── Add tracks in batches of 100 ─────────────────────────────────────
    total_added = 0
    for offset in range(0, len(track_uris), BATCH_SIZE):
        batch = track_uris[offset : offset + BATCH_SIZE]
        resp = httpx.post(
            f"{SPOTIFY_API}/playlists/{playlist_id}/tracks",
            headers=headers,
            json={"uris": batch, "position": offset},
        )
        if resp.status_code == 201:
            total_added += len(batch)
            logger(f"  +{len(batch)} tracks ({total_added}/{len(track_uris)})")
        else:
            logger(f"  ⚠ Batch {offset // BATCH_SIZE + 1} failed: {resp.status_code}")
            logger(f"    {resp.text}")

        # Rate-limit courtesy — Spotify allows ~200 writes/minute
        if offset > 0 and offset % 500 == 0:
            time.sleep(2)

    logger(f"\n✓ Done: {total_added}/{len(track_uris)} tracks added to playlist")

    # Save playlist ID for later feature-fetching
    meta_path = Path(__file__).resolve().parent / ".spotify_playlist_id"
    meta_path.write_text(playlist_id)
    logger(f"Playlist ID saved to {meta_path}")


# ── Feature Fetch ────────────────────────────────────────────────────────────


def cmd_fetch() -> None:
    """Fetch audio features from Spotify API and store in track_features.

    Reads the playlist created by ``cmd_playlist()`` (or from a saved file),
    requests audio-features for each track URI in batches of 100, and
    upserts them into the ``track_features`` table.
    """
    client_id, client_secret = _get_client_creds()

    with sync_engine.connect() as conn:
        _create_tokens_table(conn)
        token = _get_valid_token(client_id, client_secret, conn)

    headers = {"Authorization": f"Bearer {token}"}

    # ── Read missing URIs ────────────────────────────────────────────────
    with sync_engine.connect() as conn:
        r = conn.execute(
            text("""
            SELECT DISTINCT t.id, t.spotify_uri, t.name
            FROM tracks t
            JOIN listening_history lh ON lh.track_id = t.id
            LEFT JOIN track_features tf ON tf.track_id = t.id
            WHERE tf.track_id IS NULL
              AND t.spotify_uri LIKE 'spotify:track:%'
        """)
        )
        track_rows = r.fetchall()

    if not track_rows:
        logger("✓ All played tracks already have features!")
        return

    # Build lookup: spotify_uri -> track_id
    uri_to_tid = {row.spotify_uri: row.id for row in track_rows}
    all_uris = list(uri_to_tid.keys())
    logger(f"Fetching audio features for {len(all_uris)} tracks...")

    # ═══════════════════════════════════════════════════════════════════════
    # Mapping from Spotify API field names to DB column names
    # Spotify docs: https://developer.spotify.com/documentation/web-api/reference/get-audio-features
    # ═══════════════════════════════════════════════════════════════════════
    FIELD_MAP = {
        "danceability": "danceability",
        "energy": "energy",
        "loudness": "loudness",
        "speechiness": "speechiness",
        "acousticness": "acousticness",
        "instrumentalness": "instrumentalness",
        "liveness": "liveness",
        "valence": "valence",
        "tempo": "tempo",
    }
    TRACK_FEATURES_TABLE = text("track_features")

    inserted = 0
    failed = 0
    skipped_no_data = 0

    # Spotify's /audio-features accepts up to 100 comma-separated IDs
    # The IDs are the URI part after "spotify:track:"
    for offset in range(0, len(all_uris), BATCH_SIZE):
        batch_uris = all_uris[offset : offset + BATCH_SIZE]
        track_ids = [u.split(":")[-1] for u in batch_uris]

        resp = httpx.get(
            f"{SPOTIFY_API}/audio-features",
            headers=headers,
            params={"ids": ",".join(track_ids)},
        )
        if resp.status_code == 429:
            # Rate limited — wait and retry once
            retry_after = int(resp.headers.get("Retry-After", 5))
            logger(f"  ⏳ Rate limited — waiting {retry_after}s...")
            time.sleep(retry_after + 1)
            resp = httpx.get(
                f"{SPOTIFY_API}/audio-features",
                headers=headers,
                params={"ids": ",".join(track_ids)},
            )

        if resp.status_code != 200:
            logger(f"  ⚠ Failed batch {offset // BATCH_SIZE + 1}: {resp.status_code}")
            failed += len(batch_uris)
            continue

        features_list = resp.json().get("audio_features", [])

        db_rows = []
        for feat in features_list:
            if feat is None:
                skipped_no_data += 1
                continue

            spotify_id = feat.get("id", "")
            spotify_uri = f"spotify:track:{spotify_id}"
            tid = uri_to_tid.get(spotify_uri)
            if tid is None:
                skipped_no_data += 1
                continue

            row = {"track_id": tid}
            for api_field, db_col in FIELD_MAP.items():
                val = feat.get(api_field)
                if val is not None:
                    row[db_col] = val

            # Key/mode/time_signature — Spotify returns them as integers,
            # but our schema stores them as VARCHAR
            key_val = feat.get("key")
            row["key"] = _key_to_name(key_val) if key_val is not None else None

            mode_val = feat.get("mode")
            row["mode"] = (
                "major" if mode_val == 1 else "minor" if mode_val == 0 else None
            )

            ts_val = feat.get("time_signature")
            row["time_signature"] = str(ts_val) if ts_val is not None else None

            # Derived: feature_vector (12-d pgvector from all numeric fields)
            vec = [
                row.get("danceability", 0.0),
                row.get("energy", 0.0),
                row.get("loudness", 0.0),
                row.get("speechiness", 0.0),
                row.get("acousticness", 0.0),
                row.get("instrumentalness", 0.0),
                row.get("liveness", 0.0),
                row.get("valence", 0.0),
                row.get("tempo", 0.0),
                0.0,  # placeholder for key (not directly mappable)
                0.0,  # placeholder for mode
                0.0,  # placeholder for time_signature
            ]
            row["feature_vector"] = json.dumps(vec) if vec else None

            db_rows.append(row)

        # Bulk upsert
        if db_rows:
            with sync_engine.begin() as conn:
                stmt = pg_insert(TRACK_FEATURES_TABLE).values(db_rows)
                stmt = stmt.on_conflict_do_update(
                    index_elements=["track_id"],
                    set_={col: stmt.excluded[col] for col in FIELD_MAP.values()},
                )
                conn.execute(stmt)

            inserted += len(db_rows)
            logger(
                f"  ✓ {offset // BATCH_SIZE + 1}/{(len(all_uris) + BATCH_SIZE - 1) // BATCH_SIZE}: "
                f"+{len(db_rows)} ({inserted}/{len(all_uris)})"
            )

        # Rate-limit courtesy
        if offset > 0 and offset % 500 == 0:
            time.sleep(3)

    # ── Summary ─────────────────────────────────────────────────────────────
    logger(f"\n{'=' * 50}")
    logger(
        f"Done: {inserted} features inserted, {failed} API failures, "
        f"{skipped_no_data} skipped (no data)"
    )
    logger(f"{'=' * 50}")

    # Show final coverage
    cmd_status()


def _key_to_name(key_val: int | None) -> str | None:
    """Convert Spotify pitch-class integer to name."""
    if key_val is None:
        return None
    keys = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
    if 0 <= key_val < len(keys):
        return keys[key_val]
    return None


# ── OAuth via CLI Redirect Server ────────────────────────────────────────────


def cmd_login() -> None:
    """Run a local web server to complete the OAuth PKCE flow from the CLI.

    This is a fallback if you prefer not to use the FastAPI server.
    Opens Spotify's auth URL in your browser, captures the callback on
    localhost, exchanges the code, and stores the token in the DB.
    """
    client_id, client_secret = _get_client_creds()

    # Generate PKCE pair
    code_verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(code_verifier.encode()).digest()
    code_challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    state = secrets.token_urlsafe(32)

    received_data: dict[str, str | None] = {"code": None, "state_received": None}

    # ── Callback server ─────────────────────────────────────────────────────
    class CallbackHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # type: ignore[misc]
            qs = urllib.parse.urlparse(self.path).query
            params = urllib.parse.parse_qs(qs)
            received_data["code"] = params.get("code", [None])[0]
            received_data["state_received"] = params.get("state", [None])[0]

            if received_data["code"] and received_data["state_received"] == state:
                body = "<html><body><h1>✓ Auth complete! You can close this tab.</h1></body></html>".encode()
                self.send_response(200)
            elif "error" in params:
                body = (
                    "<html><body><h1>✗ Auth error: "
                    f"{params['error'][0]}</h1></body></html>"
                ).encode()
                self.send_response(400)
            else:
                body = b"<html><body><h1>Something went wrong</h1></body></html>"
                self.send_response(400)

            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt: str, *args: Any) -> None:  # type: ignore[misc]
            pass  # silence server logs

    # ── Start callback server ───────────────────────────────────────────────
    server = http.server.HTTPServer(("127.0.0.1", 8888), CallbackHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    # ── Build and open auth URL ─────────────────────────────────────────────
    params = {
        "response_type": "code",
        "client_id": client_id,
        "scope": SCOPES,
        "redirect_uri": "http://127.0.0.1:8888",
        "state": state,
        "code_challenge_method": "S256",
        "code_challenge": code_challenge,
    }
    auth_url = f"{SPOTIFY_AUTH_URL}?{urllib.parse.urlencode(params)}"
    logger("Opening browser for Spotify OAuth...")
    logger(f"If the browser doesn't open, visit:\n  {auth_url}")
    webbrowser.open(auth_url)

    # Wait for callback (up to 120 seconds)
    server.timeout = 120
    while received_data["code"] is None:
        server.handle_request()

    server.shutdown()

    code = received_data["code"]
    if not code:
        logger("❌ No authorization code received")
        sys.exit(1)

    logger("✓ Authorization code received — exchanging for tokens...")

    # ── Exchange code for token ─────────────────────────────────────────────
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": "http://127.0.0.1:8888",
        "client_id": client_id,
        "code_verifier": code_verifier,
    }
    auth = httpx.BasicAuth(client_id, client_secret)
    resp = httpx.post(SPOTIFY_TOKEN_URL, data=data, auth=auth)
    if resp.status_code != 200:
        logger(f"❌ Token exchange failed: {resp.status_code} {resp.text}")
        sys.exit(1)

    token_data = resp.json()
    expires_in = token_data.get("expires_in")
    expires_at = (
        datetime.now(timezone.utc).replace(tzinfo=None)
        + timedelta(seconds=int(expires_in))
        if expires_in
        else None
    )

    # ── Store token ─────────────────────────────────────────────────────────
    with sync_engine.begin() as conn:
        _create_tokens_table(conn)
        _save_token(
            conn,
            token_data["access_token"],
            token_data.get("refresh_token", ""),
            expires_at,
        )

    logger("✓ OAuth complete! Token stored in DB.")
    logger(f"  Access token expires at: {expires_at}")


# ── CLI Dispatch ────────────────────────────────────────────────────────────


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Spotify audio features — playlist + fetch + status",
    )
    parser.add_argument(
        "command",
        choices=["status", "playlist", "fetch", "login"],
        help=(
            "status   — show audio-features coverage\n"
            "login    — OAuth PKCE flow from the CLI\n"
            "playlist — create a Spotify playlist with missing-feature tracks\n"
            "fetch    — get audio features from Spotify API and store in DB"
        ),
    )

    args = parser.parse_args()

    if args.command == "status":
        cmd_status()
    elif args.command == "login":
        cmd_login()
    elif args.command == "playlist":
        cmd_playlist()
    elif args.command == "fetch":
        cmd_fetch()


if __name__ == "__main__":
    main()
