"""Roadmap v6 P5.4 · real headless Chromium mobile+desktop no-overflow gate."""

from __future__ import annotations

import os

import pytest
from playwright.sync_api import Browser, Page

BASE_URL = "http://localhost:8765"

VIEWPORTS = []
for _raw in os.environ.get("E2E_VIEWPORTS", "390x844,375x667,1440x900").split(","):
    _w, _h = _raw.strip().split("x")
    VIEWPORTS.append((int(_w), int(_h)))


@pytest.mark.e2e
@pytest.mark.parametrize("theme", ["dark", "light"])
@pytest.mark.parametrize("viewport", VIEWPORTS, ids=[f"{w}x{h}" for w, h in VIEWPORTS])
def test_pages_have_no_overflow_console_errors_or_small_targets(
    server: None,
    browser: Browser,
    viewport: tuple[int, int],
    theme: str,
) -> None:
    width, height = viewport
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        color_scheme=theme,
        ignore_https_errors=True,
        user_agent=(
            "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/149.0.0.0 Mobile Safari/537.36"
        ),
    )
    page: Page = ctx.new_page()
    errors: list[str] = []
    page.on(
        "console", lambda msg: errors.append(msg.text) if msg.type == "error" else None
    )
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    try:
        for path in (
            "/",
            "/insights",
            "/library",
            "/library/liked",
            "/history",
            "/playlists",
            "/settings",
        ):
            page.goto(f"{BASE_URL}{path}", wait_until="networkidle", timeout=30000)
            overflow = page.evaluate(
                "() => Math.max(0, document.documentElement.scrollWidth - window.innerWidth)"
            )
            assert overflow <= 1, (
                f"{path} overflows by {overflow}px at {width}x{height} ({theme})"
            )
            if path == "/":
                if width <= 390:
                    reading = page.evaluate(
                        """() => {
                          const el = document.querySelector('[data-chat-role="messages"]')
                            || document.getElementById('chat-messages')
                            || document.querySelector('.chat-messages');
                          return el ? el.getBoundingClientRect().height : 0;
                        }"""
                    )
                    assert reading >= 500, (
                        f"mobile chat reading height too small: {reading}px"
                    )
                small = page.evaluate(
                    """() => {
                      const bad = [];
                      document.querySelectorAll('.ui-btn, .chat-playlist-action, .chat-bottom-nav a, .tabbar a').forEach((el) => {
                        const r = el.getBoundingClientRect();
                        if (r.width > 0 && r.height > 0 && (r.width < 44 || r.height < 44)) bad.push(el.className + ':' + Math.round(r.height));
                      });
                      return bad.slice(0, 5);
                    }"""
                )
                assert not small, f"sub-44px targets on /: {small}"
        fatal = [e for e in errors if "401" in e or "Uncaught" in e or "TypeError" in e]
        assert not fatal, f"console errors: {fatal[:5]}"
    finally:
        page.close()
        ctx.close()
