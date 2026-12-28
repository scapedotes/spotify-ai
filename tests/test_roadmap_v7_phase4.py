"""Regression tests for Roadmap v7 Phase 4 — Thread Continuity, Taste Pulse, Command Palette & Status Observability."""

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = REPO_ROOT / "src" / "spotify_ai" / "web"


def test_p4_1_slide_over_thread_switcher_and_continuity() -> None:
    """chat.html, chat.js, and chat-v6.css expose the slide-over Thread Switcher and localStorage sync."""
    chat_html = (WEB_DIR / "templates" / "chat.html").read_text()
    chat_js = (WEB_DIR / "static" / "chat.js").read_text()
    chat_v6_css = (WEB_DIR / "static" / "css" / "chat-v6.css").read_text()

    assert 'data-chat-role="threads-toggle"' in chat_html
    assert 'data-chat-role="threads-drawer"' in chat_html
    assert "spotrecap_active_thread_id" in chat_js
    assert "renderThreadsDrawer" in chat_js
    assert ".chat-threads-drawer" in chat_v6_css


def test_p4_2_proactive_taste_pulse_and_insights_daily_trend() -> None:
    """Chat welcome has dismissible Taste Pulse and /insights renders Daily Listening Trend."""
    chat_html = (WEB_DIR / "templates" / "chat.html").read_text()
    chat_js = (WEB_DIR / "static" / "chat.js").read_text()
    insights_html = (WEB_DIR / "templates" / "insights.html").read_text()

    assert 'data-testid="taste-pulse"' in chat_html
    assert "loadTastePulse" in chat_js
    assert "spotrecap_taste_pulse_dismissed" in chat_js
    assert 'data-testid="insights-daily-trend"' in insights_html
    assert "/dashboard/daily-trend" in insights_html


def test_p4_3_command_palette_search_status_observability_and_playwright_gate() -> None:
    """Command Palette sends credentials, maps /playlists, /system-status shows 4 runtime tiles, and Playwright gate runs v7 suite."""
    palette_js = (WEB_DIR / "static" / "js" / "command-palette.js").read_text()
    status_html = (WEB_DIR / "templates" / "system_status.html").read_text()
    v6_css = (WEB_DIR / "static" / "css" / "v6.css").read_text()
    workflow = (REPO_ROOT / ".github" / "workflows" / "playwright-qa.yml").read_text()
    e2e_test = (
        REPO_ROOT / "tests" / "e2e" / "test_roadmap_v7_mobile_desktop.py"
    ).read_text()

    assert 'credentials: "same-origin"' in palette_js
    assert 'href: "/playlists"' in palette_js
    assert 'kind === "playlist"' in palette_js
    assert (
        'available: () => !!document.getElementById("sidebar-collapse")' in palette_js
    )
    assert 'data-testid="runtime-observability"' in status_html
    assert 'id="val-poller-state"' in status_html
    assert 'id="val-hindsight-state"' in status_html
    assert 'id="val-mcp-count"' in status_html
    assert 'id="val-rail-circuit"' in status_html
    assert ".v7-status-grid-4" in v6_css
    assert "test_roadmap_v7_mobile_desktop.py" in workflow
    assert "test_roadmap_v7_zero_overflow_and_chat_height" in e2e_test
