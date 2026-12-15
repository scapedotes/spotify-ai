"""Regression tests for the 2026-12-15 QA/chat upgrade.

Pins the surfaces this pass added so a later refactor cannot quietly drop
them: the chat focus/verbose controls, the early SSE status beats, the
developer tools, and the Discover Liked Songs fragment.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.web import pages

ROOT = Path(__file__).resolve().parents[1]
CHAT_HTML = ROOT / "src/spotify_ai/web/templates/chat.html"
CHAT_JS = ROOT / "src/spotify_ai/web/static/chat.js"
CHAT_CSS = ROOT / "src/spotify_ai/web/static/css/chat.css"


def test_chat_has_focus_and_verbose_controls() -> None:
    html = CHAT_HTML.read_text()
    assert 'data-chat-role="focus-toggle"' in html
    assert 'data-chat-role="verbose-toggle"' in html
    assert 'data-chat-role="debug-log"' in html


def test_chat_client_implements_focus_and_verbose() -> None:
    js = CHAT_JS.read_text()
    assert "chat-focus-mode" in js
    assert "recordVerbose" in js
    assert "chatVerbose" in js
    # The status beat is rendered, not dropped.
    assert 'case "status"' in js
    css = CHAT_CSS.read_text()
    assert "body.chat-focus-mode" in css
    assert ".chat-debug-log" in css


def test_chat_stream_emits_early_status_beats() -> None:
    source = (ROOT / "src/spotify_ai/ai/routes.py").read_text()
    assert 'yield _sse_event("status", "Reading your question' in source
    assert 'yield _sse_event("status", "Searching your listening history' in source


def test_developer_tools_are_registered() -> None:
    source = (ROOT / "src/spotify_ai/ai/agent.py").read_text()
    assert '"name": "query_database_sql"' in source
    assert '"name": "spotify_api_get"' in source
    # Read-only guards, not a bare passthrough.
    assert "SET TRANSACTION READ ONLY" in source
    assert "credential/secret tables are not queryable" in source


@pytest.fixture(scope="module")
def client() -> TestClient:
    app = FastAPI()
    app.state.db_available = False
    app.include_router(pages.router)
    return TestClient(app)


def test_discover_hub_loads_liked_rail(client: TestClient) -> None:
    hub = client.get("/discover")
    assert hub.status_code == 200
    body = hub.text
    assert "Liked songs" in body
    assert 'hx-get="/discover/liked"' in body
    # The heading must live outside the swapped target, or it disappears.
    assert 'id="discover-liked-body"' in body
    assert body.index('id="discover-liked-title"') < body.index(
        'id="discover-liked-body"'
    )

    fragment = client.get("/discover/liked")
    assert fragment.status_code == 200
    text = fragment.text
    assert "discover-liked-row" in text or "discover-liked-empty" in text
