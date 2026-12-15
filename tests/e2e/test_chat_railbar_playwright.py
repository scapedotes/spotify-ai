"""Real-browser tests for the chat header rail bar and the Memory view.

Two surfaces shipped together and are verified together:

* ``LLM-1`` — the header's three rail chips (LiteLLM / OpenCode Go / 9Router)
  with a health dot painted from ``/api/system/llm/health`` and a tooltip that
  spells out the endpoint, the active model, the key state and the latency.
  Clicking a chip must persist that rail as the one every turn uses.
* ``F-6b`` — the in-chat Memory browser: search, category filter and a delete
  per row, with honest loading / empty / error states.

The rails themselves are live (the server is expected to be running on :8765),
so the probe is real: a chip may legitimately read ``unreachable``.  What is
asserted is that the *page* paints whatever the probe says — never that a rail
is up.

The delete test drives the network at the fetch layer (a fixed two-row store
that empties after the delete) so it proves the wiring without destroying a real
memory; the store's own DELETE semantics are covered in ``test_memory_page.py``.

Run::

    uv run pytest tests/e2e/test_chat_railbar_playwright.py -v

Skips when Chromium is missing or nothing is listening on :8765.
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

RAILS = ("litellm", "opencode_go", "9router", "agy", "hermes", "google", "deepseek")
STATUSES = {"ok", "auth", "unreachable", "error"}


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


@pytest.fixture
def errors(page: Page) -> list[str]:
    """Every console error and uncaught page error, in order."""
    collected: list[str] = []
    page.on(
        "console",
        lambda message: (
            collected.append(message.text) if message.type == "error" else None
        ),
    )
    page.on("pageerror", lambda error: collected.append(str(error)))
    return collected


def _open(page: Page) -> None:
    page.goto(f"{BASE_URL}/chat", wait_until="networkidle")
    page.wait_for_selector('[data-chat-role="rail-chip"]')


def _chip(page: Page, rail: str) -> str:
    return f'[data-chat-role="rail-chip"][data-rail="{rail}"]'


class TestRailChips:
    """The header states which rail is live, and lets the owner change it."""

    def test_the_three_rails_are_chips_in_display_order(
        self, page: Page, errors: list[str]
    ) -> None:
        _open(page)
        chips = page.locator('[data-chat-role="rail-chip"]')
        assert chips.count() == len(RAILS)
        assert [
            chips.nth(index).get_attribute("data-rail") for index in range(len(RAILS))
        ] == list(RAILS)
        assert errors == []

    def test_the_probe_paints_every_dot(self, page: Page, errors: list[str]) -> None:
        """A dot may say any real state, but it must stop saying ``unknown``."""
        _open(page)
        page.wait_for_function(
            """(rails) => rails.every((rail) => {
                const dot = document.querySelector(
                    '[data-chat-role="rail-chip"][data-rail="' + rail + '"] '
                    + '[data-chat-role="rail-dot"]'
                );
                return dot && dot.getAttribute('data-state') !== 'unknown';
            })""",
            arg=list(RAILS),
        )
        states = {
            rail: page.get_attribute(
                f'{_chip(page, rail)} [data-chat-role="rail-dot"]', "data-state"
            )
            for rail in RAILS
        }
        assert set(states.values()) <= STATUSES, states
        # The probe names one rail active (or none, for the env default rail);
        # at most one chip may carry the active class.
        active = page.locator('[data-chat-role="rail-chip"].is-active')
        assert active.count() <= 1
        assert errors == []

    def test_hovering_a_chip_explains_the_endpoint_and_model(
        self, page: Page, errors: list[str]
    ) -> None:
        _open(page)
        page.wait_for_function(
            """() => document.querySelector(
                '[data-chat-role="rail-dot"]'
            ).getAttribute('data-state') !== 'unknown'"""
        )
        page.hover(_chip(page, "litellm"))
        tooltip = page.locator("#chat-rail-tooltip")
        tooltip.wait_for(state="visible")
        text = page.inner_text("#chat-rail-tooltip")
        assert "Endpoint" in text
        assert "Model" in text
        assert "Key" in text
        assert "http" in text.lower()
        assert errors == []

    def test_escape_hides_the_tooltip(self, page: Page, errors: list[str]) -> None:
        _open(page)
        page.hover(_chip(page, "9router"))
        page.locator("#chat-rail-tooltip").wait_for(state="visible")
        page.keyboard.press("Escape")
        page.locator("#chat-rail-tooltip").wait_for(state="hidden")
        assert errors == []

    def test_clicking_a_chip_makes_it_the_rail_every_turn_uses(
        self, page: Page, errors: list[str]
    ) -> None:
        """The click persists server-side, then the header re-paints from truth."""
        _open(page)
        try:
            page.click(_chip(page, "9router"))
            page.wait_for_function(
                """() => {
                    const chip = document.querySelector(
                        '[data-chat-role="rail-chip"][data-rail="9router"]'
                    );
                    return chip && chip.classList.contains('is-active');
                }"""
            )
            selected = page.evaluate(
                """() => fetch('/api/system/llm', {
                    headers: { Accept: 'application/json' },
                }).then((response) => response.json())"""
            )
            assert selected["selection"]["provider"] == "9router"
        finally:
            # Leave the deployment on its env-default rail, which is what it was
            # before this test ran.
            page.evaluate("""() => fetch('/api/system/llm', { method: 'DELETE' })""")
        assert errors == []


class TestMemoryView:
    """The Memory tab browses the store the chat recalls from."""

    def _stub_store(
        self, page: Page, rows: list[dict[str, object]]
    ) -> dict[str, object]:
        """Serve a mutable store; the returned handle counts and holds the rows."""
        seen: dict[str, object] = {"list": 0, "delete": 0, "rows": list(rows)}

        def on_list(route: object) -> None:
            seen["list"] = int(seen["list"]) + 1
            current = seen["rows"]
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(
                    {
                        "total": len(current),
                        "retired": 0,
                        "memories": current,
                    }
                ),
            )

        def on_delete(route: object) -> None:
            seen["delete"] = int(seen["delete"]) + 1
            seen["rows"] = []
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({"ok": True}),
            )

        page.context.route(re.compile(r".*/api/memory($|\?.*)"), on_list)
        page.context.route(re.compile(r".*/api/memory/[^/]+$"), on_delete)
        return seen

    def test_the_tab_switches_and_lists_memories(
        self, page: Page, errors: list[str]
    ) -> None:
        self._stub_store(
            page,
            [
                {
                    "id": 1,
                    "content": "User listens to long ambient sets late at night.",
                    "category": "behavioral_pattern",
                    "created_at": "2026-11-09T23:01:27Z",
                    "confidence": 0.7,
                    "retired": False,
                },
                {
                    "id": 2,
                    "content": "User's top artist this year is Aurora Bellamy.",
                    "category": "observation",
                    "created_at": "2026-11-08T10:00:00Z",
                    "confidence": None,
                    "retired": False,
                },
            ],
        )
        _open(page)
        page.click('[data-chat-role="tab-memory"]')

        panel = page.locator("#chat-memory-panel")
        panel.wait_for(state="visible")
        page.wait_for_function(
            """() => document.querySelector(
                '[data-chat-role="memory-status"]'
            ).textContent === '2 memories'"""
        )
        rows = page.locator(".chat-memory-row")
        assert rows.count() == 2
        assert "Aurora Bellamy" in page.inner_text('[data-chat-role="memory-list"]')
        # The transcript and the composer are out of the way while browsing.
        assert not page.locator(".chat-input-bar").is_visible()
        # Categories the rows mention are offered by the filter.
        options = page.locator('[data-chat-role="memory-filter"] option')
        values = [options.nth(i).get_attribute("value") for i in range(options.count())]
        assert "behavioral_pattern" in values
        assert "observation" in values
        assert errors == []

    def test_reopening_the_tab_picks_up_a_memory_written_meanwhile(
        self, page: Page, errors: list[str]
    ) -> None:
        """A chat turn writes a memory; the panel must not show a stale list."""
        store = self._stub_store(
            page,
            [
                {
                    "id": 11,
                    "content": "User listens to long ambient sets late at night.",
                    "category": "behavioral_pattern",
                    "created_at": "2026-11-09T23:01:27Z",
                    "confidence": 0.7,
                    "retired": False,
                }
            ],
        )
        _open(page)
        page.click('[data-chat-role="tab-memory"]')
        page.wait_for_function(
            """() => document.querySelector(
                '[data-chat-role="memory-status"]'
            ).textContent === '1 memory'"""
        )
        page.click('[data-chat-role="tab-chat"]')

        # The turn happens while the owner is on the chat view.
        rows = store["rows"]
        assert isinstance(rows, list)
        rows.append(
            {
                "id": 12,
                "content": "User skips anything with heavy drums.",
                "category": "preference",
                "created_at": "2026-11-09T23:58:23Z",
                "confidence": 0.5,
                "retired": False,
            }
        )

        page.click('[data-chat-role="tab-memory"]')
        page.wait_for_function(
            """() => document.querySelector(
                '[data-chat-role="memory-status"]'
            ).textContent === '2 memories'"""
        )
        assert page.locator(".chat-memory-row").count() == 2
        assert "heavy drums" in page.inner_text('[data-chat-role="memory-list"]')
        assert store["list"] == 2  # once per activation, no polling
        assert errors == []

    def test_the_refresh_button_re_reads_the_store(
        self, page: Page, errors: list[str]
    ) -> None:
        store = self._stub_store(page, [])
        _open(page)
        page.click('[data-chat-role="tab-memory"]')
        page.wait_for_function(
            """() => document.querySelector(
                '[data-chat-role="memory-status"]'
            ).textContent.includes('No memories yet')"""
        )
        rows = store["rows"]
        assert isinstance(rows, list)
        rows.append(
            {
                "id": 21,
                "content": "User works late into the night.",
                "category": "observation",
                "created_at": "2026-11-09T23:59:00Z",
                "confidence": 0.6,
                "retired": False,
            }
        )
        page.click('[data-chat-role="memory-refresh"]')
        page.wait_for_function(
            """() => document.querySelector(
                '[data-chat-role="memory-status"]'
            ).textContent === '1 memory'"""
        )
        assert page.locator(".chat-memory-row").count() == 1
        assert store["list"] == 2
        assert errors == []

    def test_search_filters_and_reports_an_honest_empty_state(
        self, page: Page, errors: list[str]
    ) -> None:
        seen = self._stub_store(page, [])
        _open(page)
        page.click('[data-chat-role="tab-memory"]')
        page.locator("#chat-memory-panel").wait_for(state="visible")
        page.fill('[data-chat-role="memory-search"]', "no-such-memory")
        page.wait_for_function(
            """() => document.querySelector(
                '[data-chat-role="memory-status"]'
            ).textContent.includes('No memories match')"""
        )
        assert seen["list"] >= 2  # the tab's fetch, then the search's
        assert page.inner_text('[data-chat-role="memory-list"]') == ""
        assert errors == []

    def test_delete_drops_the_row_and_refreshes(
        self, page: Page, errors: list[str]
    ) -> None:
        seen = self._stub_store(
            page,
            [
                {
                    "id": 7,
                    "content": "Deliberately forgettable memory.",
                    "category": "observation",
                    "created_at": "2026-11-09T23:01:27Z",
                    "confidence": 0.4,
                    "retired": False,
                }
            ],
        )
        _open(page)
        page.click('[data-chat-role="tab-memory"]')
        page.locator("#chat-memory-panel").wait_for(state="visible")
        page.locator('.chat-memory-row[data-memory-id="7"]').wait_for()

        page.click('[data-chat-role="memory-delete"][data-memory-id="7"]')

        page.wait_for_function(
            """() => document.querySelector(
                '[data-chat-role="memory-status"]'
            ).textContent.includes('No memories yet')"""
        )
        assert seen["delete"] == 1
        assert seen["list"] >= 2  # the tab's fetch, then the post-delete refresh
        assert page.locator(".chat-memory-row").count() == 0
        assert errors == []

    def test_returning_to_chat_restores_the_composer(
        self, page: Page, errors: list[str]
    ) -> None:
        self._stub_store(page, [])
        _open(page)
        page.click('[data-chat-role="tab-memory"]')
        page.locator("#chat-memory-panel").wait_for(state="visible")
        page.click('[data-chat-role="tab-chat"]')
        page.locator("#chat-memory-panel").wait_for(state="hidden")
        assert page.locator(".chat-input-bar").is_visible()
        assert (
            page.get_attribute('[data-chat-role="tab-chat"]', "aria-pressed") == "true"
        )
        assert (
            page.get_attribute('[data-chat-role="tab-memory"]', "aria-pressed")
            == "false"
        )
        assert errors == []
