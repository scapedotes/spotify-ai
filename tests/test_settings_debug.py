"""S1 · the two sections this lane added to ``/settings``, and the honesty of
the scope block they carry.

The page is rendered through the app's own router with the database marked
unavailable — the sections under test never touch it — so the assertions below
are about markup a browser receives, not about a mock of it:

* ``#debug`` — a real ``role="switch"`` wired to ``debugEnabled``, a filter
  select whose six options are exactly the console's six tabs, and the stated
  promise that the console survives page changes.
* ``#shortcuts`` — a plain table of player and shell keys.
* the Spotify card's scope block — a *placeholder* that names the two endpoints
  it will read, plus the re-consent link; no scope is ever pre-rendered as
  granted, because on this page nobody measured anything at render time.
"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.web import pages

CONSOLE_FILTERS = ("all", "api", "ai", "spotify", "hindsight", "error")


@pytest.fixture()
def html() -> str:
    """The rendered ``/settings`` page, with no database behind it."""
    app = FastAPI()
    app.state.db_available = False
    app.include_router(pages.router)
    client = TestClient(app, raise_server_exceptions=False)
    response = client.get("/settings")
    assert response.status_code == 200, f"GET /settings -> {response.status_code}"
    return response.text


def test_debug_section_is_reachable_from_the_subnav(html: str) -> None:
    subnav = html.split('data-testid="settings-subnav"', 1)[1].split("</nav>", 1)[0]
    assert 'href="#debug"' in subnav
    assert 'href="#shortcuts"' in subnav
    assert 'id="debug"' in html
    assert 'id="shortcuts"' in html


def test_the_switch_is_a_switch_and_starts_off(html: str) -> None:
    section = html.split('data-testid="settings-debug"', 1)[1]
    switch_at = section.index('data-testid="settings-debug-switch"')
    tag = section[section.rindex("<button", 0, switch_at) : switch_at]
    assert 'role="switch"' in tag
    # Off is the persisted default, so the rendered attribute must say so
    # rather than waiting for script to admit it.
    assert 'aria-checked="false"' in section[: section.index("</button>", switch_at)]
    assert "debugEnabled" in section


def test_every_console_tab_has_a_filter_option(html: str) -> None:
    select = html.split('data-testid="settings-debug-filter"', 1)[1].split(
        "</select>", 1
    )[0]
    for key in CONSOLE_FILTERS:
        assert f'value="{key}"' in select, key
    assert select.count("<option") == len(CONSOLE_FILTERS)


def test_the_survives_navigation_promise_is_stated(html: str) -> None:
    section = html.split('data-testid="settings-debug-persistence"', 1)[1]
    assert "survives page" in section.split("</p>", 1)[0]


def test_shortcuts_table_lists_the_player_and_console_keys(html: str) -> None:
    table = html.split('data-testid="settings-shortcuts-table"', 1)[1].split(
        "</table>", 1
    )[0]
    rows = table.count("<tr")
    assert rows >= 7, f"expected a header row and six shortcut rows, found {rows}"
    for key in ("Space", "s", "r", "d", "Esc"):
        assert f"<kbd>{key}</kbd>" in table, key
    assert "Seek 10 seconds" in table


def test_scope_block_names_the_endpoints_it_reads(html: str) -> None:
    block = html.split('data-testid="settings-scope-section"', 1)[1]
    assert "/api/spotify/me" in block
    assert "/api/spotify/capabilities" in block
    # The table is built by settings.js from the API's answer; the template
    # must not ship one row of its own.
    assert 'data-testid="settings-scopes-table"' not in html


def test_reconsent_links_the_login_route(html: str) -> None:
    block = html.split('data-testid="settings-scope-section"', 1)[1]
    assert 'href="/api/spotify/connect"' in block
    assert "/api/spotify/login" in block


def test_resume_strip_states_nothing_it_did_not_read(html: str) -> None:
    strip = html.split('data-testid="settings-resume"', 1)[1].split("</p>", 1)[0]
    assert "Where you left off" in strip
    # The line is filled from the Store at runtime; the server must not claim a
    # surface it has no way to know.
    assert "Last surface" not in strip


def test_chat_model_picker_has_active_pill_and_no_raw_form() -> None:
    """Verify Track 5 Chat Model Picker has removed raw form and added active pill + searchable sheet."""
    app = FastAPI()
    app.state.db_available = False
    app.include_router(pages.router)
    client = TestClient(app, raise_server_exceptions=False)
    response = client.get("/chat")
    assert response.status_code == 200, f"GET /chat -> {response.status_code}"
    chat_html = response.text

    assert 'data-chat-role="model-form"' not in chat_html
    assert 'data-testid="chat-model-provider"' not in chat_html
    assert 'data-testid="chat-model-id"' not in chat_html
    assert 'data-testid="chat-model-key"' not in chat_html

    assert 'data-chat-role="model-pill"' in chat_html
    assert 'data-testid="chat-model-pill"' in chat_html
    assert 'data-chat-role="model-tabs"' in chat_html
    assert 'data-testid="chat-model-tabs"' in chat_html
    assert 'data-chat-role="model-search"' in chat_html
    assert 'data-testid="chat-model-search"' in chat_html
    assert 'data-chat-role="model-options"' in chat_html
    assert 'data-testid="chat-model-options"' in chat_html


def test_mini_player_has_live_transport_controls() -> None:
    """Verify live transport controls (prev, play, next, queue) on mini-player."""
    app = FastAPI()
    app.state.db_available = False
    app.include_router(pages.router)
    client = TestClient(app, raise_server_exceptions=False)
    response = client.get("/settings")
    assert response.status_code == 200
    page_html = response.text

    assert 'id="mp-prev"' in page_html
    assert 'id="mp-play"' in page_html
    assert 'id="mp-next"' in page_html
    assert 'id="mp-queue"' in page_html

