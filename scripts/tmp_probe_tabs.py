import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from playwright.sync_api import sync_playwright  # noqa: E402

from tests.e2e.conftest import chromium_executable  # noqa: E402

PAGES = [
    "/",
    "/history",
    "/insights",
    "/library",
    "/discover",
    "/recommend",
    "/cultural",
    "/quiz",
    "/explore",
    "/visualizer",
    "/memory",
    "/compatibility",
    "/system-status",
    "/digest",
    "/jobs",
    "/settings",
]

with sync_playwright() as pw:
    browser = pw.chromium.launch(executable_path=chromium_executable())
    for name, width, height in [("android", 412, 915), ("android-large", 480, 1040)]:
        ctx = browser.new_context(viewport={"width": width, "height": height})
        page = ctx.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        for path in PAGES:
            page.goto("http://127.0.0.1:8765" + path, wait_until="domcontentloaded")
            page.wait_for_timeout(700)
            data = page.evaluate(
                """() => {
                  const doc = document.documentElement;
                  const main = document.querySelector('.main-content') || document.querySelector('main');
                  const h = document.querySelector('.page-header');
                  return {
                    overflow: doc.scrollWidth > innerWidth + 1,
                    scrollW: doc.scrollWidth, vw: innerWidth,
                    mainW: main ? Math.round(main.getBoundingClientRect().width) : null,
                    headerH: h ? Math.round(h.getBoundingClientRect().height) : null,
                    bodyH: doc.scrollHeight,
                  };
                }"""
            )
            print(name, path, json.dumps(data), "errors", errors[-2:])
            errors.clear()
        ctx.close()
    browser.close()
