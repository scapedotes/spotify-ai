"""KI-025 · the service worker, in a real Chromium, at its real scope.

The plain suite can parse ``sw.js``, assert the route that serves it and do the
arithmetic that says a script at ``/sw.js`` has the scope ``/``.  Three things
only a browser can answer are answered here:

* the **scope the browser reports** for the registration the page makes — the
  string ``registration.scope``, plus the script URL the browser's own worker
  registry holds.  That is the measurement KI-025 asked for; the unit suite
  merely predicts it from the URL;
* the **navigation path is live**: with the page controlled by the worker and
  the browser offline, a page navigation comes back as the worker's offline
  notice — a status and a body the worker wrote, not the server's;
* the **conservative policy survived the wider scope**: the same offline
  browser still gets a precached ``/static/`` stylesheet out of the cache, and
  ``/api/`` still reaches the network and fails rather than being answered by
  the worker.  An over-broad worker would show up here as a cached API
  response or, worse, a stale authenticated page.

What is *not* claimed: this is ``http://localhost``, which the spec treats as a
secure context, so it is the service-worker machinery that is measured — not
the deployed origin's TLS or the install prompt's UI.

Run: ``uv run pytest tests/e2e/test_pwa_playwright.py`` (needs Chromium and a
database the dev server can reach).
"""

from __future__ import annotations

from playwright.sync_api import Browser, BrowserContext, Page

#: Same origin the e2e conftest starts the dev server on.
BASE_URL = "http://localhost:8765"
#: A page the shell renders at its own URL.  ``/`` is the first-run dashboard,
#: which redirects a fresh profile to /onboarding, and this module is about the
#: worker, not about that redirect.
PAGE_PATH = "/system-status"

#: The registration the page's own script makes, read back from the browser's
#: registry rather than from the template.
REGISTRATION = """() => navigator.serviceWorker.ready.then((registration) => ({
  scope: registration.scope,
  script: (registration.active
    || registration.installing
    || registration.waiting).scriptURL,
}))"""


def _context(browser: Browser) -> BrowserContext:
    return browser.new_context(ignore_https_errors=True)


def _registered(page) -> dict:
    """Wait for the page's registration and return what the browser reports."""
    return page.evaluate(REGISTRATION)


def _online_and_controlled(context: BrowserContext) -> Page:
    """A page at PAGE_PATH whose requests the worker actually controls.

    The first load only installs and activates the worker; the second one is
    the first that can be controlled by it, which is what makes the offline
    assertions below about the worker rather than about the network.
    """
    page = context.new_page()
    page.goto(f"{BASE_URL}{PAGE_PATH}", wait_until="load")
    _registered(page)
    page.reload(wait_until="load")
    assert page.evaluate("navigator.serviceWorker.controller !== null"), (
        "the page is not controlled by a service worker after a reload"
    )
    return page


class TestTheScopeTheBrowserReports:
    def test_the_registration_has_the_root_scope_and_the_root_script(
        self, browser: Browser, server: None
    ) -> None:
        context = _context(browser)
        try:
            page = context.new_page()
            page.goto(f"{BASE_URL}{PAGE_PATH}", wait_until="load")
            reported = _registered(page)

            assert reported["scope"] == f"{BASE_URL}/", reported
            assert reported["script"] == f"{BASE_URL}/sw.js", reported
            # The browser's own registry agrees, and holds nothing at the old
            # /static/ scope: registration is the root one and only that one.
            scripts = [worker.url for worker in context.service_workers]
            assert f"{BASE_URL}/sw.js" in scripts, scripts
            assert not any(url.endswith("/static/sw.js") for url in scripts), scripts
        finally:
            context.close()


class TestTheNavigationPathIsLive:
    def test_an_offline_navigation_is_the_workers_offline_notice(
        self, browser: Browser, server: None
    ) -> None:
        """The dormant path, exercised: offline, a navigation is the notice."""
        context = _context(browser)
        try:
            page = _online_and_controlled(context)
            online = page.content()
            assert "You are offline" not in online

            context.set_offline(True)
            response = page.goto(
                f"{BASE_URL}{PAGE_PATH}", wait_until="domcontentloaded"
            )

            assert response is not None
            # B-4 (sw.js ``offlineNotice()`` → ``renderOfflineShell()``):
            # offline, a navigation is the worker-drawn app shell served
            # 200, superseding B-3's bare 503 notice.
            assert response.status == 200, response.status
            assert "data-offline-shell" in page.content()
            assert "You are offline" in page.content()
            # And emphatically not the authenticated page the online load
            # rendered: the worker stores no document, so there is none to
            # replay.  This is the assertion that keeps it conservative.
            assert page.content() != online
        finally:
            context.set_offline(False)
            context.close()

    def test_the_offline_notice_says_why_there_is_nothing_to_show(
        self, browser: Browser, server: None
    ) -> None:
        context = _context(browser)
        try:
            page = _online_and_controlled(context)
            context.set_offline(True)
            page.goto(f"{BASE_URL}{PAGE_PATH}", wait_until="domcontentloaded")
            text = page.inner_text("body")
            # B-4 shell wording: it names every live surface as unavailable.
            assert "Unavailable while offline" in text, text
            assert "read live" in text, text
        finally:
            context.set_offline(False)
            context.close()


class TestThePolicyDidNotWiden:
    def test_the_offline_browser_still_gets_the_cached_shell(
        self, browser: Browser, server: None
    ) -> None:
        context = _context(browser)
        try:
            page = _online_and_controlled(context)
            context.set_offline(True)
            served = page.evaluate(
                """() => fetch('/static/style.css')
                     .then((response) => `http-${response.status}`)
                     .catch(() => 'network-error')"""
            )
            assert served == "http-200", served
        finally:
            context.set_offline(False)
            context.close()

    def test_offline_api_requests_are_not_answered_by_the_worker(
        self, browser: Browser, server: None
    ) -> None:
        """``/api/`` gets no ``respondWith()``: offline it must fail, not be
        served from the shell cache."""
        context = _context(browser)
        try:
            page = _online_and_controlled(context)
            context.set_offline(True)
            outcome = page.evaluate(
                """() => fetch('/api/analytics/dashboard')
                     .then((response) => `http-${response.status}`)
                     .catch(() => 'network-error')"""
            )
            assert outcome == "network-error", outcome
        finally:
            context.set_offline(False)
            context.close()


# ---------------------------------------------------------------------------
# The update path, as a fact rather than a comment
# ---------------------------------------------------------------------------
# A version bump is the documented way to ship a new cache: the served script
# carries Cache-Control: no-cache (pinned in tests/test_pwa.py), so the browser
# revalidates it on the next visit and installs the worker whose
# CACHE_VERSION changed; that worker's activate deletes every
# `spotify-ai-shell-*` cache that is not the current name.  What cannot be
# measured here is a *live* bump: it would require deploying a second version
# of sw.js while a browser held the first, which is a deploy-time experiment,
# not a test.  Stated as the mechanism, deliberately not as a verified claim.
