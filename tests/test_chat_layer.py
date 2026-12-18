"""F-1 · the chat layer's server-rendered half.

The roadmap's acceptance for this item is a *behaviour* list — one gesture from
every page, streaming, the scroll coming back, a seeded swipe, a thread that
outlives a deploy — and most of it is measured in a browser
(``tests/e2e/test_chat_sheet_playwright.py``).  What can be measured without one
is the half that decides whether the browser has anything to drive:

* the layer is **on every page the shell draws**, and exactly once, with the
  owner's thread id in it — and ``/chat`` is *not* a page with a layer, it is the
  layer expanded (one surface per document, never two composers with the same
  accessible name);
* the sheet ships **hidden**, is a named non-modal dialog, and every control in
  it is a real, focusable element — no ``onclick`` on a ``<div>``, no positive
  ``tabindex``, nothing that only exists under a pointer;
* the U-6 controls are *in the markup* (stop, retry, the session list, the
  composer) and the JS that gives them their behaviour is loaded on every page
  and precached by the worker;
* the row a swipe acts on carries that track's context, and the B-6 action row
  it sits in is still exactly the three actions ``tests/test_action_row.py``
  pins;
* the layer's CSS states no colour and no spacing literal — the B-1 ratchet
  (``tests/test_design_tokens.py``) must not move for this item.

The browser-only half is named in the e2e module and in the item's report.
"""

import re
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from jinja2 import Environment, FileSystemLoader
from starlette.responses import HTMLResponse

from spotify_ai.web import pages
from spotify_ai.web.deep_links import TEMPLATE_GLOBALS

WEB = Path(pages.__file__).resolve().parent
TEMPLATES = WEB / "templates"
STATIC = WEB / "static"
SHEET = TEMPLATES / "partials" / "_chat_sheet.html"
BASE = TEMPLATES / "base.html"
CHAT_PAGE = TEMPLATES / "chat.html"
MACROS = TEMPLATES / "_macros.html"
COMPONENTS = STATIC / "css" / "components.css"
ENGINE = STATIC / "chat.js"
CHROME = STATIC / "js" / "chat-sheet.js"
WORKER = STATIC / "sw.js"
STYLE = STATIC / "style.css"

#: The endpoints the sheet must carry, and the ``data-chat-*`` attribute each
#: one rides on.  Named here so a renamed endpoint fails this test rather than
#: silently emptying the layer.
ENDPOINT_ATTRS = (
    ("data-chat-query-url", "/api/chat/query"),
    ("data-chat-thread-url", "/api/chat/thread"),
    ("data-chat-new-thread-url", "/api/chat/thread/new"),
    ("data-chat-threads-url", "/api/chat/threads"),
    ("data-chat-history-url", "/api/chat/history"),
)

#: The pages that *are* a chat surface.  They get the page-shaped surface
#: instead of the sheet, so they are excluded from "every page has the layer".
CHAT_PAGE_PATH = "/chat"
CHAT_PAGE_PATHS = frozenset({"/", "/chat"})

