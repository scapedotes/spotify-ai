"""Playwright Mobile (390x844, 375x667) & Desktop (1440x900) E2E gate for Roadmap v7."""

import os

import pytest

pytestmark = pytest.mark.e2e

BASE_URL = os.getenv("SPOTRECAP_E2E_URL", "http://127.0.0.1:8765").rstrip("/")
VIEWPORTS: tuple[tuple[int, int, str], ...] = (
    (390, 844, "mobile-390"),
    (375, 667, "mobile-375"),
    (1440, 900, "desktop-1440"),
)
ROUTES: tuple[str, ...] = (
    "/",
    "/dashboard",
    "/insights",
    "/playlists",
    "/library",
    "/library/liked",
    "/discover",
    "/history",
    "/settings",
    "/system-status",
)


def _playwright_sync():
    playwright_sync = pytest.importorskip("playwright.sync_api")
    return playwright_sync.sync_playwright


@pytest.mark.parametrize(("width", "height", "label"), VIEWPORTS)
def test_roadmap_v7_zero_overflow_and_chat_height(
    width: int, height: int, label: str
) -> None:
    """Assert 0px horizontal overflow, >=44px mobile chat reading space, and paginated /playlists."""
    sync_playwright = _playwright_sync()
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        failed_requests: list[str] = []
        page.on(
            "response",
            lambda r: (
                failed_requests.append(f"{r.status} {r.url}")
                if r.status in (401, 404, 500)
                and "/api/" in r.url
                and "/features" not in r.url
                else None
            ),
        )
        for route in ROUTES:
            resp = page.goto(
                f"{BASE_URL}{route}", wait_until="domcontentloaded", timeout=20000
            )
            assert resp is not None and resp.status < 500, f"{label} {route} failed"
            overflow = page.evaluate(
                "() => document.documentElement.scrollWidth - window.innerWidth"
            )
            assert overflow <= 1, f"{label} {route} horizontal overflow: {overflow}px"
            if route == "/" and width <= 400:
                log_height = page.evaluate(
                    "() => { const el = document.querySelector('.chat-messages'); return el ? el.getBoundingClientRect().height : 0; }"
                )
                assert log_height >= 400, (
                    f"{label} mobile chat reading area too small: {log_height}px"
                )
            if route == "/playlists":
                card_count = page.evaluate(
                    "() => document.querySelectorAll('[data-testid=\"playlist-hub-card\"]').length"
                )
                assert card_count <= 24, f"{label} /playlists unpaginated: {card_count}"
        assert not failed_requests, f"{label} API errors: {failed_requests}"
        browser.close()
