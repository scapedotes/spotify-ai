"""Real-browser tests for the memory browser's list, paging and delete wiring.

The page fetches ``/api/memory`` from JavaScript, so nothing the server renders
proves the controls work. These tests drive a real Chromium against a running
server and stub the API at the network layer — the stub keeps its own corpus, so
a delete is observable in the count and the page label. No database, no stored
memories.

Run::

    uv run pytest tests/test_memory_page_playwright.py -v

They skip when Chromium is missing or nothing is listening on :8765, exactly
like ``test_oauth_playwright.py``.
"""

import json
import re
import socket
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import Browser, Page, sync_playwright

BASE_URL = "http://localhost:8765"
PAGE_SIZE = 25
TOTAL = 60  # three pages of 25

pytestmark = pytest.mark.e2e


def _chromium_path() -> str | None:
    """Return the Chromium binary Playwright would launch, if installed."""
    try:
        with sync_playwright() as pw:
            path = pw.chromium.executable_path
    except Exception:  # noqa: BLE001 — no browser download, broken install, …
        return None
    return path if path and Path(path).exists() else None


def _server_is_up() -> bool:
    """True when something is listening on the app's port."""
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


class FakeCorpus:
    """The API's contract in miniature: limit/offset/search plus deletes."""

    def __init__(self, total: int = TOTAL) -> None:
        self.ids = list(range(total))
        self.deleted: list[int] = []

    def rows(self) -> list[dict]:
        return [
            {
                "id": i,
                "content": f"memory number {i}",
                "category": "preference" if i % 2 else "observation",
                "created_at": "2026-09-26T10:00:00Z",
                "sentiment_score": 0.5,
                "mood_tag": "neutral",
            }
            for i in self.ids
        ]

    def delete(self, memory_id: int) -> bool:
        if memory_id not in self.ids:
            return False
        self.ids.remove(memory_id)
        self.deleted.append(memory_id)
        return True

    def list_payload(self, url: str) -> dict:
        qs = parse_qs(urlparse(url).query)
        limit = int(qs.get("limit", [PAGE_SIZE])[0])
        offset = int(qs.get("offset", [0])[0])
        search = (qs.get("search", [""])[0] or "").lower()
        rows = self.rows()
        if search:
            rows = [r for r in rows if search in r["content"]]
        return {"total": len(rows), "memories": rows[offset : offset + limit]}


@pytest.fixture(scope="module")
def browser() -> Iterator[Browser]:
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=CHROMIUM_PATH)
        yield browser
        browser.close()


@pytest.fixture
def corpus() -> FakeCorpus:
    return FakeCorpus()


@pytest.fixture
def page(browser: Browser, corpus: FakeCorpus) -> Iterator[Page]:
    """A page whose ``/api/memory`` calls are answered by *corpus*.

    The pattern is a regex on purpose: a glob like ``**/api/memory*`` does not
    match ``/api/memory/5`` (``*`` never crosses ``/``), which silently sent
    DELETEs to the live server instead of the stub.
    """
    context = browser.new_context()

    def handler(route) -> None:
        request = route.request
        if request.method == "DELETE":
            memory_id = int(request.url.rstrip("/").rsplit("/", 1)[-1])
            ok = corpus.delete(memory_id)
            route.fulfill(
                status=200 if ok else 404,
                content_type="application/json",
                body=json.dumps({"status": "deleted" if ok else "not found"}),
            )
            return
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(corpus.list_payload(request.url)),
        )

    context.route(re.compile(r".*/api/memory(?:/.*)?(?:\?.*)?$"), handler)
    page = context.new_page()
    page.goto(f"{BASE_URL}/memory", wait_until="networkidle")
    yield page
    context.close()


class TestMemoryPagination:
    """The paging controls must reflect the page the user is actually on."""

    def test_first_page_state(self, page: Page) -> None:
        assert page.inner_text("#page-label") == "Page 1 of 3"
        assert page.is_disabled("#btn-prev")
        assert not page.is_disabled("#btn-next")
        assert page.inner_text("#memory-count") == f"{TOTAL} memories"

    def test_next_moves_the_label_and_enables_prev(self, page: Page) -> None:
        page.click("#btn-next")
        page.wait_for_function(
            "document.querySelector('#page-label').textContent.includes('Page 2')"
        )
        assert page.inner_text("#page-label") == "Page 2 of 3"
        assert not page.is_disabled("#btn-prev")

    def test_prev_returns_to_the_first_page(self, page: Page) -> None:
        page.click("#btn-next")
        page.wait_for_function(
            "document.querySelector('#page-label').textContent.includes('Page 2')"
        )
        page.click("#btn-prev")
        page.wait_for_function(
            "document.querySelector('#page-label').textContent.includes('Page 1')"
        )
        assert page.is_disabled("#btn-prev")

    def test_last_page_disables_next(self, page: Page) -> None:
        for _ in range(2):
            page.click("#btn-next")
            page.wait_for_timeout(300)
        assert page.inner_text("#page-label") == "Page 3 of 3"
        assert page.is_disabled("#btn-next")

    def test_search_resets_to_the_first_page(self, page: Page) -> None:
        page.click("#btn-next")
        page.wait_for_function(
            "document.querySelector('#page-label').textContent.includes('Page 2')"
        )
        page.fill("#memory-search", "memory number 1")
        # The input is debounced by 400 ms; the search itself is server-side.
        page.wait_for_function(
            "document.querySelector('#page-label').textContent.includes('Page 1')"
        )
        assert page.inner_text("#page-label") == "Page 1 of 1"
        assert page.is_disabled("#btn-next")


class TestMemoryDelete:
    """A delete changes the server's total, so the count must follow it."""

    def test_delete_refreshes_the_count(self, page: Page, corpus: FakeCorpus) -> None:
        page.on("dialog", lambda dialog: dialog.accept())
        first_id = corpus.rows()[0]["id"]
        page.evaluate(f"deleteMemory({first_id})")
        page.wait_for_function(
            "document.querySelector('#memory-count').textContent"
            f" === '{TOTAL - 1} memories'"
        )
        assert corpus.deleted == [first_id]

    def test_delete_on_the_last_page_does_not_strand_the_user(
        self, page: Page, corpus: FakeCorpus
    ) -> None:
        """Emptying the final page must not leave a blank list under a count.

        Paging to page 3 and deleting all 10 rows there used to leave the list
        empty while the count still claimed rows existed.
        """
        page.on("dialog", lambda dialog: dialog.accept())
        page.click("#btn-next")
        page.wait_for_timeout(300)
        page.click("#btn-next")
        page.wait_for_function(
            "document.querySelector('#page-label').textContent.includes('Page 3')"
        )
        for memory_id in list(corpus.ids)[-10:]:
            page.evaluate(f"deleteMemory({memory_id})")
        page.wait_for_function(
            "document.querySelector('#memory-count').textContent"
            f" === '{TOTAL - 10} memories'"
        )
        page.wait_for_function(
            "document.querySelector('#page-label').textContent.includes('Page 2')"
        )
        assert page.is_disabled("#btn-next")
        assert "memory number" in page.inner_text("#memory-list")
