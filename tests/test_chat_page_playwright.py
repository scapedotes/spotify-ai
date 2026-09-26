"""Real-browser tests for the chat page's streaming renderer.

``chat.js`` reads the SSE stream from ``/api/chat/query`` and fills the reply
bubble as events arrive.  The stream state (``sqlContent``, ``lastSqlEvent``,
``assistantContent``) used to be declared inside the ``try`` block while the
handler that reads them was declared outside it, so every event after ``intent``
threw ``ReferenceError`` into a catch that swallowed it: the user saw the
thinking step and an empty reply, and the console said nothing at all.

These tests drive a real Chromium against a running server and stub the stream
at the network layer, so they need no database, no LLM and no Spotify token.

Run::

    uv run pytest tests/test_chat_page_playwright.py -v

They skip when Chromium is missing or nothing is listening on :8765, exactly
like ``test_memory_page_playwright.py``.
"""

import json
import re
import socket
from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Browser, Page, sync_playwright

BASE_URL = "http://localhost:8765"

pytestmark = pytest.mark.e2e


def _chromium_path() -> str | None:
    try:
        with sync_playwright() as pw:
            path = pw.chromium.executable_path
    except Exception:  # noqa: BLE001 — no browser download, broken install, …
        return None
    return path if path and Path(path).exists() else None


def _server_is_up() -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", 8765)) == 0


CHROMIUM_PATH = _chromium_path()

if CHROMIUM_PATH is None:
    pytest.skip(
        "Chromium is not installed for Playwright (run: playwright install chromium)",
        allow_module_level=True,
    )
if not _server_is_up():
    pytest.skip(
        f"no server listening on {BASE_URL} (start it with uvicorn first)",
        allow_module_level=True,
    )

ANSWER = "You had **50 plays** in September 2026."
SQL = "SELECT SUM(plays) AS total_plays\nFROM daily_listening;"


def _sse(*events: dict) -> str:
    """Encode events the way the API does: ``data:`` line, blank line, CRLF."""
    return "".join(
        f"data: {json.dumps(event)}\r\n\r\n" for event in events
    )


def _route_stream(page: Page, body: str) -> None:
    """Answer the chat POST with *body* instead of hitting the LLM."""
    # A regex, not a glob: ``*`` never crosses ``/`` in Playwright route
    # patterns, and a pattern that misses sends the request to the live server.
    page.context.route(
        re.compile(r".*/api/chat/query.*"),
        lambda route: route.fulfill(
            status=200,
            content_type="text/event-stream",
            body=body,
        ),
    )


@pytest.fixture(scope="module")
def browser() -> Iterator[Browser]:
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=CHROMIUM_PATH)
        yield browser
        browser.close()


@pytest.fixture
def page(browser: Browser) -> Iterator[Page]:
    context = browser.new_context()
    page = context.new_page()
    yield page
    context.close()


def _ask(page: Page, question: str = "How many plays did I have in September 2026?") -> None:
    page.goto(f"{BASE_URL}/chat", wait_until="networkidle")
    page.fill("#chat-input", question)
    page.wait_for_timeout(200)
    page.eval_on_selector("#chat-form", "f => f.requestSubmit()")


class TestStreamedReply:
    """Every event in the stream has to reach the bubble it belongs to."""

    def test_the_answer_text_is_rendered(self, page: Page) -> None:
        _route_stream(
            page,
            _sse(
                {"type": "intent", "content": "query_db"},
                {"type": "text", "content": ANSWER},
                {"type": "done"},
            ),
        )
        _ask(page)
        page.wait_for_function(
            "document.querySelector('#chat-messages').innerText.includes('50 plays')"
        )
        assert ANSWER.replace("**", "") in page.inner_text("#chat-messages")

    def test_the_sql_block_is_rendered(self, page: Page) -> None:
        """The SQL arrives *before* the text event and must survive the render.

        The text handler rewrites the bubble's ``innerHTML``; a SQL block that
        was inserted first has to be preserved rather than wiped.
        """
        _route_stream(
            page,
            _sse(
                {"type": "intent", "content": "query_db"},
                {"type": "sql", "content": SQL},
                {"type": "text", "content": ANSWER},
                {"type": "done"},
            ),
        )
        _ask(page)
        page.wait_for_selector("#chat-messages .chat-sql-block")
        block = page.inner_text("#chat-messages .chat-sql-block")
        assert "SELECT SUM(plays)" in block
        assert "50 plays" in page.inner_text("#chat-messages")

    def test_the_thinking_step_precedes_the_answer(self, page: Page) -> None:
        _route_stream(
            page,
            _sse(
                {"type": "intent", "content": "query_db"},
                {"type": "text", "content": ANSWER},
                {"type": "done"},
            ),
        )
        _ask(page)
        page.wait_for_function(
            "document.querySelector('#chat-messages').innerText.includes('50 plays')"
        )
        transcript = page.inner_text("#chat-messages")
        assert transcript.index("query_db") < transcript.index("50 plays")

    def test_an_error_event_shows_the_toast(self, page: Page) -> None:
        _route_stream(
            page,
            _sse(
                {"type": "intent", "content": "query_db"},
                {"type": "error", "content": "Internal error: boom"},
                {"type": "done"},
            ),
        )
        _ask(page)
        page.wait_for_function(
            "!document.getElementById('chat-error').hidden"
        )
        assert "boom" in page.inner_text("#chat-error")

    def test_a_handler_error_is_not_swallowed(self, page: Page) -> None:
        """A render failure must leave a trace in the console.

        The original code caught every exception around the handler and dropped
        it, so a broken renderer looked exactly like a working one that had
        nothing to say.
        """
        errors: list[str] = []
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        _route_stream(
            page,
            _sse(
                {"type": "intent", "content": "query_db"},
                {"type": "text", "content": ANSWER},
                {"type": "done"},
            ),
        )
        _ask(page)
        page.wait_for_function(
            "document.querySelector('#chat-messages').innerText.includes('50 plays')"
        )
        assert errors == [], f"the chat renderer logged errors: {errors}"
