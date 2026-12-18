"""Playwright E2E tests for the Chat page.

Verifies the AI chat interface renders correctly — welcome message,
input bar, suggestion chips, and error toast.
"""

import pytest
from playwright.sync_api import Page, expect

BASE_URL = "http://localhost:8765"


@pytest.mark.e2e
class TestChatPage:
    """Chat interface rendering and layout."""

    def test_page_title(self, page: Page, server: None) -> None:
        """The page title should indicate Chat."""
        page.goto(f"{BASE_URL}/chat", wait_until="domcontentloaded")
        expect(page).to_have_title("Chat — Spotify AI Analytics")

    def _empty_thread(self, page: Page) -> None:
        """Start a fresh thread: /chat renders the welcome only for an empty one.

        The thread is persisted server-side (and the endpoint is session
        gated), so this loads the page once to pick up the session cookie, asks
        for a new thread, and then hands back for the real assertion.
        """
        page.goto(f"{BASE_URL}/chat", wait_until="domcontentloaded")
        page.request.post(f"{BASE_URL}/api/chat/thread/new")

    def test_welcome_message(self, page: Page, server: None) -> None:
        """The welcome heading and descriptive text should be visible."""
        self._empty_thread(page)
        page.goto(f"{BASE_URL}/chat", wait_until="domcontentloaded")
        welcome = page.locator(".chat-welcome")
        expect(welcome).to_be_visible()
        expect(welcome.locator("h2")).to_have_text("Ask about your music")
        expect(welcome.locator(".chat-welcome-copy")).to_be_visible()

    def test_suggestion_chips(self, page: Page, server: None) -> None:
        """Suggestion chips for common queries should be present."""
        page.goto(f"{BASE_URL}/chat", wait_until="domcontentloaded")
        chips = page.locator(".suggestion-chip")
        expect(chips.first).to_be_visible()
        chip_count = chips.count()
        assert chip_count >= 3, (
            f"Expected at least 3 suggestion chips, got {chip_count}"
        )

    def test_chip_contains_query_text(self, page: Page, server: None) -> None:
        """Each suggestion chip should have a data-query attribute."""
        page.goto(f"{BASE_URL}/chat", wait_until="domcontentloaded")
        chips = page.locator(".suggestion-chip")
        count = chips.count()
        for i in range(count):
            query = chips.nth(i).get_attribute("data-query")
            assert query and len(query) > 5, (
                f"Chip {i} missing or short data-query: {query!r}"
            )

    def test_chat_input_bar_visible(self, page: Page, server: None) -> None:
        """The input bar with textarea and send button should be visible."""
        page.goto(f"{BASE_URL}/chat", wait_until="domcontentloaded")
        input_bar = page.locator(".chat-input-bar")
        expect(input_bar).to_be_visible()

        textarea = page.locator("#chat-input")
        expect(textarea).to_be_visible()

        send_btn = page.locator("#chat-send-btn")
        expect(send_btn).to_be_visible()

    def test_chat_input_placeholder(self, page: Page, server: None) -> None:
        """The textarea should have a descriptive placeholder."""
        page.goto(f"{BASE_URL}/chat", wait_until="domcontentloaded")
        textarea = page.locator("#chat-input")
        placeholder = textarea.get_attribute("placeholder")
        assert placeholder and (
            "Ask about" in placeholder or placeholder.startswith("Ask: ")
        ), f"Unexpected placeholder: {placeholder!r}"

    def test_chat_form_exists(self, page: Page, server: None) -> None:
        """The chat form element should be present."""
        page.goto(f"{BASE_URL}/chat", wait_until="domcontentloaded")
        form = page.locator("#chat-form")
        expect(form).to_be_visible()

    def test_chat_messages_container(self, page: Page, server: None) -> None:
        """The chat-messages container should be present."""
        page.goto(f"{BASE_URL}/chat", wait_until="domcontentloaded")
        container = page.locator("#chat-messages")
        expect(container).to_be_visible()

    def test_error_toast_initial_state(self, page: Page, server: None) -> None:
        """The error toast should be hidden on initial load."""
        page.goto(f"{BASE_URL}/chat", wait_until="domcontentloaded")
        error_toast = page.locator("#chat-error")
        expect(error_toast).to_be_hidden()
