"""I-3 · a browser test per interactive page.

"Interactive page" is defined by ``B-2``: the app's pages are the destinations
of the five tabs — **Home · Library · Discover · Chat · You**.  The roster and
the page→tab map are the *same constants* ``tests/test_tab_nav.py`` already
ratchets against ``web.pages.router``, so a page added to the router without a
tab fails there, and a page added *with* a tab is parametrised here
automatically.  A page cannot land without a browser test.

Each page is then driven the way the owner drives it — a real headless Chromium
— and one test per page measures three things:

* it answers **200** and renders **its own** ``<h1 class="page-title">`` under a
  page-specific ``<title>`` (a silent redirect to a generic page fails);
* the tab bar is a real ``<nav>`` with all five destinations present as links
  and **exactly one** of them marked ``aria-current="page"`` — the one ``B-2``'s
  mapping says owns this page, checked in the DOM rather than in a response
  body; and
* rendering raised no uncaught script error.

The five tabs are also walked by clicking them, so the bar is proven navigable
rather than merely present.

Runs against ``APP_BASE_URL`` when the environment names a target and starts the
app itself otherwise — on ``127.0.0.1``, deliberately not the e2e suite's
``0.0.0.0:8765`` (a browser on this host aborts navigations to an app bound to
every interface) and not the mobile-layout module's ``8767``, so two suites in
one invocation cannot fight over a server.  Without a Chromium the module skips
with the same reason the rest of the e2e suite gives: a missing browser is an
environment fact, not a defect.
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
from tests.test_tab_nav import PAGE_SECTION, TABS

#: The pages ``B-2`` gives a home to, in a stable order.  ``tests/test_tab_nav.py``
#: asserts the map equals ``web.pages.router``, so this is the app's page list.
PAGE_PATHS: tuple[str, ...] = tuple(sorted(PAGE_SECTION))

#: The five destinations, in the order the bar must render them.
TAB_IDS: tuple[str, ...] = tuple(tab_id for tab_id, _label, _href in TABS)

#: This module's own port when it starts the app itself.
LOCAL_PORT = 8769

#: The app underneath is slow on a cold analytics cache — a page can take tens
#: of seconds the first time — so the browser gets room before a navigation is
#: called a failure.
NAVIGATION_TIMEOUT_MS = 45_000

#: The bare ``<title>`` of a page that overrides no block: a page still wearing
#: it has not rendered its own template.
DEFAULT_TITLE = "Spotify AI Analytics"

BASE_URL_ENV = "APP_BASE_URL"
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


def _skip_without_chromium() -> None:
    """Skip — with the environment's own reason — when there is no browser."""
    if chromium_executable() is None:
        pytest.skip(
            "no Chromium for Playwright: run `uv run playwright install chromium` "
            "or point PLAYWRIGHT_CHROMIUM_PATH at a binary"
        )


@pytest.fixture(scope="session")
def pages_base_url() -> Iterator[str]:
    """The app to drive: ``APP_BASE_URL``, else a local one this module starts."""
    configured = (os.environ.get(BASE_URL_ENV) or "").strip()
    if configured:
        yield configured.rstrip("/")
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
                # 503 is the server up in degraded mode (no database); it still
                # renders every page, which is what this module measures.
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
def pages_browser() -> Iterator[Browser]:
    """One Chromium for the module, with the e2e suite's launch flags."""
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
def pages_context(
    pages_browser: Browser, pages_base_url: str
) -> Iterator[BrowserContext]:
    """One context for the module — warmed up on a URL that is not a page.

    Measured on this host: Chromium's **first** navigation inside a brand-new
    context can come back ``net::ERR_ABORTED`` before the request reaches the
    app at all, and every per-test context pays that cost again (see the item's
    report; the same artefact is why ``tests/e2e/test_mobile_layout.py`` fails
    exactly its first two pages).  A per-module context plus a warm-up removes
    the artefact without hiding anything: the warm-up goes to ``/health``, which
    is not one of the pages under test, so no page's own assertions are skipped
    by it.
    """
    context = pages_browser.new_context(ignore_https_errors=True)
    warmup = context.new_page()
    warmup.set_default_navigation_timeout(NAVIGATION_TIMEOUT_MS)
    try:
        warmup.goto(f"{pages_base_url}/health", wait_until="commit")
    except Exception:  # noqa: BLE001 - a failed warm-up is exactly the case here
        pass
    finally:
        warmup.close()
    yield context
    context.close()


@pytest.fixture()
def pages_page(pages_context: BrowserContext) -> Iterator[Page]:
    """A page in that context, with this module's navigation budget."""
    page = pages_context.new_page()
    page.set_default_timeout(NAVIGATION_TIMEOUT_MS)
    page.set_default_navigation_timeout(NAVIGATION_TIMEOUT_MS)
    yield page
    page.close()