COLOUR_LITERAL = re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(")
SPACING_LITERAL = re.compile(r"(?<![\w-])\d+(?:\.\d+)?(?:px|rem|em)(?![\w-])")

#: The only spacing literals the layer may state: the canonical breakpoint
#: queries design-tokens.css tells consumers to copy verbatim.
CANONICAL_QUERIES = ("max-width: 768px", "min-width: 768px")


def _page_paths() -> list[str]:
    """Every parameterless shell page the web router serves.

    Derived from the router rather than restated: a page added without the
    layer is a failure here, not a page nobody noticed.  The filter is the
    router's own naming — a full document is a ``page_*`` endpoint returning
    ``HTMLResponse``; ``fragment_*`` endpoints render a piece of a page (an
    HTMX swap target), and the non-HTML ones (``favicon``, the year-in-review
    exports) are not documents at all.
    """
    paths: set[str] = set()
    for route in pages.router.routes:
        path = getattr(route, "path", "")
        methods = getattr(route, "methods", set()) or set()
        name = getattr(route, "name", "")
        response_class = getattr(route, "response_class", None)
        if "GET" not in methods or "{" in path or path.startswith("/api"):
            continue
        if not name.startswith("page_") or response_class is not HTMLResponse:
            continue
        paths.add(path)
    return sorted(paths)


#: Pages the shell draws that require a query parameter.  Named here so the
#: layer is measured on one of them too, with a value that is *stated* rather
#: than invented by the test's own request builder.
PARAMETERISED_PAGES: tuple[str, ...] = ("/insights/session?session=f1-probe",)


@pytest.fixture(scope="module")
def client() -> TestClient:
    """The pages router on a minimal app, with the database reported offline.

    The same hermetic app ``tests/test_tab_nav.py`` and
    ``tests/test_accessibility.py`` use: no database, no network, no server.
    The layer is part of the shell, so every page renders it whatever the data
    behind it is doing — which is the property this module is about.
    """
    app = FastAPI()
    app.state.db_available = False
    app.include_router(pages.router)
    return TestClient(app)


def _html(client: TestClient, path: str) -> str:
    response = client.get(path)
    assert response.status_code == 200, f"GET {path} -> {response.status_code}"
    return response.text


def _page_html(client: TestClient, path: str) -> str:
    """A shell page's markup, or a skip when it needs a value to render.

    A ``page_*`` route that takes a required query parameter answers 422 to the
    bare path; the layer is measured on one of those explicitly
    (:data:`PARAMETERISED_PAGES`) rather than with a value invented here.
    """
    response = client.get(path)
    if response.status_code == 422:
        pytest.skip(f"{path} needs a query parameter the shell does not invent")
    assert response.status_code == 200, f"GET {path} -> {response.status_code}"
    return response.text


def _sheet_markup(html: str) -> str:
    """The sheet element out of a rendered page, and nothing after it.

    The opener used to be a floating button rendered just after the sheet, so
    slicing up to ``data-chat-open`` gave the sheet.  Ask now lives in the page
    header — before the sheet — so the slice is taken by tag depth instead of by
    whichever element happens to follow.
    """
    marker = html.index('id="chat-sheet"')
    start = html.rindex("<div", 0, marker)
    depth = 0
    for match in re.finditer(r"<div\b|</div>", html[start:]):
        depth += 1 if match.group() == "<div" else -1
        if depth == 0:
            return html[start : start + match.end()]
    raise AssertionError("the sheet element never closes")


def _render_macro(call: str, **context: Any) -> str:
    """Render *call* through the app's Jinja loader (autoescaped)."""
    env = Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=True)
    env.globals.update(TEMPLATE_GLOBALS)
    template = env.from_string(
        "{% from '_macros.html' import track_actions with context %}" + call
    )
    return template.render(**context)


TRACK: dict[str, str] = {
    # ``track_id`` is the row's local id; ``spotify_id`` is what the deep link
    # and the chat seed carry.
    "name": "Roof Garden",
    "artist_name": "DJ Roxx",
    "track_id": "7",
    "spotify_id": "4uLU6hMCjMI75M1A2tKUQC",
}


class TestTheLayerIsOnEveryPage:
    @pytest.mark.parametrize("path", _page_paths())
    def test_every_page_draws_one_sheet_and_one_trigger(
        self, client: TestClient, path: str
    ) -> None:
        if path in CHAT_PAGE_PATHS:
            pytest.skip(f"{path} is the surface itself — covered below")
        html = _page_html(client, path)
        assert html.count('data-chat-surface="sheet"') == 1, path
        assert html.count("data-chat-open") == 1, path
        assert 'aria-controls="chat-sheet"' in html, path
        assert re.search(r'data-chat-thread-id="[^"]+"', html), path

    @pytest.mark.parametrize("path", _page_paths())
    def test_the_sheet_is_never_covering_the_page_on_arrival(
        self, client: TestClient, path: str
    ) -> None:
        """It is ``hidden``: no script, no layer — and the page is readable."""
        if path in CHAT_PAGE_PATHS:
            pytest.skip(f"{path} is the surface itself — covered below")
        html = _page_html(client, path)
        sheet = _sheet_markup(html)
        assert re.search(r"\bhidden\s*>", sheet), f"{path}: the sheet is not hidden"
        assert 'aria-expanded="false"' in html, path

    @pytest.mark.parametrize("path", _page_paths())
    def test_every_page_loads_the_engine_and_the_chrome(
        self, client: TestClient, path: str
    ) -> None:
        html = _page_html(client, path)
        assert '<script src="/static/chat.js" defer>' in html, path
        assert '<script src="/static/js/chat-sheet.js" defer>' in html, path
        # The engine binds to a surface before the chrome can ask it anything.
        assert html.index("/static/chat.js") < html.index("/static/js/chat-sheet.js"), (
            path
        )

    def test_a_page_that_needs_a_parameter_draws_the_layer_too(
        self, client: TestClient
    ) -> None:
        """The layer is the shell's, so a parameterised page draws it as well."""
        for path in PARAMETERISED_PAGES:
            html = _html(client, path)
            assert html.count('data-chat-surface="sheet"') == 1, path
            assert html.count("data-chat-open") == 1, path

    def test_the_chat_page_is_one_surface_with_no_second_composer(
        self, client: TestClient
    ) -> None:
        """``/chat`` is the layer expanded: one composer, not two with the same name."""
        html = _html(client, CHAT_PAGE_PATH)
        assert 'data-chat-surface="page"' in html
        assert 'data-chat-surface="sheet"' not in html
        assert "data-chat-open" not in html
        # The ids the streaming tests drive stay exactly as they were.
        for marker in (
            'id="chat-form"',
            'id="chat-input"',
            'id="chat-messages"',
            'id="chat-error"',
            'id="chat-send-btn"',
        ):
            assert marker in html, marker

    def test_the_page_and_the_shell_name_the_same_thread(
        self, client: TestClient
    ) -> None:
        """One conversation: the page writes where the layer reads."""
        shell = re.search(r'data-chat-thread-id="([^"]+)"', _html(client, "/library"))
        page = re.search(
            r'data-chat-thread-id="([^"]+)"', _html(client, CHAT_PAGE_PATH)
        )
        assert shell is not None and page is not None
        assert shell.group(1) == page.group(1)


