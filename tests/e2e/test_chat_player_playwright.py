"""Real-browser tests for the L3 play bar above the chat composer.

What only a browser can prove:

* the bar is *pinned directly above the composer* at phone size — its box ends
  at or above the composer's box, and no chrome sits between them;
* it states the truth today.  This checkout has no Spotify token, so
  ``/api/spotify/player/state`` answers 503 ``{"reason": "no_token"}`` and the
  bar must say "Connect Spotify to play here" with a link to Settings — never a
  fake track and never an empty strip;
* it survives a turn: sending a message must not unmount or hide it.

Run::

    uv run pytest tests/e2e/test_chat_player_playwright.py -v

Skips when Chromium is missing or nothing is listening on :8767.
"""

import socket
from pathlib import Path

import pytest
from playwright.sync_api import Browser, Page, sync_playwright

BASE_URL = "http://localhost:8767"

pytestmark = pytest.mark.e2e

VIEWPORT = {"width": 390, "height": 844}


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
        return sock.connect_ex(("127.0.0.1", 8767)) == 0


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
def browser() -> Browser:
    with sync_playwright() as pw:
        instance = pw.chromium.launch(headless=True)
        try:
            yield instance
        finally:
            instance.close()


@pytest.fixture()
def page(browser: Browser) -> Page:
    context = browser.new_context(viewport=VIEWPORT)
    page = context.new_page()
    try:
        yield page
    finally:
        context.close()


def _open_chat(page: Page) -> None:
    response = page.goto(f"{BASE_URL}/chat", wait_until="load", timeout=30000)
    assert response is not None, "no response from /chat"
    assert response.status == 200, f"/chat answered HTTP {response.status}"
    page.locator('[data-testid="chat-player"]').first.wait_for(state="visible")


def _boxes(page: Page) -> tuple[dict[str, float], dict[str, float]]:
    bar = page.locator('[data-testid="chat-player"]').first.bounding_box()
    composer = page.locator(".chat-composer").first.bounding_box()
    assert bar is not None and composer is not None, "bar or composer has no box"
    return bar, composer


def test_the_bar_sits_directly_above_the_composer(page: Page) -> None:
    _open_chat(page)
    bar, composer = _boxes(page)
    print(f"bar={bar} composer={composer}")
    bar_bottom = bar["y"] + bar["height"]
    assert bar_bottom <= composer["y"] + 1, (
        f"bar overlaps the composer: {bar} {composer}"
    )
    assert composer["y"] - bar_bottom < 24, (
        f"a gap opened between the bar and the composer: {composer['y'] - bar_bottom!r}"
    )
    assert bar["x"] >= composer["x"] - 1, "bar starts left of the composer"
    assert bar["width"] <= composer["width"] + 1, "bar is wider than the composer"


def test_the_bar_states_the_truth_with_no_token(page: Page) -> None:
    page.route(
        "**/api/spotify/player/state",
        lambda route: route.fulfill(
            status=503,
            content_type="application/json",
            body='{"available": false, "reason": "no_token"}',
        ),
    )
    _open_chat(page)
    state = page.locator('[data-testid="chat-player-state"]').first
    state.wait_for(state="visible")
    text = (state.text_content() or "").strip()
    print(f"state={text!r}")
    assert "Connect Spotify to play here" in text, f"no_token is not stated: {text!r}"
    link = state.locator("a")
    assert link.count() == 1 and link.get_attribute("href") == "/settings#spotify"


def test_the_bar_states_the_truth_from_live_server(page: Page) -> None:
    _open_chat(page)
    state = page.locator('[data-testid="chat-player-state"]').first
    state.wait_for(state="visible")
    text = (state.text_content() or "").strip()
    assert any(
        phrase in text
        for phrase in (
            "Connect Spotify to play here",
            "No active device",
            "Spotify Premium required",
            "Reconnect Spotify",
        )
    ) or (
        (
            page.locator('[data-testid="chat-player-title"]').first.text_content() or ""
        ).strip()
        not in {"", "Nothing playing", "Player unavailable"}
    ), f"unexpected live player state strip: {text!r}"


def test_play_is_disabled_quietly_but_present_and_bounded(page: Page) -> None:
    _open_chat(page)
    play = page.locator('[data-testid="chat-player-play"]').first
    play.wait_for(state="visible")
    play.scroll_into_view_if_needed()
    # Tapping it must not pretend a track started: the state strip still says
    # the truth afterwards.
    play.click()
    page.wait_for_timeout(600)
    title = page.locator('[data-testid="chat-player-title"]').first.text_content()
    assert (title or "").strip() in {"Nothing playing", "Player unavailable"}
    bar, _ = _boxes(page)
    assert bar["y"] + bar["height"] <= VIEWPORT["height"], "bar sits below the fold"


def test_the_bar_survives_a_sent_message(page: Page) -> None:
    _open_chat(page)
    page.locator("#chat-input").fill("What did I listen to this week?")
    page.locator("#chat-send-btn").click()
    page.wait_for_timeout(1500)
    bar = page.locator('[data-testid="chat-player"]').first
    assert bar.is_visible(), "the play bar disappeared after sending a message"
    bar_box, composer_box = _boxes(page)
    assert bar_box["y"] + bar_box["height"] <= composer_box["y"] + 1