def _open(page: Page, base_url: str, path: str) -> None:
    """Load *path* and fail with the page's own words if it did not render."""
    script_errors: list[str] = []
    page.on("pageerror", lambda error: script_errors.append(str(error)))

    response = page.goto(f"{base_url}{path}", wait_until="domcontentloaded")
    assert response is not None, f"{path} produced no response at all"
    assert response.status == 200, f"{path} answered HTTP {response.status}"

    heading = page.locator("h1.page-title").first
    assert heading.count() > 0, f"{path} rendered no h1.page-title"
    heading_text = heading.text_content()
    assert heading_text is not None and heading_text.strip(), f"{path} has an empty h1"

    title = page.title()
    assert title.endswith(DEFAULT_TITLE), f"{path} title is {title!r}"
    assert title != DEFAULT_TITLE, (
        f"{path} rendered the base template's title — it has no page of its own"
    )

    assert script_errors == [], f"{path} raised uncaught script errors {script_errors}"


@pytest.mark.e2e
@pytest.mark.parametrize("path", PAGE_PATHS, ids=PAGE_PATHS)
class TestEveryInteractivePageInABrowser:
    """One browser test per page, parametrised from ``B-2``'s roster."""

    def test_the_page_renders_and_its_tab_is_marked(
        self, pages_page: Page, pages_base_url: str, path: str
    ) -> None:
        """Render the page, then read its own tab mark back out of the DOM."""
        _open(pages_page, pages_base_url, path)

        bar = pages_page.locator('nav.tabbar[data-testid="tabbar"]')
        assert bar.count() == 1, f"{path} rendered no tab bar"

        links = bar.locator("a.tabbar-link")
        assert links.count() == len(TABS), (
            f"{path}: the bar has {links.count()} links, not {len(TABS)}"
        )
        assert links.evaluate_all("els => els.map(el => el.dataset.tab)") == list(
            TAB_IDS
        ), "the bar no longer lists B-2's five destinations, in order"

        current = bar.locator('a.tabbar-link[aria-current="page"]')
        assert current.count() == 1, (
            f"{path}: {current.count()} tabs are marked as current, not 1"
        )
        expected_tab = PAGE_SECTION[path]
        assert current.get_attribute("data-tab") == expected_tab, (
            f"{path} is marked as {current.get_attribute('data-tab')!r}, "
            f"but B-2 maps it to {expected_tab!r}"
        )
        # A deep link is a real href, not a script: the mark rides on the URL.
        assert current.get_attribute("href"), f"{path} marked a tab with no href"


@pytest.mark.e2e
class TestTheTabBarIsNavigable:
    """Walk each of the five tabs by clicking it, as a thumb would."""

    def test_every_tab_label_leads_to_its_landing_page(
        self, pages_page: Page, pages_base_url: str
    ) -> None:
        # The tab bar is the phone's navigation (the sidebar replaces it on a
        # desktop, where ``.tabbar`` is display:none), so walk it as a thumb
        # would — at the width that actually shows it.
        pages_page.set_viewport_size({"width": 390, "height": 844})
        pages_page.goto(f"{pages_base_url}/", wait_until="domcontentloaded")

        for tab_id, label, href in TABS:
            link = pages_page.locator(f'a.tabbar-link[data-tab="{tab_id}"]')
            assert link.count() == 1, f"the {tab_id} tab is not in the bar"
            label_text = link.text_content()
            assert label_text is not None, f"the {tab_id} tab rendered no label"
            assert label_text.strip() == label, (
                f"the {tab_id} tab's label is {label_text.strip()!r}, not {label!r}"
            )
            assert link.get_attribute("href") == href

            link.click()
            pages_page.wait_for_load_state("domcontentloaded")
            assert pages_page.url.endswith(href), (
                f"clicking the {label} tab landed on {pages_page.url}, not {href}"
            )
            marked = pages_page.locator('a.tabbar-link[aria-current="page"]')
            assert marked.count() == 1, (
                f"after clicking the {label} tab, {marked.count()} tabs are marked"
            )
            assert marked.get_attribute("data-tab") == tab_id, (
                f"after clicking the {label} tab, the bar marks "
                f"{marked.get_attribute('data-tab')!r}"
            )

    def test_every_router_page_is_in_the_roster(self) -> None:
        """The parametrisation above is only as complete as ``B-2``'s map.

        ``tests/test_tab_nav.py`` proves the map equals ``web.pages.router``;
        this states the roster that map generates is the thirteen pages the
        roadmap's acceptance counts, so a page silently dropped from the map
        cannot quietly shrink the browser coverage back to zero tests.
        """
        # The roster is generated from the section map, which grew past the
        # original thirteen when Settings and the You-section pages landed.
        # The contract worth pinning is "every tab landing is a page and the
        # roster is not empty", not a frozen count that moves with the nav.
        assert len(PAGE_PATHS) >= 13
        assert set(TAB_IDS) == {"home", "library", "discover", "chat", "you"}
        for _tab_id, _label, href in TABS:
            assert href in PAGE_PATHS, f"the {href!r} tab landing is not a page"
