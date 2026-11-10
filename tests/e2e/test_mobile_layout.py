"""B-5, "the mobile layout pass", measured rather than asserted.

The roadmap's acceptance for B-5 is two numbers on every page of the app:

* ``scrollWidth <= clientWidth`` at **380 px** - the width A-10's deploy smoke
  check already renders at, so the narrowest profile the project promised
  cannot scroll sideways either; and
* every interactive control is at least **44 px** in both axes, so a thumb can
  actually hit it.

Both are measured here in a real headless Chromium on the same device profile
the A-12 journey uses (``tests/e2e/journey_harness.py``), with the viewport
narrowed from 390 to 380.  The page list is imported from that harness on
purpose: if a page is added to the app, the A-12 journey and this test grow
together instead of this one silently measuring a stale subset.

Runs against ``APP_BASE_URL`` when the environment names a target, and starts
the app itself (on a port of its own, never the e2e suite's 8765) otherwise, so
it is meaningful standalone.  Without a Chromium it skips with the same reason
the e2e suite gives - a missing browser is an environment fact, not a defect.

The colour/spacing values of the fix live in ``style.css``; every one of them
comes from ``design-tokens.css`` so the B-1 ad-hoc-CSS ratchet is untouched.
"""

import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Browser, BrowserContext, Page, sync_playwright

from tests.e2e.conftest import chromium_executable
from tests.e2e.journey_harness import (
    APP_PAGES,
    BASE_URL_ENV,
    DEVICE_SCALE_FACTOR,
    MOBILE_USER_AGENT,
    sign_in,
)

#: The width the older 380 px smoke check renders at (A-10's fifth criterion).
MOBILE_VIEWPORT_WIDTH = 380
MOBILE_VIEWPORT_HEIGHT = 844

#: Phase B's minimum hit area for a touch control (the ``--tap-min`` token).
TAP_TARGET_MIN_PX = 44

#: Port for the app started when APP_BASE_URL names no target.  Deliberately
#: not the e2e suite's 8765: running both suites in one pytest invocation must
#: not have one suite's teardown kill the other's server.
LOCAL_PORT = 8767

PROJECT_ROOT = Path(__file__).resolve().parent.parent

#: Every page of the app, in sidebar order, as the A-12 journey names them.
APP_PAGE_PATHS: tuple[str, ...] = (
    "/",
    "/dashboard",
    "/chat",
    "/insights",
    "/recommend",
    "/memory",
    "/explore",
    "/visualizer",
    "/cultural",
    "/compatibility",
    "/quiz",
    "/system-status",
)

#: What counts as an interactive control.  ``[onclick]`` is included because
#: this codebase wires some affordances onto non-button elements; an element
#: with a handler is a tap target whether or not it is a <button>.
CONTROL_SELECTOR = (
    "a[href], button, input:not([type='hidden']), select, textarea, "
    "[role='button'], [onclick]"
)

#: Measures the document's horizontal scroll and every undersized control.
_MEASURE_JS = """
() => {
  const TAP = %d;
  const controls = document.querySelectorAll(%s);
  const small = [];
  const seen = new Set();
  for (const el of controls) {
    if (seen.has(el)) { continue; }
    seen.add(el);
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') { continue; }
    const rect = el.getBoundingClientRect();
    if (rect.width === 0 && rect.height === 0) { continue; }
    // Layout rounds to the nearest device pixel, so a 44px floor can render
    // 43.99999; judge the box against the floor with that tolerance rather than
    // demanding exact float equality.
    const EPS = 0.5;
    if (rect.width >= TAP - EPS && rect.height >= TAP - EPS) { continue; }
    small.push({
      tag: el.tagName.toLowerCase(),
      id: el.id || '',
      text: (el.textContent || '').trim().slice(0, 40),
      width: Math.round(rect.width),
      height: Math.round(rect.height),
    });
  }
  return {
    scrollWidth: document.scrollingElement.scrollWidth,
    clientWidth: document.scrollingElement.clientWidth,
    controlCount: seen.size,
    small: small,
  };
}
""" % (TAP_TARGET_MIN_PX, repr(CONTROL_SELECTOR))


def _skip_without_chromium() -> None:
    """Skip — with the environment's own reason — when there is no browser."""
    if chromium_executable() is None:
        pytest.skip(
            "no Chromium for Playwright: run `uv run playwright install chromium` "
            "or point PLAYWRIGHT_CHROMIUM_PATH at a binary"
        )


