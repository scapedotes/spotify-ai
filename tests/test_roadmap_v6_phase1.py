"""Tests for Roadmap v6 Phase 1: Mobile-First Chat Shell & Universal Contextual Layer."""

from pathlib import Path

from fastapi.testclient import TestClient

from spotify_ai.api.main import create_app

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src" / "spotify_ai" / "web" / "static"
TEMPLATES = ROOT / "src" / "spotify_ai" / "web" / "templates"


def test_mobile_chat_shell_collapses_chrome_and_fixes_touch_targets() -> None:
    """Mobile Chat keeps a slim 1-row header + model bottom sheet + >=44px followups + >=8px gaps."""
    chat_html = (TEMPLATES / "chat.html").read_text(encoding="utf-8")
    chat_css = (STATIC / "css" / "chat.css").read_text(encoding="utf-8")
    chat_js = (STATIC / "chat.js").read_text(encoding="utf-8")

    # Slim mobile header exposes compact Model pill wired to Model Bottom Sheet
    assert 'data-chat-role="header-model-pill"' in chat_html
    assert 'role(root, "header-model-pill")' in chat_js
    assert "openModelPanel();" in chat_js

    # Mobile media query collapses secondary composer bands to reclaim >=500px reading viewport
    p1_css = chat_css.split("Roadmap v6 — Phase 1", 1)[1]
    assert 'body[data-chat-page="true"] .chat-telemetry-strip' in p1_css
    assert 'body[data-chat-page="true"] .chat-composer-tools' in p1_css
    assert 'body[data-chat-page="true"] .chat-config-bar .chat-config-field' in p1_css

    # Real _chat_followups.html classes meet 44x44px touch targets with 8px spacing
    assert 'body[data-chat-page="true"] .chat-followups-refresh' in p1_css
    assert 'body[data-chat-page="true"] .chat-followups-showall' in p1_css
    assert "min-width: var(--tap-min);" in p1_css
    assert "min-height: var(--tap-min);" in p1_css
    assert "gap: var(--space-xs);" in p1_css

    # Jump-to-latest stays hidden while pinned and does not span full width over typing dots
    assert "if (!overflows || atBottom() || pinned)" in chat_js
    assert "max-width: fit-content;" in p1_css

    # Memory tab input wraps cleanly full-width on mobile
    assert 'body[data-chat-page="true"] .chat-memory-add-input' in p1_css


def test_contextual_chat_sheet_intercepts_ask_chat_and_supports_fullscreen() -> None:
    """_chat_sheet.html offers 1-tap full-screen handoff and chat-sheet.js intercepts [data-ask-chat]."""
    sheet_html = (TEMPLATES / "partials" / "_chat_sheet.html").read_text(
        encoding="utf-8"
    )
    sheet_js = (STATIC / "js" / "chat-sheet.js").read_text(encoding="utf-8")
    macros_html = (TEMPLATES / "_macros.html").read_text(encoding="utf-8")

    assert 'data-chat-role="open-fullscreen"' in sheet_html
    assert 'data-testid="chat-open-fullscreen"' in sheet_html
    assert "data-ask-question=" in macros_html
    assert "data-ask-context-kind=" in macros_html
    assert "data-ask-context-label=" in macros_html
    assert 'target.closest("[data-ask-chat]")' in sheet_js
    assert "questionFromAskLink" in sheet_js
    assert "sheet.querySelector('[data-chat-role=\"open-fullscreen\"]')" in sheet_js


def test_core_surfaces_render_contextual_ask_chat_triggers_and_sheet() -> None:
    """Discover, History, Library, and Settings all render 1-tap contextual Ask Chat triggers."""
    app = create_app()
    client = TestClient(app)

    for path in ("/discover", "/history", "/library", "/settings"):
        resp = client.get(path)
        assert resp.status_code == 200, f"{path} returned {resp.status_code}"
        html = resp.text
        assert "data-ask-chat" in html, f"{path} missing data-ask-chat trigger"
        assert "data-ask-question=" in html, f"{path} missing data-ask-question"
        assert 'id="chat-sheet"' in html, f"{path} missing contextual chat sheet"
        assert 'data-chat-role="open-fullscreen"' in html


def test_mobile_you_hub_and_tabbar_spacing() -> None:
    """5th You tab wraps without clipping on mobile and tabbar items have >=8px spacing."""
    studio_css = (STATIC / "css" / "studio.css").read_text(encoding="utf-8")
    p1_studio = studio_css.split("Roadmap v6 — Phase 1", 1)[1]

    assert ".tabbar {\n    gap: var(--space-xs);" in p1_studio
    assert 'body .section-bar[data-section="you"]' in p1_studio
    assert "flex-wrap: wrap;" in p1_studio
    assert ".ask-chat-link,\n.ui-chat-fullscreen" in p1_studio