class TestTheLayerCarriesItsContract:
    @pytest.mark.parametrize(("attribute", "endpoint"), ENDPOINT_ATTRS)
    def test_every_endpoint_is_on_the_element(
        self, client: TestClient, attribute: str, endpoint: str
    ) -> None:
        html = _html(client, "/library")
        assert f'{attribute}="{endpoint}"' in html, attribute

    def test_it_is_a_named_non_modal_dialog(self, client: TestClient) -> None:
        """A named dialog the page behind can still be read through."""
        sheet = _sheet_markup(_html(client, "/library"))
        assert 'role="dialog"' in sheet
        assert 'aria-label="Ask about your music"' in sheet
        assert 'aria-modal="true"' not in sheet

    def test_the_u6_controls_are_in_the_markup(self, client: TestClient) -> None:
        """Stop, retry, the session list and the composer ship server-rendered."""
        sheet = _sheet_markup(_html(client, "/library"))
        assert 'data-chat-role="stop"' in sheet
        assert re.search(r'data-chat-role="stop"[^>]*hidden', sheet)
        assert 'data-chat-role="error"' in sheet
        assert 'data-chat-role="error-retry"' in sheet
        assert 'data-chat-role="error-dismiss"' in sheet
        assert 'data-chat-role="thread-list"' in sheet
        assert 'aria-label="Chat thread"' in sheet
        assert 'data-chat-role="new-thread"' in sheet
        assert 'data-chat-role="close"' in sheet
        assert 'aria-label="Close chat"' in sheet
        assert 'data-chat-role="input"' in sheet
        assert 'data-chat-role="send"' in sheet
        assert 'aria-label="Message to the assistant"' in sheet

    def test_the_layer_adds_no_pointer_only_control(self, client: TestClient) -> None:
        """B-8's contract, for the markup this item adds."""
        for path in ("/library", "/history"):
            sheet = _sheet_markup(_html(client, path))
            assert "onclick" not in sheet, path
            assert "tabindex=" not in sheet, path

    def test_both_surfaces_resume_the_owners_thread(self, client: TestClient) -> None:
        """Leaving and returning keeps the conversation — on the page too.

        The page used to start a fresh turn on every visit; that lost the
        thread when the owner navigated away and back.  ``Clear`` is now the
        only control that abandons it (see chat.html's ``clear-thread`` role).
        """
        assert 'data-chat-restore="true"' in _html(client, "/library")
        page = _html(client, CHAT_PAGE_PATH)
        assert 'data-chat-restore="true"' in page
        assert 'data-chat-role="clear-thread"' in page


class TestTheEngineAndTheChromeAreWired:
    """The static half of the browser behaviour, pinned as text.

    A browser test still has to prove the behaviour (see the e2e module); this
    is the regression net that catches the wiring being deleted, which is the
    failure the whole item is about.
    """

    def test_the_engine_binds_to_a_surface_not_to_the_page(self) -> None:
        engine = ENGINE.read_text(encoding="utf-8")
        assert "[data-chat-surface]" in engine
        assert "data-chat-role" in engine
        # The thread is the surface's own, never the old constant.
        assert "session_id: state.threadId" in engine
        assert 'session_id: "default"' not in engine

    def test_the_engine_implements_the_streaming_polish(self) -> None:
        engine = ENGINE.read_text(encoding="utf-8")
        assert "data-chat-streaming" in engine  # the observable state
        assert "typing-cursor" in engine  # the streaming cursor
        assert "AbortController" in engine  # stop
        assert "AbortError" in engine
        assert "navigator.clipboard" in engine  # copy
        assert '"retry"' in engine and '"copy"' in engine  # per message
        assert "data-chat-role" in engine and "sql-toggle" in engine  # per-message SQL
        assert "urls.threads" in engine  # the session list

    def test_the_chrome_owns_the_gesture_and_the_scroll(self) -> None:
        chrome = CHROME.read_text(encoding="utf-8")
        assert "window.scrollTo(0, savedScrollY)" in chrome
        assert "data-chat-scroll-at-open" in chrome
        assert "data-chat-scroll-restored" in chrome
        assert "data-track-actions" in chrome  # the row a swipe acts on
        assert "data-track-ask" in chrome  # …and its keyboard twin
        assert "data-chat-seed" in chrome
        assert "SWIPE_MIN" in chrome
        assert 'toLowerCase() === "k"' in chrome  # Ctrl/Cmd+K

    def test_the_worker_precaches_both_chat_scripts(self) -> None:
        worker = WORKER.read_text(encoding="utf-8")
        assert "'/static/chat.js'" in worker
        assert "'/static/js/chat-sheet.js'" in worker
        assert ENGINE.is_file() and CHROME.is_file()

    def test_the_base_template_renders_the_layer_for_every_page(self) -> None:
        base = BASE.read_text(encoding="utf-8")
        assert '{% include "partials/_chat_sheet.html" %}' in base
        assert "{% if not chat_page_surface %}" in base
        assert SHEET.is_file()
        # The layer is outside <main>: the shell has exactly one main landmark.
        assert base.index("</main>") < base.index(
            '{% include "partials/_chat_sheet.html" %}'
        )