@pytest.fixture(scope="session")
def layout_base_url() -> Iterator[str]:
    """The app to measure: ``APP_BASE_URL``, else a local one this test starts."""
    configured = (os.environ.get(BASE_URL_ENV) or "").strip()
    if configured:
        yield configured
        return

    _skip_without_chromium()
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "spotify_ai.api.main:create_app",
            "--factory",
            "--host",
            "127.0.0.1",
            "--port",
            str(LOCAL_PORT),
        ],
        cwd=str(PROJECT_ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base_url = f"http://127.0.0.1:{LOCAL_PORT}"
    try:
        for _ in range(60):
            try:
                response = urllib.request.urlopen(f"{base_url}/health", timeout=2)
                if response.getcode() in (200, 503):
                    break
                time.sleep(1)
            except urllib.error.HTTPError as exc:
                # 503 is the server up in degraded mode (no database), which is
                # still a running app that renders every page.
                if exc.code == 503:
                    break
                time.sleep(1)
            except urllib.error.URLError, ConnectionRefusedError, OSError:
                time.sleep(1)
        else:
            pytest.fail("the local app did not answer /health within 60 seconds")
        yield base_url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


@pytest.fixture(scope="session")
def layout_browser() -> Iterator[Browser]:
    """One Chromium for the module, matching the e2e suite's launch flags."""
    _skip_without_chromium()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            executable_path=chromium_executable(),
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        yield browser
        browser.close()


@pytest.fixture(scope="session")
def layout_context(
    layout_browser: Browser, layout_base_url: str
) -> Iterator[BrowserContext]:
    """The A-12 device profile at the 380 px width, signed in when gated."""
    context = layout_browser.new_context(
        viewport={"width": MOBILE_VIEWPORT_WIDTH, "height": MOBILE_VIEWPORT_HEIGHT},
        device_scale_factor=DEVICE_SCALE_FACTOR,
        is_mobile=True,
        has_touch=True,
        ignore_https_errors=True,
        user_agent=MOBILE_USER_AGENT,
    )
    password = (os.environ.get("SESSION_PASSWORD") or "").strip()
    if password:
        page = context.new_page()
        try:
            # Raises with the reason if the password is rejected.
            sign_in(page, layout_base_url, password)
        finally:
            page.close()
    yield context
    context.close()


@pytest.fixture()
def layout_page(layout_context: BrowserContext) -> Iterator[Page]:
    """A fresh page in the shared, device-profiled context."""
    page = layout_context.new_page()
    page.set_default_timeout(20000)
    yield page
    page.close()


def _open(layout_page: Page, base_url: str, path: str) -> dict:
    """Load *path* and return the layout measurements for it."""
    response = layout_page.goto(f"{base_url}{path}", wait_until="load")
    assert response is not None, f"{path}: navigation produced no response"
    assert response.status == 200, f"{path}: answered HTTP {response.status}"
    metrics = layout_page.evaluate(_MEASURE_JS)
    assert metrics["controlCount"] > 0, (
        f"{path}: found no interactive control at all, so the tap-target check "
        "would pass vacuously - the page did not render as expected"
    )
    return metrics


class TestThePageListIsTheAppsPageList:
    """The parametrization must not drift away from the app."""

    def test_it_matches_the_journey_harness(self) -> None:
        assert tuple(APP_PAGES) == APP_PAGE_PATHS

    def test_it_covers_every_page_the_roadmap_names(self) -> None:
        assert len(APP_PAGE_PATHS) == 12
        assert APP_PAGE_PATHS[0] == "/"


@pytest.mark.parametrize("path", APP_PAGES)
def test_no_horizontal_scroll_at_380px(
    layout_page: Page, layout_base_url: str, path: str
) -> None:
    """A phone must never scroll sideways: ``scrollWidth <= clientWidth``."""
    metrics = _open(layout_page, layout_base_url, path)
    overflow = metrics["scrollWidth"] - metrics["clientWidth"]
    assert overflow <= 0, (
        f"{path}: the document is {overflow} px wider than the "
        f"{metrics['clientWidth']} px viewport "
        f"({metrics['scrollWidth']} px scrollWidth). Fix the layout, do not "
        f"clip it: a card, grid or flex row is overflowing its column."
    )


@pytest.mark.parametrize("path", APP_PAGES)
def test_tap_targets_are_at_least_44px(
    layout_page: Page, layout_base_url: str, path: str
) -> None:
    """Every interactive control must be a >= 44x44 px hit area."""
    metrics = _open(layout_page, layout_base_url, path)
    small = metrics["small"]
    assert not small, (
        f"{path}: {len(small)} interactive control(s) below "
        f"{TAP_TARGET_MIN_PX}x{TAP_TARGET_MIN_PX} px: {small}"
    )
