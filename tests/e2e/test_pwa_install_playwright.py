"""L1 · the install layer, in a real Chromium.

The plain suite (``tests/test_pwa_install.py``) reads the files: the manifest's
shape, the worker's headers, the head partial, the client script's surface.
Three things only a browser can answer are answered here:

* the manifest the page actually fetches parses and every ``src`` it names comes
  back 200 with an image content type — i.e. the install is backed by real
  files, not by paths that happen to look right;
* a dispatched ``beforeinstallprompt`` renders the card into the slot that the
  head partial ships inside a ``<template>`` — mounted into ``<body>``, not left
  inert, and with both controls at the 44 px tap minimum on a 390 px phone,
  where the card is actually used;
* an iPhone Safari user agent gets the one-line Add-to-Home-Screen hint and no
  card, because iOS never fires the event the card depends on.

A synthetic ``Event('beforeinstallprompt', {cancelable: true})`` is dispatched
on purpose: the browser's *decision* to install is not testable headlessly
(installability criteria are a browser policy), but the render path is exactly
the code this lane wrote, and ``preventDefault()`` is real on a cancelable
event.  Nothing here claims the browser would have offered the prompt itself.

Run: ``uv run pytest tests/e2e/test_pwa_install_playwright.py`` (needs Chromium
and a database the dev server can reach).
"""

from __future__ import annotations

import json

import pytest
from playwright.sync_api import Browser, BrowserContext, Page

#: The dev server is a session fixture and is not autouse: every test here needs
#: a real origin for the manifest and the page.
pytestmark = pytest.mark.usefixtures("server")

#: Same origin the e2e conftest starts the dev server on.
BASE_URL = "http://localhost:8765"
#: A page the shell renders at its own URL, without the first-run redirect that
#: ``/`` does on a fresh profile.
PAGE_PATH = "/system-status"
#: ``iphone`` Safari, which has no ``beforeinstallprompt``.
IOS_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Mobile/15E148 Safari/604.1"
)

CARD = """() => {
  const slot = document.getElementById('pwa-install-slot');
  const card = document.querySelector('[data-testid="pwa-install-card"]');
  const box = (sel) => {
    const el = document.querySelector(sel);
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return { w: Math.round(r.width), h: Math.round(r.height), top: Math.round(r.top) };
  };
  return {
    slotInBody: !!slot && !!slot.closest('body'),
    card: !!card,
    cardBox: box('[data-testid="pwa-install-card"]'),
    accept: box('.pwa-install-accept'),
    dismiss: box('.pwa-install-dismiss'),
    vw: document.documentElement.clientWidth,
  };
}"""


def _phone(browser: Browser, user_agent: str | None = None) -> BrowserContext:
    options = {"viewport": {"width": 390, "height": 844}, "ignore_https_errors": True}
    if user_agent:
        options["user_agent"] = user_agent
    return browser.new_context(**options)


def test_the_manifest_a_browser_fetches_is_backed_by_real_files(
    browser: Browser,
) -> None:
    context = _phone(browser)
    page: Page = context.new_page()
    response = page.request.get(f"{BASE_URL}/static/manifest.webmanifest")
    assert response.status == 200
    manifest = json.loads(response.text())
    assert manifest["display"] == "standalone"
    assert manifest["display_override"][0] == "standalone"

    sources = [icon["src"] for icon in manifest["icons"]]
    sources += [
        icon["src"] for shortcut in manifest["shortcuts"] for icon in shortcut["icons"]
    ]
    sources += [shot["src"] for shot in manifest["screenshots"]]
    for src in sources:
        asset = page.request.get(BASE_URL + src)
        assert asset.status == 200, src
        assert asset.headers["content-type"].startswith("image/"), (src, asset.headers)
        assert len(asset.body()) > 0, src
    context.close()


def test_the_install_card_renders_into_the_slot_at_a_phone_width(
    browser: Browser,
) -> None:
    context = _phone(browser)
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(f"{BASE_URL}{PAGE_PATH}", wait_until="load")
    page.wait_for_timeout(500)

    page.evaluate(
        "() => window.dispatchEvent(new Event('beforeinstallprompt', {cancelable: true}))"
    )
    page.wait_for_timeout(200)
    card = page.evaluate(CARD)

    assert card["slotInBody"], "the slot must be moved out of <template> into <body>"
    assert card["card"], "a beforeinstallprompt event must render the card"
    assert card["cardBox"]["w"] <= card["vw"], card["cardBox"]
    assert card["cardBox"]["top"] >= 58, "the card must sit below the app header"
    for control in ("accept", "dismiss"):
        box = card[control]
        assert box is not None, control
        assert box["w"] >= 44 and box["h"] >= 44, (control, box)
    assert errors == []

    # "Not now" is remembered, and a reload does not ask again.
    page.click(".pwa-install-dismiss")
    page.wait_for_timeout(100)
    assert page.evaluate("() => !!document.querySelector('.pwa-install-card')") is False
    dismissed = page.evaluate(
        "() => window.localStorage.getItem('hermes:pwaInstallDismissed')"
    )
    assert dismissed == "1"
    context.close()


def test_ios_gets_the_add_to_home_screen_hint_instead(browser: Browser) -> None:
    context = _phone(browser, user_agent=IOS_UA)
    page = context.new_page()
    page.goto(f"{BASE_URL}{PAGE_PATH}", wait_until="load")
    page.wait_for_timeout(500)

    hint = page.evaluate(
        """() => {
          const el = document.querySelector('[data-testid="pwa-ios-install-hint"]');
          const card = document.querySelector('[data-testid="pwa-install-card"]');
          if (!el) return null;
          const r = el.getBoundingClientRect();
          return { w: Math.round(r.width), h: Math.round(r.height),
                   text: el.textContent, card: !!card };
        }"""
    )
    assert hint is not None, "iOS Safari must get the hint without any event"
    assert "Add to Home Screen" in hint["text"]
    assert hint["card"] is False, "iOS must never draw a card it cannot honour"
    assert hint["w"] <= 390
    context.close()
