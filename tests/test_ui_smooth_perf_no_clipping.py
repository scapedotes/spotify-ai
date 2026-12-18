"""Regression tests for smooth 60fps scrolling, zero-reflow JS, and anti-clipping UI polish."""

from pathlib import Path
import re

WEB_DIR = Path(__file__).resolve().parents[1] / "src" / "spotify_ai" / "web"
STATIC = WEB_DIR / "static"
STATIC_CSS = STATIC / "css"
STATIC_JS = STATIC / "js"
TEMPLATES = WEB_DIR / "templates"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_studio_uses_composited_ambient_layer_not_body_bg_fixed() -> None:
    css = _read(STATIC_CSS / "studio.css")
    assert "background-attachment: fixed;" not in css
    assert "body::before" in css
    assert "contain: strict;" in css
    assert "touch-action: manipulation;" in css
    assert "content-visibility: auto;" in css
    assert "will-change: transform, width;" not in css


def test_desktop_main_content_flushes_sticky_header_at_top_zero() -> None:
    css = _read(STATIC_CSS / "studio.css")
    assert "padding: 0 var(--space-xl) var(--space-3xl);" in css
    assert "overflow: clip;" in css


def test_scrolling_cards_do_not_stack_backdrop_blur_layers() -> None:
    studio_css = _read(STATIC_CSS / "studio.css")
    card_block = studio_css.split(".card,\n.ui-card {")[1].split("}")[0]
    assert "backdrop-filter" not in card_block
    assert "overflow: clip;" in card_block

    memory_css = _read(STATIC_CSS / "memory.css")
    mem_card_block = memory_css.split(".mem-card {")[1].split("}")[0]
    assert "backdrop-filter" not in mem_card_block
    assert "content-visibility: auto;" in mem_card_block

    chat_css = _read(STATIC_CSS / "chat.css")
    bubble_block = chat_css.split(".chat-msg.assistant .chat-msg-content {")[1].split(
        "}"
    )[0]
    assert "backdrop-filter" not in bubble_block
    assert "content-visibility: auto;" in chat_css


def test_style_css_eliminates_layout_thrashing_transition_all() -> None:
    css = _read(STATIC / "style.css")
    assert re.search(r"transition\s*:[^;]*\ball\b", css) is None


def test_ranked_track_actions_wrap_without_right_edge_clipping() -> None:
    page_core = _read(STATIC_CSS / "page-core.css")
    block = page_core.split(".ranked-item .ui-track-actions {")[1].split("}")[0]
    assert "flex-wrap: wrap;" in block
    assert "overflow: visible;" in block

    dashboard_css = _read(STATIC_CSS / "dashboard.css")
    dash_block = dashboard_css.split(".ranked-item .ui-track-actions {")[1].split("}")[
        0
    ]
    assert "flex-wrap: wrap;" in dash_block
    assert "overflow: visible;" in dash_block


def test_base_html_avoids_render_blocking_font_import_and_head_reflow() -> None:
    html = _read(TEMPLATES / "base.html")
    assert 'rel="preload" as="style"' in html
    assert 'href="https://fonts.googleapis.com/css2?' in html
    assert "DOMContentLoaded" in html


def test_glass_blur_is_lightweight_and_hidden_scroll_top_avoids_layer_cost() -> None:
    tokens = _read(STATIC_CSS / "design-tokens.css")
    assert "--glass-blur: 10px;" in tokens

    studio = _read(STATIC_CSS / "studio.css")
    btn_block = studio.split(".scroll-top-btn {")[1].split("}")[0]
    assert "visibility: hidden;" in btn_block
    assert "saturate(" not in btn_block


def test_shell_js_uses_targeted_observers_and_passive_raf_scroll() -> None:
    js = _read(STATIC_JS / "shell.js")
    assert "subtree: true" not in js
    assert "{ capture: true, passive: true }" in js
    assert "attachPlayerObserver" in js
    assert "scheduleStateSync" in js
    assert "lastScrolled" in js


def test_chat_page_js_avoids_innertext_reflow_and_root_subtree_observers() -> None:
    js = _read(STATIC_JS / "chat-page.js")
    assert ".innerText" not in js
    assert "scheduleContextPill" in js
    assert "scheduleMessagesSync" in js
    assert "scheduleTabsSync" in js
    assert "scheduleRailsSync" in js


def test_viewport_and_scroll_listeners_are_passive_and_raf_coalesced() -> None:
    sheet_js = _read(STATIC_JS / "chat-sheet.js")
    assert 'vv.addEventListener("scroll", scheduleApply, { passive: true })' in sheet_js
    assert 'vv.addEventListener("resize", scheduleApply, { passive: true })' in sheet_js

    pill_js = _read(STATIC_JS / "memory-pill.js")
    assert (
        'window.addEventListener("scroll", onViewportChange, { capture: true, passive: true })'
        in pill_js
    )
    assert "requestAnimationFrame" in pill_js

    settings_js = _read(STATIC_JS / "settings.js")
    assert "scheduleMark" in settings_js
    assert "requestAnimationFrame" in settings_js

    chat_js = _read(STATIC / "chat.js")
    assert (
        'window.visualViewport.addEventListener("scroll", schedulePageKeyboard, { passive: true })'
        in chat_js
    )
