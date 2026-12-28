"""Regression tests for the Memory tab header layout & minimize toggle.

Ensures the Memory tab header stays pinned above the scrolling pane without
overlapping underlying Memory Vault / Graph content, and provides a persistent
minimize/expand toggle for mobile viewports.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHAT_HTML = ROOT / "src" / "spotify_ai" / "web" / "templates" / "chat.html"
CHAT_V6_CSS = ROOT / "src" / "spotify_ai" / "web" / "static" / "css" / "chat-v6.css"
CHAT_PAGE_JS = ROOT / "src" / "spotify_ai" / "web" / "static" / "js" / "chat-page.js"


def test_memory_tab_template_has_collapsible_header_bar() -> None:
    html = CHAT_HTML.read_text(encoding="utf-8")
    assert 'id="chat-memory-header-bar"' in html
    assert "data-mem-header-bar" in html
    assert 'id="chat-memory-active-label"' in html
    assert 'id="chat-memory-header-toggle"' in html
    assert "data-mem-header-toggle" in html
    assert 'aria-controls="chat-memory-header-body"' in html
    assert 'id="chat-memory-header-body"' in html


def test_memory_tab_css_prevents_sticky_overlap_and_isolates_scroll() -> None:
    css = CHAT_V6_CSS.read_text(encoding="utf-8")
    # Outer .chat-memory must not scroll (flex column with overflow: hidden).
    assert 'body[data-chat-page="true"] .chat-memory:not([hidden])' in css
    assert "overflow: hidden !important;" in css
    # Header bar must be static so it never floats over underlying content.
    assert ".chat-memory-header-bar" in css
    assert "position: static !important;" in css
    # Minimized state hides the subtabs/actions body.
    assert ".chat-memory-header-bar.is-minimized .chat-memory-header-body" in css
    assert "display: none !important;" in css
    # Only the active pane scrolls.
    assert ".chat-hindsight-pane:not([hidden])" in css
    assert "overflow-y: auto;" in css


def test_memory_tab_js_wires_minimize_toggle_and_pane_scroll_reset() -> None:
    js = CHAT_PAGE_JS.read_text(encoding="utf-8")
    assert "function setMemHeaderMinimized(minimized)" in js
    assert "spotrecap_mem_header_min" in js
    assert 'querySelector("[data-mem-header-toggle]")' in js
    assert 'getElementById("chat-memory-active-label")' in js
    assert "if (isTarget) p.scrollTop = 0;" in js