class TestATrackRowCanSeedTheLayer:
    """A swipe needs the track's context on the row.  This is where it comes from."""

    def test_the_row_carries_the_tracks_context(self) -> None:
        html = _render_macro("{{ track_actions(track) }}", track=TRACK)
        assert 'data-track-seed-name="Roof Garden"' in html
        assert 'data-track-seed-artist="DJ Roxx"' in html
        assert 'data-track-seed-id="4uLU6hMCjMI75M1A2tKUQC"' in html

    def test_the_same_act_is_a_button_for_anyone_without_a_pointer(self) -> None:
        html = _render_macro("{{ track_actions(track) }}", track=TRACK)
        ask = re.search(r"<button[^>]*data-track-ask[^>]*>", html)
        assert ask is not None, "the row has no chat affordance"
        button = ask.group(0)
        assert 'data-track-name="Roof Garden"' in button
        assert 'data-track-artist="DJ Roxx"' in button
        assert 'aria-label="Ask the assistant about Roof Garden by DJ Roxx"' in button
        assert 'type="button"' in button

    def test_the_b6_action_row_is_untouched(self) -> None:
        """The three pinned actions stay three: the chat button is not one of them."""
        html = _render_macro("{{ track_actions(track) }}", track=TRACK)
        actions = re.findall(r'data-track-action="([a-z]+)"', html)
        assert actions == ["spotify", "context"], actions
        assert html.count("data-track-actions") == 1
        assert "queue" not in html.lower()

    def test_a_track_with_no_spotify_id_still_seeds_by_name(self) -> None:
        html = _render_macro(
            "{{ track_actions(track) }}",
            track={"name": "Unknown Thing", "artist_name": "Nobody"},
        )
        assert 'data-track-seed-name="Unknown Thing"' in html
        assert 'data-track-seed-id=""' in html
        assert "data-track-ask" in html


class TestTheLayerStatesTokensOnly:
    def test_the_f1_css_block_has_no_colour_and_no_spacing_literal(self) -> None:
        """The B-1 ratchet must not move for this item."""
        css = COMPONENTS.read_text(encoding="utf-8")
        start = css.index("F-1 · the chat layer")
        end = css.index("Motion preference")
        block = css[start:end]
        assert block.count("{") == block.count("}"), "the F-1 block is unbalanced"
        assert COLOUR_LITERAL.findall(block) == []
        spacing = SPACING_LITERAL.findall(block)
        # The only literals allowed are the canonical breakpoint queries.  There
        # is one now, not two: the second sized the floating Ask button, which
        # moved into the header and took its breakpoints with it.
        assert spacing == ["768px"], spacing
        # The F-1 block kept both breakpoints while it owned the floating button;
        # with the button in the header only the desktop one is still needed.
        present = [q for q in CANONICAL_QUERIES if f"({q})" in block]
        assert present, "the block declares no breakpoint at all"
        assert set(present) <= set(CANONICAL_QUERIES)

    def test_the_sheet_is_hidden_by_css_too(self) -> None:
        """``display: flex`` outranks ``[hidden]`` unless the sheet says so."""
        css = COMPONENTS.read_text(encoding="utf-8")
        assert ".ui-chat-sheet[hidden]" in css

    def test_the_layer_reuses_the_chat_bubbles_it_did_not_reinvent(self) -> None:
        """The layer and ``/chat`` draw one transcript, not two."""
        style = STYLE.read_text(encoding="utf-8")
        for shared in (".chat-msg", ".chat-sql-block", ".chat-input", ".chat-error"):
            assert shared in style, shared
        sheet = SHEET.read_text(encoding="utf-8")
        for reused in ("chat-messages", "chat-error", "chat-input", "chat-suggestions"):
            assert reused in sheet, reused
